// cx-agent Zygisk 壳（阶段 0：观察模式）—— 纯 C 子集，零 STL
//
// ⚠️ 2026-10-25 教训（docs/记忆-zygisk-agent.md）：ZygiskNext 用 builtin linker
//    装载模块，静态链 libc++ 会拖进 openlog/__sF/memfd_create 等无版本标签的
//    导入符号 ⇒ daemon preload 失败（"open module N ... not preloaded"）。
//    所以本文件**不许用任何 C++ STL**（std::string/std::vector 都不行），
//    只许 C 字符串 + 固定缓冲。
//
// 职责：companion 读配置；preAppSpecialize 过滤包名；postAppSpecialize dlopen agent。

#include <sys/types.h>
#include <sys/socket.h>
#include <sys/time.h>
#include <jni.h>
#include <sys/mman.h>
#include <sys/stat.h>
#include <fcntl.h>
#include <errno.h>
#include <time.h>
#include <pthread.h>
#include <sys/stat.h>
#include "zygisk.hpp"
#include "cx_dex.h"
#include "cx_dex_core.h"   // 生成物：agent-core dex（从 app 抄来的业务层），build_core.py --emit-header 生成
#include <unistd.h>
#include <cstring>
#include <cstdio>
#include <cstdlib>
#include <dlfcn.h>
#include <android/log.h>

#define LOG_TAG "cx-agent"
#define LOGI(...) __android_log_print(ANDROID_LOG_INFO,  LOG_TAG, __VA_ARGS__)
#define LOGW(...) __android_log_print(ANDROID_LOG_WARN,  LOG_TAG, __VA_ARGS__)
#define LOGE(...) __android_log_print(ANDROID_LOG_ERROR, LOG_TAG, __VA_ARGS__)

// 时效闸（一代 LSPosed native 的「强制更新窗口」移植 + Zygisk 版**用时校验**，见 time_gate.h）：
// **不做启动/心跳预热**（空闲不发对时包）；做题入口或 #TIMEGATE 时按需同步对时：
// 缓存新鲜(300s)→直接判 / 过期→当场同步对时(≤4.5s，10s 节流) / 彻底没时间→fail-closed。
// 每次校验后原子写 cache/cx-timegate.txt 给 WebUI 读（单行 key=value）。
// ⚠️ 必须定义在 LOG* 宏之后（头里的故障日志用它们）。
#include "time_gate.h"

namespace {

// ── 合并自 agent/src/observer.cpp（阶段 0：观察器内置，无第二个 .so）──

struct JNINativeInterface_;   // fwd
using RegisterNatives_t = jint(*)(JNIEnv*, jclass, const JNINativeMethod*, jint);

RegisterNatives_t g_origRN = nullptr;
// 观察记录上限：梆梆壳懒加载类会逐类注册，观察器每次反射 Class.getName + dladdr
// 会给页面加载加延迟（用户实测考试列表变慢）。前 500 条足够建符号表，之后直通。
static volatile int g_rnCount = 0;
static const int kRnCap = 500;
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
    if (__sync_fetch_and_add(&g_rnCount, 1) >= kRnCap) {
        return g_origRN(env, clazz, methods, n);   // 超限直通：零额外开销
    }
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
    snprintf(path, sizeof(path), "/data/data/com.chaoxing.mobile/cache/cx-rn.%d.log", (int)getpid());
    g_logFd = open(path, O_WRONLY | O_CREAT | O_APPEND, 0644);
}



constexpr const char* kAgentPath = "/data/local/tmp/cx-agent/agent.so";
constexpr const char* kTargetsFile = "/data/local/tmp/cx-agent/targets.txt";

bool is_target(const char* pkg) {
    return pkg && strcmp(pkg, "com.chaoxing.mobile") == 0;
}

bool read_full_fd(int fd, void* buf, unsigned n) {
    char* p = (char*)buf;
    unsigned got = 0;
    while (got < n) {
        long r = read(fd, p + got, n - got);
        if (r <= 0) return false;
        got += (unsigned)r;
    }
    return true;
}

// companion socket（注入进程 ↔ root 守护）收发超时：一代 native 的 socket 作业超时
// = 4000ms（native-lib.cpp:366 kPerSourceTimeoutMs，靠 SO_RCVTIMEO/SO_SNDTIMEO 实现）。
// 一代没有 companion，这是"按一代同机制/同值"补的：任一端不读/不写时最多等 4s，
// 超时后 read/write 返回 -1(EAGAIN) → 调用方走既有降级（读配置失败=默认开），不挂死启动线程。
static void set_socket_timeout_ms(int fd, int ms) {
    if (fd < 0 || ms <= 0) return;
    struct timeval tv;
    tv.tv_sec = ms / 1000;
    tv.tv_usec = (ms % 1000) * 1000;
    setsockopt(fd, SOL_SOCKET, SO_RCVTIMEO, &tv, sizeof(tv));
    setsockopt(fd, SOL_SOCKET, SO_SNDTIMEO, &tv, sizeof(tv));
}

// 带超时的"写全"：对端不读时 write 可能阻塞（SO_SNDTIMEO 到点返回 EAGAIN）或短写；
// 返回 false 由调用方 WARN + 收工（companion 守护只做配置下发，失败不该把进程挂住）。
static bool write_all_fd(int fd, const void* buf, size_t n) {
    const char* p = (const char*)buf;
    size_t sent = 0;
    while (sent < n) {
        ssize_t w = write(fd, p + sent, n - sent);
        if (w < 0) {
            if (errno == EINTR) continue;
            return false;                  // 含 EAGAIN/EWOULDBLOCK = SO_SNDTIMEO 超时
        }
        if (w == 0) return false;
        sent += (size_t)w;
    }
    return true;
}


// ══ 阶段1：WebView 桥（纯 JNI 反射 + 调用，零 hook）════════════════════
// 链路：触发文件(cache/cx-trigger) → 轮询线程 → Handler(mainLooper).post(CxRunnable)
//       → nativeRun(主线程) → WindowManagerGlobal.mViews 遍历找 WebView
//       → evaluateJavascript(console.log CXRESULT...) → chromium logcat 可见

static JavaVM* g_vm = nullptr;
static jclass g_runClass = nullptr;      // CxRunnable（global ref）
static jmethodID g_runCtor = nullptr;
static jclass g_cbClass = nullptr;
static jclass g_fetchClass = nullptr;
static jclass g_coreClass = nullptr;     // cxagent.core.AgentBridge（agent-core dex）
static jmethodID g_coreAsk = nullptr;    // AgentBridge.ask(String,String) -> String
static jmethodID g_coreAskWithImages = nullptr;  // AgentBridge.askWithImages(String,String,Z)（新 dex；老 dex 回退 ask）
static bool g_warnedNoAskWithImages = false;     // 回退 ask 的 WARN 只打一次
static jmethodID g_coreNextJs = nullptr; // AgentBridge.nextJs(String) -> String（新 dex；老 dex 置 null）
static bool g_warnedNoNextJs = false;    // 老 dex 没有 nextJs 的 WARN 只打一次
// #HUD 应用内悬浮窗（第一切片）：C 壳经 AgentBridge 转调 CxHud（agent-core dex）。
// 签名 (Landroid/view/ViewGroup;Ljava/lang/String;)Z —— 发布后别改。
static jmethodID g_coreHudShow = nullptr;    // AgentBridge.hudShow(ViewGroup,String) -> boolean
static jmethodID g_coreHudHide = nullptr;    // AgentBridge.hudHide() -> boolean
static jmethodID g_coreHudToggle = nullptr;  // AgentBridge.hudToggle(ViewGroup,String) -> boolean
static bool g_warnedNoHud = false;       // 老 dex 没有 HUD 入口的 WARN 只打一次
static jmethodID g_cbCtor = nullptr;
static pthread_t g_pollThread = 0;
static int g_resFd = -1;
// stage3 读题： #DUMPHTML 把整页 outerHTML 存文件；#PARSEHTML 交给 agent-core 的 QuestionParser
static const char* kPageHtmlPath = "/data/data/com.chaoxing.mobile/cache/cx-page.html";
static const char* kParseJsonPath = "/data/data/com.chaoxing.mobile/cache/cx-parse.json";
static volatile int g_dumpWanted = 0;
static volatile size_t g_dumpBestLen = 0;
static volatile int g_dumpSavedSeq = 0;   // dump 回调成功保存了几份（poller 侧 #AI2R 用它判断"新页面已落盘"）
// 页面刷新等待超时（#DUMPHTML 普通触发 与 #AI2R 共用）：
// 一代 native 没有对应等待（JS 注入是 fire-and-forget，见下方超时对标注释）⇒ 值沿用 #AI2R 的 15s；
// 超时清 g_dumpWanted + WARN，别让"等页面回执"的状态永远挂着。
#define CX_PAGE_DUMP_TIMEOUT_SECONDS 15
static struct timespec g_pageDumpDeadline = {0, 0};   // 当前 g_dumpWanted 的 deadline
// #AI2R：「先刷新当前页（#DUMPHTML 同款）再跑 #AI2 全链路」的状态机（poller 线程读写）。
// 用 g_dumpSavedSeq 判断刷新完成，比文件 mtime 可靠（同一秒内写盘也能区分；mtime 只有秒级）。
static volatile int g_ai2AfterDump = 0;             // 1 = 已派发 dump，等新页面落盘
static int g_ai2DumpSeqAt = 0;                      // 触发时的 dump 保存序号
static char g_jsPayload[65536] = {0};   // 触发文件携带的 JS（空 = 默认探针）；承载 AnswerScripts 生成的大 JS（最大资产 13KB+参数）
static char g_shot[600000] = {0};        // vision 截图 base64（定义在此，ai_pipeline.h 共用）
// 自动下一题状态（poller 线程驱动）：1=待点下一题 2=待重放 #AI
static volatile int g_anStage = 0;
static volatile int g_busy = 0;          // 一轮 AI 流水进行中：手动触发一律忽略（共享 g_jsPayload 会被循环覆盖——今晚 null 元凶）
static struct timespec g_busyAt = {0, 0}; // busy 起始（60s 超时自愈——读题全 null 时走不到作答回执解锁点，会死锁，踩过）
static volatile int g_rxBad = 0;          // 本轮回执中"读题失败"个数（null/no_container）
static volatile int g_retry = 0;          // 读题失败自动重试次数（上限 3）
static struct timespec g_anAt = {0, 0};
// #HUD 状态（触发文件在 poller 线程只置 pending，主线程 nativeRunImpl 消费）：
// 为什么不在 poller 线程直接调 Java：View 操作必须主线程；而 mViews 根只有主线程那份最准。
static volatile int g_hudPending = 0;   // 0=无 1=show/update 2=hide 3=toggle
static volatile int g_hudNoJs = 0;      // 本次主线程任务只为 HUD，不派发 JS（HUD 触发不占 AI 流水）
static volatile int g_hudAttached = 0;  // 最近一次 Java 返回"已显示"（只用于日志/排查）
static char g_hudText[256] = {0};       // 最近一次 HUD 文本（poller 写、主线程读；命令幂等，短暂竞态可接受）

// #ANSWERJS/#AI2 多 WebView 回执聚合（一次派发给 N 个 WebView、每个回一条；回调都在主线程）。
// 只有题目那个 WebView 会真正作答，其余回"未找到选项"——聚合结果落盘便于回读、日志只打一行汇总。
// 时序：ans_agg_begin()（派发前）→ nativeRun 执行完记录 WebView 个数 → evaluateJavascript
//       回调 ans_agg_on_result() 累加 → 收满 expected 条落盘 cache/cx-answer-result.json。
// 线程：计数用 __sync 原子（volatile 兜底）；两个 JSON 片段缓冲只在主线程追加。
static const char* kAnswerResultPath = "/data/data/com.chaoxing.mobile/cache/cx-answer-result.json";
static volatile int g_ansAggOn = 0;        // 1 = 本轮作答派发还在等回执
static volatile int g_ansExpected = -1;    // 本轮 WebView 个数（nativeRun 里记录；-1=还没记录）
static volatile int g_ansGot = 0;          // 已收回执条数（__sync 原子累加）
static volatile int g_ansHitCount = 0;     // 判定"命中"的条数
static volatile int g_runSeq = 0;          // nativeRun 执行序号
static volatile int g_dispatchSeq = 0;     // dispatchMainThread 成功 post 次数
static volatile int g_ansStartAtSeq = -1;  // 本轮作答 JS 是第几个 runnable（序号对齐用）
static char g_ansHits[8192] = {0};         // 命中回执 JSON 片段（逗号分隔）
static char g_ansIgnored[8192] = {0};      // 忽略回执 JSON 片段
static size_t g_ansHitsLen = 0;
static size_t g_ansIgnoredLen = 0;
static void ans_agg_begin(void);
static void ans_agg_on_dispatch(int webViewCount);
static void ans_agg_on_result(int tag, const char* result);
static bool ensureCoreClass(JNIEnv* env);   // 定义在后面（stage2 装载 agent-core dex）

static void safe_clear_exc(JNIEnv* env, const char* where) {
    if (env->ExceptionCheck()) {
        env->ExceptionDescribe();       // 打到 logcat
        env->ExceptionClear();
        LOGW("jni 异常已清除 @ %s", where);
    }
}


// 递归找视图树里的 WebView（mViews 只给根，WebView 在子树里）
// evalJs=false = 只定位（HUD 找"含 WebView 的根 ViewGroup"用），不往 WebView 注 JS。
struct WvCtx { JNIEnv* env; jclass webCls; jmethodID eval; jclass cbCls; jmethodID cbCtor;
               int found; int visited; bool evalJs; };

// vision 截图：View.draw(Bitmap) → JPEG → Base64 → g_shot（主线程内调用）
static int g_shotWanted = 0;       // 触发时装载（cfg.vision）
static void snapWebView(JNIEnv* env, jobject view) {
    jclass vClass = env->GetObjectClass(view);
    jmethodID getW = env->GetMethodID(vClass, "getWidth", "()I");
    jmethodID getH = env->GetMethodID(vClass, "getHeight", "()I");
    if (!getW || !getH) { env->DeleteLocalRef(vClass); return; }
    int w = env->CallIntMethod(view, getW), h = env->CallIntMethod(view, getH);
    if (w < 50 || h < 50 || w > 2200 || h > 4000) { env->DeleteLocalRef(vClass); return; }
    jclass bmpClass = env->FindClass("android/graphics/Bitmap");
    jclass cfgClass = env->FindClass("android/graphics/Bitmap$Config");
    jfieldID argb = env->GetStaticFieldID(cfgClass, "ARGB_8888", "Landroid/graphics/Bitmap$Config;");
    jobject cfgV = env->GetStaticObjectField(cfgClass, argb);
    jmethodID createBmp = env->GetStaticMethodID(bmpClass, "createBitmap",
        "(IILandroid/graphics/Bitmap$Config;)Landroid/graphics/Bitmap;");
    jobject bmp = env->CallStaticObjectMethod(bmpClass, createBmp, w, h, cfgV);
    if (!bmp || env->ExceptionCheck()) { env->ExceptionClear(); env->DeleteLocalRef(vClass); return; }
    jclass canvasClass = env->FindClass("android/graphics/Canvas");
    jmethodID canvasCtor = env->GetMethodID(canvasClass, "<init>", "(Landroid/graphics/Bitmap;)V");
    jobject canvas = env->NewObject(canvasClass, canvasCtor, bmp);
    jmethodID draw = env->GetMethodID(vClass, "draw", "(Landroid/graphics/Canvas;)V");
    env->CallVoidMethod(view, draw, canvas);
    if (env->ExceptionCheck()) env->ExceptionClear();
    // 压缩（限宽：>900 时创建 1/2 缩放位图——简化：只压 quality）
    jclass baosClass = env->FindClass("java/io/ByteArrayOutputStream");
    jmethodID baosCtor = env->GetMethodID(baosClass, "<init>", "()V");
    jobject baos = env->NewObject(baosClass, baosCtor);
    jclass fmtClass = env->FindClass("android/graphics/Bitmap$CompressFormat");
    jfieldID jpegF = env->GetStaticFieldID(fmtClass, "JPEG", "Landroid/graphics/Bitmap$CompressFormat;");
    jobject jpegV = env->GetStaticObjectField(fmtClass, jpegF);
    jmethodID compress = env->GetMethodID(bmpClass, "compress",
        "(Landroid/graphics/Bitmap$CompressFormat;ILjava/io/OutputStream;)Z");
    env->CallBooleanMethod(bmp, compress, jpegV, 55, baos);
    jclass b64Class = env->FindClass("android/util/Base64");
    jmethodID toB64 = env->GetStaticMethodID(b64Class, "encodeToString", "([BI)Ljava/lang/String;");
    jfieldID noWrap = env->GetStaticFieldID(b64Class, "NO_WRAP", "I");
    jint noWrapV = env->GetStaticIntField(b64Class, noWrap);
    jmethodID toBarr = env->GetMethodID(baosClass, "toByteArray", "()[B");
    jbyteArray barr = (jbyteArray)env->CallObjectMethod(baos, toBarr);
    jstring b64 = (jstring)env->CallStaticObjectMethod(b64Class, toB64, barr, noWrapV);
    if (b64 && !env->ExceptionCheck()) {
        const char* p = env->GetStringUTFChars(b64, nullptr);
        if (p) { snprintf(g_shot, sizeof(g_shot), "%s", p); env->ReleaseStringUTFChars(b64, p); }
        LOGI("vision 截图完成：%dx%d → %zu 字节 base64", w, h, strlen(g_shot));
    } else env->ExceptionClear();
    env->DeleteLocalRef(vClass); env->DeleteLocalRef(bmp); env->DeleteLocalRef(canvas);
    env->DeleteLocalRef(baos); env->DeleteLocalRef(barr); env->DeleteLocalRef(b64);
}

