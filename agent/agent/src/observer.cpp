// cx-agent 观察器（阶段 0）：只记录，不改行为
//
// 原理：RegisterNatives 是 JNIEnv 函数表（JNINativeInterface）的一个槽位。
// 与其 inline hook libart，不如**换函数表指针**：每个 JNIEnv 的 functions 指针
// 指向的是进程共享的只读表，但我们可以在自己的表副本上改——
// 不过最简路径：直接 mprotect 那张表（它在一个可写页上，ART 自己初始化后不再改），
// 把 RegisterNatives 槽位换成我们的观察函数，其余槽位原样转发。
//
// ⚠️ 为什么不用 shadowhook 做这一步：观察 RN 只需要表指针替换（无指令补丁），
//    不会触发任何以代码完整性为目标的检测；shadowhook 留给阶段 1+ 的 inline 需求。
//
// 输出：/data/local/tmp/cx-agent/rn.log（本进程私有追加）
// 格式：class<TAB>method<TAB>sig<TAB>fn_addr<TAB>lib（lib 从 dladdr 反查）

#include <jni.h>
#include <dlfcn.h>
#include <pthread.h>
#include <sys/mman.h>
#include <sys/stat.h>
#include <unistd.h>
#include <fcntl.h>
#include <string>
#include <cstring>
#include <cstdio>
#include <cstdlib>
#include <android/log.h>

#define LOG_TAG "cx-agent"
#define LOGI(...) __android_log_print(ANDROID_LOG_INFO,  LOG_TAG, __VA_ARGS__)
#define LOGW(...) __android_log_print(ANDROID_LOG_WARN,  LOG_TAG, __VA_ARGS__)

namespace {

struct JNINativeInterface_;   // fwd
using RegisterNatives_t = jint(*)(JNIEnv*, jclass, const JNINativeMethod*, jint);

RegisterNatives_t g_origRN = nullptr;
pthread_mutex_t g_logMu = PTHREAD_MUTEX_INITIALIZER;
int g_logFd = -1;
pid_t g_myPid = 0;

void log_line(const char* cls, const char* name, const char* sig, void* fn) {
    Dl_info info{};
    const char* lib = "";
    if (dladdr(fn, &info) && info.dli_fname) lib = info.dli_fname;
    const char* base = strrchr(lib, '/');
    lib = base ? base + 1 : lib;

    pthread_mutex_lock(&g_logMu);
    if (g_logFd >= 0) {
        char buf[2048];
        int n = snprintf(buf, sizeof(buf), "%s\t%s\t%s\t%p\t%s\n",
                         cls, name, sig, fn, lib);
        if (n > 0) write(g_logFd, buf, (size_t)n);
    }
    pthread_mutex_unlock(&g_logMu);
}

// 观察函数：签名与 JNI 的 RegisterNatives 完全一致
jint observeRegisterNatives(JNIEnv* env, jclass clazz, const JNINativeMethod* methods, jint n) {
    // 先记录，再原样转发（不改变任何行为 = 观察模式）
    if (methods && n > 0 && n < 4096) {
        char clsName[256] = {0};
        // jclass 名字通过 JNI 拿（GetClassName 不可用，走 Object.toString 的
        // Class.getName 反射太重；直接 JNI 标准法：GetObjectClass + 没有直接 API。
        // 简化：用 java.lang.Class.getName via 反射一次）
        static jclass cClass = nullptr;
        static jmethodID getName = nullptr;
        if (!cClass && env) {
            jclass local = env->FindClass("java/lang/Class");
            if (local) {
                cClass = (jclass)env->NewGlobalRef(local);
                getName = env->GetMethodID(cClass, "getName", "()Ljava/lang/String;");
                env->DeleteLocalRef(local);
            }
        }
        if (cClass && getName) {
            jstring jn = (jstring)env->CallObjectMethod(clazz, getName);
            if (jn) {
                const char* s = env->GetStringUTFChars(jn, nullptr);
                if (s) { snprintf(clsName, sizeof(clsName), "%s", s); env->ReleaseStringUTFChars(jn, s); }
                env->DeleteLocalRef(jn);
            }
        }
        for (int i = 0; i < n; i++) {
            if (methods[i].name && methods[i].signature && methods[i].fnPtr) {
                log_line(clsName, methods[i].name, methods[i].signature, methods[i].fnPtr);
            }
        }
    }
    return g_origRN(env, clazz, methods, n);
}

void installObserver(JNIEnv* env) {
    // JNIEnv 的函数表在 ART 里是一张 const 表；但每个 JNIEnv* 实例的 functions
    // 指向同一张。Android 8+ 这张表所在页可写（art runtime 构造时就在堆上）。
    // 安全起见：mprotect 只在失败时兜底；如果表真只读（某些 ROM），
    // 打 WARN 并放弃（观察器失败 ≠ 崩溃）。
    auto* table = (JNINativeInterface*)env->functions;
    if (!table) return;
    const size_t slot = offsetof(JNINativeInterface, RegisterNatives);
    const uintptr_t page = (uintptr_t)table & ~(uintptr_t)(getpagesize() - 1);
    const uintptr_t slotEnd = (uintptr_t)table + slot + sizeof(void*);
    const size_t span = (slotEnd - page + getpagesize() - 1) & ~(size_t)(getpagesize() - 1);
    if (mprotect((void*)page, span, PROT_READ | PROT_WRITE) != 0) {
        LOGW("JNIEnv 表不可写（mprotect=%d），RN 观察器退化为仅日志", errno);
        return;
    }
    g_origRN = (RegisterNatives_t)table->RegisterNatives;
    if (!g_origRN) return;
    table->RegisterNatives = observeRegisterNatives;
    LOGI("RN 观察器已安装 (orig=%p)", (void*)g_origRN);
}

void openLog() {
    const char* dir = "/data/local/tmp/cx-agent";
    mkdir(dir, 0755);
    char path[256];
    snprintf(path, sizeof(path), "%s/rn.%d.log", dir, (int)getpid());
    g_logFd = open(path, O_WRONLY | O_CREAT | O_APPEND, 0644);
}

} // namespace

// agent 唯一导出：Zygisk 壳 dlopen 之后用 android_dlopen_ext 不可用时的常规构造器入口
__attribute__((constructor))
static void cx_agent_ctor() {
    if (g_myPid == 0) g_myPid = getpid();
    // 构造器里拿不到 JNIEnv —— 由 zygisk 壳在 postAppSpecialize 里通过
    // dlsym 找到本函数并传 env。这里只做无 env 的初始化。
    openLog();
    LOGI("agent ctor (pid=%d, observer)", (int)g_myPid);
}

// 供壳调用的入口（壳 dlopen 后 dlsym("cx_agent_init") 并传 env）
extern "C" __attribute__((visibility("default")))
void cx_agent_init(JNIEnv* env) {
    if (!env) return;
    openLog();
    installObserver(env);
    LOGI("agent init 完成 (pid=%d)", (int)getpid());
}
