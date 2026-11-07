/*
 * cx-agent 音量键触发 daemon（root 常驻，Zygisk 模块的 companion(root) 侧）
 * ============================================================================
 *
 * 为什么是独立可执行而不是 Zygisk companion：
 *   Zygisk companion（main.cpp 的 companion_handler / REGISTER_ZYGISK_COMPANION）
 *   只在本进程 preAppSpecialize 调 connectCompanion() 时被拉起一次，跑完就结束——
 *   它是"请求/应答"式的，没有常驻线程、也没有随时可用的 IPC 通道
 *   （main.cpp:1670、zygisk.hpp 的 companion 协议）。所以音量键监听必须自己常驻。
 *
 * 为什么需要 root：
 *   /dev/input/event* 只有 uid 0 / 组 input 可读（现代 Android 上应用进程读不到），
 *   而音量键是在**注入进程之外**按的，注入进程里没有 hook 就拿不到按键。
 *
 * 链路（零 hook，全部走"文件 + 轮询"这条已存在的通道）：
 *
 *   音量键 → 本 daemon 手势状态机 → 写 cache/cx-trigger（原子 rename）
 *     → 注入进程 triggerPoller（500ms 轮询，main.cpp:1535）消费
 *     → 派发到主线程 → 走既有 #AI2 / #AI / #NEXTJS / #HUD 触发协议
 *
 * 部署：agent/build.sh 编成 out/arm64-v8a/cxvolkeyd，push 到
 *       /data/adb/modules/cxagent/bin/cxvolkeyd；由模块 service.sh（KernelSU
 *       late_start，root）在开机时拉起，也可手动 su -c 启动。
 *
 * 手势（默认值；全部可在 /data/adb/modules/cxagent/cxvolkey.conf 里改）：
 *   VolUp  双击（两次短按，松开→再按下 ≤ debounce_ms）        → #AI2R（刷新页面再作答）
 *   VolUp  长按（按住 ≥ long_ms）                              → #AI（全自动流水）
 *   VolDown 双击                                               → #NEXTJS（下一题）
 *   VolUp + VolDown 组合（两键按下的间隔 ≤ combo_window_ms）    → #HUD toggle（悬浮窗开关）
 *   ⚠️ #AI2R 需要 main.cpp 有对应触发分支（#AI2R = 先刷新页面再跑 #AI2 全链路）；
 *      若装的是老 so 没有那个分支，可在 conf 里显式写 double_cmd=#AI2 覆盖。
 *      改 conf 后**必须重启 daemon 或 `kill -HUP $(cat cxvolkey.pid)`** 才生效。
 *
 * 防误触（每条都是踩坑换来的，别随手删）：
 *   1) 单击**不触发**（音量键单击本来就是调音量，占用了会让人以为按键坏了）；
 *   2) 双击判定窗口 debounce_ms：只有"松开后这个窗口内又按下"才算双击；
 *   3) 每次真正写触发后 cooldown_ms 内忽略一切手势（连按不会把命令灌爆）；
 *   4) 目标进程检查：pidof 拿不到 com.chaoxing.mobile → 不写（否则触发文件会留到
 *      下次启动才执行 = "一打开就自己答题"的误触）；
 *   5) 前台检查：读目标进程 /proc/<pid>/oom_score_adj，> max_oom_adj 视为后台
 *      （在别的 App 里调音量不该触发超星答题）；读不到时放行并 WARN 一次；
 *   6) 触发文件 tmp + rename 原子写：poller 不会读到半截命令；
 *   7) 注入进程 poller 侧还有"触发文件超过 10s 视为过期、丢弃"的保护（main.cpp）。
 *
 * 写权限（真机上唯一可能卡住的一步）：
 *   root 在 app 私有 cache 里创建的文件，DAC 上 app 读得到（0644），但 SELinux 标签
 *   默认可能是 root 自己的类型 ⇒ app 读被拒。这里 best-effort 复制**父目录**的
 *   security.selinux 标签（等价于 su 改 prefs 配方里的 restorecon），并用
 *   /proc/<pid> 的 uid 反查不到时退回父目录 stat 的 uid:gid 做 chown。
 *   两步都失败只 WARN，不阻断——真机上用 `ls -lZ` 自查（见 agent/README.md 排查节）。
 *
 * 日志：logcat（tag=cx-volkey）+ /data/adb/modules/cxagent/cxvolkey.log
 *       （>256KB 时轮转到 cxvolkey.log.1，方便 adb pull 排查）。
 *
 * 编译：NDK clang（**C 模式**，不是 clang++），只链 liblog：
 *   aarch64-linux-android24-clang -std=c11 -O2 -fvisibility=hidden src/cxvolkey.c \
 *       -o out/arm64-v8a/cxvolkeyd -llog
 *
 * 本文件刻意"C + 纯 libc"：root daemon 里不放业务、不引第三方库，
 * 业务全在 agent-core dex 里（见 docs/交接-zygisk-agent.md §9）。
 */

#include <dirent.h>
#include <errno.h>
#include <fcntl.h>
#include <poll.h>
#include <signal.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <strings.h>
#include <time.h>
#include <unistd.h>
#include <sys/file.h>
#include <sys/ioctl.h>
#include <sys/stat.h>
#include <sys/types.h>
#include <sys/xattr.h>
#include <linux/input.h>
#include <linux/input-event-codes.h>
#include <android/log.h>

#define CX_TAG "cx-volkey"
#define CX_LOGI(...) __android_log_print(ANDROID_LOG_INFO, CX_TAG, __VA_ARGS__)
#define CX_LOGW(...) __android_log_print(ANDROID_LOG_WARN, CX_TAG, __VA_ARGS__)
#define CX_LOGE(...) __android_log_print(ANDROID_LOG_ERROR, CX_TAG, __VA_ARGS__)

/* ── 常量（路径/上限） ─────────────────────────────────────────────── */

