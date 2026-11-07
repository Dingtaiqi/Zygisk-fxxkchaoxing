// time_gate.h — 一代 LSPosed native 的「强制更新窗口（时效闸）」移植 + Zygisk 版**用时校验**改造
//
// ═══════════════════════════════════════════════════════════════════════════
// 一代（app/src/main/cpp/，逐函数对照；数值/机制/行为照抄，未改语义）
//   native-build-config.h:16   const int64_t EXPIRY_TIMESTAMP = 1793504714L
//                              = 2026-11-01 03:45:14 UTC = 北京时间 11:45:14
//   native-time-gate.h:44-62   CX_TIME_OK=0 / NO_TIME=1 / EXPIRED=2
//                              cxTimeVerdict: net<=0→NO_TIME；net>=expiry→EXPIRED；否则 OK
//   native-lib.cpp:94-115      tm_to_unix() / month_to_num()（手写 UTC 换算，不依赖 timegm）
//   native-lib.cpp:117-234     http_date_request(host,4000)：TCP:80 + SO_RCVTIMEO/SO_SNDTIMEO=4s
//                              （connect/getaddrinfo **无超时** —— 一代遗留缺陷，照抄并注释）
//   native-lib.cpp:236-306     ntp_request(server,4000)：UDP:123 + 同一套 4s socket 超时
//   native-lib.cpp:338-405     fetch_time_once()：12 源（NTP×9 + HTTP-Date×3）并发竞速、
//                              单源 4s、join 全部；全失败 -1
//   native-lib.cpp:407-424     get_concurrent_time()：base + 单调时钟增量
//   native-lib.cpp:446-495     cxNetTimeCached() / cxTimeGateCheck()：只读缓存判，
//                              fail-closed + 每原因码一次 ERROR
//
// ═══════════════════════════════════════════════════════════════════════════
// Zygisk 版差异（用户 2026-10-29 明确要求，别改回去）
//   ❌ 不要"开机就校验/后台一直校验"：**不做启动预热、不做定时心跳预热**，空闲时不发任何对时包。
//   ✅ 改成"**用时校验 + 按需同步对时**"：只在 #AI/#AI2/#AI2R/#CORETEST/#ANSWERJS/#NEXTJS
//      这些"会做题/会作答"的入口触发时才跑 cx_tg_gate_check()：
//        1) 缓存可信且**新鲜**（距上次对时 < CX_TG_FRESH_MS=300s，Lead 指定值）→ 直接判；
//        2) 否则**当场同步**跑一次 fetch_time_once()（阻塞 ≤ CX_TG_SYNC_WAIT_MS=4500ms，
//           日志 `时间闸：做题前即时对时…`），成功则更新缓存再判；
//        3) 同步对时有 **CX_TG_SYNC_THROTTLE_MS=10s 节流**（Lead 指定值），防连点把界面卡住；
//           节流期内用现有缓存判；
//        4) 完全没有可信时间（冷缓存 + 同步失败）⇒ **fail-closed** 拒绝（本机时间绝不兜底）；
//           有旧缓存但刚过期且同步失败 ⇒ 用旧缓存判（缓存 = 网络时间+单调时钟增量，可信；
//           一代对时成功后也是永久用缓存，本实现不会比一代更严）。日志会 WARN 说明。
//   ✅ WebUI 状态文件：每次校验/对时后**原子写**
//      `/data/data/com.chaoxing.mobile/cache/cx-timegate.txt`（单行 key=value，纯 ASCII）：
//      `fetched=<0|1> netTime=<unix秒> verdict=<OK|NO_TRUSTED_TIME|EXPIRED> expiry=<unix秒>
//       remaining=<秒> checked_at=<设备墙钟 unix 秒>`
//      属主 chown 到 cache 目录的 uid:gid（失败只 WARN）—— WebUI 打开时读文件即可，不用另开进程。
//   ✅ 诊断：#TIMEGATE = 走一次"用时校验"并打印状态；#TIMEGATE refresh = 强制同步对时；
//      `#TIMEGATE refresh verbose` = 逐源打印结果/errno（定位"秒失败"用）。
//
// ═══════════════════════════════════════════════════════════════════════════
// 三条判据（**一条都不许放宽**，一代注释原话）
//   1) netTime <= 0      ⇒ 拦（fail-closed；不用本机时间兜底）
//   2) netTime >= EXPIRY ⇒ 拦（正常到期）
//   3) 否则放行
#ifndef CX_TIME_GATE_H
#define CX_TIME_GATE_H

#include <stdint.h>
#include <stddef.h>
#include <stdio.h>
#include <string.h>

// ── 常量（来源标注；⚠️ 300s/10s/4.5s 是 Lead 在"用时校验"需求里指定的值，不是一代值） ──
#define CX_TG_PER_SOURCE_TIMEOUT_MS 4000    // native-lib.cpp:366 kPerSourceTimeoutMs（一代同值）
#define CX_TG_FRESH_MS              300000  // 缓存新鲜阈值 300s（Lead 指定：超过就当场同步对时）
#define CX_TG_SYNC_THROTTLE_MS      10000   // 同步对时节流 10s（Lead 指定：防连点卡界面）
#define CX_TG_SYNC_WAIT_MS          4500    // 同步对时最多阻塞 4.5s（Lead 指定；4s 单源上限 + 0.5s 余量）
#ifndef CX_TG_STATUS_DIR
#define CX_TG_STATUS_DIR            "/data/data/com.chaoxing.mobile/cache"
#endif
#ifndef CX_TG_STATUS_PATH
#define CX_TG_STATUS_PATH           "/data/data/com.chaoxing.mobile/cache/cx-timegate.txt"
#endif