static void walkForWebView(WvCtx* c, jobject v, int depth) {
    if (!v || depth > 25 || c->visited > 2000) return;
    c->visited++;
    JNIEnv* env = c->env;
    if (env->IsInstanceOf(v, c->webCls)) {
        c->found++;
        // vision：只截第一个（题面）WebView（仅真正的 JS 派发轮次才需要；HUD 定位轮不截）
        if (c->evalJs && g_shotWanted && !g_shot[0] && c->found == 1) snapWebView(env, v);
        if (c->evalJs) {
            // 触发文件携带的 JS（空 = 默认标题探针）；表达式求值，结果走 Cb → native
            const char* js = g_jsPayload[0] ? g_jsPayload : "document.title + ' @ ' + location.href";
            jstring jss = env->NewStringUTF(js);
            jobject cb = env->NewObject(c->cbCls, c->cbCtor, (jint)c->found);
            env->CallVoidMethod(v, c->eval, jss, cb);
            env->DeleteLocalRef(jss); env->DeleteLocalRef(cb);
            safe_clear_exc(env, "evaluateJavascript");
            LOGI("WebView 命中#%d（depth=%d），带回调注入", c->found, depth);
        } else {
            LOGI("WebView 命中#%d（depth=%d），仅定位不注 JS（HUD 找挂点）", c->found, depth);
        }
    }
    // 是 ViewGroup 就走子节点
    jclass vgClass = env->FindClass("android/view/ViewGroup");
    if (vgClass && env->IsInstanceOf(v, vgClass)) {
        jmethodID cnt = env->GetMethodID(vgClass, "getChildCount", "()I");
        jmethodID get = env->GetMethodID(vgClass, "getChildAt", "(I)Landroid/view/View;");
        jint n = env->CallIntMethod(v, cnt);
        for (jint i = 0; i < n && i < 64; i++) {
            jobject ch = env->CallObjectMethod(v, get, i);
            if (ch) { walkForWebView(c, ch, depth + 1); env->DeleteLocalRef(ch); }
        }
        safe_clear_exc(env, "walk");
    }
    if (vgClass) env->DeleteLocalRef(vgClass);
}

// ══ #HUD：应用内悬浮窗（第一切片 + 修复轮）══════════════════════════════
// 原理：把 CxHud 的 TextView addView 到**超星当前窗口的 DecorView**（就是 mViews 的根），
//       不需要 SYSTEM_ALERT_WINDOW、不碰任何 hook（View 是加进宿主已有窗口，不是系统级浮窗）。
// C 侧只做三件事：
//   1) 主线程内把触发命令变成 g_hudPending（poller 线程只置标志，不碰 View）；
//   2) 从 mViews 里挑挂载根：**优先含 WebView 的根 ViewGroup**（题目窗口）；超星首页等
//      原生页面没有 WebView ⇒ 退到**最后一个根 ViewGroup**（≈当前 Activity 的 DecorView），
//      两种都优先 isAttachedToWindow() 的；一个根 ViewGroup 都没有才 WARN；
//   3) 经 AgentBridge.hudShow/hudHide/hudToggle（agent-core dex）转调 CxHud。
// Java 侧失败一律 boolean=false + WARN，绝不影响读题/作答；老 dex 没有这三个方法 → 只 WARN 一次。
//
// 容器跟踪（Activity 重建自动重挂）：
//   每次 HUD 触发都重新从 mViews 取根（旧窗口的 DecorView 已被 WindowManagerGlobal 移出；
//   新 Activity 的 DecorView 是**另一个对象**）。另用 weak global ref 记住"上次成功挂载的
//   容器"，只用于日志判定：容器对象变了 = Activity 重建/换窗口 → 重挂；没变但
//   isAttachedToWindow()==false = 容器失效 → 也重挂。
//   Java 的 CxHud.attach 幂等：同一个 View 跨根时会先 removeView 旧根再 addView 新根，
//   不会出现"同一个 View 加进两个父容器"（那会抛 IllegalStateException）。

// 上次成功挂载的容器（weak global ref；nullptr = 没挂过/已清理）。
// 只做判定与日志，不参与 View 操作；weak 引用不会拖住被销毁的 Activity。
static jobject g_hudRootWeak = nullptr;

// View 是否已挂到窗口上（API 19+；取不到方法/异常一律按 false 处理，不影响挂载）
static bool hud_view_attached(JNIEnv* env, jobject view) {
    if (!view) return false;
    jclass vCls = env->FindClass("android/view/View");
    if (!vCls) { safe_clear_exc(env, "HUD FindClass View"); return false; }
    jmethodID m = env->GetMethodID(vCls, "isAttachedToWindow", "()Z");
    bool attached = false;
    if (m) {
        jboolean r = env->CallBooleanMethod(view, m);
        if (env->ExceptionCheck()) safe_clear_exc(env, "isAttachedToWindow");
        else attached = (r == JNI_TRUE);
    }
    env->DeleteLocalRef(vCls);
    return attached;
}

// 从 mViews 里挑 HUD 挂载根。返回本地引用（调用方 DeleteLocalRef），挑不到返回 nullptr。
// 优先级：① 最后一个"含 WebView 且已 attach"的根 → ② 最后一个含 WebView 的根 →
//         ③ 最后一个"已 attach"的根 ViewGroup → ④ 最后一个根 ViewGroup。
// whyOut（可选）写选中的原因，只进日志。
static jobject hud_pick_root(JNIEnv* env, jobject views, jmethodID sizeM, jmethodID getM,
                             const char** whyOut) {
    if (whyOut) *whyOut = nullptr;
    jclass webCls = env->FindClass("android/webkit/WebView");
    jclass vgCls = env->FindClass("android/view/ViewGroup");
    if (!webCls || !vgCls) {
        safe_clear_exc(env, "HUD FindClass");
        if (webCls) env->DeleteLocalRef(webCls);
        if (vgCls) env->DeleteLocalRef(vgCls);
        return nullptr;
    }
    const jint n = env->CallIntMethod(views, sizeM);

    // ── ① 优先：含 WebView 的根（题目/考试窗口）──
    jobject wvAny = nullptr;      // 最后一个含 WebView 的根
    jobject wvAtt = nullptr;      // 最后一个含 WebView 且已 attach 的根
    for (jint i = 0; i < n && i < 32; i++) {
        jobject root = env->CallObjectMethod(views, getM, i);
        if (!root) continue;
        if (!env->IsInstanceOf(root, vgCls)) { env->DeleteLocalRef(root); continue; }
        WvCtx c = { env, webCls, nullptr, nullptr, nullptr, 0, 0, false };
        walkForWebView(&c, root, 0);
        if (c.found > 0) {
            if (wvAny) env->DeleteLocalRef(wvAny);
            wvAny = root;                             // 引用转交
            if (hud_view_attached(env, root)) {
                if (wvAtt) env->DeleteLocalRef(wvAtt);
                wvAtt = env->NewLocalRef(root);        // 单独持一个本地引用
            }
        } else {
            env->DeleteLocalRef(root);
        }
    }
    if (wvAtt) {
        if (wvAny) env->DeleteLocalRef(wvAny);
        if (whyOut) *whyOut = "含 WebView 的根（已 attach）";
        env->DeleteLocalRef(webCls);
        env->DeleteLocalRef(vgCls);
        safe_clear_exc(env, "hud_pick_root");
        return wvAtt;
    }
    if (wvAny) {
        if (whyOut) *whyOut = "含 WebView 的根（未 attach，页面加载中？）";
        env->DeleteLocalRef(webCls);
        env->DeleteLocalRef(vgCls);
        safe_clear_exc(env, "hud_pick_root");
        return wvAny;
    }

    // ── ② 兜底：最后一个根 ViewGroup（超星首页/原生页面没有 WebView，修的就是这个场景）──
    jobject vgAny = nullptr;
    jobject vgAtt = nullptr;
    for (jint i = 0; i < n && i < 32; i++) {
        jobject root = env->CallObjectMethod(views, getM, i);
        if (!root) continue;
        if (!env->IsInstanceOf(root, vgCls)) { env->DeleteLocalRef(root); continue; }
        if (vgAny) env->DeleteLocalRef(vgAny);
        vgAny = root;
        if (hud_view_attached(env, root)) {
            if (vgAtt) env->DeleteLocalRef(vgAtt);
            vgAtt = env->NewLocalRef(root);
        }
    }
    env->DeleteLocalRef(webCls);
    env->DeleteLocalRef(vgCls);
    safe_clear_exc(env, "hud_pick_root");
    if (vgAtt) {
        if (vgAny) env->DeleteLocalRef(vgAny);
        if (whyOut) *whyOut = "无 WebView，退到最后根 ViewGroup（已 attach）";
        return vgAtt;
    }
    if (vgAny) {
        if (whyOut) *whyOut = "无 WebView，退到最后根 ViewGroup（未 attach）";
        return vgAny;
    }
    return nullptr;
}

// 主线程内执行一次 HUD 操作（g_hudPending 已置；调用后清零）。任何失败只 WARN 不崩。
static void hud_apply(JNIEnv* env, jobject views, jmethodID sizeM, jmethodID getM) {
    const int op = g_hudPending;
    g_hudPending = 0;
    if (op <= 0) return;
    if (!ensureCoreClass(env)) {
        LOGW("#HUD：agent-core dex 装载失败，忽略本次 HUD 请求");
        return;
    }
    if (!g_coreHudShow || !g_coreHudHide) {
        if (!g_warnedNoHud) {
            g_warnedNoHud = true;
            LOGW("#HUD：当前 agent-core dex 没有 hudShow/hudHide（老 dex），忽略 #HUD"
                 "（重编 dex 后可用，见 agent/README.md）");
        }
        return;
    }
    if (op == 2) {                       // hide
        jboolean ok = env->CallStaticBooleanMethod(g_coreClass, g_coreHudHide);
        if (env->ExceptionCheck()) safe_clear_exc(env, "hudHide");
        g_hudAttached = 0;
        if (g_hudRootWeak) {             // 已摘掉：忘掉容器，下次 show 按"首次挂载"走
            env->DeleteWeakGlobalRef(g_hudRootWeak);
            g_hudRootWeak = nullptr;
        }
        if (ok) LOGI("HUD hide ok");
        else LOGW("HUD hide 未成功（本来没挂？详见 logcat cx-agent-hud）");
        return;
    }
    const char* why = nullptr;
    jobject root = hud_pick_root(env, views, sizeM, getM, &why);
    if (!root) {
        LOGW("#HUD：mViews 里一个可用根 ViewGroup 都没有（roots 为空/只剩非 ViewGroup？），"
             "本次忽略（不影响作答）");
        return;
    }
    // 容器跟踪：只影响日志与"是否需要重挂"的判断；真正的跨根搬移在 Java attach 里做。
    if (!g_hudRootWeak) {
        LOGI("HUD 首次挂载：选根=%s", why ? why : "?");
    } else if (!env->IsSameObject(g_hudRootWeak, root)) {
        LOGI("HUD 容器变化（Activity 重建/换窗口）→ 从旧根摘下、重挂到新根（选根=%s）",
             why ? why : "?");
    } else if (!hud_view_attached(env, root)) {
        LOGI("HUD 容器已失效（isAttachedToWindow=false）→ 重挂（选根=%s）", why ? why : "?");
    } else {
        LOGI("HUD 容器未变（同一根，走 Java attach 幂等更新；选根=%s）", why ? why : "?");
    }
    const char* text = g_hudText[0] ? g_hudText : "cx-agent";
    jstring jt = env->NewStringUTF(text);
    bool mounted = false;
    if (op == 3) {                       // toggle（音量键组合键）
        if (!g_coreHudToggle) {
            LOGW("#HUD：当前 dex 没有 hudToggle，忽略 toggle");
            env->DeleteLocalRef(jt);
            env->DeleteLocalRef(root);
            return;
        }
        jboolean vis = env->CallStaticBooleanMethod(g_coreClass, g_coreHudToggle, root, jt);
        if (env->ExceptionCheck()) safe_clear_exc(env, "hudToggle");
        g_hudAttached = vis ? 1 : 0;
        mounted = (vis == JNI_TRUE);
        LOGI("HUD toggle：现在显示=%d（选根=%s）", (int)vis, why ? why : "?");
    } else {                             // show / update
        jboolean ok = env->CallStaticBooleanMethod(g_coreClass, g_coreHudShow, root, jt);
        if (env->ExceptionCheck()) safe_clear_exc(env, "hudShow");
        g_hudAttached = ok ? 1 : 0;
        mounted = (ok == JNI_TRUE);
        if (mounted) LOGI("HUD show ok：%d 字节文本（text=%s）", (int)strlen(text), text);
        else LOGW("HUD show 失败（详见 logcat cx-agent-hud / cx-agent-core）");
    }
    if (mounted) {
        // 记住容器：weak global ref，不拖住被销毁的 Activity。
        if (g_hudRootWeak) env->DeleteWeakGlobalRef(g_hudRootWeak);
        g_hudRootWeak = env->NewWeakGlobalRef(root);
        if (!g_hudRootWeak) {
            LOGW("#HUD：容器 weak 引用创建失败（不影响 HUD，只是重建日志会退化成首次挂载）");
        }
    }
    env->DeleteLocalRef(jt);
    env->DeleteLocalRef(root);
}

// 主线程执行：扫 WebView + 注 JS
static void nativeRunImpl(JNIEnv* env) {
    // WindowManagerGlobal.getInstance().mViews (ArrayList<View>)
    jclass wmgClass = env->FindClass("android/view/WindowManagerGlobal");
    if (!wmgClass) { safe_clear_exc(env, "FindClass WMG"); return; }
    jmethodID getInstance = env->GetStaticMethodID(wmgClass, "getInstance", "()Landroid/view/WindowManagerGlobal;");
    jfieldID mViews = env->GetFieldID(wmgClass, "mViews", "Ljava/util/ArrayList;");
    if (!getInstance || !mViews) { safe_clear_exc(env, "WMG members"); env->DeleteLocalRef(wmgClass); return; }
    jobject wmg = env->CallStaticObjectMethod(wmgClass, getInstance);
    jobject views = wmg ? env->GetObjectField(wmg, mViews) : nullptr;
    if (!views) { LOGW("mViews 拿不到"); env->DeleteLocalRef(wmgClass); return; }

    jclass webViewClass = env->FindClass("android/webkit/WebView");
    if (!webViewClass) { safe_clear_exc(env, "FindClass WebView"); env->DeleteLocalRef(wmgClass); return; }
    jmethodID eval = env->GetMethodID(webViewClass, "evaluateJavascript",
                                      "(Ljava/lang/String;Landroid/webkit/ValueCallback;)V");

    jclass listClass = env->FindClass("java/util/ArrayList");
    jmethodID sizeM = env->GetMethodID(listClass, "size", "()I");
    jmethodID getM = env->GetMethodID(listClass, "get", "(I)Ljava/lang/Object;");

    // #HUD 第一切片：HUD 操作优先（复用同一份 mViews/主线程），本次只为 HUD 就不派发 JS。
    if (g_hudPending) {
        hud_apply(env, views, sizeM, getM);
        if (g_hudNoJs) {
            g_hudNoJs = 0;
            LOGI("HUD 处理完成（本次触发不派发 JS）");
            env->DeleteLocalRef(wmgClass);
            env->DeleteLocalRef(webViewClass);
            env->DeleteLocalRef(listClass);
            if (views) env->DeleteLocalRef(views);
            if (wmg) env->DeleteLocalRef(wmg);
            return;
        }
    }

    jint n = views ? env->CallIntMethod(views, sizeM) : 0;
    WvCtx ctx = { env, webViewClass, eval, g_cbClass, g_cbCtor, 0, 0, true };
    for (jint i = 0; i < n && i < 32; i++) {
        jobject v = env->CallObjectMethod(views, getM, i);
        if (v) { walkForWebView(&ctx, v, 0); env->DeleteLocalRef(v); }
    }
    LOGI("主线程扫描完成：roots=%d visited=%d WebView=%d%s", (int)n, ctx.visited, ctx.found,
         ctx.found ? "" : "（视图树里没有 WebView）");
    ans_agg_on_dispatch(ctx.found);   // 若是本轮作答派发：记录 WebView 个数，开始等回执
    env->DeleteLocalRef(wmgClass);
    env->DeleteLocalRef(webViewClass);
    env->DeleteLocalRef(listClass);
    if (views) env->DeleteLocalRef(views);
    if (wmg) env->DeleteLocalRef(wmg);
}

// CxRunnable.nativeRun 的 JNI 实现（主线程）
static void JNICALL cxNativeRun(JNIEnv* env, jclass) {
    LOGI("nativeRun：已上主线程 (tid=%d)", (int)gettid());
    nativeRunImpl(env);
}

