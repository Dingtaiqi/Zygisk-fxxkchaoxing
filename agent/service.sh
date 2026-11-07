#!/system/bin/sh
# cx-agent 模块常驻服务（KernelSU late_start 阶段，root 上下文）
#
# 只做一件事：拉起音量键触发 daemon（cxvolkeyd）。
#   - daemon 源码：agent/src/cxvolkey.c（随模块编进 bin/）
#   - 部署：agent/build.sh push → /data/adb/modules/cxagent/{service.sh,bin/cxvolkeyd}
#   - 通道：daemon 写 cache/cx-trigger，注入进程的 500ms poller 消费（零 hook）
#
# 约定：
#   * 已有一个实例在跑就什么都不做（daemon 自己还有 flock 单实例锁，双保险）；
#   * 任何一步失败都只 log 不阻塞开机（KernelSU 的脚本崩了会影响开机体验）；
#   * 想看 daemon 日志：logcat -s cx-volkey 或 cat /data/adb/modules/cxagent/cxvolkey.log。

MODDIR=${0%/*}
BIN="$MODDIR/bin/cxvolkeyd"
LOG="$MODDIR/cxvolkey.log"

[ -f "$MODDIR/disable" ] && { log -p i -t cx-volkey "service.sh: 模块已 disable，跳过"; exit 0; }

if [ ! -x "$BIN" ]; then
    log -p w -t cx-volkey "service.sh: 缺 $BIN（build.sh push 没成功？），跳过"
    exit 0
fi

# 已运行就不重复拉起。⚠️ 别用 pid 文件判活：/data 跨重启持久化、pid 会被别的进程复用，
# 拿旧 pid 做 kill -0 可能误判"还在跑"→ daemon 永远起不来。用 pidof 按名字查。
if pidof cxvolkeyd >/dev/null 2>&1; then
    log -p i -t cx-volkey "service.sh: cxvolkeyd 已在运行（pid=$(pidof cxvolkeyd)）"
    exit 0
fi

# 清掉上次异常退出可能留下的半截触发文件（正常消费即删，正常不会残留）
rm -f /data/data/com.chaoxing.mobile/cache/cx-trigger 2>/dev/null
rm -f /data/data/com.chaoxing.mobile/cache/cx-trigger.tmp 2>/dev/null

# daemonize：nohup + 后台；daemon 自己写 pid 文件（比 $! 准，见 cxvolkey.c cx_setup_pidfile）
nohup "$BIN" >>"$LOG" 2>&1 &
NEWPID=$!
log -p i -t cx-volkey "service.sh: 已拉起 cxvolkeyd（nohup pid=$NEWPID）"
