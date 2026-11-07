#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""一键把 cx-agent 模块 zip 装到设备上（KernelSU 优先，Magisk 兜底）。

用法（在仓库根目录）：
    python agent/tools/install_module.py                 # 自动挑 agent/out 里的最新 zip
    python agent/tools/install_module.py --zip path.zip  # 指定 zip
    python agent/tools/install_module.py --reboot        # 装完自动重启（zygisk 改动必须重启才生效）

做的事：
  1. `adb push <zip> /data/local/tmp/cxagent-install.zip`；
  2. `su -c 'ksud module install <tmp>'`（KernelSU）；
     失败再试 `su -c 'magisk --install-module <tmp>'`（Magisk）；
  3. 打印结果并提醒重启（不自动重启，除非 --reboot）。

注意：模块 zip 本身已经带安装脚本（`META-INF/.../update-binary` 调 `install_module`），
用户侧正常是"KernelSU/Magisk 管理器 → 从本地安装 → 选 zip"，这个脚本只是给我们/开发
用 adb 快速装同一份 zip 的便捷入口，不改变刷入格式。
"""
import argparse
import os
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # agent/
OUT = os.path.join(ROOT, "out")
TMP = "/data/local/tmp/cxagent-install.zip"


def find_zip(explicit):
    if explicit:
        return os.path.abspath(explicit)
    preferred = os.path.join(OUT, "cxagent.zip")
    if os.path.isfile(preferred):
        return preferred
    zips = [os.path.join(OUT, f) for f in os.listdir(OUT)
            if f.startswith("cxagent") and f.endswith(".zip")] if os.path.isdir(OUT) else []
    zips = [p for p in zips if os.path.isfile(p)]
    if not zips:
        sys.exit("✗ 找不到模块 zip：先跑 `MSYS_NO_PATHCONV=1 sh agent/build.sh`，"
                 "再 `python agent/tools/pack_module.py` 打包")
    return max(zips, key=os.path.getmtime)


def adb(args, serial=None, timeout=180):
    cmd = ["adb"] + (["-s", serial] if serial else []) + args
    return subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8",
                          errors="replace", timeout=timeout)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--zip", help="模块 zip 路径（默认 agent/out/cxagent.zip 或最新 cxagent-*.zip）")
    ap.add_argument("--serial", help="多设备时指定 adb serial")
    ap.add_argument("--reboot", action="store_true", help="安装成功后自动 adb reboot")
    ap.add_argument("--dry-run", action="store_true", help="只打印将执行的命令")
    args = ap.parse_args()

    zip_path = find_zip(args.zip)
    if not os.path.isfile(zip_path):
        sys.exit("✗ zip 不存在: %s" % zip_path)
    size = os.path.getsize(zip_path)
    print("模块 zip: %s (%.2f MB)" % (os.path.relpath(zip_path), size / 1024 / 1024))

    if args.dry_run:
        print("adb push %s %s" % (zip_path, TMP))
        print("adb shell su -c 'ksud module install %s'" % TMP)
        print("adb shell su -c 'magisk --install-module %s'" % TMP)
        print("adb reboot  # 仅 --reboot 时")
        return

    dev = adb(["devices"])
    if "\tdevice" not in dev.stdout:
        sys.exit("✗ 没有已连接的 adb 设备：%s" % dev.stdout.strip())
    print("设备已连接")

    push = adb(["push", zip_path, TMP])
    if push.returncode != 0:
        sys.exit("✗ adb push 失败: %s" % (push.stderr or push.stdout).strip())
    print("已推送: %s" % TMP)

    installed = False
    for tool, shell in (
        ("KernelSU", "ksud module install '%s'" % TMP),
        ("Magisk", "magisk --install-module '%s'" % TMP),
    ):
        r = adb(["shell", "su", "-c", shell])
        out = ((r.stdout or "") + (r.stderr or "")).strip()
        if r.returncode == 0 and "error" not in out.lower():
            print("✓ 已通过 %s 安装" % tool)
            if out:
                print("  %s" % out.replace("\n", "\n  "))
            installed = True
            break
        print("✗ %s 安装失败（rc=%d）: %s" % (tool, r.returncode, out[:300]))

    if not installed:
        sys.exit("✗ 两种安装方式都失败；可在 KernelSU/Magisk 管理器里手动刷入")

    if args.reboot:
        print("重启中…")
        adb(["reboot"])
    else:
        print("提醒：zygisk 模块改动**需要重启**（或 KernelSU 标记的生效方式）才会加载；确认后自行重启。")


if __name__ == "__main__":
    main()