#define CX_MAX_DEVS 8
#define CX_PATH_LEN 256
#define CX_CMD_LEN 160
#define CX_PKG_LEN 128
#define CX_LOG_MAX_BYTES (256 * 1024)

#define CX_DEFAULT_CFG "/data/adb/modules/cxagent/cxvolkey.conf"
#define CX_DEFAULT_LOG "/data/adb/modules/cxagent/cxvolkey.log"
#define CX_DEFAULT_PID "/data/adb/modules/cxagent/cxvolkey.pid"
#define CX_DEFAULT_TRIGGER "/data/data/com.chaoxing.mobile/cache/cx-trigger"
#define CX_DEFAULT_TARGET "com.chaoxing.mobile"

/* 长按/双击的时钟：CLOCK_MONOTONIC（不受系统改时间影响） */
static long long cx_now_ms(void) {
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (long long)ts.tv_sec * 1000LL + ts.tv_nsec / 1000000LL;
}

/* ── 日志（logcat + 模块目录文件，带轮转） ─────────────────────────── */

static int g_logFd = -1;
static char g_logPath[CX_PATH_LEN];
static unsigned g_logLines = 0;

static void cx_log_open(const char *path) {
    snprintf(g_logPath, sizeof(g_logPath), "%s", path);
    struct stat st;
    if (stat(path, &st) == 0 && st.st_size > CX_LOG_MAX_BYTES) {
        char rot[CX_PATH_LEN + 4];
        snprintf(rot, sizeof(rot), "%s.1", path);
        unlink(rot);
        rename(path, rot);
    }
    g_logFd = open(path, O_WRONLY | O_CREAT | O_APPEND | O_CLOEXEC, 0644);
}

static void cx_log_rotate_if_needed(void) {
    if (g_logFd < 0) return;
    if ((g_logLines % 512) != 0) return;
    struct stat st;
    if (fstat(g_logFd, &st) != 0 || st.st_size <= CX_LOG_MAX_BYTES) return;
    close(g_logFd);
    cx_log_open(g_logPath);
}

/* 一行日志：logcat INFO/WARN + 文件（带墙钟时间戳，排查跨重启问题用） */
static void cx_log(int level, const char *fmt, ...) {
    char msg[1024];
    va_list ap;
    va_start(ap, fmt);
    vsnprintf(msg, sizeof(msg), fmt, ap);
    va_end(ap);

    if (level == ANDROID_LOG_WARN) CX_LOGW("%s", msg);
    else if (level == ANDROID_LOG_ERROR) CX_LOGE("%s", msg);
    else CX_LOGI("%s", msg);

    if (g_logFd < 0) return;
    struct timespec ts;
    clock_gettime(CLOCK_REALTIME, &ts);
    struct tm tm;
    localtime_r(&ts.tv_sec, &tm);
    char line[1200];
    int n = snprintf(line, sizeof(line), "%04d-%02d-%02d %02d:%02d:%02d.%03ld %s %s\n",
                     tm.tm_year + 1900, tm.tm_mon + 1, tm.tm_mday,
                     tm.tm_hour, tm.tm_min, tm.tm_sec, ts.tv_nsec / 1000000,
                     level == ANDROID_LOG_WARN ? "W" : (level == ANDROID_LOG_ERROR ? "E" : "I"),
                     msg);
    if (n > 0) write(g_logFd, line, (size_t)n);
    g_logLines++;
    cx_log_rotate_if_needed();
}

#define CX_LOGINFO(...) cx_log(ANDROID_LOG_INFO, __VA_ARGS__)
#define CX_LOGWARN(...) cx_log(ANDROID_LOG_WARN, __VA_ARGS__)

/* ── 配置 ──────────────────────────────────────────────────────────── */

typedef struct {
    int enabled;             /* 0 = daemon 起来也直接退出 */
    int debounce_ms;         /* 双击窗口 / 短按判据 */
    int long_ms;             /* 长按阈值 */
    int cooldown_ms;         /* 触发后静默 */
    int combo_window_ms;     /* 组合键：两键按下的最大间隔 */
    int require_foreground;  /* 1 = 目标进程在后台时跳过（防误触） */
    int max_oom_adj;         /* oom_score_adj 上限（> 视为后台） */
    char double_cmd[CX_CMD_LEN];       /* VolUp 双击 */
    char long_cmd[CX_CMD_LEN];         /* VolUp 长按 */
    char down_double_cmd[CX_CMD_LEN];  /* VolDown 双击 */
    char combo_cmd[CX_CMD_LEN];        /* VolUp+VolDown */
    char target[CX_PKG_LEN];           /* 目标包名（pidof 用） */
    char trigger[CX_PATH_LEN];         /* 触发文件绝对路径 */
    int double_cmd_from_file;          /* 1 = double_cmd 显式写在 conf 里（兼容旧配置提示用） */
} CxConfig;

static void cx_cfg_defaults(CxConfig *c) {
    memset(c, 0, sizeof(*c));
    c->enabled = 1;
    c->debounce_ms = 400;
    c->long_ms = 800;
    c->cooldown_ms = 600;
    c->combo_window_ms = 250;
    c->require_foreground = 1;
    c->max_oom_adj = 200;
    // 默认 #AI2R = 先刷新页面再作答（页面状态残留时更稳）；老 so 没有 #AI2R 分支时可 conf 覆盖成 #AI2。
    snprintf(c->double_cmd, sizeof(c->double_cmd), "#AI2R");
    snprintf(c->long_cmd, sizeof(c->long_cmd), "#AI");
    snprintf(c->down_double_cmd, sizeof(c->down_double_cmd), "#NEXTJS");
    snprintf(c->combo_cmd, sizeof(c->combo_cmd), "#HUD toggle");
    snprintf(c->target, sizeof(c->target), "%s", CX_DEFAULT_TARGET);
    snprintf(c->trigger, sizeof(c->trigger), "%s", CX_DEFAULT_TRIGGER);
}