// 到期时间戳：当前版本值 1794195914L = 2026-11-09 03:45:14 UTC = 北京时间 2026-11-09 11:45:14
// （历史：初版照抄 app/src/main/cpp/native-build-config.h:16 的 1793504714L = 2026-11-01 03:45:14 UTC；
//   发行版按 Lead 指定改为 1794195914L）。
// ⚠️ 改它 = 改产品到期日；别在本地调试时随手推后忘了收（一代注释原话）。
static const int64_t CX_TG_EXPIRY_TIMESTAMP = 1794195914L;

// NTP 服务器（native-lib.cpp:61-71 原表，9 个）
static const char* const CX_TG_NTP_SERVERS[] = {
    "ntp1.aliyun.com",
    "ntp2.aliyun.com",
    "ntp3.aliyun.com",
    "ntp4.tencent.com",
    "ntp.ntsc.ac.cn",
    "cn.pool.ntp.org",
    "pool.ntp.org",
    "time.android.com",
    "time.google.com",
};
#define CX_TG_NTP_SERVER_COUNT ((int)(sizeof(CX_TG_NTP_SERVERS) / sizeof(CX_TG_NTP_SERVERS[0])))

// HTTP Date 回退（native-lib.cpp:75-79 原表；NTP 被整段封掉时用）
static const char* const CX_TG_HTTP_DATE_SERVERS[] = {
    "www.baidu.com",
    "www.qq.com",
    "www.aliyun.com",
};
#define CX_TG_HTTP_DATE_SERVER_COUNT \
    ((int)(sizeof(CX_TG_HTTP_DATE_SERVERS) / sizeof(CX_TG_HTTP_DATE_SERVERS[0])))
#define CX_TG_SOURCE_COUNT (CX_TG_NTP_SERVER_COUNT + CX_TG_HTTP_DATE_SERVER_COUNT)

// ── 结论码（native-time-gate.h:44-48 原值） ──
enum CxTimeGateVerdict {
    CX_TG_TIME_OK = 0,       // 有可信时间且未过期 ⇒ 放行
    CX_TG_TIME_NO_TIME = 1,  // 没拿到可信时间 ⇒ 拦（fail-closed）
    CX_TG_TIME_EXPIRED = 2,  // 已过强制更新窗口 ⇒ 拦
};

// ═══════════════════════════════════════════════════════════════════════════
// 纯逻辑（宿主 clang++ 可直接断言；无 socket/线程/日志依赖）
// ═══════════════════════════════════════════════════════════════════════════

// 唯一判据（native-time-gate.h:51-55 逐字移植）
static inline int cx_tg_verdict(int64_t net_time, int64_t expiry) {
    if (net_time <= 0) return CX_TG_TIME_NO_TIME;
    if (net_time >= expiry) return CX_TG_TIME_EXPIRED;
    return CX_TG_TIME_OK;
}

// 原因码 → 日志/状态文件短名（native-time-gate.h:58-62）
static inline const char* cx_tg_verdict_name(int verdict) {
    if (verdict == CX_TG_TIME_EXPIRED) return "EXPIRED";
    if (verdict == CX_TG_TIME_NO_TIME) return "NO_TRUSTED_TIME";
    return "OK";
}

// 剩余秒数（诊断/日志用；没时间或已到期 → 0）
static inline int64_t cx_tg_remaining_sec(int64_t net_time, int64_t expiry) {
    if (net_time <= 0 || expiry <= 0 || net_time >= expiry) return 0;
    return expiry - net_time;
}

// 缓存时间 = 对时基准 + 单调时钟增量（native-lib.cpp:407-424 get_concurrent_time 同款）
static inline int64_t cx_tg_cached_time(int64_t base, int64_t base_at_ms, int64_t now_ms) {
    if (base <= 0) return 0;
    const int64_t elapsed = now_ms - base_at_ms;
    return base + (elapsed > 0 ? elapsed / 1000 : 0);
}

// 缓存是否新鲜（距上次成功对时 < fresh_ms；base_at<=0 视为不新鲜）
static inline int cx_tg_is_fresh(int64_t now_ms, int64_t base_at_ms, int64_t fresh_ms) {
    if (base_at_ms <= 0 || fresh_ms <= 0) return 0;
    if (now_ms <= base_at_ms) return 0;   // 单调时钟异常 → 保守按不新鲜
    return (now_ms - base_at_ms) < fresh_ms;
}

// 同步对时节流（上次尝试在 throttle_ms 内 → 节流；last_try<=0/时钟异常 → 不节流）
static inline int cx_tg_sync_throttled(int64_t now_ms, int64_t last_try_ms, int64_t throttle_ms) {
    if (last_try_ms <= 0 || throttle_ms <= 0) return 0;
    if (now_ms <= last_try_ms) return 0;
    return (now_ms - last_try_ms) < throttle_ms;
}