// 4 位十六进制（json \uXXXX）
static int json_hex4(const char* p) {
    int v = 0;
    for (int k = 0; k < 4; k++) {
        char c = p[k];
        int d;
        if (c >= '0' && c <= '9') d = c - '0';
        else if (c >= 'a' && c <= 'f') d = c - 'a' + 10;
        else if (c >= 'A' && c <= 'F') d = c - 'A' + 10;
        else return -1;
        v = v * 16 + d;
    }
    return v;
}

// evaluateJavascript 回调值是 JSON 字符串编码（"..."，内含 \" \\ \n \u003C 等）——解一层
// ⚠️ 必须处理 \uXXXX：Android 的 JSON 编码会把 < > & ' = 等转成 \u 转义；只当它字面量
//    会把整页 HTML 解成 "u003Chtml..."，parser 一个容器都找不到（2026-10-28 真机踩到）。
static void json_unwrap(const char* in, char* out, size_t outSz) {
    size_t i = 0, o = 0;
    size_t n = strlen(in);
    if (n >= 2 && in[0] == '"' && in[n-1] == '"') { i = 1; n -= 1; }
    while (i < n && o + 4 < outSz) {
        char ch = in[i];
        if (ch != '\\' || i + 1 >= n) { out[o++] = ch; i++; continue; }
        char c = in[i+1];
        if (c == 'u' && i + 5 < n) {
            int cp = json_hex4(in + i + 2);
            if (cp < 0) { out[o++] = c; i += 2; continue; }
            i += 6;
            // UTF-16 代理对（emoji 等）
            if (cp >= 0xD800 && cp <= 0xDBFF && i + 5 < n && in[i] == '\\' && in[i+1] == 'u') {
                int lo = json_hex4(in + i + 2);
                if (lo >= 0xDC00 && lo <= 0xDFFF) {
                    cp = 0x10000 + ((cp - 0xD800) << 10) + (lo - 0xDC00);
                    i += 6;
                }
            }
            // 转 UTF-8
            if (cp < 0x80) out[o++] = (char)cp;
            else if (cp < 0x800) {
                out[o++] = (char)(0xC0 | (cp >> 6));
                out[o++] = (char)(0x80 | (cp & 0x3F));
            } else if (cp < 0x10000) {
                out[o++] = (char)(0xE0 | (cp >> 12));
                out[o++] = (char)(0x80 | ((cp >> 6) & 0x3F));
                out[o++] = (char)(0x80 | (cp & 0x3F));
            } else {
                out[o++] = (char)(0xF0 | (cp >> 18));
                out[o++] = (char)(0x80 | ((cp >> 12) & 0x3F));
                out[o++] = (char)(0x80 | ((cp >> 6) & 0x3F));
                out[o++] = (char)(0x80 | (cp & 0x3F));
            }
            continue;
        }
        i += 2;
        if (c == 'n') out[o++] = '\n';
        else if (c == 't') out[o++] = '\t';
        else if (c == 'r') out[o++] = '\r';
        else if (c == 'b') out[o++] = '\b';
        else if (c == 'f') out[o++] = '\f';
        else out[o++] = c;        // \" \\ \/ 等
    }
    out[o] = 0;
}

// evaluateJavascript 结果直达（比 console 通道可靠：release WebView 不转发 console）
// AI 编排的前向声明（实现见 ai_pipeline.h，在文件后段 include）
// AI 编排入口（实现见 ai_pipeline.h，文件后段 include）
static void ai_on_question(JNIEnv* env, const char* unwrapped);
static bool ai_should_auto_next(const char* unwrapped);
static void ai_on_http(JNIEnv* env, int tag, const char* body);
static void JNICALL cxNativeResult(JNIEnv* env, jobject, jint tag, jstring v) {
    const char* s = v ? env->GetStringUTFChars(v, nullptr) : "(null)";
    size_t len = s ? strlen(s) : 0;
    LOGI("CXRESULT#%d: len=%zu %.*s", (int)tag, len, (int)(len > 300 ? 300 : len), s ? s : "?");
    // stage3： #DUMPHTML 的回执 —— 取"含题目容器且最长"的那份 HTML 存文件（多 WebView 时挑题面）
    if (g_dumpWanted && s && len > 500) {
        char* ubuf = (char*)malloc(len + 8);
        if (ubuf) {
            json_unwrap(s, ubuf, len + 8);
            size_t ulen = strlen(ubuf);
            bool looksQuestion = strstr(ubuf, "singleQuesId") || strstr(ubuf, "questionWrap")
                                 || strstr(ubuf, "answer-title");
            if (looksQuestion && ulen > g_dumpBestLen) {
                int fd = open(kPageHtmlPath, O_WRONLY | O_CREAT | O_TRUNC, 0600);
                if (fd >= 0) {
                    write(fd, ubuf, ulen);
                    close(fd);
                    g_dumpBestLen = ulen;
                    g_dumpWanted = 0;      // 存到一份就够了
                    __sync_add_and_fetch(&g_dumpSavedSeq, 1);   // #AI2R 靠它判断"新页面已刷新"
                    LOGI("HTML dump：%zu 字节 → %s", ulen, kPageHtmlPath);
                }
            }
            free(ubuf);
        }
    }
    // 全量落盘（cache/cx-result.log，root 可拉；大 HTML 不走 logcat）
    pthread_mutex_lock(&g_logMu);
    if (g_resFd < 0) {
        g_resFd = open("/data/data/com.chaoxing.mobile/cache/cx-result.log",
                       O_WRONLY | O_CREAT | O_APPEND, 0644);
    }
    if (g_resFd >= 0 && s && !g_dumpWanted) {
        char head[64];
        int hn = snprintf(head, sizeof(head), "\n===== CX#%d (%zu bytes) =====\n", (int)tag, len);
        write(g_resFd, head, hn);
        write(g_resFd, s, len);
        write(g_resFd, "\n", 1);
    }
    pthread_mutex_unlock(&g_logMu);
    // AI 编排第一环：读题结果（unwrap 后 {"q":...,"t":...}）→ 题库/AI
    if (s) {
        static char unwrapped[8192];
        json_unwrap(s, unwrapped, sizeof(unwrapped));
        // #ANSWERJS/#AI2 多 WebView 回执聚合（仅在本轮作答派发期间生效；tag=WebView 序号）
        ans_agg_on_result((int)tag, unwrapped);
        if (strncmp(unwrapped, "{\"q\":", 5) == 0) {
            ai_on_question(env, unwrapped);
        }
        // 自动下一题：作答回执 → poller 线程 2s 后点下一题、再 3s 重放 #AI
        if (ai_should_auto_next(unwrapped)) {
            LOGI("自动下一题：2 秒后翻题");
            g_anStage = 1;
            clock_gettime(CLOCK_MONOTONIC, &g_anAt);
            g_anAt.tv_sec += 2;
        }
        env->ReleaseStringUTFChars(v, s);
    }
}

// HTTP POST 结果（Fetcher 回调）
static void JNICALL cxNativeResponse(JNIEnv* env, jobject, jint tag, jint code, jstring body) {
    const char* s = body ? env->GetStringUTFChars(body, nullptr) : "(null)";
    size_t len = s ? strlen(s) : 0;
    LOGI("CXHTTP#%d: code=%d len=%zu %.*s", (int)tag, (int)code, len, (int)(len > 400 ? 400 : len), s ? s : "?");
    pthread_mutex_lock(&g_logMu);
    if (g_resFd < 0) g_resFd = open("/data/data/com.chaoxing.mobile/cache/cx-result.log", O_WRONLY | O_CREAT | O_APPEND, 0644);
    if (g_resFd >= 0 && s) {
        char head[64];
        int hn = snprintf(head, sizeof(head), "\n===== HTTP#%d code=%d (%zu bytes) =====\n", (int)tag, (int)code, len);
        write(g_resFd, head, hn);
        write(g_resFd, s, len);
        write(g_resFd, "\n", 1);
    }
    pthread_mutex_unlock(&g_logMu);
    // AI 编排：OCS(2001) / AI 投票(1001..1003) 的响应分发
    if (s && (tag == 2001 || (tag >= 1001 && tag <= 1003))) {
        if (code == 200) ai_on_http(env, (int)tag, s);
        else if (tag >= 1001 && tag <= 1003) {
            // 某档失败也计一票（空票），保证投票收得齐
            LOGW("AI#%d HTTP %d，计空票", (int)(tag - 1001), (int)code);
            ai_on_http(env, (int)tag, "{\"content\":\"\"}");
        }
    }
    if (s) env->ReleaseStringUTFChars(body, s);
}

// native 侧发起 HTTP POST（任意 JNIEnv 可调；结果异步回 cxNativeResponse）。
// connectMs/readMs 按一代同用途通道给值（见文件头的超时对标注释）：
//   · 旧 #AI 链路 AI 请求 → 30000/180000（一代 ModuleMain.java:9779/:9780）
//   · OCS 题库请求        → 5000/8000  （一代 OcsAnswerer.java:35/:36）
//   · #FETCH 连通测试     → 15000/90000（一代无对应，沿用原值）
// 传 0/0 = 用 Fetcher 侧默认（15s/90s）。超时由 Java 的 HttpURLConnection 执行，
// 超时结果 = 回调 (tag, -1, "ERR:...") → 上层按失败处理（与一代"超时算失败"一致）。
static bool cxHttpPost(JNIEnv* env, int tag, const char* url, const char* json,
                       const char* bearer, int connectMs, int readMs) {
    if (!g_fetchClass) return false;
    jmethodID m = env->GetStaticMethodID(g_fetchClass, "post",
        "(ILjava/lang/String;Ljava/lang/String;Ljava/lang/String;II)V");
    if (!m) return false;
    jstring ju = env->NewStringUTF(url), jj = env->NewStringUTF(json), jb = env->NewStringUTF(bearer ? bearer : "");
    env->CallStaticVoidMethod(g_fetchClass, m, (jint)tag, ju, jj, jb, (jint)connectMs, (jint)readMs);
    env->DeleteLocalRef(ju); env->DeleteLocalRef(jj); env->DeleteLocalRef(jb);
    return !env->ExceptionCheck() || (safe_clear_exc(env, "post"), true);
}

// 把 g_jsPayload 派发到主线程执行（ensureBridgeClass 必须已成功）
// 返回 true = 已 post（主线程任务稍后跑）；false = 跳板没装上/post 失败。
// ⚠️ 返回值给 #HUD 用：post 失败要立刻清 g_hudNoJs，否则后一次普通触发会误跳过 JS。
static bool ensureBridgeClass(JNIEnv* env);   // 定义在后面
static bool dispatchMainThread(JNIEnv* env) {
    if (!ensureBridgeClass(env)) return false;
    jclass looperClass = env->FindClass("android/os/Looper");
    jmethodID getMain = env->GetStaticMethodID(looperClass, "getMainLooper", "()Landroid/os/Looper;");
    jobject mainLp = env->CallStaticObjectMethod(looperClass, getMain);
    jclass hClass = env->FindClass("android/os/Handler");
    jmethodID hCtor = env->GetMethodID(hClass, "<init>", "(Landroid/os/Looper;)V");
    jobject handler = env->NewObject(hClass, hCtor, mainLp);
    jmethodID post = env->GetMethodID(hClass, "post", "(Ljava/lang/Runnable;)Z");
    jobject run = env->NewObject(g_runClass, g_runCtor);
    jboolean ok = env->CallBooleanMethod(handler, post, run);
    if (ok) __sync_add_and_fetch(&g_dispatchSeq, 1);   // runnable 序号（回执聚合按序号认本轮）
    LOGI("Handler.post=%d", (int)ok);
    safe_clear_exc(env, "post");
    env->DeleteLocalRef(run); env->DeleteLocalRef(handler);
    env->DeleteLocalRef(mainLp); env->DeleteLocalRef(hClass); env->DeleteLocalRef(looperClass);
    return ok == JNI_TRUE;
}

// 旧 #AI 链路 Fetcher（HTTP POST 跳板）的通道超时 —— 一代同用途同值：
//   AI 请求 30s/180s（ModuleMain.java:9779/:9780）、OCS 5s/8s（OcsAnswerer.java:35/:36）、
//   #FETCH 15s/90s（一代无对应，沿用原值）。完整对标见后文「超时对标（完整重扫版）」注释块。
// ⚠️ 必须定义在 #include "ai_pipeline.h" 之前（该头文件的 OCS/AI 请求要传这两个值）。
#define CX_FETCH_AI_CONNECT_MS 30000
#define CX_FETCH_AI_READ_MS 180000
#define CX_FETCH_OCS_CONNECT_MS 5000
#define CX_FETCH_OCS_READ_MS 8000
#define CX_FETCH_DEFAULT_CONNECT_MS 15000
#define CX_FETCH_DEFAULT_READ_MS 90000

#include "ai_pipeline.h"

// 装载跳板 dex 并绑 native 方法（幂等）
static bool ensureBridgeClass(JNIEnv* env) {
    if (g_runClass) return true;
    // ART 不支持 JNI DefineClass（实测 17 报 "not supported"）——走 InMemoryDexClassLoader
    jbyteArray arr = env->NewByteArray(CX_DEX_LEN);
    env->SetByteArrayRegion(arr, 0, CX_DEX_LEN, (const jbyte*)CX_DEX);
    jclass bbClass = env->FindClass("java/nio/ByteBuffer");
    jmethodID wrap = env->GetStaticMethodID(bbClass, "wrap", "([B)Ljava/nio/ByteBuffer;");
    jobject buf = env->CallStaticObjectMethod(bbClass, wrap, arr);
    jclass clClass = env->FindClass("java/lang/ClassLoader");
    jmethodID sysCl = env->GetStaticMethodID(clClass, "getSystemClassLoader", "()Ljava/lang/ClassLoader;");
    jobject parent = env->CallStaticObjectMethod(clClass, sysCl);
    jclass imdlClass = env->FindClass("dalvik/system/InMemoryDexClassLoader");
    jmethodID imdlCtor = env->GetMethodID(imdlClass, "<init>", "(Ljava/nio/ByteBuffer;Ljava/lang/ClassLoader;)V");
    jobject loader = env->NewObject(imdlClass, imdlCtor, buf, parent);
    jmethodID loadClass = env->GetMethodID(clClass, "loadClass", "(Ljava/lang/String;)Ljava/lang/Class;");
    jstring name = env->NewStringUTF("CxRunnable");
    jclass c = (jclass)env->CallObjectMethod(loader, loadClass, name);
    if (env->ExceptionCheck()) { env->ExceptionDescribe(); env->ExceptionClear(); LOGW("IMDCL 装载失败"); return false; }
    env->DeleteLocalRef(arr); env->DeleteLocalRef(bbClass); env->DeleteLocalRef(buf);
    env->DeleteLocalRef(parent); env->DeleteLocalRef(name);
    if (!c) return false;
    JNINativeMethod m = { (char*)"nativeRun", (char*)"()V", (void*)cxNativeRun };
    if (env->RegisterNatives(c, &m, 1) != 0) { safe_clear_exc(env, "RegisterNatives"); return false; }
    g_runCtor = env->GetMethodID(c, "<init>", "()V");
    if (!g_runCtor) { safe_clear_exc(env, "ctor"); return false; }
    // Cb：ValueCallback<String> 结果通道
    jstring cbName = env->NewStringUTF("CxRunnable$Cb");
    jclass cb = (jclass)env->CallObjectMethod(loader, loadClass, cbName);
    env->DeleteLocalRef(cbName);
    if (!cb) { safe_clear_exc(env, "loadClass Cb"); return false; }
    JNINativeMethod m2 = { (char*)"nativeResult", (char*)"(ILjava/lang/String;)V", (void*)cxNativeResult };
    if (env->RegisterNatives(cb, &m2, 1) != 0) { safe_clear_exc(env, "RN Cb"); return false; }
    g_cbClass = (jclass)env->NewGlobalRef(cb);
    g_cbCtor = env->GetMethodID(cb, "<init>", "(I)V");
    // Fetcher：HTTP POST 通道
    jstring fName = env->NewStringUTF("CxRunnable$Fetcher");
    jclass fc = (jclass)env->CallObjectMethod(loader, loadClass, fName);
    env->DeleteLocalRef(fName);
    if (!fc) { safe_clear_exc(env, "loadClass Fetcher"); return false; }
    JNINativeMethod m3 = { (char*)"nativeResponse", (char*)"(IILjava/lang/String;)V", (void*)cxNativeResponse };
    if (env->RegisterNatives(fc, &m3, 1) != 0) { safe_clear_exc(env, "RN Fetcher"); return false; }
    g_fetchClass = (jclass)env->NewGlobalRef(fc);
    env->DeleteLocalRef(fc);
    env->DeleteLocalRef(cb); env->DeleteLocalRef(imdlClass); env->DeleteLocalRef(loader); env->DeleteLocalRef(clClass);
    g_runClass = (jclass)env->NewGlobalRef(c);
    env->DeleteLocalRef(c);
    LOGI("CxRunnable+Cb 跳板已装载（IMDCL+RegisterNatives）");
    return true;
}

// ══ stage2：装载 agent-core dex（从 app 抄来的业务层，Zygisk 模块自有）════════
// 与 cx_dex.h（跳板 CxRunnable）分开两个 IMDCL：cx_dex_core.h 只放业务层。
// 仍然在超星进程内、零 hook；与 app/LSPosed 模块无任何运行时依赖（源码抄过来的独立拷贝）。
static const char* kCoreCfgPath = "/data/data/com.chaoxing.mobile/cache/cx-config.json";
static const char* kCoreLogPath = "/data/data/com.chaoxing.mobile/cache/cx-core.log";