static char *cx_trim(char *s) {
    while (*s == ' ' || *s == '\t' || *s == '\r' || *s == '\n') s++;
    char *e = s + strlen(s);
    while (e > s && (e[-1] == ' ' || e[-1] == '\t' || e[-1] == '\r' || e[-1] == '\n')) e--;
    *e = 0;
    return s;
}

/* 包名只允许 [A-Za-z0-9._:]：拼进 popen 的 shell 命令，必须挡注入 */
static int cx_pkg_is_safe(const char *pkg) {
    if (!pkg || !pkg[0]) return 0;
    for (const char *p = pkg; *p; p++) {
        char ch = *p;
        if ((ch >= 'a' && ch <= 'z') || (ch >= 'A' && ch <= 'Z') ||
            (ch >= '0' && ch <= '9') || ch == '.' || ch == '_' || ch == ':') continue;
        return 0;
    }
    return 1;
}

static int cx_atoi_or(const char *v, int def, int lo, int hi, const char *key) {
    char *end = NULL;
    long n = strtol(v, &end, 10);
    if (end == v || (end && *end != 0) || n < lo || n > hi) {
        CX_LOGWARN("配置 %s=%s 不是合法整数（区间 %d..%d），用默认 %d", key, v, lo, hi, def);
        return def;
    }
    return (int)n;
}

/* 读 cxvolkey.conf；文件不存在 = 全默认（开机时通常没有，属正常） */
static void cx_cfg_load(CxConfig *c, const char *path, int quietMissing) {
    FILE *f = fopen(path, "re");
    if (!f) {
        if (!quietMissing) CX_LOGINFO("没有配置文件 %s，用内置默认值", path);
        return;
    }
    char line[1024];
    int ln = 0;
    while (fgets(line, sizeof(line), f)) {
        ln++;
        char *s = cx_trim(line);
        if (!s[0] || s[0] == '#') continue;
        char *eq = strchr(s, '=');
        if (!eq) {
            CX_LOGWARN("配置第 %d 行没有 '='，忽略：%s", ln, s);
            continue;
        }
        *eq = 0;
        char *key = cx_trim(s);
        char *val = cx_trim(eq + 1);
        if (strcasecmp(key, "enabled") == 0) {
            c->enabled = cx_atoi_or(val, c->enabled, 0, 1, key);
        } else if (strcasecmp(key, "debounce_ms") == 0) {
            c->debounce_ms = cx_atoi_or(val, c->debounce_ms, 50, 3000, key);
        } else if (strcasecmp(key, "long_ms") == 0) {
            c->long_ms = cx_atoi_or(val, c->long_ms, 200, 5000, key);
        } else if (strcasecmp(key, "cooldown_ms") == 0) {
            c->cooldown_ms = cx_atoi_or(val, c->cooldown_ms, 0, 10000, key);
        } else if (strcasecmp(key, "combo_window_ms") == 0) {
            c->combo_window_ms = cx_atoi_or(val, c->combo_window_ms, 30, 2000, key);
        } else if (strcasecmp(key, "require_foreground") == 0) {
            c->require_foreground = cx_atoi_or(val, c->require_foreground, 0, 1, key);
        } else if (strcasecmp(key, "max_oom_adj") == 0) {
            c->max_oom_adj = cx_atoi_or(val, c->max_oom_adj, -1000, 1000, key);
        } else if (strcasecmp(key, "double_cmd") == 0) {
            snprintf(c->double_cmd, sizeof(c->double_cmd), "%s", val);
            c->double_cmd_from_file = 1;
        } else if (strcasecmp(key, "long_cmd") == 0) {
            snprintf(c->long_cmd, sizeof(c->long_cmd), "%s", val);
        } else if (strcasecmp(key, "down_double_cmd") == 0) {
            snprintf(c->down_double_cmd, sizeof(c->down_double_cmd), "%s", val);
        } else if (strcasecmp(key, "combo_cmd") == 0) {
            snprintf(c->combo_cmd, sizeof(c->combo_cmd), "%s", val);
        } else if (strcasecmp(key, "target") == 0) {
            if (cx_pkg_is_safe(val)) snprintf(c->target, sizeof(c->target), "%s", val);
            else CX_LOGWARN("配置 target=%s 含非法字符（只许 [A-Za-z0-9._:]），忽略", val);
        } else if (strcasecmp(key, "trigger") == 0) {
            if (val[0] == '/') snprintf(c->trigger, sizeof(c->trigger), "%s", val);
            else CX_LOGWARN("配置 trigger=%s 不是绝对路径，忽略", val);
        } else {
            CX_LOGWARN("配置第 %d 行是未知键「%s」（拼错？），忽略", ln, key);
        }
    }
    fclose(f);
    CX_LOGINFO("配置已加载：%s（%d 行）", path, ln);
    // 兼容旧配置：double_cmd 的默认值从 #AI2 改成了 #AI2R（刷新页面再作答）。
    // 旧 conf 里**显式**写的值仍然生效（配置优先），但很多设备是照旧 README 抄的
    // double_cmd=#AI2 —— 那看起来就像"改了默认却没生效"，所以专门提示一句。
    // 缺失的键自动用新默认（cx_cfg_defaults 先跑，这里只覆盖出现过的键）。
    if (c->double_cmd_from_file && strcmp(c->double_cmd, "#AI2") == 0) {
        CX_LOGINFO("兼容提示：旧配置显式写了 double_cmd=#AI2（新默认 #AI2R=刷新页面再作答）；"
                   "想用新默认请删掉/改掉该行。改配置后需重启 daemon 或 kill -HUP 才生效");
    }
}