// 校验计划（纯状态机）：新鲜缓存直接判 / 需要同步 / 被节流
enum CxTimeCheckPlan {
    CX_TG_PLAN_JUDGE = 0,      // 有缓存且新鲜 → 直接判
    CX_TG_PLAN_SYNC = 1,       // 无缓存或已过期 → 当场同步对时
    CX_TG_PLAN_THROTTLED = 2,  // 已过期但 10s 内试过 → 用现有缓存判（没有缓存就 fail-closed）
};
static inline int cx_tg_check_plan(int has_cache, int fresh, int throttled) {
    if (has_cache && fresh) return CX_TG_PLAN_JUDGE;
    if (throttled) return CX_TG_PLAN_THROTTLED;
    return CX_TG_PLAN_SYNC;
}

// Unix 秒 → UTC 年月日时分秒（纯整数 civil-from-days；诊断/报告自证 EXPIRY 换算用）
static inline void cx_tg_utc_ymdhms(int64_t unix_sec, int* y, int* mo, int* d,
                                    int* h, int* mi, int* s) {
    int64_t days = unix_sec / 86400;
    int64_t rem = unix_sec % 86400;
    if (rem < 0) { rem += 86400; days -= 1; }
    const int64_t z = days + 719468;
    const int64_t era = (z >= 0 ? z : z - 146096) / 146097;
    const int64_t doe = z - era * 146097;
    const int64_t yoe = (doe - doe / 1460 + doe / 36524 - doe / 146096) / 365;
    const int64_t yy = yoe + era * 400;
    const int64_t doy = doe - (365 * yoe + yoe / 4 - yoe / 100);
    const int64_t mp = (5 * doy + 2) / 153;
    *d = (int)(doy - (153 * mp + 2) / 5 + 1);
    *mo = (int)(mp < 10 ? mp + 3 : mp - 9);
    *y = (int)(yy + (*mo <= 2 ? 1 : 0));
    if (h) *h = (int)(rem / 3600);
    if (mi) *mi = (int)((rem % 3600) / 60);
    if (s) *s = (int)(rem % 60);
}

// 状态快照（#TIMEGATE 诊断用）
struct CxTimeGateStatus {
    int fetched;              // 1 = 曾经成功对过时
    int64_t net_time;         // 缓存网络时间（0 = 冷缓存）
    int64_t base;             // 对时基准（Unix 秒）
    int64_t base_at_ms;       // 基准对应的单调时钟毫秒
    int64_t last_sync_try_ms; // 上次"同步对时尝试"时刻（单调毫秒；节流判据）
    int64_t last_check_ms;    // 上次用时校验时刻（单调毫秒）
    int64_t now_ms;           // 快照时刻（单调毫秒）
    int64_t expiry;           // 到期时间戳
    int fresh;                // 缓存是否新鲜
    int last_sync_ok;         // 上次同步对时结果（1=成功 -1=没试过 0=失败）
    int verdict;              // cx_tg_verdict(net_time, expiry)
};

// 一行诊断文本（纯逻辑，宿主可断言；expiry 日期由 cx_tg_utc_ymdhms 换算）
static inline int cx_tg_format_status(char* out, size_t cap, const struct CxTimeGateStatus* st) {
    if (!out || cap == 0) return 0;
    int y = 0, mo = 0, d = 0, h = 0, mi = 0, s = 0;
    cx_tg_utc_ymdhms(st->expiry, &y, &mo, &d, &h, &mi, &s);
    const int64_t age = (st->fetched && st->base_at_ms > 0 && st->now_ms > st->base_at_ms)
                        ? (st->now_ms - st->base_at_ms) / 1000 : -1;
    const int64_t left = cx_tg_remaining_sec(st->net_time, st->expiry);
    const int n = snprintf(out, cap,
        "fetched=%d netTime=%lld verdict=%s(%d) EXPIRY=%lld(%04d-%02d-%02d %02d:%02d:%02d UTC) "
        "remaining=%llds days=%lld cache_age=%llds fresh=%d base=%lld "
        "last_sync_ok=%d last_sync_tried=%lldms_ago",
        st->fetched, (long long)st->net_time, cx_tg_verdict_name(st->verdict), st->verdict,
        (long long)st->expiry, y, mo, d, h, mi, s,
        (long long)left, (long long)(left / 86400), (long long)age, st->fresh,
        (long long)st->base, st->last_sync_ok,
        (long long)(st->last_sync_try_ms > 0 && st->now_ms > st->last_sync_try_ms
                    ? st->now_ms - st->last_sync_try_ms : -1));
    return n;
}

// 状态文件单行（纯逻辑；WebUI 读这个文件显示状态。纯 ASCII，key=value 空格分隔）
static inline int cx_tg_format_status_file(char* out, size_t cap, const struct CxTimeGateStatus* st,
                                           int64_t checked_at_wall) {
    if (!out || cap == 0) return 0;
    const int64_t left = cx_tg_remaining_sec(st->net_time, st->expiry);
    return snprintf(out, cap,
        "fetched=%d netTime=%lld verdict=%s expiry=%lld remaining=%lld checked_at=%lld\n",
        st->fetched, (long long)st->net_time, cx_tg_verdict_name(st->verdict),
        (long long)st->expiry, (long long)left, (long long)checked_at_wall);
}

// ═══════════════════════════════════════════════════════════════════════════
// 设备侧：网络对时（NTP×9 + HTTP-Date×3 并发竞速）+ 内存缓存 + fail-closed 用时校验
// 宿主测试（CX_TG_HOST_TEST）时整段不编（无 socket/线程/文件依赖）
// ═══════════════════════════════════════════════════════════════════════════
#if !defined(CX_TG_HOST_TEST)