static bool ensureCoreClass(JNIEnv* env) {
    if (g_coreAsk) return true;
    jbyteArray arr = env->NewByteArray((jsize)CX_CORE_DEX_LEN);
    env->SetByteArrayRegion(arr, 0, (jsize)CX_CORE_DEX_LEN, (const jbyte*)CX_CORE_DEX);
    jclass bbClass = env->FindClass("java/nio/ByteBuffer");
    jmethodID wrap = env->GetStaticMethodID(bbClass, "wrap", "([B)Ljava/nio/ByteBuffer;");
    jobject buf = env->CallStaticObjectMethod(bbClass, wrap, arr);
    jclass clClass = env->FindClass("java/lang/ClassLoader");
    jmethodID sysCl = env->GetStaticMethodID(clClass, "getSystemClassLoader", "()Ljava/lang/ClassLoader;");
    jobject parent = env->CallStaticObjectMethod(clClass, sysCl);
    jclass imdlClass = env->FindClass("dalvik/system/InMemoryDexClassLoader");
    jmethodID imdlCtor = env->GetMethodID(imdlClass, "<init>", "(Ljava/nio/ByteBuffer;Ljava/lang/ClassLoader;)V");
    jobject loader = env->NewObject(imdlClass, imdlCtor, buf, parent);
    jmethodID loadClass = env->GetMethodID(clClass, "loadClass", "(Ljava/lang/String;)Ljava/lang/Class;");
    jstring name = env->NewStringUTF("cxagent.core.AgentBridge");
    jclass c = (jclass)env->CallObjectMethod(loader, loadClass, name);
    if (env->ExceptionCheck() || !c) {
        env->ExceptionDescribe();
        env->ExceptionClear();
        LOGW("agent-core dex 装载失败（%u 字节）", CX_CORE_DEX_LEN);
        return false;
    }
    jmethodID ask = env->GetStaticMethodID(c, "ask",
        "(Ljava/lang/String;Ljava/lang/String;)Ljava/lang/String;");
    if (!ask) { safe_clear_exc(env, "AgentBridge.ask"); return false; }
    // vision（图片题）：新 dex 有 AgentBridge.askWithImages(configPath, questionJson, withImages)；
    // 老 dex 没有就回退 ask（纯文本），别让整条链路装载失败。
    jmethodID askImg = env->GetStaticMethodID(c, "askWithImages",
        "(Ljava/lang/String;Ljava/lang/String;Z)Ljava/lang/String;");
    if (env->ExceptionCheck()) {
        env->ExceptionClear();     // 老 dex：这里会抛 NoSuchMethodError，静默清掉，首次调用时 WARN
        askImg = nullptr;
    }
    // 作答后流程（#NEXTJS）：新 dex 有 AgentBridge.nextJs(mode)；老 dex 没有就置 null，
    // 首次 #NEXTJS 时 WARN 一次 —— 不影响既有触发（答题主链路不依赖它）。
    jmethodID nextJs = env->GetStaticMethodID(c, "nextJs",
        "(Ljava/lang/String;)Ljava/lang/String;");
    if (env->ExceptionCheck()) {
        env->ExceptionClear();     // 老 dex：NoSuchMethodError，静默置 null
        nextJs = nullptr;
    }
    // #HUD 悬浮窗入口（新 dex 有 hudShow/hudHide/hudToggle，实现在 CxHud.java）；
    // 老 dex 没有就置 null —— 首次 #HUD 时 WARN 一次，不影响任何既有触发。
    jmethodID hudShow = env->GetStaticMethodID(c, "hudShow",
        "(Landroid/view/ViewGroup;Ljava/lang/String;)Z");
    if (env->ExceptionCheck()) { env->ExceptionClear(); hudShow = nullptr; }
    jmethodID hudHide = env->GetStaticMethodID(c, "hudHide", "()Z");
    if (env->ExceptionCheck()) { env->ExceptionClear(); hudHide = nullptr; }
    jmethodID hudToggle = env->GetStaticMethodID(c, "hudToggle",
        "(Landroid/view/ViewGroup;Ljava/lang/String;)Z");
    if (env->ExceptionCheck()) { env->ExceptionClear(); hudToggle = nullptr; }
    g_coreClass = (jclass)env->NewGlobalRef(c);
    g_coreAsk = ask;
    g_coreAskWithImages = askImg;
    g_coreNextJs = nextJs;
    g_coreHudShow = hudShow;
    g_coreHudHide = hudHide;
    g_coreHudToggle = hudToggle;
    env->DeleteLocalRef(name);
    env->DeleteLocalRef(arr); env->DeleteLocalRef(bbClass); env->DeleteLocalRef(buf);
    env->DeleteLocalRef(parent); env->DeleteLocalRef(imdlClass); env->DeleteLocalRef(loader);
    env->DeleteLocalRef(clClass); env->DeleteLocalRef(c);
    LOGI("agent-core 已装载（IMDCL，%u 字节）：cxagent.core.AgentBridge（askWithImages=%s nextJs=%s hud=%s）",
         CX_CORE_DEX_LEN, askImg ? "有" : "无", nextJs ? "有" : "无",
         (hudShow && hudHide) ? "有" : "无");
    return true;
}

// 一次 AI 询问（#AI2 / #CORETEST 共用）：优先 askWithImages（vision=1 时图片题带图），
// 老 dex 没有该方法就回退 ask（纯文本），WARN 只打一次（不刷屏）。
static jstring core_call_ask(JNIEnv* env, jstring jcfg, jstring jq, int vision) {
    if (g_coreAskWithImages) {
        return (jstring)env->CallStaticObjectMethod(g_coreClass, g_coreAskWithImages,
                                                    jcfg, jq, vision ? JNI_TRUE : JNI_FALSE);
    }
    if (!g_warnedNoAskWithImages) {
        LOGW("agent-core 没有 askWithImages（老 dex）：回退 ask 纯文本请求（图片题不带图）");
        g_warnedNoAskWithImages = true;
    }
    return (jstring)env->CallStaticObjectMethod(g_coreClass, g_coreAsk, jcfg, jq);
}

// ══ 超时对标（完整重扫版）：一代 LSPosed 模块 native 里**所有**超时/等待原语 ══
//
// 一代 native（app/src/main/cpp/**，全量重扫 2026-10-30）：
//   ① native-security.cpp:2199 canGetRoot()：fork/exec `su -c true`；waitpid(WNOHANG) 每 100ms
//      轮询、最多 30 次（3s）；超时 kill(SIGKILL) + waitpid 收尸 → 按"拿不到 root"
//      （**fail-closed**）、不重试、结果进程内缓存；LOGI("RootCheck: canGetRoot=%d")。
//   ② native-security.cpp:40 detectFridaPorts()：socket SO_RCVTIMEO/SO_SNDTIMEO = **500ms**；
//      connect 127.0.0.1:27042/27043/9999（connect 无显式超时，本地失败快）；命中 → WARN；
//      检测失败/超时 = 继续（不挡功能）。
//   ③ native-lib.cpp:118 http_date_request(host, timeout_ms) / :237 ntp_request(server, timeout_ms)：
//      socket SO_RCVTIMEO/SO_SNDTIMEO = **4000ms**（调用方 fetch_time_once:366
//      kPerSourceTimeoutMs=4000，单源上限 = 整轮上限）；connect/getaddrinfo **无超时**
//      （一代遗留缺陷：DNS/connect 挂起时 socket 超时管不住）；send/recv 超时 → 该源返回 -1。
//   ④ native-lib.cpp:365 fetch_time_once()：12 源 std::thread 并发竞速 + join（总耗时 ≈ 最慢源
//      ≤ 4s）；全失败返回 -1；Java 侧重试（ModuleExpiryPolicy：MAX_ATTEMPTS=4 /
//      TOTAL_BUDGET_MS=20s / 退避 2-3-5s）。
//   ⑤ native-lib.cpp:459 cxWarmUpNetworkTime()：不阻塞（detached 线程）+ g_timeWarmInFlight
//      原子在飞锁 + **60s 节流**；冷缓存判时 fail-closed（native-time-gate.h）。
//   ⑥ native-security.cpp:2054 cxFlushLogs()：usleep(**150ms**) 给 logd 落盘（_exit 前，非超时）。
//   ⑦ native-activation.h:191 cxDegradeDelay()：篡改降级时 usleep(**1~5s 随机**) 再回空答案
//      （静默降级，模拟"查询慢"）。
//   ⑧ native-config-vault.cpp:29 std::mutex 无超时（进程内锁；一代未处理死锁）。
//   ⑨ 没有的东西：一代 native **没有** AI/HTTP 客户端、没有 WebView JS 派发/回执等待
//      （evaluateJavascript 是 fire-and-forget）、没有截图/输入等待。AI 超时全在 Java：
//      ModuleMain.java:350 AI_TIMEOUT_SECONDS=180；:9677 callTimeout(180s)；:9779 connect 30s；
//      :9780 read 180s；:10660 future.get(180s)；图片下载 :8429/:8430 connect=read=timeoutSeconds，
//      调用点 :8541/:9850 传 **10s/张**；OCS 5s/8s（OcsAnswerer.java:35/:36）；搜索 10~15s。
//
// ⇒ 本壳（agent/zygisk/src/main.cpp + ai_pipeline.h + agent-core）对标：
//   · AI 请求（#AI2/#CORETEST）：照 ① 的"100ms 轮询 done + deadline 到就放弃 + 超时按失败"
//     机制，超时值用一代 Java AI 多级值（30+180+图片 4×10），并照 ⑤ 加 g_askInFlight 在飞锁。
//     内部各级仍由 Java 侧按一代同值先触发：HttpTransport connect 30s / read 180s、
//     ImageFetcher 每张 10s；外层只兜住"Java 超时没兜住"的病态挂起（如 DNS 无超时）。
//   · 旧 #AI 链路的 HTTP（Fetcher 跳板）：按一代 Java 分通道给值 —— AI 30s/180s（:9779/:9780）、
//     OCS 5s/8s（OcsAnswerer.java:35/:36）；#FETCH 无一代对应，沿用 15s/90s。
//   · 页面刷新等待（#DUMPHTML / #AI2R）：一代无对应等待 ⇒ 值沿用 #AI2R 的 15s，超时 WARN 放弃。
//   · companion socket（root 守护 ↔ 注入进程，2KB 配置）：一代无对应 ⇒ 照 ③ 的 socket 作业
//     超时 4000ms 设 SO_RCVTIMEO/SO_SNDTIMEO，超时 WARN + 走"读配置失败=默认开"的既有降级。
//   · WebView JS 回执聚合：一代不等回执 ⇒ 本壳也只被动累加、不阻塞等待（等价）。
//   · N/A（本壳没有对应功能，不搬）：canGetRoot / Frida 探测 / 激活降级 /
//     配置加密锁 / logd flush —— agent-core 不做激活与时间闸（见 README「未完成」）。
// 无法等价点：一代超时后能 SIGKILL 子进程；ART 里 JNI 同步调用没有 cancel 手段，只能
//   "放弃 + 忽略迟到结果"（线程等 Java socket 超时自己结束），并用 in-flight 标志拒绝上一轮
//   没结束时的新请求（等价于一代 warm-up 的 g_timeWarmInFlight）。
#define CX_AI_CONNECT_TIMEOUT_SECONDS 30   // 一代 connect 30s（我们 HttpTransport.java 同值）
#define CX_AI_TIMEOUT_SECONDS 180          // 一代 ModuleMain.java:350 AI_TIMEOUT_SECONDS（read）
#define CX_AI_IMAGE_TIMEOUT_SECONDS 10     // 一代图片下载 10s/张（ModuleMain.java:8541/9850）
#define CX_AI_MAX_IMAGES 4                 // agent-core DEFAULT_MAX_IMAGES（一代行为）
#define CX_ASK_POLL_MS 100                 // 一代 canGetRoot 的轮询间隔（usleep(100000)）
#define CX_SOCKET_TIMEOUT_MS 4000          // 一代 native socket 作业超时（native-lib.cpp:366）
// 旧 #AI 链路 Fetcher 的通道超时（CX_FETCH_*）定义在文件前段 #include "ai_pipeline.h" 之前。

// jstring → malloc 的 C 串（失败返回 NULL；不删 local ref，调用方管）
static char* jstring_dup_malloc(JNIEnv* env, jstring s) {
    if (!s) return nullptr;
    const char* p = env->GetStringUTFChars(s, nullptr);
    if (!p) return nullptr;
    size_t n = strlen(p);
    char* out = (char*)malloc(n + 1);
    if (out) memcpy(out, p, n + 1);
    env->ReleaseStringUTFChars(s, p);
    return out;
}

// 一次 AI 调用的任务：工作线程自己 Attach JVM、自己建 jstring（JNIEnv/jstring 都是线程私有的），
// poller 线程只轮询 done 标志。refs=2（poller + worker），归零才释放。
struct AskTask {
    const char* cfgPath;   // 指向常量（不拥有）
    char* question;        // malloc（拥有）
    int vision;
    char* reply;           // malloc（拥有）；NULL = 失败
    volatile int done;     // 1 = worker 已结束（reply 已就绪）
    volatile int refs;
};

static void ask_task_release(AskTask* t) {
    if (__sync_sub_and_fetch(&t->refs, 1) == 0) {
        free(t->question);
        free(t->reply);
        free(t);
    }
}

// in-flight 标志：一代 cxWarmUpNetworkTime 的 g_timeWarmInFlight 同义 —— 同一时刻只允许一次
// AI 请求在飞；看门狗超时放弃后线程还在飞，下轮直接拒绝（ART 里不能 SIGKILL，这就是等价物）。
static volatile int g_askInFlight = 0;

// 工作线程：调 core_call_ask（内部是 HttpURLConnection 同步请求），把结果拷成 C 串。
static void* ask_worker(void* arg) {
    AskTask* t = (AskTask*)arg;
    JNIEnv* env = nullptr;
    JavaVMAttachArgs atta = { JNI_VERSION_1_6, (char*)"cx-ask", nullptr };
    bool attached = (g_vm && g_vm->AttachCurrentThread(&env, &atta) == JNI_OK && env != nullptr);
    if (attached) {
        jstring jcfg = env->NewStringUTF(t->cfgPath);
        jstring jq = env->NewStringUTF(t->question);
        if (jcfg && jq && !env->ExceptionCheck()) {
            jstring jr = core_call_ask(env, jcfg, jq, t->vision);
            if (env->ExceptionCheck()) {
                env->ExceptionDescribe();
                env->ExceptionClear();
            } else if (jr) {
                t->reply = jstring_dup_malloc(env, jr);
                if (env->ExceptionCheck()) env->ExceptionClear();
                env->DeleteLocalRef(jr);
            }
        } else {
            env->ExceptionClear();
        }
        if (jcfg) env->DeleteLocalRef(jcfg);
        if (jq) env->DeleteLocalRef(jq);
        g_vm->DetachCurrentThread();
    }
    __sync_synchronize();                  // 先写 reply，再置 done
    t->done = 1;
    __sync_lock_release(&g_askInFlight);   // 在飞标志只由 worker 清（超时放弃时也一样）
    ask_task_release(t);                   // 放掉 worker 这份
    return nullptr;
}

// 带超时看门狗的 AI 询问（#AI2 / #CORETEST 共用）。
// 返回 malloc 的回复串（调用方 free）；NULL = 失败（*timedOutOut=1 表示看门狗超时放弃）。
// 机制照一代 canGetRoot：每 100ms 轮询一次 done，deadline 到就放弃本轮（迟到结果丢弃）。
static char* ask_with_deadline(JNIEnv* env, const char* questionJson, int vision,
                               int* timedOutOut, int* budgetSecOut) {
    if (timedOutOut) *timedOutOut = 0;
    const int imageBudget = vision ? CX_AI_IMAGE_TIMEOUT_SECONDS * CX_AI_MAX_IMAGES : 0;
    // 多级照搬：connect 30s + read 180s + 图片阶段上限（4×10s）= 210s / 250s
    const int budgetSec = CX_AI_CONNECT_TIMEOUT_SECONDS + CX_AI_TIMEOUT_SECONDS + imageBudget;
    if (budgetSecOut) *budgetSecOut = budgetSec;

    if (__sync_lock_test_and_set(&g_askInFlight, 1)) {
        if (timedOutOut) *timedOutOut = 2;   // 2 = 上一轮还在飞，本轮跳过（不是超时）
        LOGW("AI 请求失败/超时：上一轮请求仍在飞（看门狗已放弃但线程无法 kill），跳过本轮");
        return nullptr;
    }

    AskTask* t = (AskTask*)calloc(1, sizeof(AskTask));
    size_t qlen = strlen(questionJson);
    char* qcopy = (char*)malloc(qlen + 1);
    if (!t || !qcopy) {
        free(t);
        free(qcopy);
        __sync_lock_release(&g_askInFlight);
        LOGW("AI 请求失败/超时：看门狗任务结构 OOM");
        return nullptr;
    }
    memcpy(qcopy, questionJson, qlen + 1);
    t->cfgPath = kCoreCfgPath;
    t->question = qcopy;
    t->vision = vision;
    t->refs = 2;

    pthread_t th;
    if (pthread_create(&th, nullptr, ask_worker, t) != 0) {
        // 起不了线程：退回同步调用（只有这一轮没有超时保护，不比现状差）
        free(t->question);
        free(t);
        __sync_lock_release(&g_askInFlight);
        LOGW("AI 请求失败/超时：pthread_create 失败，退回同步调用（本轮无看门狗）");
        jstring jcfg = env->NewStringUTF(kCoreCfgPath);
        jstring jq = env->NewStringUTF(questionJson);
        char* out = nullptr;
        if (jcfg && jq) {
            jstring jr = core_call_ask(env, jcfg, jq, vision);
            if (env->ExceptionCheck()) {
                env->ExceptionDescribe();
                env->ExceptionClear();
            } else if (jr) {
                out = jstring_dup_malloc(env, jr);
                env->DeleteLocalRef(jr);
            }
        } else {
            env->ExceptionClear();
        }
        if (jcfg) env->DeleteLocalRef(jcfg);
        if (jq) env->DeleteLocalRef(jq);
        return out;
    }

    // 一代 canGetRoot 的轮询：i = 轮数，每轮 100ms；deadline = budgetSec
    const int rounds = budgetSec * (1000 / CX_ASK_POLL_MS);
    for (int i = 0; i < rounds && !t->done; i++) {
        usleep(CX_ASK_POLL_MS * 1000);
    }
    if (!t->done) {
        // 超时：与一代 canGetRoot 的"超时按失败处理"一致 —— WARN + 放弃、不重试。
        // 线程 detach 后等 Java socket 超时自己结束；task 由 worker 结束时释放。
        if (timedOutOut) *timedOutOut = 1;
        pthread_detach(th);
        ask_task_release(t);
        return nullptr;
    }

    pthread_join(th, nullptr);             // 已 done，立即返回；回收线程资源
    char* out = t->reply;
    t->reply = nullptr;                    // 所有权转给调用方
    if (!out) LOGW("AI 请求失败/超时：worker 结束但没有回复（JNI 异常/OOM）");
    ask_task_release(t);
    return out;
}