static void cx_cfg_log(const CxConfig *c) {
    CX_LOGINFO("生效参数：enabled=%d debounce=%dms long=%dms cooldown=%dms combo=%dms "
               "require_fg=%d max_oom_adj=%d",
               c->enabled, c->debounce_ms, c->long_ms, c->cooldown_ms,
               c->combo_window_ms, c->require_foreground, c->max_oom_adj);
    CX_LOGINFO("手势命令：VolUp双击=%s / VolUp长按=%s / VolDown双击=%s / 组合=%s%s",
               c->double_cmd, c->long_cmd, c->down_double_cmd, c->combo_cmd,
               c->double_cmd_from_file ? "（double_cmd 来自配置文件）" : "（double_cmd 用内置默认）");
    CX_LOGINFO("目标=%s 触发文件=%s", c->target, c->trigger);
    CX_LOGINFO("改 cxvolkey.conf 后需重启 daemon 或 kill -HUP $(cat cxvolkey.pid) 才生效");
}

/* ── 触发投递（目标检查 + 原子写 + SELinux 标签） ───────────────────── */

static int g_dryRun = 0;          /* 1 = 只 log 不写（--dry-run / --selftest） */
static long long g_lastFireAt = 0;
static int g_warnedPidof = 0;
static int g_warnedAdj = 0;
static int g_warnedRelabel = 0;

/* 路径的父目录（原地写进 buf） */
static void cx_path_dir(const char *path, char *buf, size_t bufSz) {
    snprintf(buf, bufSz, "%s", path);
    char *slash = strrchr(buf, '/');
    if (slash && slash != buf) *slash = 0;
    else snprintf(buf, bufSz, "/");
}

/* 读一个整数文件（/proc/<pid>/oom_score_adj）；失败返回 -9999 */
static int cx_read_int_file(const char *path) {
    int fd = open(path, O_RDONLY | O_CLOEXEC);
    if (fd < 0) return -9999;
    char buf[32];
    ssize_t n = read(fd, buf, sizeof(buf) - 1);
    close(fd);
    if (n <= 0) return -9999;
    buf[n] = 0;
    char *end = NULL;
    long v = strtol(buf, &end, 10);
    if (end == buf) return -9999;
    return (int)v;
}

/* pidof <target>：1=有（写 pid），0=没有，-1=pidof 不可用 */
static int cx_target_pid(const char *target, pid_t *out) {
    char cmd[CX_PKG_LEN + 32];
    snprintf(cmd, sizeof(cmd), "pidof %s 2>/dev/null", target);
    FILE *p = popen(cmd, "r");
    if (!p) return -1;
    char buf[64];
    size_t n = fread(buf, 1, sizeof(buf) - 1, p);
    pclose(p);
    if (n == 0) return 0;
    buf[n] = 0;
    long pid = strtol(buf, NULL, 10);
    if (pid <= 0) return 0;
    if (out) *out = (pid_t)pid;
    return 1;
}

/* 目标进程是否值得触发：活着 + （可选）在前台。
 * 返回 1 = 放行，0 = 跳过（带日志）。 */
static int cx_target_ok(const CxConfig *c) {
    if (g_dryRun) return 1;   /* dry-run/自检不碰设备状态 */
    pid_t pid = 0;
    int r = cx_target_pid(c->target, &pid);
    if (r < 0) {
        if (!g_warnedPidof) {
            g_warnedPidof = 1;
            CX_LOGWARN("pidof 不可用（%s），无法做目标进程检查；仍然写触发（请核对设备）", c->target);
        }
        return 1;
    }
    if (r == 0) {
        CX_LOGINFO("目标进程 %s 未运行 ⇒ 跳过本次触发（避免陈旧触发下次启动才执行）", c->target);
        return 0;
    }
    if (!c->require_foreground) return 1;
    char path[64];
    snprintf(path, sizeof(path), "/proc/%d/oom_score_adj", (int)pid);
    int adj = cx_read_int_file(path);
    if (adj == -9999) {
        if (!g_warnedAdj) {
            g_warnedAdj = 1;
            CX_LOGWARN("读不到 %s，无法判断前后台 ⇒ 放行（只 WARN 一次）", path);
        }
        return 1;
    }
    if (adj > c->max_oom_adj) {
        CX_LOGINFO("目标在后台（pid=%d oom_score_adj=%d > %d）⇒ 跳过本次触发（防误触）",
                   (int)pid, adj, c->max_oom_adj);
        return 0;
    }
    return 1;
}

/* 把父目录的 SELinux 标签复制给新文件 = restorecon 的等价物（best-effort）。
 * 为什么需要：root 在 app 私有目录创建的文件，标签默认不是 app 可读的类型，
 * app 侧 open() 会被 SELinux 拒（DAC 0644 挡不住 SELinux）。 */
static void cx_copy_selinux_label(const char *dir, const char *file) {
    char label[256];
    ssize_t n = getxattr(dir, "security.selinux", label, sizeof(label) - 1);
    if (n <= 0) {
        if (!g_warnedRelabel) {
            g_warnedRelabel = 1;
            CX_LOGWARN("读父目录 SELinux 标签失败（%s, errno=%d）：新文件可能被 app 侧 SELinux 拒",
                       dir, errno);
        }
        return;
    }
    label[n] = 0;
    if (setxattr(file, "security.selinux", label, (size_t)n, 0) != 0) {
        if (!g_warnedRelabel) {
            g_warnedRelabel = 1;
            CX_LOGWARN("复制 SELinux 标签失败（%s ← %s, errno=%d）", file, label, errno);
        }
    }
}

/* 原子写触发：tmp → chown/chmod/relabel → rename
 * 返回 1 = 成功，0 = 失败（已 log；只 WARN 不崩）。 */