#include <sys/types.h>
#include <sys/socket.h>
#include <sys/time.h>
#include <sys/stat.h>
#include <netinet/in.h>
#include <arpa/inet.h>
#include <netdb.h>
#include <unistd.h>
#include <time.h>
#include <fcntl.h>
#include <errno.h>
#include <stdlib.h>
#include <strings.h>
#include <pthread.h>

// 单调时钟毫秒（native-lib.cpp:354-359 同款）
static long long cx_tg_monotonic_ms(void) {
    struct timespec ts;
    if (clock_gettime(CLOCK_MONOTONIC, &ts) != 0) return 0;
    return (long long)ts.tv_sec * 1000LL + (long long)(ts.tv_nsec / 1000000);
}

// struct tm (UTC) → Unix 时间戳（native-lib.cpp:94-108 逐字移植，不依赖 timegm）
static int64_t cx_tg_tm_to_unix(struct tm* tm) {
    static const int days_before_month[] = {0,31,59,90,120,151,181,212,243,273,304,334};
    int year = tm->tm_year + 1900;
    long days = (long)(year - 1970) * 365;
    days += (year - 1969) / 4 - (year - 1901) / 100 + (year - 1601) / 400;
    days += days_before_month[tm->tm_mon] + tm->tm_mday - 1;
    if (tm->tm_mon > 1 && (year % 4 == 0 && (year % 100 != 0 || year % 400 == 0)))
        days++;
    return (int64_t)days * 86400 + tm->tm_hour * 3600 + tm->tm_min * 60 + tm->tm_sec;
}

// 月份名→数字（native-lib.cpp:110-115）
static int cx_tg_month_to_num(const char* mon) {
    static const char* const months[] =
        {"Jan","Feb","Mar","Apr","May","Jun","Jul","Aug","Sep","Oct","Nov","Dec"};
    for (int i = 0; i < 12; i++) if (strncasecmp(mon, months[i], 3) == 0) return i;
    return -1;
}

// HTTP Date（native-lib.cpp:117-234 逐字移植）
// ⚠️ 照抄一代：只给 socket 设 SO_RCVTIMEO/SO_SNDTIMEO；**connect/getaddrinfo 没有超时**
//    （一代遗留缺陷）。它只在同步对时的 worker 线程里跑，最坏由外层 4.5s 等待上限兜住。
static int64_t cx_tg_http_date_request(const char* host, int timeout_ms, int* out_errno) {
    int sock = socket(AF_INET, SOCK_STREAM, 0);
    if (sock < 0) { if (out_errno) *out_errno = errno; return -1; }

    struct timeval tv;
    tv.tv_sec = timeout_ms / 1000;
    tv.tv_usec = (timeout_ms % 1000) * 1000;
    setsockopt(sock, SOL_SOCKET, SO_RCVTIMEO, &tv, sizeof(tv));
    setsockopt(sock, SOL_SOCKET, SO_SNDTIMEO, &tv, sizeof(tv));

    struct sockaddr_in addr;
    memset(&addr, 0, sizeof(addr));
    addr.sin_family = AF_INET;
    addr.sin_port = htons(80);

    if (inet_pton(AF_INET, host, &addr.sin_addr) <= 0) {
        struct addrinfo hints, *result = NULL;
        memset(&hints, 0, sizeof(hints));
        hints.ai_family = AF_INET;
        hints.ai_socktype = SOCK_STREAM;
        int gai = getaddrinfo(host, NULL, &hints, &result);
        if (gai != 0 || result == NULL) {
            if (out_errno) *out_errno = gai != 0 ? gai : EAI_FAIL;
            close(sock);
            return -1;
        }
        memcpy(&addr.sin_addr, &((struct sockaddr_in*)result->ai_addr)->sin_addr,
               sizeof(addr.sin_addr));
        freeaddrinfo(result);
    }

    if (connect(sock, (struct sockaddr*)&addr, sizeof(addr)) < 0) {
        if (out_errno) *out_errno = errno;
        close(sock);
        return -1;
    }

    char req[256];
    snprintf(req, sizeof(req),
        "HEAD / HTTP/1.1\r\nHost: %s\r\nConnection: close\r\n\r\n", host);
    if (send(sock, req, strlen(req), 0) < 0) {
        if (out_errno) *out_errno = errno;
        close(sock);
        return -1;
    }

    char buf[2048];
    memset(buf, 0, sizeof(buf));
    ssize_t total = 0;
    while (total < (ssize_t)sizeof(buf) - 1) {
        ssize_t n = recv(sock, buf + total, sizeof(buf) - 1 - (size_t)total, 0);
        if (n <= 0) { if (out_errno) *out_errno = errno; break; }
        total += n;
        if (strstr(buf, "\r\n\r\n")) break;
    }
    close(sock);
    if (total == 0) return -1;

    const char* p = buf;
    const char* date_val = NULL;
    while ((p = strstr(p, "\n")) != NULL) {
        p++;
        if (strncasecmp(p, "Date:", 5) == 0) {
            date_val = p + 5;
            while (*date_val == ' ') date_val++;
            break;
        }
    }
    if (!date_val) { if (out_errno) *out_errno = ENOENT; return -1; }

    char date_line[128];
    const char* end = strpbrk(date_val, "\r\n");
    size_t len = end ? (size_t)(end - date_val) : strlen(date_val);
    if (len >= sizeof(date_line)) len = sizeof(date_line) - 1;
    memcpy(date_line, date_val, len);
    date_line[len] = '\0';

    const char* time_part = strchr(date_line, ' ');
    if (!time_part) { if (out_errno) *out_errno = EINVAL; return -1; }
    time_part++;
    const char* after_day = strchr(time_part, ' ');
    if (!after_day) { if (out_errno) *out_errno = EINVAL; return -1; }

    int day, year, hour, min, sec;
    char mon[4] = {0};
    int n = sscanf(after_day + 1, "%3s %d %d:%d:%d", mon, &year, &hour, &min, &sec);
    if (n < 5) { if (out_errno) *out_errno = EINVAL; return -1; }
    day = atoi(time_part);

    int mon_num = cx_tg_month_to_num(mon);
    if (mon_num < 0) { if (out_errno) *out_errno = EINVAL; return -1; }

    struct tm tmv;
    memset(&tmv, 0, sizeof(tmv));
    tmv.tm_year = year - 1900;
    tmv.tm_mon = mon_num;
    tmv.tm_mday = day;
    tmv.tm_hour = hour;
    tmv.tm_min = min;
    tmv.tm_sec = sec;
    tmv.tm_isdst = 0;

    time_t t = (time_t)cx_tg_tm_to_unix(&tmv);
    if (t <= 0) { if (out_errno) *out_errno = EINVAL; return -1; }
    return (int64_t)t;
}

