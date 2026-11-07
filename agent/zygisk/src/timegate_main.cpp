// cx-agent 独立时效对时工具（root 可执行；不注入任何进程）
//
// 用途：KernelSU WebUI「刷新状态」直接跑本工具完成联网对时，不再依赖学习通进程
// 是否在跑（旧路径是往学习通 cache 投递 #TIMEGATE，由注入进程的轮询线程消费）。
// 对时逻辑与模块内完全同源：include "time_gate.h"（12 源并发竞速 + fail-closed 判据），
// 状态写到模块目录 /data/adb/modules/cxagent/cx-timegate.txt，WebUI 以 root 读取。
//
// 用法：
//   cxtimegate refresh [quiet]   ← 强制同步对时并写状态文件；退出码 0=OK，1=失败/过期
//   不带参数等价 refresh。
//
// 构建：agent/build.sh（NDK clang++，-nostdlib++，只链 liblog）。

#include <android/log.h>
#include <stdio.h>
#include <string.h>

#define LOG_TAG "cx-timegate"
#define LOGI(...) __android_log_print(ANDROID_LOG_INFO, LOG_TAG, __VA_ARGS__)
#define LOGW(...) __android_log_print(ANDROID_LOG_WARN, LOG_TAG, __VA_ARGS__)
#define LOGE(...) __android_log_print(ANDROID_LOG_ERROR, LOG_TAG, __VA_ARGS__)

// 状态文件写到模块目录（不写学习通 cache —— 那个目录可能被系统/学习通清理，
// 而且学习通没在跑时注入进程不在，写不了）。
#define CX_TG_STATUS_DIR  "/data/adb/modules/cxagent"
#define CX_TG_STATUS_PATH "/data/adb/modules/cxagent/cx-timegate.txt"

#include "time_gate.h"

int main(int argc, char** argv) {
    const char* mode = (argc > 1) ? argv[1] : "refresh";
    int verbose = 1;
    if (argc > 2 && strcmp(argv[2], "quiet") == 0) verbose = 0;

    if (strcmp(mode, "refresh") != 0 && strcmp(mode, "force") != 0) {
        fprintf(stderr, "usage: %s [refresh] [quiet]\n", argv[0]);
        return 2;
    }

    const int ok = cx_tg_force_refresh(verbose);
    struct CxTimeGateStatus st;
    cx_tg_status(&st);
    char line[512];
    cx_tg_format_status(line, sizeof(line), &st);
    printf("%s\n", line);
    if (st.verdict == CX_TG_TIME_OK) return 0;
    return 1;
}