static int cx_write_trigger(const CxConfig *c, const char *cmd) {
    char dir[CX_PATH_LEN];
    cx_path_dir(c->trigger, dir, sizeof(dir));

    char tmp[CX_PATH_LEN + 8];
    snprintf(tmp, sizeof(tmp), "%s.tmp", c->trigger);
    int fd = open(tmp, O_WRONLY | O_CREAT | O_TRUNC | O_CLOEXEC, 0644);
    if (fd < 0) {
        CX_LOGWARN("写触发失败：open(%s) errno=%d（SELinux/目录权限？见 README 排查节）", tmp, errno);
        return 0;
    }
    size_t len = strlen(cmd);
    ssize_t w = write(fd, cmd, len);
    close(fd);
    if (w != (ssize_t)len) {
        CX_LOGWARN("写触发失败：write(%s) 只写 %ld/%zu 字节", tmp, (long)w, len);
        unlink(tmp);
        return 0;
    }
    chmod(tmp, 0644);

    /* chown 到 cache 目录的属主（app uid），DAC 上 app 才读得顺手 */
    struct stat st;
    if (stat(dir, &st) == 0) {
        if (chown(tmp, st.st_uid, st.st_gid) != 0 && errno != EPERM) {
            CX_LOGWARN("chown(%s,%d:%d) 失败 errno=%d（继续，0644 下 app 仍可读）",
                       tmp, (int)st.st_uid, (int)st.st_gid, errno);
        }
    } else {
        CX_LOGWARN("stat(%s) 失败 errno=%d，跳过 chown", dir, errno);
    }
    cx_copy_selinux_label(dir, tmp);

    if (rename(tmp, c->trigger) != 0) {
        CX_LOGWARN("rename(%s → %s) 失败 errno=%d", tmp, c->trigger, errno);
        unlink(tmp);
        return 0;
    }
    CX_LOGINFO("触发已投递：cmd=%s（%zu 字节 → %s）", cmd, len, c->trigger);
    return 1;
}

/* 手势命中 → 冷却判定 → 目标检查 → 写触发。why 只进日志。 */
static void cx_fire(const CxConfig *c, const char *why, const char *cmd) {
    if (!cmd || !cmd[0]) return;
    long long now = cx_now_ms();
    if (g_lastFireAt > 0 && now - g_lastFireAt < c->cooldown_ms) {
        CX_LOGINFO("手势命中（%s）但还在冷却（%lldms < %dms），忽略",
                   why, now - g_lastFireAt, c->cooldown_ms);
        return;
    }
    if (g_dryRun) {
        CX_LOGINFO("[dry-run] 手势命中：%s → 将写触发 %s", why, cmd);
        g_lastFireAt = now;
        return;
    }
    if (!cx_target_ok(c)) return;
    if (cx_write_trigger(c, cmd)) g_lastFireAt = now;
}

/* ── 输入设备（/dev/input/event*） ─────────────────────────────────── */

typedef struct {
    int fd;
    char path[64];
    char name[96];
} CxDev;

static int cx_dev_has_volume_keys(int fd) {
    unsigned char bits[(KEY_MAX + 8) / 8];
    memset(bits, 0, sizeof(bits));
    if (ioctl(fd, EVIOCGBIT(EV_KEY, sizeof(bits)), bits) < 0) return 0;
#define CX_BIT_SET(n) ((bits[(n) / 8] >> ((n) % 8)) & 1)
    return CX_BIT_SET(KEY_VOLUMEUP) || CX_BIT_SET(KEY_VOLUMEDOWN);
#undef CX_BIT_SET
}

/* 扫描 /dev/input/event0..31，挑出带音量键的节点。返回打开的设备数。 */
static int cx_scan_devices(CxDev *devs, int max) {
    int n = 0;
    for (int i = 0; i < 32 && n < max; i++) {
        char path[64];
        snprintf(path, sizeof(path), "/dev/input/event%d", i);
        int fd = open(path, O_RDONLY | O_NONBLOCK | O_CLOEXEC);
        if (fd < 0) continue;
        if (!cx_dev_has_volume_keys(fd)) {
            close(fd);
            continue;
        }
        CxDev *d = &devs[n];
        memset(d, 0, sizeof(*d));
        d->fd = fd;
        snprintf(d->path, sizeof(d->path), "%s", path);
        char name[96] = {0};
        if (ioctl(fd, EVIOCGNAME(sizeof(name) - 1), name) >= 0) {
            snprintf(d->name, sizeof(d->name), "%s", name);
        }
        CX_LOGINFO("监听输入设备：%s（%s）", d->path, d->name[0] ? d->name : "?");
        n++;
    }
    return n;
}

static void cx_close_devices(CxDev *devs, int n) {
    for (int i = 0; i < n; i++) {
        if (devs[i].fd >= 0) close(devs[i].fd);
        devs[i].fd = -1;
    }
}

/* ── 手势状态机 ───────────────────────────────────────────────────── */

typedef struct {
    int up_down;
    long long up_down_at;
    int up_long_fired;
    long long up_last_release;
    int dn_down;
    long long dn_down_at;
    long long dn_last_release;
    int up_double_pending;
    int dn_double_pending;
    int combo_pending;
    int combo_fired;            /* 组合已触发，等两键都松开再恢复 */
} CxGesture;

static void cx_gesture_reset(CxGesture *g) {
    memset(g, 0, sizeof(*g));
}

static void cx_on_up_press(const CxConfig *c, CxGesture *g, long long now) {
    g->up_down = 1;
    g->up_down_at = now;
    g->up_long_fired = 0;
    g->up_double_pending = 0;
    if (g->combo_fired) return;                 /* 组合还没松完：忽略 */
    if (g->dn_down && now - g->dn_down_at <= c->combo_window_ms) {
        g->combo_pending = 1;
        g->dn_double_pending = 0;
        CX_LOGINFO("组合键候选：VolDown 已按住 %lldms（≤%dms）",
                   now - g->dn_down_at, c->combo_window_ms);
    } else if (g->up_last_release > 0 && now - g->up_last_release <= c->debounce_ms) {
        g->up_double_pending = 1;
        CX_LOGINFO("VolUp 双击候选（距上次松开 %lldms ≤ %dms）",
                   now - g->up_last_release, c->debounce_ms);
    }
}