// NTP（native-lib.cpp:236-306 逐字移植；DNS 无超时，同 HTTP 的说明）
static int64_t cx_tg_ntp_request(const char* server, int timeout_ms, int* out_errno) {
    int sock = socket(AF_INET, SOCK_DGRAM, IPPROTO_UDP);
    if (sock < 0) { if (out_errno) *out_errno = errno; return -1; }

    struct timeval tv;
    tv.tv_sec = timeout_ms / 1000;
    tv.tv_usec = (timeout_ms % 1000) * 1000;
    setsockopt(sock, SOL_SOCKET, SO_RCVTIMEO, &tv, sizeof(tv));
    setsockopt(sock, SOL_SOCKET, SO_SNDTIMEO, &tv, sizeof(tv));

    uint8_t buffer[48];
    memset(buffer, 0, sizeof(buffer));
    buffer[0] = 0x1B;

    struct sockaddr_in serv_addr;
    memset(&serv_addr, 0, sizeof(serv_addr));
    serv_addr.sin_family = AF_INET;
    serv_addr.sin_port = htons(123);

    if (inet_pton(AF_INET, server, &serv_addr.sin_addr) <= 0) {
        struct addrinfo hints, *result = NULL;
        memset(&hints, 0, sizeof(hints));
        hints.ai_family = AF_INET;
        hints.ai_socktype = SOCK_DGRAM;
        int gai = getaddrinfo(server, NULL, &hints, &result);
        if (gai != 0 || result == NULL) {
            if (out_errno) *out_errno = gai != 0 ? gai : EAI_FAIL;
            close(sock);
            return -1;
        }
        memcpy(&serv_addr.sin_addr, &((struct sockaddr_in*)result->ai_addr)->sin_addr,
               sizeof(serv_addr.sin_addr));
        freeaddrinfo(result);
    }

    if (sendto(sock, buffer, sizeof(buffer), 0, (struct sockaddr*)&serv_addr,
               sizeof(serv_addr)) < 0) {
        if (out_errno) *out_errno = errno;
        close(sock);
        return -1;
    }

    socklen_t addr_len = sizeof(serv_addr);
    ssize_t recv_len = recvfrom(sock, buffer, sizeof(buffer), 0,
                                (struct sockaddr*)&serv_addr, &addr_len);
    if (recv_len < 48) {
        if (out_errno) *out_errno = errno ? errno : ETIMEDOUT;
        close(sock);
        return -1;
    }
    close(sock);

    uint8_t header = buffer[0];
    if ((header & 0x07) != 4) { if (out_errno) *out_errno = EPROTO; return -1; }

    uint32_t int_part = ((uint32_t)buffer[40] << 24) | ((uint32_t)buffer[41] << 16) |
                        ((uint32_t)buffer[42] << 8) | (uint32_t)buffer[43];
    if (int_part == 0) { if (out_errno) *out_errno = EPROTO; return -1; }
    const uint64_t NTP_TO_UNIX = 2208988800ULL;
    return (int64_t)((uint64_t)int_part - NTP_TO_UNIX);
}

// 单个源的参数/结果（verbose 诊断：#TIMEGATE refresh verbose 逐源打印）
struct CxTgSourceArg {
    volatile int64_t* shared_result;  // 整轮先到先得（CAS）
    const char* host;
    int is_ntp;
    int64_t value;                    // 本源结果（-1=失败，-2=跳过）
    int err;                          // 失败 errno/getaddrinfo 码 / 线程创建失败号
};

struct CxTgFetchCtx {
    volatile int64_t result;   // -1 = 还没有结果
};