// #CORETEST：用一代的 12 题型契约问一次（在 poller 线程跑，别上主线程——网络不能在主线程）
static void core_ask(JNIEnv* env, const char* questionJson) {
    if (!ensureCoreClass(env)) { LOGW("CORE 跳过：agent-core 未装载"); return; }
    static struct CxConfig coreCfg;
    cx_config_load(&coreCfg);          // 热读：vision 等配置即时生效
    const int vision = coreCfg.vision ? 1 : 0;
    const int coreImageBudget = vision ? CX_AI_IMAGE_TIMEOUT_SECONDS * CX_AI_MAX_IMAGES : 0;
    LOGI("CORE 触发：vision=%d（图片题会带图；看门狗预算 %ds）", vision,
         CX_AI_CONNECT_TIMEOUT_SECONDS + CX_AI_TIMEOUT_SECONDS + coreImageBudget);
    int timedOut = 0, budgetSec = 0;
    char* r = ask_with_deadline(env, questionJson, vision, &timedOut, &budgetSec);
    if (!r) {
        if (timedOut == 1) {
            LOGW("CORE 失败 @ AI 请求失败/超时：%ds 内未返回（connect %ds + AI_TIMEOUT_SECONDS=%d + 图片 %ds），放弃本轮",
                 budgetSec, CX_AI_CONNECT_TIMEOUT_SECONDS, CX_AI_TIMEOUT_SECONDS, coreImageBudget);
        } else if (timedOut == 2) {
            LOGW("CORE 失败 @ AI 请求失败/超时：上一轮请求仍在飞，跳过本轮");
        } else {
            LOGW("CORE 返回 null");
        }
        return;
    }
    LOGI("CORE RESULT len=%zu：%s", strlen(r), r);
    int fd = open(kCoreLogPath, O_WRONLY | O_CREAT | O_APPEND, 0644);
    if (fd >= 0) {
        write(fd, r, strlen(r));
        write(fd, "\n", 1);
        close(fd);
    }
    free(r);
}

// #PARSEHTML：把 cache/cx-page.html 交给 agent-core 的 QuestionParser（jsoup 版，抄自一代）
static void core_parse_html_file(JNIEnv* env) {
    FILE* f = fopen(kPageHtmlPath, "rb");
    if (!f) { LOGW("PARSEHTML：没有 %s（先 #DUMPHTML）", kPageHtmlPath); return; }
    fseek(f, 0, SEEK_END);
    long sz = ftell(f);
    fseek(f, 0, SEEK_SET);
    if (sz <= 0 || sz > 4 * 1024 * 1024) { fclose(f); LOGW("PARSEHTML：文件大小异常 %ld", sz); return; }
    char* html = (char*)malloc((size_t)sz + 1);
    if (!html) { fclose(f); return; }
    size_t rd = fread(html, 1, (size_t)sz, f);
    fclose(f);
    html[rd] = 0;
    LOGI("PARSEHTML：HTML %zu 字节，交给 agent-core QuestionParser", rd);
    if (!ensureCoreClass(env)) { free(html); return; }
    jmethodID m = env->GetStaticMethodID(g_coreClass, "parseHtml", "(Ljava/lang/String;)Ljava/lang/String;");
    if (!m) { safe_clear_exc(env, "AgentBridge.parseHtml"); free(html); return; }
    jstring jh = env->NewStringUTF(html);
    free(html);
    if (!jh || env->ExceptionCheck()) { env->ExceptionClear(); LOGW("PARSEHTML：构造 jstring 失败"); return; }
    jstring jr = (jstring)env->CallStaticObjectMethod(g_coreClass, m, jh);
    env->DeleteLocalRef(jh);
    if (env->ExceptionCheck()) { env->ExceptionDescribe(); env->ExceptionClear(); LOGW("PARSEHTML 调用异常"); }
    if (!jr) { LOGW("PARSEHTML 返回 null"); return; }
    const char* r = env->GetStringUTFChars(jr, nullptr);
    size_t rlen = r ? strlen(r) : 0;
    LOGI("PARSE 结果 len=%zu %.220s", rlen, r ? r : "?");
    if (r) {
        int fd = open(kParseJsonPath, O_WRONLY | O_CREAT | O_TRUNC, 0600);
        if (fd >= 0) {
            write(fd, r, rlen);
            write(fd, "\n", 1);
            close(fd);
        }
        env->ReleaseStringUTFChars(jr, r);
    }
    env->DeleteLocalRef(jr);
}

// 极简 JSON：取第一个 `"<key>":"<value>"` 的字符串值（#ANSWERJS / #NEXTJS 共用同一份极简解析，
// 只认顶层字符串字段，值里不支持转义引号 —— mode/type 这种标识够用；不是通用 JSON 解析器）。
static bool json_string_field(const char* json, const char* key, char* out, size_t outSz) {
    if (!json || !key || !out || outSz == 0) return false;
    out[0] = 0;
    char pat[64];
    int pn = snprintf(pat, sizeof(pat), "\"%s\"", key);
    if (pn <= 0 || (size_t)pn >= sizeof(pat)) return false;
    const char* p = strstr(json, pat);
    if (!p) return false;
    p = strchr(p + (size_t)pn, ':');
    if (!p) return false;
    p = strchr(p + 1, '"');
    if (!p) return false;
    p++;
    const char* q = strchr(p, '"');
    if (!q) return false;
    size_t n = (size_t)(q - p);
    if (n >= outSz) return false;
    memcpy(out, p, n);
    out[n] = 0;
    return true;
}

// 时效闸判定（一代 native 强制更新窗口；实现见 fire_ai_cycle 上方）——前向声明：
// core_answer_js_file 是 #ANSWERJS/#AI2 共用的作答派发点，位置在定义之前。
static bool time_gate_allow(const char* where);

// #ANSWERJS：读 cache/cx-answer.json（{"mode":"exam","type":"multi_choice","params":{...}}）
// → AgentBridge.buildAnswerJs（Kotlin AnswerScripts 填 __PARAM__ 占位符）→ 派发 WebView 执行
static void core_answer_js_file(JNIEnv* env) {
    // 时效闸二次检查（一代每个答题入口都过闸；本函数是 #ANSWERJS 与 #AI2 [6/6] 共用的
    // 真正"作答 JS 派发点"——#AI2 的 AI 请求可能要几分钟，入口过闸后到这里仍可能刚过期）。
    if (!time_gate_allow("#ANSWERJS 派发")) return;   // 前向声明见 fire_ai_cycle 上方
    const char* kAnswerJsonPath = "/data/data/com.chaoxing.mobile/cache/cx-answer.json";
    FILE* f = fopen(kAnswerJsonPath, "rb");
    if (!f) { LOGW("ANSWERJS：没有 %s", kAnswerJsonPath); return; }
    fseek(f, 0, SEEK_END);
    long sz = ftell(f);
    fseek(f, 0, SEEK_SET);
    if (sz <= 0 || sz > 65536) { fclose(f); LOGW("ANSWERJS：文件大小异常 %ld", sz); return; }
    char* buf = (char*)malloc((size_t)sz + 1);
    if (!buf) { fclose(f); return; }
    size_t rd = fread(buf, 1, (size_t)sz, f);
    fclose(f);
    buf[rd] = 0;
    // 极简解析：mode/type 取字符串值（json_string_field，与 #NEXTJS 共用），params 取对象原文
    char mode[64] = {0}, type[64] = {0};
    const char* pp = strstr(buf, "\"params\"");
    json_string_field(buf, "mode", mode, sizeof(mode));
    json_string_field(buf, "type", type, sizeof(type));
    if (!mode[0] || !type[0]) { free(buf); LOGW("ANSWERJS：解析 mode/type 失败"); return; }
    // params：从 {"params" 后的第一个 '{' 起做括号配对
    char params[32768] = "{}";
    if (pp) {
        const char* br = strchr(pp, '{');
        if (br) {
            int depth = 0; const char* p = br; bool inStr = false, esc = false;
            for (; *p; p++) {
                char c = *p;
                if (inStr) { if (esc) esc = false; else if (c == '\\') esc = true; else if (c == '"') inStr = false; continue; }
                if (c == '"') inStr = true;
                else if (c == '{') depth++;
                else if (c == '}') { depth--; if (depth == 0) { p++; break; } }
            }
            size_t n = (size_t)(p - br);
            if (n >= sizeof(params)) n = sizeof(params) - 1;
            memcpy(params, br, n); params[n] = 0;
        }
    }
    free(buf);
    LOGI("ANSWERJS：mode=%s type=%s params=%zu 字节", mode, type, strlen(params));
    if (!ensureCoreClass(env)) { LOGW("ANSWERJS：agent-core 未装载"); return; }
    jmethodID m = env->GetStaticMethodID(g_coreClass, "buildAnswerJs",
        "(Ljava/lang/String;Ljava/lang/String;Ljava/lang/String;)Ljava/lang/String;");
    if (!m) { safe_clear_exc(env, "AgentBridge.buildAnswerJs"); return; }
    jstring jm = env->NewStringUTF(mode), jt = env->NewStringUTF(type), jp = env->NewStringUTF(params);
    jstring jr = (jstring)env->CallStaticObjectMethod(g_coreClass, m, jm, jt, jp);
    env->DeleteLocalRef(jm); env->DeleteLocalRef(jt); env->DeleteLocalRef(jp);
    if (env->ExceptionCheck()) { env->ExceptionDescribe(); env->ExceptionClear(); LOGW("ANSWERJS：Kotlin 调用异常"); }
    if (!jr) { LOGW("ANSWERJS：buildAnswerJs 返回 null"); return; }
    const char* js = env->GetStringUTFChars(jr, nullptr);
    size_t jlen = js ? strlen(js) : 0;
    if (js && jlen > 200) {
        LOGI("ANSWERJS 生成：len=%zu head=%.160s", jlen, js);
        if (jlen < sizeof(g_jsPayload) - 1) {
            memcpy(g_jsPayload, js, jlen + 1);
            ans_agg_begin();          // #ANSWERJS/#AI2 作答派发：开始收集多 WebView 回执
            dispatchMainThread(env);
        } else LOGW("ANSWERJS：JS 超过 g_jsPayload（%zu）", jlen);
        env->ReleaseStringUTFChars(jr, js);
    } else {
        LOGW("ANSWERJS：没生成有效 JS（%.120s）", js ? js : "?");
        if (js) env->ReleaseStringUTFChars(jr, js);
    }
    env->DeleteLocalRef(jr);
}

// ══ #AI2 全链路：读题 → AI → 作答参数 → 作答 JS 派发 ═══════════════════════
// 一次性触发、不占 g_busy（AI 调用在 poller 线程同步跑，这期间轮询循环不会处理别的触发）。
// 每步 LOGI；任何一步失败 LOGW + return（不 crash、不把半成品派发到 WebView）。
// 这里**不内嵌大段 JS**（C 字符串转义坑见 ai_pipeline.h / check_js_syntax.py）：作答 JS 全由
// agent-core 的 Kotlin AnswerScripts 生成，本文件只把字符串传给 JNI。
static const char* kAiTextPath = "/data/data/com.chaoxing.mobile/cache/cx-ai.txt";
static const char* kAi2AnswerPath = "/data/data/com.chaoxing.mobile/cache/cx-answer.json"; // core_answer_js_file 读同一路径

// 读整个文本文件（maxBytes 上限；成功返回 malloc 的 NUL 结尾缓冲，*outLen = 有效字节数）
static char* read_text_file_alloc(const char* path, size_t maxBytes, size_t* outLen) {
    FILE* f = fopen(path, "rb");
    if (!f) return nullptr;
    if (fseek(f, 0, SEEK_END) != 0) { fclose(f); return nullptr; }
    long sz = ftell(f);
    if (sz <= 0 || (size_t)sz > maxBytes) { fclose(f); return nullptr; }
    rewind(f);
    char* buf = (char*)malloc((size_t)sz + 1);
    if (!buf) { fclose(f); return nullptr; }
    size_t rd = fread(buf, 1, (size_t)sz, f);
    fclose(f);
    if (rd == 0) { free(buf); return nullptr; }
    buf[rd] = 0;
    if (outLen) *outLen = rd;
    return buf;
}

// 写文本文件（O_TRUNC；0600 = 仅当前 uid 可读写）
static bool write_text_file(const char* path, const char* data, size_t len, int mode) {
    int fd = open(path, O_WRONLY | O_CREAT | O_TRUNC, mode);
    if (fd < 0) return false;
    size_t off = 0;
    while (off < len) {
        ssize_t w = write(fd, data + off, len - off);
        if (w <= 0) { close(fd); return false; }
        off += (size_t)w;
    }
    close(fd);
    return true;
}

// 极简 JSON：取顶层 key 对应的对象值原文（"{...}" 括号配对，字符串里的括号不算）。
// ⚠️ 只服务于 #AI2（输入是 QuestionParser 用 org.json 生成的合法 JSON），不是通用解析器。
static char* json_object_field_dup(const char* json, const char* key) {
    if (!json || !key) return nullptr;
    char pat[96];
    int pn = snprintf(pat, sizeof(pat), "\"%s\"", key);
    if (pn <= 0 || (size_t)pn >= sizeof(pat)) return nullptr;
    const char* p = strstr(json, pat);
    if (!p) return nullptr;
    p = strchr(p + (size_t)pn, ':');
    if (!p) return nullptr;
    p++;
    while (*p == ' ' || *p == '\t' || *p == '\r' || *p == '\n') p++;
    if (*p != '{') return nullptr;
    const char* start = p;
    int depth = 0;
    bool inStr = false, esc = false;
    for (; *p; p++) {
        char c = *p;
        if (inStr) {
            if (esc) esc = false;
            else if (c == '\\') esc = true;
            else if (c == '"') inStr = false;
            continue;
        }
        if (c == '"') inStr = true;
        else if (c == '{') depth++;
        else if (c == '}') {
            depth--;
            if (depth == 0) { p++; break; }
        }
    }
    if (depth != 0) return nullptr;
    size_t n = (size_t)(p - start);
    char* out = (char*)malloc(n + 1);
    if (!out) return nullptr;
    memcpy(out, start, n);
    out[n] = 0;
    return out;
}

// ══ #ANSWERJS/#AI2 多 WebView 回执聚合 ═════════════════════════════════════
// 一次作答派发会被所有 WebView 执行：题目那个真作答（回执如 "作业单选题已选key=D"），
// 其余回 "作业未找到选项 key=D"。这里把同一轮的回执聚合成
// cache/cx-answer-result.json，并在 logcat 只打一行汇总（不逐条回打，避免噪音）。
// 时序：派发前 ans_agg_begin() → 主线程 nativeRun 收尾 ans_agg_on_dispatch(WebView 数)
//       → 每条 evaluateJavascript 回调 ans_agg_on_result() 计数 → 收满后 ans_agg_finish() 落盘。
// 线程：回调都在主线程；计数用 __sync 原子（volatile 兜底），JSON 片段只在主线程追加。