static void cx_on_up_release(const CxConfig *c, CxGesture *g, long long now) {
    long long dur = now - g->up_down_at;
    g->up_down = 0;
    if (g->combo_fired) {
        if (!g->dn_down) g->combo_fired = 0;
        g->up_last_release = 0;
        return;
    }
    if (g->up_long_fired) {
        CX_LOGINFO("VolUp 长按结束（按住 %lldms；触发已在按住时发生）", dur);
        g->up_long_fired = 0;
        g->combo_pending = 0;
        g->up_last_release = 0;
        return;
    }
    if (g->combo_pending && !g->combo_fired) {
        g->combo_fired = 1;
        g->combo_pending = 0;
        g->up_double_pending = 0;
        cx_fire(c, "组合键 VolUp+VolDown", c->combo_cmd);
        g->up_last_release = 0;
        return;
    }
    if (g->up_double_pending) {
        g->up_double_pending = 0;
        g->up_last_release = 0;
        cx_fire(c, "VolUp 双击", c->double_cmd);
        return;
    }
    if (dur <= c->debounce_ms) {
        g->up_last_release = now;               /* 短按：留作双击的第一击 */
        CX_LOGINFO("VolUp 短按（%lldms）：不触发，留作双击第一击", dur);
    } else {
        g->up_last_release = 0;
        CX_LOGINFO("VolUp 单击（%lldms）：不触发", dur);
    }
}

static void cx_on_dn_press(const CxConfig *c, CxGesture *g, long long now) {
    g->dn_down = 1;
    g->dn_down_at = now;
    g->dn_double_pending = 0;
    if (g->combo_fired) return;
    if (g->up_down && now - g->up_down_at <= c->combo_window_ms) {
        g->combo_pending = 1;
        g->up_double_pending = 0;
        CX_LOGINFO("组合键候选：VolUp 已按住 %lldms（≤%dms）",
                   now - g->up_down_at, c->combo_window_ms);
    } else if (g->dn_last_release > 0 && now - g->dn_last_release <= c->debounce_ms) {
        g->dn_double_pending = 1;
        CX_LOGINFO("VolDown 双击候选（距上次松开 %lldms ≤ %dms）",
                   now - g->dn_last_release, c->debounce_ms);
    }
}

static void cx_on_dn_release(const CxConfig *c, CxGesture *g, long long now) {
    long long dur = now - g->dn_down_at;
    g->dn_down = 0;
    if (g->combo_fired) {
        if (!g->up_down) g->combo_fired = 0;
        g->dn_last_release = 0;
        return;
    }
    if (g->combo_pending) {
        g->combo_fired = 1;
        g->combo_pending = 0;
        g->dn_double_pending = 0;
        cx_fire(c, "组合键 VolUp+VolDown", c->combo_cmd);
        g->dn_last_release = 0;
        return;
    }
    if (g->dn_double_pending) {
        g->dn_double_pending = 0;
        g->dn_last_release = 0;
        cx_fire(c, "VolDown 双击", c->down_double_cmd);
        return;
    }
    if (dur <= c->debounce_ms) {
        g->dn_last_release = now;
        CX_LOGINFO("VolDown 短按（%lldms）：不触发，留作双击第一击", dur);
    } else {
        g->dn_last_release = 0;
        CX_LOGINFO("VolDown 单击（%lldms）：不触发", dur);
    }
}

/* 长按判定：靠 poll 超时周期性调用（不依赖按键后续事件，一直按住也会按时触发） */
static void cx_gesture_tick(const CxConfig *c, CxGesture *g, long long now) {
    if (g->up_down && !g->up_long_fired && now - g->up_down_at >= c->long_ms) {
        g->up_long_fired = 1;
        g->combo_pending = 0;       /* 长按优先于组合：两键长按只算长按 */
        g->up_double_pending = 0;
        cx_fire(c, "VolUp 长按", c->long_cmd);
    }
}

static void cx_handle_input(const struct input_event *ev, const CxConfig *c,
                            CxGesture *g, long long now) {
    if (ev->type != EV_KEY) return;
    if (ev->code != KEY_VOLUMEUP && ev->code != KEY_VOLUMEDOWN) return;
    if (ev->value == 1) {
        if (ev->code == KEY_VOLUMEUP) cx_on_up_press(c, g, now);
        else cx_on_dn_press(c, g, now);
    } else if (ev->value == 0) {
        if (ev->code == KEY_VOLUMEUP) cx_on_up_release(c, g, now);
        else cx_on_dn_release(c, g, now);
    }
    /* value == 2（自动重复）对音量键没有语义，忽略 */
}

/* ── 单实例锁 / pid 文件 ─────────────────────────────────────────── */

#define CX_PIDFILE_BUSY (-2)   /* 已有实例（flock 失败） */
#define CX_PIDFILE_FAIL (-3)   /* 连文件都开不了（继续跑，双保险靠 service.sh） */

/* 返回 >=0 的 fd（锁由本进程持有到退出）；CX_PIDFILE_BUSY = 已有实例；其它负 = 拿不到锁 */
static int cx_setup_pidfile(const char *path) {
    int fd = open(path, O_RDWR | O_CREAT | O_CLOEXEC, 0644);
    if (fd < 0) {
        CX_LOGWARN("open(%s) 失败 errno=%d（无 pid 锁，继续）", path, errno);
        return CX_PIDFILE_FAIL;
    }
    if (flock(fd, LOCK_EX | LOCK_NB) != 0) {
        close(fd);
        return CX_PIDFILE_BUSY;
    }
    if (ftruncate(fd, 0) == 0) {
        char buf[32];
        int n = snprintf(buf, sizeof(buf), "%d\n", (int)getpid());
        if (n > 0) write(fd, buf, (size_t)n);
    }
    return fd;
}

/* ── 自检：不碰设备/文件，只跑手势状态机（真机验证用） ─────────────── */