static void* cx_tg_source_thread(void* p) {
    struct CxTgSourceArg* a = (struct CxTgSourceArg*)p;
    if (a->shared_result && *a->shared_result <= 0) {
        int err = 0;
        int64_t t = a->is_ntp
            ? cx_tg_ntp_request(a->host, CX_TG_PER_SOURCE_TIMEOUT_MS, &err)
            : cx_tg_http_date_request(a->host, CX_TG_PER_SOURCE_TIMEOUT_MS, &err);
        a->value = t;
        a->err = err;
        if (t > 0) {
            int64_t expected = -1;
            __sync_bool_compare_and_swap(a->shared_result, expected, t);
        }
    } else {
        a->value = -2;   // 已有结果，跳过（不浪费流量）
    }
    return NULL;
}

// 12 源并发竞速（native-lib.cpp:365-405 逐字语义）。
// 修正：join 用"每个线程是否创建成功"的独立标记 —— 旧实现 `started` 计数与 `threads[]` 下标
// 在 create 失败时错位，会漏 join 甚至立刻返回 -1（这就是 #TIMEGATE refresh "47ms 秒失败"的根因）。
static int64_t cx_tg_fetch_time_once(int verbose) {
    struct CxTgFetchCtx ctx;
    ctx.result = -1;
    struct CxTgSourceArg args[CX_TG_SOURCE_COUNT];
    pthread_t threads[CX_TG_SOURCE_COUNT];
    int created[CX_TG_SOURCE_COUNT];
    memset(args, 0, sizeof(args));
    memset(created, 0, sizeof(created));
    int idx = 0;
    for (int i = 0; i < CX_TG_NTP_SERVER_COUNT; i++, idx++) {
        args[idx].shared_result = &ctx.result;
        args[idx].host = CX_TG_NTP_SERVERS[i];
        args[idx].is_ntp = 1;
        if (pthread_create(&threads[idx], NULL, cx_tg_source_thread, &args[idx]) == 0)
            created[idx] = 1;
        else args[idx].err = errno;
    }
    for (int i = 0; i < CX_TG_HTTP_DATE_SERVER_COUNT; i++, idx++) {
        args[idx].shared_result = &ctx.result;
        args[idx].host = CX_TG_HTTP_DATE_SERVERS[i];
        args[idx].is_ntp = 0;
        if (pthread_create(&threads[idx], NULL, cx_tg_source_thread, &args[idx]) == 0)
            created[idx] = 1;
        else args[idx].err = errno;
    }
    for (int i = 0; i < CX_TG_SOURCE_COUNT; i++) if (created[i]) pthread_join(threads[i], NULL);
    if (verbose) {
        for (int i = 0; i < CX_TG_SOURCE_COUNT; i++) {
            const char* name = i < CX_TG_NTP_SERVER_COUNT
                ? CX_TG_NTP_SERVERS[i] : CX_TG_HTTP_DATE_SERVERS[i - CX_TG_NTP_SERVER_COUNT];
            const char* kind = i < CX_TG_NTP_SERVER_COUNT ? "ntp" : "http";
            if (!created[i]) LOGW("TIMEGATE verbose：%s(%s) 线程创建失败 errno=%d", name, kind, args[i].err);
            else if (args[i].value == -2) LOGI("TIMEGATE verbose：%s(%s) 跳过（已有结果）", name, kind);
            else if (args[i].value > 0) LOGI("TIMEGATE verbose：%s(%s) = %lld ✓", name, kind,
                                            (long long)args[i].value);
            else LOGW("TIMEGATE verbose：%s(%s) 失败 errno/gai=%d", name, kind, args[i].err);
        }
    }
    return ctx.result;
}

// ── 内存缓存 ──
static volatile int64_t g_tg_base = 0;          // 上次成功拿到的网络时间（Unix 秒）
static volatile int64_t g_tg_base_at_ms = 0;    // 拿到它时的 CLOCK_MONOTONIC 毫秒
static volatile int g_tg_fetched = 0;           // 是否曾经成功对过时
static volatile int64_t g_tg_last_sync_try_ms = 0;  // 上次同步对时尝试（节流判据）
static volatile int64_t g_tg_last_check_ms = 0;     // 上次用时校验时刻（诊断）
static volatile int g_tg_last_sync_ok = -1;     // -1=没试过 1=成功 0=失败
static volatile int g_tg_logged_mask = 0;       // 每个原因码只打一次 ERROR
static volatile int g_tg_ok_count = 0;          // 成功对时次数（诊断）
static volatile int g_tg_fail_count = 0;        // 同步对时失败次数（诊断）

// 只读内存缓存（native-lib.cpp:446-453；**不发网络包**）
static int64_t cx_tg_net_time_cached(void) {
    if (!__sync_fetch_and_add(&g_tg_fetched, 0)) return 0;
    const int64_t base = g_tg_base;
    if (base <= 0) return 0;
    return cx_tg_cached_time(base, g_tg_base_at_ms, cx_tg_monotonic_ms());
}

// 写缓存（成功对时后）：先写 base/base_at 再置 fetched
static void cx_tg_update_cache(int64_t net_time) {
    if (net_time <= 0) return;
    g_tg_base_at_ms = cx_tg_monotonic_ms();
    g_tg_base = net_time;
    __sync_synchronize();
    __sync_lock_test_and_set(&g_tg_fetched, 1);
    __sync_add_and_fetch(&g_tg_ok_count, 1);
}

