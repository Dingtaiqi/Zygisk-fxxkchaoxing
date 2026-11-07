#!/bin/sh
# cx-agent 构建脚本
# 产物：
#   out/arm64-v8a/libcxagentzygisk.so ← zygisk 壳（纯 C 子集 + -nostdlib++，见下）
#   out/arm64-v8a/libcxagent.so       ← agent 本体（app 进程内 dlopen，普通链接即可）
#
# 壳必须 -nostdlib++：ZygiskNext 的 builtin linker 装载模块，静态/共享 libc++
# 都会拖进 openlog/__sF/memfd_create 等无版本标签导入 = daemon preload 失败
# （症状："open module N with builtin linker failed: not preloaded"）。
#
# 用法：MSYS_NO_PATHCONV=1 sh agent/build.sh [push]
set -e
cd "$(dirname "$0")"

# agent-core dex（从 app 抄来的业务层）→ zygisk/src/cx_dex_core.h（生成物，.gitignore 忽略）
# 兼容 Windows 开发机（python）与 CI Ubuntu（python3）。
PY="${PYTHON:-}"
if [ -z "$PY" ]; then
  if command -v python >/dev/null 2>&1; then PY=python
  elif command -v python3 >/dev/null 2>&1; then PY=python3
  fi
fi
if [ -n "$PY" ]; then
  "$PY" tools/build_core.py --emit-header
else
  echo "WARN: 没找到 python/python3，跳过 agent-core dex 生成（需要 cx_dex_core.h 已存在）"
fi
[ -f zygisk/src/cx_dex_core.h ] || {
  echo "ERROR: 缺 zygisk/src/cx_dex_core.h —— 先跑 python agent/tools/build_core.py --emit-header"
  exit 1
}

# NDK 定位顺序：显式 NDK 环境变量 → ANDROID_NDK_HOME（CI）→ Windows 开发机默认路径。
if [ -z "${NDK:-}" ]; then
  if [ -n "${ANDROID_NDK_HOME:-}" ]; then
    NDK="$ANDROID_NDK_HOME"
  elif [ -d /d/Android/Sdk/ndk ]; then
    NDK=$(ls -d /d/Android/Sdk/ndk/* | sort -V | tail -1)
  elif [ -d "$HOME/Android/Sdk/ndk" ]; then
    NDK=$(ls -d "$HOME/Android/Sdk/ndk"/* | sort -V | tail -1)
  fi
fi
[ -n "${NDK:-}" ] || { echo "ERROR: 找不到 NDK（设 NDK 或 ANDROID_NDK_HOME）"; exit 1; }

# prebuilt 宿主目录在 Windows 是 windows-x86_64、Linux 是 linux-x86_64。
NDK_BIN=$(ls -d "$NDK"/toolchains/llvm/prebuilt/*/bin 2>/dev/null | head -1 || true)
[ -n "$NDK_BIN" ] || { echo "ERROR: $NDK 下没有 toolchains/llvm/prebuilt/*/bin"; exit 1; }
CC="$NDK_BIN/aarch64-linux-android24-clang++"
[ -x "$CC" ] || CC="$CC.cmd"
STRIP="$NDK_BIN/llvm-strip"
[ -x "$STRIP" ] || STRIP="$STRIP.exe"

OUT=out/arm64-v8a
mkdir -p "$OUT"

"$CC" -std=c++17 -O2 -fvisibility=hidden -fno-exceptions -fno-rtti -nostdlib++ \
  -Izygisk/src \
  zygisk/src/main.cpp \
  -shared -o "$OUT/libcxagentzygisk.so" \
  -llog
"$STRIP" "$OUT/libcxagentzygisk.so"

"$CC" -std=c++17 -O2 -fvisibility=hidden -fno-exceptions -fno-rtti -static-libstdc++ \
  agent/src/observer.cpp \
  -shared -o "$OUT/libcxagent.so" \
  -llog -ldl
"$STRIP" "$OUT/libcxagent.so"