static void cx_selftest(const CxConfig *cfg) {
    CxConfig c = *cfg;
    /* 自检固定用默认窗口，避免现场配置把断言搞成"看运气" */
    c.debounce_ms = 400;
    c.long_ms = 800;
    c.cooldown_ms = 600;
    c.combo_window_ms = 250;
    g_dryRun = 1;
    g_lastFireAt = 0;
    CxGesture g;
    long long t = 100000;

    CX_LOGINFO("SELFTEST ① VolUp 双击（期望 dry-run 触发 %s）", c.double_cmd);
    cx_gesture_reset(&g);
    /* 第一击：短按 80ms；松开后 200ms 内再次按下（双击窗口 400ms 内） */
    cx_handle_input(&(struct input_event){.type = EV_KEY, .code = KEY_VOLUMEUP, .value = 1}, &c, &g, t);
    cx_handle_input(&(struct input_event){.type = EV_KEY, .code = KEY_VOLUMEUP, .value = 0}, &c, &g, t + 80);
    cx_handle_input(&(struct input_event){.type = EV_KEY, .code = KEY_VOLUMEUP, .value = 1}, &c, &g, t + 280);
    cx_handle_input(&(struct input_event){.type = EV_KEY, .code = KEY_VOLUMEUP, .value = 0}, &c, &g, t + 360);
    t += 2000; g_lastFireAt = 0;

    CX_LOGINFO("SELFTEST ② VolUp 长按（期望 dry-run 触发 %s）", c.long_cmd);
    cx_gesture_reset(&g);
    cx_handle_input(&(struct input_event){.type = EV_KEY, .code = KEY_VOLUMEUP, .value = 1}, &c, &g, t);
    cx_gesture_tick(&c, &g, t + 900);
    cx_handle_input(&(struct input_event){.type = EV_KEY, .code = KEY_VOLUMEUP, .value = 0}, &c, &g, t + 1000);
    t += 2000; g_lastFireAt = 0;

    CX_LOGINFO("SELFTEST ③ VolDown 双击（期望 dry-run 触发 %s）", c.down_double_cmd);
    cx_gesture_reset(&g);
    cx_handle_input(&(struct input_event){.type = EV_KEY, .code = KEY_VOLUMEDOWN, .value = 1}, &c, &g, t);
    cx_handle_input(&(struct input_event){.type = EV_KEY, .code = KEY_VOLUMEDOWN, .value = 0}, &c, &g, t + 80);
    cx_handle_input(&(struct input_event){.type = EV_KEY, .code = KEY_VOLUMEDOWN, .value = 1}, &c, &g, t + 280);
    cx_handle_input(&(struct input_event){.type = EV_KEY, .code = KEY_VOLUMEDOWN, .value = 0}, &c, &g, t + 360);
    t += 2000; g_lastFireAt = 0;

    CX_LOGINFO("SELFTEST ④ 组合键（期望 dry-run 触发 %s）", c.combo_cmd);
    cx_gesture_reset(&g);
    cx_handle_input(&(struct input_event){.type = EV_KEY, .code = KEY_VOLUMEUP, .value = 1}, &c, &g, t);
    cx_handle_input(&(struct input_event){.type = EV_KEY, .code = KEY_VOLUMEDOWN, .value = 1}, &c, &g, t + 60);
    cx_handle_input(&(struct input_event){.type = EV_KEY, .code = KEY_VOLUMEUP, .value = 0}, &c, &g, t + 120);
    cx_handle_input(&(struct input_event){.type = EV_KEY, .code = KEY_VOLUMEDOWN, .value = 0}, &c, &g, t + 140);
    t += 2000; g_lastFireAt = 0;

    CX_LOGINFO("SELFTEST ⑤ 单击不应触发（期望下面最多一条「不触发」日志、无 dry-run 触发）");
    cx_gesture_reset(&g);
    cx_handle_input(&(struct input_event){.type = EV_KEY, .code = KEY_VOLUMEUP, .value = 1}, &c, &g, t);
    cx_handle_input(&(struct input_event){.type = EV_KEY, .code = KEY_VOLUMEUP, .value = 0}, &c, &g, t + 90);

    CX_LOGINFO("SELFTEST 完成：期望 ①②③④ 各一条 [dry-run]、⑤ 只有短按日志");
}

/* ── 主循环 ───────────────────────────────────────────────────────── */

static volatile sig_atomic_t g_stop = 0;
static volatile sig_atomic_t g_reload = 0;

static void cx_on_signal(int sig) {
    if (sig == SIGHUP) g_reload = 1;
    else g_stop = 1;
}

static void cx_usage(const char *argv0) {
    printf("用法: %s [选项]\n"
           "  --config <path>   配置文件（默认 %s）\n"
           "  --dry-run         只打日志、不写触发文件\n"
           "  --list            列出输入设备（带音量键的）后退出，用来核对 /dev/input 编号\n"
           "  --selftest        跑手势状态机自检（不碰设备/文件），真机首验用\n"
           "  --dry-run-note    同 --dry-run，日志里会标记\n"
           "  --verbose         打开调试日志（本版日志已足够，保留参数占位）\n",
           argv0, CX_DEFAULT_CFG);
}