// ── 同步对时（用时校验路径；阻塞上限 CX_TG_SYNC_WAIT_MS，超时后 worker 自行 detach 退出） ──
struct CxTgSyncJob {
    volatile int done;
    int64_t result;
    int verbose;
    volatile int refs;   // 2 = waiter + worker
};

static void cx_tg_sync_job_release(struct CxTgSyncJob* j) {
    if (__sync_sub_and_fetch(&j->refs, 1) == 0) free(j);
}

static void* cx_tg_sync_worker(void* arg) {
    struct CxTgSyncJob* j = (struct CxTgSyncJob*)arg;
    j->result = cx_tg_fetch_time_once(j->verbose);
    __sync_synchronize();
    j->done = 1;
    cx_tg_sync_job_release(j);   // 释放 worker 这份（waiter 若已放弃就是最后一份）
    return NULL;
}

// 同步对时：等到结果返回 1 并写 out；超时/失败返回 0。cost_ms 输出实际耗时。
static int cx_tg_fetch_sync(int timeout_ms, int verbose, int64_t* out, int* cost_ms) {
    struct CxTgSyncJob* j = (struct CxTgSyncJob*)calloc(1, sizeof(struct CxTgSyncJob));
    if (!j) {
        if (cost_ms) *cost_ms = 0;
        LOGW("时间闸：同步对时任务结构 OOM");
        return 0;
    }
    j->refs = 2;
    j->verbose = verbose;
    const int64_t t0 = cx_tg_monotonic_ms();
    pthread_t th;
    if (pthread_create(&th, NULL, cx_tg_sync_worker, j) != 0) {
        free(j);
        if (cost_ms) *cost_ms = 0;
        LOGW("时间闸：同步对时 pthread_create 失败（errno=%d）", errno);
        return 0;
    }
    const int64_t deadline = t0 + (timeout_ms > 0 ? timeout_ms : CX_TG_SYNC_WAIT_MS);
    while (!j->done) {
        if (cx_tg_monotonic_ms() >= deadline) {
            const int64_t t1 = cx_tg_monotonic_ms();
            if (cost_ms) *cost_ms = (int)(t1 - t0);
            LOGW("时间闸：同步对时超过 %dms 未完成，放弃本次（后台线程等它自己退，迟到结果不写缓存）",
                 timeout_ms > 0 ? timeout_ms : CX_TG_SYNC_WAIT_MS);
            pthread_detach(th);
            cx_tg_sync_job_release(j);   // waiter 这份
            return 0;
        }
        usleep(100 * 1000);
    }
    pthread_join(th, NULL);
    const int64_t got = j->result;
    const int64_t t1 = cx_tg_monotonic_ms();
    if (cost_ms) *cost_ms = (int)(t1 - t0);
    cx_tg_sync_job_release(j);
    if (out) *out = got;
    return got > 0 ? 1 : 0;
}

// ── 状态文件（WebUI 读；原子写 + chown 到 cache 目录 uid:gid；失败只 WARN） ──
static void cx_tg_write_status_file(const struct CxTimeGateStatus* st) {
    char line[512];
    cx_tg_format_status_file(line, sizeof(line), st, (int64_t)time(NULL));
    char tmp_path[128];
    snprintf(tmp_path, sizeof(tmp_path), "%s.tmp", CX_TG_STATUS_PATH);
    int fd = open(tmp_path, O_WRONLY | O_CREAT | O_TRUNC, 0644);
    if (fd < 0) {
        LOGW("时间闸：状态文件写入失败（open %s errno=%d）", tmp_path, errno);
        return;
    }
    size_t len = strlen(line);
    ssize_t w = write(fd, line, len);
    close(fd);
    if (w != (ssize_t)len) {
        LOGW("时间闸：状态文件写入失败（write %s 返 %d errno=%d）", tmp_path, (int)w, errno);
        unlink(tmp_path);
        return;
    }
    // Android app 进程 umask 通常是 0077，open(0644) 实际会变 0600 —— 显式 chmod，
    // 保证 WebUI（root 或 shell）一定读得到这个纯展示用状态文件（不含敏感信息）。
    chmod(tmp_path, 0644);
    struct stat dir_st;
    if (stat(CX_TG_STATUS_DIR, &dir_st) == 0) {
        if (chown(tmp_path, dir_st.st_uid, dir_st.st_gid) != 0)
            LOGW("时间闸：状态文件 chown 失败（uid=%d gid=%d errno=%d，文件仍可读）",
                 (int)dir_st.st_uid, (int)dir_st.st_gid, errno);
    }
    if (rename(tmp_path, CX_TG_STATUS_PATH) != 0) {
        LOGW("时间闸：状态文件 rename 失败（errno=%d）", errno);
        unlink(tmp_path);
    }
}

// 当前状态快照（#TIMEGATE / 状态文件）
static void cx_tg_status(struct CxTimeGateStatus* st) {
    memset(st, 0, sizeof(*st));
    st->now_ms = cx_tg_monotonic_ms();
    st->fetched = __sync_fetch_and_add(&g_tg_fetched, 0);
    st->base = g_tg_base;
    st->base_at_ms = g_tg_base_at_ms;
    st->last_sync_try_ms = g_tg_last_sync_try_ms;
    st->last_check_ms = g_tg_last_check_ms;
    st->expiry = CX_TG_EXPIRY_TIMESTAMP;
    st->net_time = cx_tg_net_time_cached();
    st->fresh = cx_tg_is_fresh(st->now_ms, st->base_at_ms, CX_TG_FRESH_MS);
    st->last_sync_ok = __sync_fetch_and_add(&g_tg_last_sync_ok, 0);
    st->verdict = cx_tg_verdict(st->net_time, st->expiry);
}