// 作答回执是否算"成功命中"。
//   明确失败（先判，失败优先）：空串 / "null" / "(null)" / 以"无"开头 /
//      含 未找到 / 未匹配 / 未命中 / 失败 / 异常 / no_ / no- / JSERR
//   明确成功：含 已选（含"已选中"）/ 已填（含"已填写"/"已填2空"）/ AI作答 /
//      selected（一代 selectFirstOption 的英文回执）
//   兜底：既没成功词也不像失败 → 按 lead 约定算命中（"非失败即命中"，宁可多记不漏）。
static bool answer_receipt_ok(const char* result) {
    if (!result || !result[0]) return false;
    if (strcmp(result, "null") == 0 || strcmp(result, "(null)") == 0) return false;
    if (strncmp(result, "无", 3) == 0) return false;   // UTF-8 "无" = 3 字节；如 "无选项"/"无匹配"
    static const char* const fails[] = {
        "未找到", "未匹配", "未命中", "失败", "异常", "no_", "no-", "JSERR"
    };
    for (size_t i = 0; i < sizeof(fails) / sizeof(fails[0]); i++) {
        if (strstr(result, fails[i])) return false;
    }
    static const char* const oks[] = { "已选", "已填", "AI作答", "selected" };
    for (size_t i = 0; i < sizeof(oks) / sizeof(oks[0]); i++) {
        if (strstr(result, oks[i])) return true;
    }
    return true;
}

// AgentBridge.ask 的 "FAILED: ..." 是不是网络层异常（DNS/超时/连不上）。
// #AI2 [3/6] 用它把日志分成 "AI 网络不可用"（重跑/换网就能好）与其它 "AI 请求失败"（多为配置错）。
static bool ai_failure_is_network(const char* aiText) {
    if (!aiText) return false;
    static const char* const net[] = {
        "UnknownHostException", "SocketTimeoutException", "ConnectException", "Unable to resolve host"
    };
    for (size_t i = 0; i < sizeof(net) / sizeof(net[0]); i++) {
        if (strstr(aiText, net[i])) return true;
    }
    return false;
}

// JSON 字符串转义追加（cap 内留 NUL；返回新 offset）。截断时别切碎 UTF-8 多字节字符。
static size_t ans_json_append_escaped(char* buf, size_t cap, size_t off, const char* text, size_t maxSrc) {
    if (!buf || cap == 0 || off + 1 >= cap) return off;
    size_t n = strlen(text);
    if (n > maxSrc) {
        n = maxSrc;
        while (n > 0 && ((unsigned char)text[n] & 0xC0) == 0x80) n--;
    }
    for (size_t i = 0; i < n && off + 7 < cap; i++) {
        unsigned char c = (unsigned char)text[i];
        if (c == '"' || c == '\\') { buf[off++] = '\\'; buf[off++] = (char)c; }
        else if (c == '\n') { buf[off++] = '\\'; buf[off++] = 'n'; }
        else if (c == '\r') { buf[off++] = '\\'; buf[off++] = 'r'; }
        else if (c == '\t') { buf[off++] = '\\'; buf[off++] = 't'; }
        else if (c < 0x20) { int w = snprintf(buf + off, cap - off, "\\u%04x", c); if (w > 0) off += (size_t)w; }
        else buf[off++] = (char)c;
    }
    if (off >= cap) off = cap - 1;
    buf[off] = 0;
    return off;
}

// 追加一条 {"tag":N,"result":"..."}，片段间用逗号分隔。
static void ans_append_entry(char* buf, size_t cap, size_t* off, int tag, const char* result) {
    if (!buf || !off || *off + 96 >= cap) return;
    char head[48];
    int hn = snprintf(head, sizeof(head), "%s{\"tag\":%d,\"result\":\"", *off ? "," : "", tag);
    if (hn <= 0 || *off + (size_t)hn + 8 >= cap) return;
    memcpy(buf + *off, head, (size_t)hn);
    *off += (size_t)hn;
    *off = ans_json_append_escaped(buf, cap, *off, result, 300);   // 单条结果最多留 300 字节
    if (*off + 2 < cap) {
        buf[(*off)++] = '"';
        buf[(*off)++] = '}';
        buf[*off] = 0;
    }
}

// 收满后：落盘 {"ok":bool,"hits":[...],"ignored":[...]}；logcat 只打一行汇总（不回打全部）。
static void ans_agg_finish(void) {
    const char* okStr = g_ansHitCount > 0 ? "true" : "false";
    char json[18432];
    int n = snprintf(json, sizeof(json), "{\"ok\":%s,\"hits\":[%s],\"ignored\":[%s]}",
                     okStr, g_ansHits, g_ansIgnored);
    if (n > 0 && (size_t)n < sizeof(json)) {
        if (write_text_file(kAnswerResultPath, json, (size_t)n, 0600)) {
            LOGI("ANSWERJS 汇总：ok=%s hits=%d/%d", okStr, (int)g_ansHitCount, (int)g_ansExpected);
        } else {
            LOGW("ANSWERJS 汇总：写 %s 失败（errno=%d）", kAnswerResultPath, errno);
        }
    } else {
        LOGW("ANSWERJS 汇总：JSON 超缓冲（%d 字节）", n);
    }
    g_ansAggOn = 0;
}

// 本轮作答派发开始（poller 线程）：只定"下一个成功 post 的 runnable 序号"，状态由主线程在
// ans_agg_on_dispatch() 里初始化（缓冲只在主线程动，避免和回执回调并发写）。
static void ans_agg_begin(void) {
    g_ansExpected = -1;
    g_ansStartAtSeq = g_dispatchSeq + 1;   // dispatchMainThread 成功 post 后 g_dispatchSeq 会 +1
    g_ansAggOn = 1;
    LOGI("ANSWERJS 派发：开始收集多 WebView 回执");
}

// 主线程 nativeRun 收尾：若这次 run 就是本轮作答派发，初始化计数并记录 WebView 个数。
static void ans_agg_on_dispatch(int webViewCount) {
    int run = __sync_add_and_fetch(&g_runSeq, 1);
    if (!g_ansAggOn || g_ansExpected >= 0 || run != g_ansStartAtSeq) return;
    // 到这里才开始收：清计数/缓冲（主线程所有，串行安全）
    g_ansGot = 0;
    g_ansHitCount = 0;
    g_ansHitsLen = 0;
    g_ansHits[0] = 0;
    g_ansIgnoredLen = 0;
    g_ansIgnored[0] = 0;
    g_ansExpected = webViewCount;
    if (webViewCount <= 0) {
        LOGW("ANSWERJS 派发：没找到 WebView，回执聚合取消");
        g_ansAggOn = 0;
        return;
    }
    LOGI("ANSWERJS 派发：%d 个 WebView，等回执", webViewCount);
}

// 每条 evaluateJavascript 回执：归 hit/ignored，收满 expected 条落盘汇总。
static void ans_agg_on_result(int tag, const char* result) {
    if (!g_ansAggOn) return;
    // expected<0 = 本轮派发规模还没确认（早于作答 run 的陈旧回执）→ 丢弃，别污染计数
    if (g_ansExpected < 0) return;
    if (answer_receipt_ok(result)) {
        __sync_add_and_fetch(&g_ansHitCount, 1);
        ans_append_entry(g_ansHits, sizeof(g_ansHits), &g_ansHitsLen, tag, result);
    } else {
        ans_append_entry(g_ansIgnored, sizeof(g_ansIgnored), &g_ansIgnoredLen, tag, result);
    }
    int got = __sync_add_and_fetch(&g_ansGot, 1);
    if (g_ansExpected > 0 && got >= g_ansExpected) ans_agg_finish();
}

// #AI2 = 读 cache/cx-page.html → QuestionParser → AgentBridge.ask → 原文落盘 cache/cx-ai.txt
//        → AgentBridge.planAnswer → plan JSON 落盘 cache/cx-answer.json
//        → 复用 #ANSWERJS 的 buildAnswerJs → g_jsPayload 派发 WebView。
// 在 poller 线程同步跑（网络不能上主线程）；一次性触发，不占 g_busy。
static void core_ai2_chain(JNIEnv* env) {
    // ── 1/6 读题文件 ──
    size_t htmlLen = 0;
    char* html = read_text_file_alloc(kPageHtmlPath, 4 * 1024 * 1024, &htmlLen);
    if (!html) {
        LOGW("AI2 [1/6] 失败：读不到 %s（先 #DUMPHTML）", kPageHtmlPath);
        return;
    }
    LOGI("AI2 [1/6] 读页面：%zu 字节 → %s", htmlLen, kPageHtmlPath);

    // ── 2/6 读题：HTML → 题目信封 JSON ──
    if (!ensureCoreClass(env)) { free(html); LOGW("AI2 [2/6] 失败：agent-core 未装载"); return; }
    jmethodID mParse = env->GetStaticMethodID(g_coreClass, "parseHtml",
        "(Ljava/lang/String;)Ljava/lang/String;");
    if (!mParse) {
        safe_clear_exc(env, "AgentBridge.parseHtml");
        free(html);
        LOGW("AI2 [2/6] 失败：找不到 AgentBridge.parseHtml");
        return;
    }
    jstring jHtml = env->NewStringUTF(html);
    free(html);
    if (!jHtml) { LOGW("AI2 [2/6] 失败：构造 HTML jstring 失败（太大？）"); return; }
    jstring jParse = (jstring)env->CallStaticObjectMethod(g_coreClass, mParse, jHtml);
    env->DeleteLocalRef(jHtml);
    if (env->ExceptionCheck()) {
        env->ExceptionDescribe();
        env->ExceptionClear();
        if (jParse) env->DeleteLocalRef(jParse);
        LOGW("AI2 [2/6] 失败：parseHtml 调用异常");
        return;
    }
    const char* ps = jParse ? env->GetStringUTFChars(jParse, nullptr) : nullptr;
    if (!ps) {
        if (jParse) env->DeleteLocalRef(jParse);
        LOGW("AI2 [2/6] 失败：parseHtml 返回 null");
        return;
    }
    size_t parseLen = strlen(ps);
    char* parseJson = (char*)malloc(parseLen + 1);
    if (parseJson) memcpy(parseJson, ps, parseLen + 1);
    env->ReleaseStringUTFChars(jParse, ps);
    env->DeleteLocalRef(jParse);
    if (!parseJson) { LOGW("AI2 [2/6] 失败：解析结果 OOM"); return; }
    LOGI("AI2 [2/6] parseHtml：%zu 字节 %.200s", parseLen, parseJson);
    if (strncmp(parseJson, "FAILED:", 7) == 0
        || strstr(parseJson, "\"ok\":false") || strstr(parseJson, "\"ok\": false")) {
        LOGW("AI2 失败 @ 读题（[2/6]）：%.300s", parseJson);
        free(parseJson);
        return;
    }
    // 两个 JSON 各有用途，都留着：
    //   envelope = parseHtml 的完整信封（planAnswer 要它 —— mode 在信封里）；
    //   question = 抠出来的题目对象（ask 要一代契约的题目 JSON，别把信封整个丢给 AI）。
    char* envelope = parseJson;
    char* question = json_object_field_dup(envelope, "question");
    const char* askJson = question ? question : envelope;
    if (!question) LOGW("AI2 [2/6] 信封里没有 question 对象，退化为整段 JSON 交给 AI（%zu 字节）", parseLen);
    LOGI("AI2 [2/6] 题目 JSON：%zu 字节 %.160s", strlen(askJson), askJson);

    // ── 3/6 AI 请求（askWithImages + 超时看门狗；配置热读 cache/cx-config.json）──
    static struct CxConfig aiCfg;
    cx_config_load(&aiCfg);            // 热读：WebUI 改配置即时生效
    const int vision = aiCfg.vision ? 1 : 0;
    LOGI("AI2 [3/6] vision=%d（图片题会带图）", vision);
    const int aiImageBudget = vision ? CX_AI_IMAGE_TIMEOUT_SECONDS * CX_AI_MAX_IMAGES : 0;
    LOGI("AI2 [3/6] AI 请求看门狗：多级预算 %ds = connect %ds + AI %ds（一代 AI_TIMEOUT_SECONDS）+ 图片 %ds",
         CX_AI_CONNECT_TIMEOUT_SECONDS + CX_AI_TIMEOUT_SECONDS + aiImageBudget,
         CX_AI_CONNECT_TIMEOUT_SECONDS, CX_AI_TIMEOUT_SECONDS, aiImageBudget);
    int askTimedOut = 0, askBudgetSec = 0;
    char* aiText = ask_with_deadline(env, askJson, vision, &askTimedOut, &askBudgetSec);
    free(question);
    question = nullptr;
    if (!aiText) {
        free(envelope);
        if (askTimedOut == 1) {
            // 超时按失败处理（一代 canGetRoot 同款：放弃、不重试）；失败也留证，便于回读/重跑
            const char* note = "FAILED: AI 请求失败/超时（看门狗放弃本轮，迟到结果丢弃）";
            write_text_file(kAiTextPath, note, strlen(note), 0600);
            LOGW("AI2 失败 @ AI 请求失败/超时（[3/6]）：%ds 内未返回（一代 connect %ds + AI_TIMEOUT_SECONDS=%d + 图片 %ds），放弃本轮",
                 askBudgetSec, CX_AI_CONNECT_TIMEOUT_SECONDS, CX_AI_TIMEOUT_SECONDS, aiImageBudget);
        } else if (askTimedOut == 2) {
            LOGW("AI2 失败 @ AI 请求失败/超时（[3/6]）：上一轮请求仍在飞，跳过本轮");
        } else {
            LOGW("AI2 [3/6] 失败：ask 返回 null（JNI 异常/看门狗线程起不来且同步调用失败）");
        }
        return;
    }
    size_t aiLen = strlen(aiText);
    // 只打长度 + 前 200 字符（完整 AI 原文不整段进 logcat）
    LOGI("AI2 [3/6] AI 返回：%zu 字节 head=%.200s", aiLen, aiText);
    const bool aiOk = strncmp(aiText, "FAILED:", 7) != 0;
    const bool aiNetFail = !aiOk && ai_failure_is_network(aiText);

    // ── 4/6 AI 原文落盘 cache/cx-ai.txt ──
    // 成功/失败都落盘（失败时这就是失败原因的可回读证据/重跑依据）；写盘失败只 WARN，不拦截作答。
    if (write_text_file(kAiTextPath, aiText, aiLen, 0600)) {
        LOGI("AI2 [4/6] AI 原文落盘：%s（%zu 字节）", kAiTextPath, aiLen);
    } else {
        LOGW("AI2 [4/6] 失败：写 %s 失败（errno=%d，继续后续步骤）", kAiTextPath, errno);
    }
    if (!aiOk) {
        // 网络层异常（DNS/超时/连不上）单独标：重跑/换网就好，别和 API 配置错误混在一起
        if (aiNetFail) LOGW("AI2 失败 @ AI 网络不可用（[3/6]）：%.300s", aiText);
        else LOGW("AI2 失败 @ AI 请求（[3/6]）：%.300s", aiText);
        free(envelope);
        free(aiText);
        return;
    }

    // ── 5/6 作答参数（planAnswer = 读题信封 + AI 原文 → {"mode","type","params"}）──
    jmethodID mPlan = env->GetStaticMethodID(g_coreClass, "planAnswer",
        "(Ljava/lang/String;Ljava/lang/String;)Ljava/lang/String;");
    if (!mPlan) {
        safe_clear_exc(env, "AgentBridge.planAnswer");
        free(envelope);
        free(aiText);
        LOGW("AI2 [5/6] 失败：找不到 AgentBridge.planAnswer（agent-core 没更新？）");
        return;
    }
    jstring jEnvelope = env->NewStringUTF(envelope);
    free(envelope);
    envelope = nullptr;
    jstring jAiStr = env->NewStringUTF(aiText);
    free(aiText);
    aiText = nullptr;
    if (!jEnvelope || !jAiStr) {
        if (jEnvelope) env->DeleteLocalRef(jEnvelope);
        if (jAiStr) env->DeleteLocalRef(jAiStr);
        LOGW("AI2 [5/6] 失败：构造 plan 入参 jstring 失败");
        return;
    }
    jstring jPlan = (jstring)env->CallStaticObjectMethod(g_coreClass, mPlan, jEnvelope, jAiStr);
    env->DeleteLocalRef(jEnvelope);
    env->DeleteLocalRef(jAiStr);
    if (env->ExceptionCheck()) {
        env->ExceptionDescribe();
        env->ExceptionClear();
        if (jPlan) env->DeleteLocalRef(jPlan);
        LOGW("AI2 [5/6] 失败：planAnswer 调用异常");
        return;
    }
    const char* pl = jPlan ? env->GetStringUTFChars(jPlan, nullptr) : nullptr;
    if (!pl) {
        if (jPlan) env->DeleteLocalRef(jPlan);
        LOGW("AI2 [5/6] 失败：planAnswer 返回 null");
        return;
    }
    size_t planLen = strlen(pl);
    char* planJson = (char*)malloc(planLen + 1);
    if (planJson) memcpy(planJson, pl, planLen + 1);
    env->ReleaseStringUTFChars(jPlan, pl);
    env->DeleteLocalRef(jPlan);
    if (!planJson) { LOGW("AI2 [5/6] 失败：plan 结果 OOM"); return; }
    LOGI("AI2 [5/6] plan：%zu 字节 %.260s", planLen, planJson);
    // 失败信封 = {"error":"..."}；桥层异常 = "FAILED: ..." —— 都别落盘/派发
    if (strncmp(planJson, "FAILED:", 7) == 0 || strstr(planJson, "\"error\"")) {
        LOGW("AI2 失败 @ 作答参数（[5/6]）：%.300s", planJson);
        free(planJson);
        return;
    }
    if (!write_text_file(kAi2AnswerPath, planJson, planLen, 0600)) {
        LOGW("AI2 [5/6] 失败：写 %s 失败（errno=%d）", kAi2AnswerPath, errno);
        free(planJson);
        return;
    }
    free(planJson);
    LOGI("AI2 [5/6] 作答参数落盘：%s", kAi2AnswerPath);

    // ── 6/6 作答 JS：复用 #ANSWERJS 通道（buildAnswerJs → g_jsPayload → 主线程派发）──
    LOGI("AI2 [6/6] 生成作答 JS 并派发（复用 #ANSWERJS 的 buildAnswerJs 通道）");
    core_answer_js_file(env);
}