# ── companion(root) 侧新增：音量键触发 daemon（独立 root 可执行，不注入任何进程） ──
# 源码/协议/手势/防误触见 src/cxvolkey.c 文件头 + agent/README.md。
# 注意这是 **C 模式** 编译（-std=c11），用同一套 NDK 的 C 驱动（clang++ → clang）。
# 它只链 liblog，由模块 service.sh 在开机 late_start（root）拉起，写 cache/cx-trigger
# 给注入进程既有的 500ms 轮询消费 —— 零 hook，也不需要 SYSTEM_ALERT_WINDOW。
CC_C="${CC%.cmd}"
CC_C="${CC_C%++}"
[ -x "$CC_C" ] || CC_C="${CC_C}.cmd"
"$CC_C" -std=c11 -O2 -fvisibility=hidden src/cxvolkey.c -o "$OUT/cxvolkeyd" -llog
"$STRIP" "$OUT/cxvolkeyd"

# ── 独立时效对时工具（root 可执行；WebUI「刷新状态」直接调用，不依赖学习通进程） ──
# 与注入进程同源 include time_gate.h；状态写到模块目录，WebUI 以 root 读。
"$CC" -std=c++17 -O2 -fvisibility=hidden -fno-exceptions -fno-rtti -nostdlib++ \
  -Izygisk/src \
  zygisk/src/timegate_main.cpp -o "$OUT/cxtimegate" -llog
"$STRIP" "$OUT/cxtimegate"

ls -la "$OUT"

if [ "$1" = "push" ]; then
  adb shell "su -c 'mkdir -p /data/local/tmp/cx-agent /data/adb/modules/cxagent'"
  adb push "$OUT/libcxagentzygisk.so" /data/local/tmp/zygisk.so.tmp
  adb push module.prop /data/local/tmp/cx-module.prop
  adb push "$OUT/libcxagent.so" /data/local/tmp/agent.so.tmp
  adb shell "su -c 'mkdir -p /data/local/tmp/cx-webroot'"
  adb push webroot/index.html /data/local/tmp/cx-webroot/index.html
  # 音量键 daemon + 时效对时工具 + 开机常驻脚本（见 src/cxvolkey.c / src/timegate_main.cpp / service.sh）
  adb push "$OUT/cxvolkeyd" /data/local/tmp/cxvolkeyd.tmp
  adb push "$OUT/cxtimegate" /data/local/tmp/cxtimegate.tmp
  adb push service.sh /data/local/tmp/cx-service.sh
  adb shell "su -c '
    M=/data/adb/modules/cxagent
    mkdir -p \$M/zygisk \$M/webroot
    cp /data/local/tmp/zygisk.so.tmp \$M/zygisk/arm64-v8a.so
    cp /data/local/tmp/cx-module.prop \$M/module.prop
    cp /data/local/tmp/cx-webroot/index.html \$M/webroot/index.html
    chmod -R 755 \$M
    chown -R root:root \$M
    mkdir -p \$M/bin
    cp /data/local/tmp/cxvolkeyd.tmp \$M/bin/cxvolkeyd
    cp /data/local/tmp/cxtimegate.tmp \$M/bin/cxtimegate
    cp /data/local/tmp/cx-service.sh \$M/service.sh
    chmod 755 \$M/bin/cxvolkeyd \$M/bin/cxtimegate \$M/service.sh
    chown root:root \$M/bin/cxvolkeyd \$M/bin/cxtimegate \$M/service.sh
    cp /data/local/tmp/agent.so.tmp /data/local/tmp/cx-agent/agent.so
    chmod 644 /data/local/tmp/cx-agent/agent.so
    rm -rf /data/local/tmp/zygisk.so.tmp /data/local/tmp/cx-module.prop /data/local/tmp/agent.so.tmp /data/local/tmp/cx-webroot /data/local/tmp/cxvolkeyd.tmp /data/local/tmp/cxtimegate.tmp /data/local/tmp/cx-service.sh
  '"
  echo "已布置。zygisk 壳改动需完整重启；webroot 即时生效。"
  echo "音量键 daemon 需重启（service.sh 在 late_start 拉起）或手动：su -c 'nohup /data/adb/modules/cxagent/bin/cxvolkeyd >/dev/null 2>&1 &'"
fi