// ═══ 用时校验（唯一入口）：新鲜缓存直接判 / 过期就当场同步对时 / 节流期内用缓存判 ═══
static int cx_tg_gate_check(void) {
    const int64_t now = cx_tg_monotonic_ms();
    g_tg_last_check_ms = now;
    int64_t net = cx_tg_net_time_cached();
    const int has_cache = net > 0;
    const int fresh = has_cache && cx_tg_is_fresh(now, g_tg_base_at_ms, CX_TG_FRESH_MS);
    const int throttled = cx_tg_sync_throttled(now, g_tg_last_sync_try_ms, CX_TG_SYNC_THROTTLE_MS);
    const int plan = cx_tg_check_plan(has_cache, fresh, throttled);

    if (plan == CX_TG_PLAN_SYNC) {
        g_tg_last_sync_try_ms = now;
        LOGI("时间闸：做题前即时对时（缓存%s，新鲜阈值 %ds）…", has_cache ? "已过期" : "不存在",
             CX_TG_FRESH_MS / 1000);
        int64_t t = 0;
        int cost = 0;
        if (cx_tg_fetch_sync(CX_TG_SYNC_WAIT_MS, 0, &t, &cost)) {
            cx_tg_update_cache(t);
            __sync_lock_test_and_set(&g_tg_last_sync_ok, 1);
            LOGI("时间闸：即时对时成功 netTime=%lld（耗时 %dms）", (long long)t, cost);
        } else {
            __sync_lock_test_and_set(&g_tg_last_sync_ok, 0);
            __sync_add_and_fetch(&g_tg_fail_count, 1);
            LOGW("时间闸：即时对时失败（耗时 %dms，%d 源全失败/超时 %dms）%s",
                 cost, CX_TG_SOURCE_COUNT, CX_TG_SYNC_WAIT_MS,
                 has_cache ? " —— 用旧的可信缓存判（单调时钟推进；一代对时成功后也是长期用缓存）"
                           : " —— 无任何可信时间，本轮 fail-closed");
        }
        net = cx_tg_net_time_cached();
    } else if (plan == CX_TG_PLAN_THROTTLED && !fresh) {
        LOGI("时间闸：即时对时被节流（距上次尝试 %lldms < %dms），用现有缓存判",
             (long long)(now - g_tg_last_sync_try_ms), CX_TG_SYNC_THROTTLE_MS);
    }

    const int verdict = cx_tg_verdict(net, CX_TG_EXPIRY_TIMESTAMP);
    struct CxTimeGateStatus st;
    cx_tg_status(&st);
    cx_tg_write_status_file(&st);   // 每次校验后都刷新，WebUI 打开即可读

    if (verdict == CX_TG_TIME_OK) return CX_TG_TIME_OK;

    const int bit = 1 << verdict;
    if ((__sync_fetch_and_or(&g_tg_logged_mask, bit) & bit) == 0) {
        LOGE("时间闸：强制更新窗口拦下 reason=%s（netTimeCache=%d，EXPIRY=%lld）"
             " —— 答题入口会被拒绝（fail-closed）。没拿到可信时间请检查网络；已到时间请更新。",
             cx_tg_verdict_name(verdict), net > 0 ? 1 : 0, (long long)CX_TG_EXPIRY_TIMESTAMP);
    }
    return verdict;
}

// 强制同步对时（#TIMEGATE refresh [verbose]）：不受新鲜度/节流限制；成功/失败都打明确日志
static int cx_tg_force_refresh(int verbose) {
    const int64_t t0 = cx_tg_monotonic_ms();
    g_tg_last_sync_try_ms = t0;
    LOGI("TIMEGATE：强制同步对时开始（%d 源并发竞速、单源 %dms、最多等 %dms%s）",
         CX_TG_SOURCE_COUNT, CX_TG_PER_SOURCE_TIMEOUT_MS, CX_TG_SYNC_WAIT_MS,
         verbose ? "，verbose 逐源打印" : "");
    int64_t t = 0;
    int cost = 0;
    const int ok = cx_tg_fetch_sync(CX_TG_SYNC_WAIT_MS, verbose, &t, &cost);
    if (ok) {
        cx_tg_update_cache(t);
        __sync_lock_test_and_set(&g_tg_last_sync_ok, 1);
        LOGI("TIMEGATE：强制同步对时成功 netTime=%lld（耗时 %dms）", (long long)t, cost);
    } else {
        __sync_lock_test_and_set(&g_tg_last_sync_ok, 0);
        __sync_add_and_fetch(&g_tg_fail_count, 1);
        LOGW("TIMEGATE：强制同步对时失败（耗时 %dms，%d 源全失败/超时 %dms）",
             cost, CX_TG_SOURCE_COUNT, CX_TG_SYNC_WAIT_MS);
    }
    struct CxTimeGateStatus st;
    cx_tg_status(&st);
    cx_tg_write_status_file(&st);
    return ok;
}

#else  // CX_TG_HOST_TEST：只编纯逻辑 + 格式化

#endif  // CX_TG_HOST_TEST

#endif  // CX_TIME_GATE_H