// #NEXTJS：作答后流程（第一切片：翻下一题）——一次性触发，不占 g_busy。
// 链路：mode → AgentBridge.nextJs(mode) → g_jsPayload → dispatchMainThread 派发 WebView；
//       回执复用 #ANSWERJS 的多 WebView 聚合（ans_agg_*）。
// mode 来源（二选一，README「与 C 壳的边界」锚点同此）：
//   ① 触发文件第二行显式给（`#NEXTJS\nhomework`，调试/手工触发用）；
//   ② 否则读 cache/cx-answer.json（#AI2/#ANSWERJS 刚写的那份，用的是 #ANSWERJS 同一份极简解析）。
// 返回值前缀语义：#ANSWERJS 同款——`NO_FLOW:` = 一代没有该模式独立流程 JS（明确语义、不是错误，
//   saveJs/switchSubJs 现在全是 NO_FLOW:，属预期）；`FAILED:` = 桥层异常。两种都不派发。
// ⚠️ next_question.js 没有返回值 → evaluateJavascript 回执是 "null"：按现有回执判据会进 ignored、
//   汇总 `ANSWERJS 汇总：ok=false hits=0/N`（N 个 WebView 都执行了，只是没有"成功回执语义"），
//   属预期，不代表翻题失败。
static void core_next_js_file(JNIEnv* env) {
    char mode[64] = {0};
    // ① 触发文件第二行（只取第一个空白前的 token）
    const char* line2 = strchr(g_jsPayload, '\n');
    if (line2) {
        line2++;
        while (*line2 == ' ' || *line2 == '\t' || *line2 == '\r') line2++;
        size_t n = 0;
        while (line2[n] && line2[n] != '\n' && line2[n] != '\r' && line2[n] != ' ' &&
               line2[n] != '\t' && n + 1 < sizeof(mode)) {
            mode[n] = line2[n];
            n++;
        }
        mode[n] = 0;
        if (mode[0]) LOGI("NEXTJS：mode 取自触发文件第二行");
    }
    // ② 读 cache/cx-answer.json（与 #ANSWERJS 同一份极简解析）
    if (!mode[0]) {
        size_t blen = 0;
        char* buf = read_text_file_alloc(kAi2AnswerPath, 65536, &blen);
        if (!buf) {
            LOGW("NEXTJS：没有 %s（先 #AI2 生成作答参数，或触发文件第二行给 mode）", kAi2AnswerPath);
            return;
        }
        if (!json_string_field(buf, "mode", mode, sizeof(mode))) {
            free(buf);
            LOGW("NEXTJS：解析 %s 的 mode 失败", kAi2AnswerPath);
            return;
        }
        free(buf);
    }

    if (!ensureCoreClass(env)) { LOGW("NEXTJS：agent-core 未装载"); return; }
    if (!g_coreNextJs) {
        if (!g_warnedNoNextJs) {
            LOGW("NEXTJS：agent-core 没有 nextJs（老 dex），跳过（不影响答题主链路）");
            g_warnedNoNextJs = true;
        }
        return;
    }
    jstring jm = env->NewStringUTF(mode);
    if (!jm) { LOGW("NEXTJS：构造 mode jstring 失败"); return; }
    jstring jr = (jstring)env->CallStaticObjectMethod(g_coreClass, g_coreNextJs, jm);
    env->DeleteLocalRef(jm);
    if (env->ExceptionCheck()) {
        env->ExceptionDescribe();
        env->ExceptionClear();
        if (jr) env->DeleteLocalRef(jr);
        LOGW("NEXTJS：nextJs 调用异常");
        return;
    }
    if (!jr) { LOGW("NEXTJS：nextJs 返回 null"); return; }
    const char* js = env->GetStringUTFChars(jr, nullptr);
    if (!js) {
        env->DeleteLocalRef(jr);
        LOGW("NEXTJS：读取 nextJs 返回值失败");
        return;
    }
    size_t jlen = strlen(js);
    if (jlen == 0) {
        LOGW("NEXTJS：nextJs 返回空串");
        env->ReleaseStringUTFChars(jr, js);
        env->DeleteLocalRef(jr);
        return;
    }
    if (strncmp(js, "NO_FLOW:", 8) == 0) {
        LOGW("NEXTJS：%.120s（一代没有该模式独立翻题 JS，属预期，不派发）", js);
        env->ReleaseStringUTFChars(jr, js);
        env->DeleteLocalRef(jr);
        return;
    }
    if (strncmp(js, "FAILED:", 7) == 0) {
        LOGW("NEXTJS：nextJs 失败：%.200s（不派发）", js);
        env->ReleaseStringUTFChars(jr, js);
        env->DeleteLocalRef(jr);
        return;
    }
    LOGI("NEXTJS：mode=%s js=%zu 字节", mode, jlen);
    if (jlen >= sizeof(g_jsPayload)) {
        LOGW("NEXTJS：JS 超过 g_jsPayload（%zu）", jlen);
        env->ReleaseStringUTFChars(jr, js);
        env->DeleteLocalRef(jr);
        return;
    }
    memcpy(g_jsPayload, js, jlen + 1);
    env->ReleaseStringUTFChars(jr, js);
    env->DeleteLocalRef(jr);
    ans_agg_begin();          // 翻题回执也计入 #ANSWERJS 的多 WebView 聚合（沿用"非失败即命中"判据）
    dispatchMainThread(env);
    LOGI("NEXTJS：已派发（回执汇总见 `ANSWERJS 汇总：ok=... hits=.../...` 一行）");
}

// ══ 时效闸接入点（一代 native 强制更新窗口 → Zygisk 版"用时校验"，见 time_gate.h）══
// 会做题/会作答的入口（#AI/#AI2/#AI2R/#CORETEST/#ANSWERJS/#NEXTJS）统一走这里，
// **每次触发都校验**（不做启动/心跳预热，空闲不发对时包）：
//   · 缓存新鲜（<300s）且未到期 → 直接放行（不阻塞、不发包）；
//   · 缓存过期/没有 → 当场同步对时一次（≤4.5s；10s 内最多一次，防连点卡界面）再判；
//   · 完全拿不到可信时间 / 已到期 → fail-closed 拒绝本轮：ERROR（每原因码一次，gate 内部打）+
//     一行 WARN（入口/原因/剩余）+ 调用方把 g_busy 归零 + 不改页面。
// 只读调试入口（#DUMPHTML/#PARSEHTML/#HUD/#FETCH/#GUARD）**不过闸** —— 一代的到期也只停答题，
// 诊断/配置功能保持可用（见 native-lib.cpp:29 注释"hook 类名、NTP、i18n、expiry 不设门"）。
static bool time_gate_allow(const char* where) {
    const int verdict = cx_tg_gate_check();
    if (verdict == CX_TG_TIME_OK) return true;
    const int64_t net = cx_tg_net_time_cached();
    LOGW("时间闸：拒绝本轮（入口=%s 原因=%s code=%d netTime=%lld EXPIRY=%lld 剩余=%llds）"
         " —— fail-closed，不改页面；拿不到时间请检查网络，已到期请更新",
         where, cx_tg_verdict_name(verdict), verdict,
         (long long)net, (long long)CX_TG_EXPIRY_TIMESTAMP,
         (long long)cx_tg_remaining_sec(net, CX_TG_EXPIRY_TIMESTAMP));
    return false;
}

// #AI 一轮的完整起点（触发文件 / 自动下一题共用）
static void fire_ai_cycle(JNIEnv* env) {
    if (!time_gate_allow("#AI")) {
        g_busy = 0;             // 被时效闸拦下：不占 AI 流水锁，下一次触发可立即进来
        g_anStage = 0;          // 自动下一题也一并停住（到期后不再自动翻题/作答）
        return;
    }
    static struct CxConfig aiCfg;
    cx_config_load(&aiCfg);           // 热读：WebUI 改配置即时生效
    g_shotWanted = aiCfg.vision;
    g_shot[0] = 0;                    // 清上一轮截图
    g_busy = 1; g_rxBad = 0;
    clock_gettime(CLOCK_MONOTONIC, &g_busyAt);
    LOGI("AI 触发（model=%s q_len=%d vote=%s%s ctx=%d%s%s）", aiCfg.model, aiCfg.q_len,
         (aiCfg.ai2_url[0] || aiCfg.ai3_url[0]) ? "on" : "off",
         aiCfg.ocs_url[0] ? " +OCS" : "", aiCfg.ctx_limit,
         aiCfg.search_json[0] ? " +search" : "", aiCfg.guard_auto ? " +guard" : "");
    if (aiCfg.guard_auto) {
        // GUARD+读题拼成单个 JS 一次派发——两个 Runnable 共享全局 g_jsPayload，
        // 分开 post 会被后者覆盖（读题跑两遍 → 双请求双作答，踩过）
        char ex[4096];   // 清洗版 EXTRACT ~1.3KB，1024 会截断（拼接体语法错→null，踩过）
        snprintf(ex, sizeof(ex), AI_JS_EXTRACT_FMT, aiCfg.q_len);
        snprintf(g_jsPayload, sizeof(g_jsPayload), "%s;%s", AI_JS_GUARD, ex);
        dispatchMainThread(env);
    } else {
        snprintf(g_jsPayload, sizeof(g_jsPayload), AI_JS_EXTRACT_FMT, aiCfg.q_len);
        dispatchMainThread(env);
    }
}