int main(int argc, char **argv) {
    CxConfig cfg;
    cx_cfg_defaults(&cfg);

    const char *cfgPath = CX_DEFAULT_CFG;
    int listOnly = 0, selfTest = 0;

    for (int i = 1; i < argc; i++) {
        if (strcmp(argv[i], "--config") == 0 && i + 1 < argc) {
            cfgPath = argv[++i];
        } else if (strcmp(argv[i], "--dry-run") == 0 || strcmp(argv[i], "--dry-run-note") == 0) {
            g_dryRun = 1;
        } else if (strcmp(argv[i], "--list") == 0) {
            listOnly = 1;
        } else if (strcmp(argv[i], "--selftest") == 0) {
            selfTest = 1;
        } else if (strcmp(argv[i], "--verbose") == 0) {
            /* 预留：当前日志已覆盖关键路径 */
        } else if (strcmp(argv[i], "-h") == 0 || strcmp(argv[i], "--help") == 0) {
            cx_usage(argv[0]);
            return 0;
        } else {
            fprintf(stderr, "未知参数：%s\n", argv[i]);
            cx_usage(argv[0]);
            return 2;
        }
    }

    /* 日志文件放在模块目录（root 可写；app 侧不需要读它） */
    cx_log_open(CX_DEFAULT_LOG);
    CX_LOGINFO("cxvolkeyd 启动：pid=%d 参数个数=%d%s", (int)getpid(), argc,
               g_dryRun ? "（dry-run）" : "");
    cx_cfg_load(&cfg, cfgPath, 0);
    cx_cfg_log(&cfg);

    if (listOnly) {
        CxDev devs[CX_MAX_DEVS];
        int n = cx_scan_devices(devs, CX_MAX_DEVS);
        if (n == 0) {
            CX_LOGWARN("没找到带音量键的 /dev/input/event*（root 才读得到；getevent -pl 核对）");
            return 1;
        }
        CX_LOGINFO("共 %d 个带音量键的输入设备（--list 结束）", n);
        cx_close_devices(devs, n);
        return 0;
    }

    if (selfTest) {
        cx_selftest(&cfg);
        return 0;
    }

    if (!cfg.enabled) {
        CX_LOGINFO("配置 enabled=0 ⇒ 不监听，直接退出");
        return 0;
    }

    int lockFd = cx_setup_pidfile(CX_DEFAULT_PID);
    if (lockFd == CX_PIDFILE_BUSY) {
        CX_LOGINFO("已有实例在运行（pid 见 %s），本实例退出", CX_DEFAULT_PID);
        return 0;
    }
    if (lockFd < 0) {
        CX_LOGWARN("单实例锁不可用（%s），继续运行（service.sh 也会查 pid）", CX_DEFAULT_PID);
    }

    signal(SIGPIPE, SIG_IGN);
    signal(SIGTERM, cx_on_signal);
    signal(SIGINT, cx_on_signal);
    signal(SIGHUP, cx_on_signal);

    CxGesture gest;
    cx_gesture_reset(&gest);
    CxDev devs[CX_MAX_DEVS];
    memset(devs, 0, sizeof(devs));
    for (int i = 0; i < CX_MAX_DEVS; i++) devs[i].fd = -1;
    int nDevs = 0;
    long long lastNoDevLog = 0;

    CX_LOGINFO("开始监听（轮询 100ms；Ctrl-C/SIGTERM 退出，SIGHUP 重读配置）");

    while (!g_stop) {
        if (g_reload) {
            g_reload = 0;
            CX_LOGINFO("收到 SIGHUP：重读配置 %s", cfgPath);
            cx_cfg_load(&cfg, cfgPath, 1);
            cx_cfg_log(&cfg);
        }

        long long now = cx_now_ms();
        if (nDevs == 0) {
            nDevs = cx_scan_devices(devs, CX_MAX_DEVS);
            if (nDevs == 0) {
                if (lastNoDevLog == 0 || now - lastNoDevLog > 10000) {
                    lastNoDevLog = now;
                    CX_LOGWARN("没有可监听的输入设备（root？/dev/input/event* 存在吗？）");
                }
                usleep(2000 * 1000);
                continue;
            }
        }

        struct pollfd pfds[CX_MAX_DEVS];
        for (int i = 0; i < nDevs; i++) {
            pfds[i].fd = devs[i].fd;
            pfds[i].events = POLLIN;
            pfds[i].revents = 0;
        }
        int pr = poll(pfds, (nfds_t)nDevs, 100);
        now = cx_now_ms();

        if (pr < 0) {
            if (errno == EINTR) continue;
            CX_LOGWARN("poll 失败 errno=%d，1s 后重扫设备", errno);
            cx_close_devices(devs, nDevs);
            nDevs = 0;
            sleep(1);
            continue;
        }

        if (pr > 0) {
            for (int i = 0; i < nDevs; i++) {
                if (!(pfds[i].revents & POLLIN)) {
                    if (pfds[i].revents & (POLLERR | POLLHUP | POLLNVAL)) {
                        CX_LOGWARN("设备 %s 失效（revents=0x%x），关闭并重扫",
                                   devs[i].path, pfds[i].revents);
                        close(devs[i].fd);
                        devs[i].fd = -1;
                    }
                    continue;
                }
                struct input_event evs[32];
                for (;;) {
                    ssize_t n = read(devs[i].fd, evs, sizeof(evs));
                    if (n > 0) {
                        size_t cnt = (size_t)n / sizeof(evs[0]);
                        for (size_t k = 0; k < cnt; k++) {
                            cx_handle_input(&evs[k], &cfg, &gest, now);
                        }
                        continue;
                    }
                    if (n < 0 && (errno == EAGAIN || errno == EWOULDBLOCK)) break;
                    CX_LOGWARN("读设备 %s 失败 n=%ld errno=%d，关闭并重扫",
                               devs[i].path, (long)n, errno);
                    close(devs[i].fd);
                    devs[i].fd = -1;
                    break;
                }
            }
            /* 压缩数组（去掉失效设备） */
            int w = 0;
            for (int i = 0; i < nDevs; i++) {
                if (devs[i].fd >= 0) {
                    if (w != i) devs[w] = devs[i];
                    w++;
                }
            }
            for (int i = w; i < nDevs; i++) devs[i].fd = -1;
            nDevs = w;
        }

        cx_gesture_tick(&cfg, &gest, now);
    }

    CX_LOGINFO("收到退出信号，关闭 %d 个输入设备", nDevs);
    cx_close_devices(devs, nDevs);
    if (lockFd >= 0) close(lockFd);
    if (g_logFd >= 0) close(g_logFd);
    return 0;
}