// 触发文件轮询线程（root 用 adb 写 cache/cx-trigger 来点火）
// 触发文件是"一次性点火"：正常 500ms 内就被本线程消费并 unlink。
// 过期阈值：音量键 daemon（agent/src/cxvolkey.c）已经做了 pidof/前台检查，但"按下后
// 进程刚好被杀/写文件与进程退出竞态"仍可能留下文件 ⇒ 超过 10s 一律丢弃，避免
// "下次打开超星才执行上次的按键"这种误触。常量按 Lead 约定，别改成配置项。
#define CX_TRIGGER_STALE_MS 10000
static void* triggerPoller(void*) {
    const char* trigger = "/data/data/com.chaoxing.mobile/cache/cx-trigger";
    JNIEnv* env = nullptr;
    JavaVMAttachArgs atta = { JNI_VERSION_1_6, (char*)"cx-poll", nullptr };
    if (g_vm->AttachCurrentThread(&env, &atta) != JNI_OK) return nullptr;
    int iter = 0;
    for (;;) {
        // ── 页面刷新等待超时：#AI2R 阶段 2/3 + 普通 #DUMPHTML 共用（CX_PAGE_DUMP_TIMEOUT_SECONDS）──
        // AI2R：等 dump 回调把新页面落盘 → 立刻跑 #AI2 全链路；期间保持 g_busy=1（占锁，
        // 别的触发会被"上轮流水未结束"挡掉，避免共享的 g_jsPayload 被覆盖）。
        // 普通 #DUMPHTML：超时只清 g_dumpWanted + WARN（它本来就不占 g_busy）。
        if (g_ai2AfterDump) {
            struct timespec nowT;
            clock_gettime(CLOCK_MONOTONIC, &nowT);
            if (__sync_fetch_and_add(&g_dumpSavedSeq, 0) != g_ai2DumpSeqAt) {
                g_ai2AfterDump = 0;
                // 时效闸复查：刷新等待期间可能刚好过期/掉时间 —— 被拦就整条链放弃（原逻辑：跑 chain）
                if (!time_gate_allow("#AI2R[2/3]")) {
                    g_dumpWanted = 0;
                    g_busy = 0;
                    LOGW("AI2R 放弃（时效闸在刷新完成后拦下，全链路不执行）");
                    continue;
                }
                LOGI("AI2R [2/3] 页面已刷新（cache/cx-page.html 已更新）→ 开始 #AI2 全链路");
                core_ai2_chain(env);       // 内部仍是 AI2 [1/6]…[6/6] 那套日志，逻辑不变
                g_busy = 0;
                LOGI("AI2R [3/3] 全链路结束（成败见上面 AI2 日志）");
                continue;
            }
            bool over = nowT.tv_sec > g_pageDumpDeadline.tv_sec
                        || (nowT.tv_sec == g_pageDumpDeadline.tv_sec
                            && nowT.tv_nsec >= g_pageDumpDeadline.tv_nsec);
            if (over) {
                g_ai2AfterDump = 0;
                g_dumpWanted = 0;          // 别留陈旧 dump 状态把后续 WebView 回执误当 HTML
                g_busy = 0;
                LOGW("AI2R 页面未刷新成功，放弃（%ds 内没等到新的 %s）",
                     CX_PAGE_DUMP_TIMEOUT_SECONDS, kPageHtmlPath);
            }
            // 没到超时：继续等，本轮不处理触发文件（g_busy 已占）
        } else if (g_dumpWanted) {
            // 普通 #DUMPHTML：15s 内没等到含题目容器的页面回执就放弃（否则 g_dumpWanted 会一直挂着，
            // 把后续任意 >500B 的 WebView 回执误当 HTML 再存一次）。
            struct timespec nowT;
            clock_gettime(CLOCK_MONOTONIC, &nowT);
            if (nowT.tv_sec > g_pageDumpDeadline.tv_sec
                || (nowT.tv_sec == g_pageDumpDeadline.tv_sec
                    && nowT.tv_nsec >= g_pageDumpDeadline.tv_nsec)) {
                g_dumpWanted = 0;
                LOGW("DUMPHTML 失败/超时：%ds 内没等到含题目容器的页面回执，放弃本轮（%s 未更新）",
                     CX_PAGE_DUMP_TIMEOUT_SECONDS, kPageHtmlPath);
            }
        }
        struct stat st;
        if (stat(trigger, &st) == 0) {
            // 过期触发保护：只对"还没被消费"的文件生效（消费即 unlink，正常路径不会触发）。
            time_t nowWall = time(nullptr);
            long long ageMs = (nowWall > 0 && st.st_mtime > 0)
                              ? (long long)(nowWall - st.st_mtime) * 1000LL : 0;
            if (ageMs > CX_TRIGGER_STALE_MS) {
                unlink(trigger);
                LOGW("触发文件已过期（%lldms > %dms），丢弃：防陈旧触发在下次启动才执行",
                     ageMs, CX_TRIGGER_STALE_MS);
                usleep(500 * 1000);
                continue;
            }
            if (g_busy) {
                struct timespec nowT;
                clock_gettime(CLOCK_MONOTONIC, &nowT);
                if (nowT.tv_sec - g_busyAt.tv_sec > 60) {
                    LOGW("busy 超时 60s，自愈解锁（上轮流水未正常收尾）");
                    g_busy = 0;
                } else {
                    unlink(trigger);
                    LOGW("上轮流水未结束，忽略本次手动触发");
                    usleep(500 * 1000);
                    continue;
                }
            }
            g_busy = 1;
            g_jsPayload[0] = 0;
            int tf = open(trigger, O_RDONLY);
            if (tf >= 0) {
                ssize_t r = read(tf, g_jsPayload, sizeof(g_jsPayload) - 1);
                if (r > 0) g_jsPayload[r] = 0;
                // 去掉尾部换行
                for (ssize_t i = r - 1; i >= 0 && (g_jsPayload[i] == '\n' || g_jsPayload[i] == '\r'); i--) g_jsPayload[i] = 0;
                close(tf);
            }
            unlink(trigger);
            // 协议扩展：首行 #FETCH <url> [<bearer>] → 直接发 HTTP POST（{}）
            if (strncmp(g_jsPayload, "#FETCH ", 7) == 0) {
                char turl[1024] = {0}, tbearer[512] = {0};
                char* sp = strchr(g_jsPayload + 7, ' ');
                if (sp) { size_t ul = sp - (g_jsPayload + 7); memcpy(turl, g_jsPayload + 7, ul > 1023 ? 1023 : ul);
                          snprintf(tbearer, sizeof(tbearer), "%s", sp + 1); }
                else snprintf(turl, sizeof(turl), "%s", g_jsPayload + 7);
                LOGI("FETCH 触发：%s", turl);
                if (ensureBridgeClass(env))
                    cxHttpPost(env, 99, turl, "{}", tbearer[0] ? tbearer : nullptr,
                               CX_FETCH_DEFAULT_CONNECT_MS, CX_FETCH_DEFAULT_READ_MS);
            } else if (strncmp(g_jsPayload, "#GUARD", 6) == 0) {
                LOGI("GUARD 触发：注入监控压制 JS");
                snprintf(g_jsPayload, sizeof(g_jsPayload), "%s", AI_JS_GUARD);
                dispatchMainThread(env);
                continue;
            } else if (strncmp(g_jsPayload, "#DUMPHTML", 9) == 0) {
                g_dumpWanted = 1;
                g_dumpBestLen = 0;
                clock_gettime(CLOCK_MONOTONIC, &g_pageDumpDeadline);
                g_pageDumpDeadline.tv_sec += CX_PAGE_DUMP_TIMEOUT_SECONDS;   // 等页面回执的上限
                snprintf(g_jsPayload, sizeof(g_jsPayload),
                    "(function(){return document.documentElement.outerHTML;})()");
                LOGI("DUMPHTML 触发：抓整页 outerHTML（挑含题目容器的那份存 %s；%ds 内没回执就放弃）",
                     kPageHtmlPath, CX_PAGE_DUMP_TIMEOUT_SECONDS);
                g_busy = 0;                   // 一次性触发，不占 AI 流水锁
                dispatchMainThread(env);
                continue;
            } else if (strncmp(g_jsPayload, "#PARSEHTML", 10) == 0) {
                g_busy = 0;
                core_parse_html_file(env);
                continue;
            } else if (strncmp(g_jsPayload, "#ANSWERJS", 9) == 0) {
                g_busy = 0;
                if (!time_gate_allow("#ANSWERJS")) continue;   // 时效闸：到期/无时间 → 拒绝作答
                core_answer_js_file(env);
                continue;
            } else if (strncmp(g_jsPayload, "#CORETEST", 9) == 0) {
                g_busy = 0;
                if (!time_gate_allow("#CORETEST")) continue;   // 时效闸（#CORETEST 会发真实 AI 请求）
                // stage2 冒烟：题目 JSON 从第二行开始（没有就用内置样例题）
                const char* q = strchr(g_jsPayload, '\n');
                q = q ? q + 1 : "";
                if (!q[0]) {
                    q = "{\"question_type\":\"single_choice\",\"type_cn\":\"单选题\",\"stem\":\"1+1=?\","
                        "\"options\":[{\"key\":\"A\",\"text\":\"1\"},{\"key\":\"B\",\"text\":\"2\"},"
                        "{\"key\":\"C\",\"text\":\"3\"},{\"key\":\"D\",\"text\":\"4\"}]}";
                    LOGI("CORE 触发：没带题目，用内置样例题");
                } else {
                    LOGI("CORE 触发：题目 %zu 字节，配置热读 %s", strlen(q), kCoreCfgPath);
                }
                core_ask(env, q);
                continue;
            } else if (strncmp(g_jsPayload, "#AI2R", 5) == 0) {
                // 作答前先刷新页面（#DUMPHTML 同款）再跑 #AI2 全链路。
                // ⚠️ 必须排在 "#AI2" 分支之前（"#AI2R" 以 "#AI2" 为前缀，strncmp 会先命中短的）。
                // 一次性触发：保持 g_busy=1 直到 [3/3]；等待/超时收尾在 poller 主循环顶部。
                if (!time_gate_allow("#AI2R")) { g_busy = 0; continue; }   // 时效闸：整条链（刷新+作答）都不跑
                g_dumpWanted = 1;
                g_dumpBestLen = 0;
                g_ai2DumpSeqAt = __sync_fetch_and_add(&g_dumpSavedSeq, 0);
                clock_gettime(CLOCK_MONOTONIC, &g_pageDumpDeadline);
                g_pageDumpDeadline.tv_sec += CX_PAGE_DUMP_TIMEOUT_SECONDS;
                g_ai2AfterDump = 1;
                snprintf(g_jsPayload, sizeof(g_jsPayload),
                    "(function(){return document.documentElement.outerHTML;})()");
                LOGI("AI2R [1/3] 刷新页面：派发 outerHTML JS（#DUMPHTML 同款），%ds 内等新页面",
                     CX_PAGE_DUMP_TIMEOUT_SECONDS);
                if (!dispatchMainThread(env)) {
                    g_ai2AfterDump = 0;
                    g_dumpWanted = 0;
                    g_busy = 0;
                    LOGW("AI2R 页面未刷新成功，放弃（派发 outerHTML JS 失败）");
                }
                continue;
            } else if (strncmp(g_jsPayload, "#AI2", 4) == 0) {
                // 全链路一次性触发：读题→AI→作答参数→作答 JS 派发（不占 AI 流水锁）
                g_busy = 0;
                if (!time_gate_allow("#AI2")) continue;        // 时效闸：整条链不跑
                core_ai2_chain(env);
                continue;
            } else if (strncmp(g_jsPayload, "#NEXTJS", 7) == 0) {
                // 作答后流程一次性触发：翻下一题（mode 取 cache/cx-answer.json 或触发文件第二行）
                g_busy = 0;
                if (!time_gate_allow("#NEXTJS")) continue;     // 时效闸：作答后流程也算"会作答"入口
                core_next_js_file(env);
                continue;
            } else if (strncmp(g_jsPayload, "#TIMEGATE", 9) == 0) {
                // 时效闸诊断（一代没有对应 trigger）。
                // 语义（Zygisk 版"用时校验"）：
                //   #TIMEGATE                  = 走一次**用时校验**（等价做题入口那次：新鲜缓存直接判，
                //                                过期就当场同步对时≤4.5s），再打印状态；
                //   #TIMEGATE refresh          = **强制**同步对时一次（不受新鲜度/10s 节流限制）；
                //   #TIMEGATE refresh verbose  = 强制对时 + 逐源打印结果/errno（定位"秒失败"用）。
                // WebUI 打开/点击控件时可以发 #TIMEGATE 拿状态（同时刷新状态文件），再发做题触发。
                g_busy = 0;
                const char* mode = g_jsPayload + 9;
                while (*mode == ' ' || *mode == '\t') mode++;
                int is_refresh = 0, verbose = 0;
                if (strncmp(mode, "refresh", 7) == 0) {
                    is_refresh = 1;
                    mode += 7;
                    while (*mode == ' ' || *mode == '\t' || *mode == '\r' || *mode == '\n') mode++;
                    if (strncmp(mode, "verbose", 7) == 0) verbose = 1;
                }
                if (is_refresh) {
                    (void)cx_tg_force_refresh(verbose);   // 内部打"开始/成功/失败"明确日志
                } else {
                    // 用时校验：和答题入口同一条路径（会按需同步对时 + 写状态文件）
                    const int verdict = cx_tg_gate_check();
                    if (verdict != CX_TG_TIME_OK) {
                        LOGW("TIMEGATE：本次用时校验未通过 verdict=%s（答题入口会被拒绝）",
                             cx_tg_verdict_name(verdict));
                    }
                }
                struct CxTimeGateStatus ts;
                cx_tg_status(&ts);
                {
                    char line[512];
                    cx_tg_format_status(line, sizeof(line), &ts);
                    LOGI("TIMEGATE 诊断：%s", line);
                }
                if (ts.verdict == CX_TG_TIME_OK) {
                    LOGI("TIMEGATE：时间可信且未到期 —— 答题入口正常（剩余 %llds ≈ %lld 天）",
                         (long long)cx_tg_remaining_sec(ts.net_time, ts.expiry),
                         (long long)(cx_tg_remaining_sec(ts.net_time, ts.expiry) / 86400));
                } else {
                    LOGW("TIMEGATE：当前 verdict=%s（%s）—— 答题入口会被拒绝（fail-closed）",
                         cx_tg_verdict_name(ts.verdict),
                         ts.verdict == CX_TG_TIME_EXPIRED ? "已过强制更新窗口" : "没拿到可信网络时间");
                }
                continue;
            } else if (strncmp(g_jsPayload, "#HUD", 4) == 0) {
                // 应用内悬浮窗（实现在 agent/core 的 CxHud.java）：
                // 一次性触发，不占 AI 流水锁；主线程 nativeRunImpl 里消费 g_hudPending。
                // 协议（命令取触发文件首行；文本可同行的第二段，也可在下一行）：
                //   #HUD show [text]    挂上/更新文字（不带 text = 复用上次，没有就 "cx-agent"）
                //   #HUD update [text]  同 show（语义别名；C 侧两者都是"幂等挂载+更新"）
                //   #HUD hide           摘掉（幂等）
                //   #HUD toggle         切换显隐（音量键组合键默认发这个）
                //   #HUD <text>         等价 #HUD show <text>
                const char* arg = g_jsPayload + 4;
                while (*arg == ' ' || *arg == '\t') arg++;
                g_busy = 0;
                if (strncmp(arg, "hide", 4) == 0) {
                    g_hudPending = 2;
                    LOGI("HUD 触发：hide");
                } else if (strncmp(arg, "toggle", 6) == 0) {
                    g_hudPending = 3;
                    LOGI("HUD 触发：toggle（音量键组合键同款）");
                } else {
                    // show/update 只是语义别名：关键词后才是文本。文本允许在下一行
                    // （触发文件 "#HUD show\n状态测试"），所以跳过换行/空白再取；
                    // 但只取到**下一个换行**为止（不会把文件后续内容吞进 HUD）。
                    if (strncmp(arg, "show", 4) == 0) arg += 4;
                    else if (strncmp(arg, "update", 6) == 0) arg += 6;
                    while (*arg == ' ' || *arg == '\t' || *arg == '\r' || *arg == '\n') arg++;
                    size_t tlen = strcspn(arg, "\r\n");
                    if (tlen > 0) {
                        if (tlen > sizeof(g_hudText) - 1) tlen = sizeof(g_hudText) - 1;
                        memcpy(g_hudText, arg, tlen);
                        g_hudText[tlen] = 0;
                        LOGI("HUD 触发：show/update（%d 字节文本「%s」）", (int)tlen, g_hudText);
                    } else {
                        if (!g_hudText[0]) snprintf(g_hudText, sizeof(g_hudText), "cx-agent");
                        LOGI("HUD 触发：show（没带文本，沿用「%s」）", g_hudText);
                    }
                    g_hudPending = 1;
                }
                // 先在 poller 线程把 agent-core dex 装载好（幂等，和 #CORETEST/#AI2 同线程串行）：
                // 主线程只做 JNI 调用，避免第一次 #HUD 时把 2.9MB dex 的 IMDCL 装载压在宿主主线程上。
                if (!ensureCoreClass(env)) LOGW("#HUD：agent-core 预装载失败（主线程会再试一次）");
                g_hudNoJs = 1;
                if (!dispatchMainThread(env)) {
                    // post 失败必须回滚：否则 g_hudNoJs 残留会让下一次普通触发误跳过 JS
                    g_hudPending = 0;
                    g_hudNoJs = 0;
                    LOGW("HUD 触发派发失败（跳板未就绪），已回滚");
                }
                continue;
            } else if (strncmp(g_jsPayload, "#AI", 3) == 0) {
                fire_ai_cycle(env);
                continue;                     // 已派发，不落通用分支
            }
            LOGI("触发文件命中（payload %zu 字节），派发主线程任务", strlen(g_jsPayload));
            dispatchMainThread(env);
        }
        // 自动下一题状态机（aggressive）：stage1 点下一题 → stage2 重放 #AI
        // #AI2R 等刷新期间跳过：它会 dispatch 覆盖 g_jsPayload，别打断正在等页面的 dump 任务。
        if (g_anStage && !g_ai2AfterDump) {
            struct timespec now;
            clock_gettime(CLOCK_MONOTONIC, &now);
            bool due = now.tv_sec > g_anAt.tv_sec
                       || (now.tv_sec == g_anAt.tv_sec && now.tv_nsec >= g_anAt.tv_nsec);
            if (due) {
                if (g_anStage == 1) {
                    snprintf(g_jsPayload, sizeof(g_jsPayload), "%s", AI_JS_NEXT);
                    dispatchMainThread(env);
                    LOGI("自动下一题：已派发翻题 JS，3 秒后继续");
                    g_anStage = 2;
                    clock_gettime(CLOCK_MONOTONIC, &g_anAt);
                    g_anAt.tv_sec += 3;
                } else if (g_anStage == 3) {
                    g_anStage = 0;
                    LOGI("读题失败自动重试");
                    fire_ai_cycle(env);
                } else {
                    g_anStage = 0;
                    LOGI("自动下一题：开始下一轮");
                    fire_ai_cycle(env);
                }
            }
        }
        if ((++iter % 120) == 0) LOGI("轮询心跳 x120");   // 存活证据（每 60s）
        // 时效闸（Zygisk 版）：**心跳不预热、不发对时包** —— 只在做题入口 / #TIMEGATE 时按需同步对时。
        usleep(500 * 1000);
    }
    g_vm->DetachCurrentThread();
    return nullptr;
}

static void startBridge(JNIEnv* env) {
    env->GetJavaVM(&g_vm);
    pthread_create(&g_pollThread, nullptr, triggerPoller, nullptr);
    LOGI("触发轮询线程已启动（500ms 间隔；写 cache/cx-trigger 点火）");
    // 时效闸（Zygisk 版 = **用时校验**，用户明确要求）：
    // ❌ 不再在启动/空闲时间发对时包（一代 JNI_OnLoad 的 cxWarmUpNetworkTime() 预热**不搬**）；
    // ✅ 第一次做题/打开 WebUI（#TIMEGATE）时才当场同步对时，之后按 300s 新鲜度 + 10s 节流复用缓存。
    LOGI("时间闸：按需校验模式（无启动预热/无心跳预热；做题或 #TIMEGATE 时才同步对时，EXPIRY=%lld）",
         (long long)CX_TG_EXPIRY_TIMESTAMP);
}

// companion：root 上下文。协议 = 4B 条数 + 每条 4B 长度 + 内容
// 收发都带 4s 超时（CX_SOCKET_TIMEOUT_MS，一代 native socket 作业同值）：
// 注入进程若迟迟不读（例如启动卡住），write 到点返回 EAGAIN → WARN 收工，别把守护挂死。
void companion_handler(int fd) {
    set_socket_timeout_ms(fd, CX_SOCKET_TIMEOUT_MS);
    char targets[16][128];
    int n = 0;
    FILE* f = fopen(kTargetsFile, "r");
    if (f) {
        char buf[256];
        while (n < 16 && fgets(buf, sizeof(buf), f)) {
            size_t len = strlen(buf);
            while (len && (buf[len-1] == '\n' || buf[len-1] == '\r' || buf[len-1] == ' ')) buf[--len] = 0;
            if (len && len < 128 && buf[0] != '#') {
                memcpy(targets[n], buf, len + 1);
                n++;
            }
        }
        fclose(f);
    }
    uint32_t cnt = (uint32_t)n;
    if (!write_all_fd(fd, &cnt, 4)) {
        LOGW("companion 下发超时/失败（%ds 内对端没读，errno=%d）→ 放弃本次配置下发",
             CX_SOCKET_TIMEOUT_MS / 1000, errno);
        return;
    }
    for (int i = 0; i < n; i++) {
        uint32_t len = (uint32_t)strlen(targets[i]);
        if (!write_all_fd(fd, &len, 4) || !write_all_fd(fd, targets[i], len)) {
            LOGW("companion 下发第 %d/%d 条超时/失败（errno=%d）→ 放弃剩余", i + 1, n, errno);
            return;
        }
    }
}

class CxAgentModule : public zygisk::ModuleBase {
public:
    void onLoad(zygisk::Api* api, JNIEnv* env) override {
        this->api = api;
        this->env = env;
    }

    void preAppSpecialize(zygisk::AppSpecializeArgs* args) override {
        const char* raw = env->GetStringUTFChars(args->nice_name, nullptr);
        if (!raw) return;
        bool target = is_target(raw);
        env->ReleaseStringUTFChars(args->nice_name, raw);
        if (!target) return;   // 非目标：一行多余代码都不跑

        int fd = api->connectCompanion();
        if (fd >= 0) {
            // 读配置最多等 4s（CX_SOCKET_TIMEOUT_MS，一代 native socket 作业同值）：
            // companion 守护没响应/写挂了时，read 到点返回 -1 → 走下面"配置读失败=默认开"。
            set_socket_timeout_ms(fd, CX_SOCKET_TIMEOUT_MS);
            uint32_t n = 0;
            if (read_full_fd(fd, &n, 4) && n && n < 16) {
                for (uint32_t i = 0; i < n; i++) {
                    uint32_t len = 0;
                    char name[128];
                    if (!read_full_fd(fd, &len, 4) || len == 0 || len >= 128) break;
                    if (!read_full_fd(fd, name, len)) break;
                    name[len] = 0;
                    if (strcmp(name, "com.chaoxing.mobile") == 0) want_load_ = true;
                }
            } else {
                LOGW("companion 读配置超时/失败（%ds，errno=%d）→ 按默认开（观察模式）",
                     CX_SOCKET_TIMEOUT_MS / 1000, errno);
                want_load_ = true;   // 配置读失败 = 默认开（观察模式）
            }
            close(fd);
        } else {
            want_load_ = true;       // companion 连不上也默认开
        }
        if (!want_load_) LOGI("目标包但配置未启用，跳过");
    }

    void postAppSpecialize(const zygisk::AppSpecializeArgs*) override {
        if (!want_load_) return;
        openLog();
        installObserver(env);
        startBridge(env);
        LOGI("observer installed in-process");
        return;
        void* h = dlopen(kAgentPath, RTLD_NOW);
        if (!h) {
            LOGE("dlopen agent 失败: %s", dlerror());
            return;
        }
        using init_t = void(*)(JNIEnv*);
        auto init = (init_t)dlsym(h, "cx_agent_init");
        if (init) {
            init(env);
            LOGI("agent loaded + init (observer mode)");
        } else {
            LOGE("找不到 cx_agent_init: %s", dlerror());
        }
    }

private:
    zygisk::Api* api = nullptr;
    JNIEnv* env = nullptr;
    bool want_load_ = false;
};

} // namespace

REGISTER_ZYGISK_MODULE(CxAgentModule)
REGISTER_ZYGISK_COMPANION(companion_handler)
