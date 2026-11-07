#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把一代 app(LSPosed 模块) 的纯业务类"抄"进 agent/core（Zygisk 模块自有拷贝）。

背景：`agent/`（KSU/Zygisk 模块）与 `app/`（LSPosed 模块）是两个独立模块，
运行期互不加载；"复用"只指把源码抄进 Zygisk 模块自己的工程里编译。

本脚本只做两处改动，其余逐字节保留：
  1. `package com.yinshibai.chaoxingx.xposed;` -> `package cxagent.core;`
  2. 文件头加 3 行来源注释（含源提交 hash）

用法：
  python agent/tools/sync_core_sources.py          # 生成/更新 agent/core/src 下的拷贝
  python agent/tools/sync_core_sources.py --check  # 只检查是否与一代源码漂移（CI/闸门用）
"""
import pathlib
import re
import subprocess
import sys

ROOT = pathlib.Path(__file__).resolve().parents[2]  # agent/tools -> agent -> 仓库根
SRC_PKG = "com.yinshibai.chaoxingx.xposed"
DST_PKG = "cxagent.core"
FILES = [
    "UniversalAiClient.java",
    "CustomBodyTemplate.java",
]
APP_DIR = ROOT / "app/src/main/java/com/yinshibai/chaoxingx/xposed"
DST_DIR = ROOT / "agent/core/src/cxagent/core"


def git_short_for(rel_app_path: str) -> str:
    """该一代源文件**最后一次**被提交的 hash（不是仓库 HEAD——否则每次提交都会让拷贝变脏）。"""
    try:
        return subprocess.check_output(
            ["git", "-C", str(ROOT), "log", "-1", "--format=%h", "--", rel_app_path],
            text=True, encoding="utf-8",
        ).strip() or "unknown"
    except Exception:
        return "unknown"


def convert(name: str, sha: str) -> str:
    src = (APP_DIR / name).read_text(encoding="utf-8")
    if not src.startswith("package "):
        raise SystemExit(f"{name}: 不是预期的 Java 源（没有 package 行）")
    out = src.replace(f"package {SRC_PKG};", f"package {DST_PKG};", 1)
    header = (
        f"// ⚠️ 自动同步自 app/src/main/java/com/yinshibai/chaoxingx/xposed/{name}\n"
        f"//    源提交 {sha}；由 agent/tools/sync_core_sources.py 生成，勿手改（改一代源再同步）。\n"
        f"//    Zygisk 模块(agent/)的自有拷贝：两模块运行期互不加载，只共用这一份源码。\n"
    )
    return header + out


def normalize_provenance(s: str) -> str:
    """比较时忽略来源头里的提交号（换 commit 不算漂移）。"""
    return re.sub(r"//    源提交 \w+；", "//    源提交 X；", s)


def main() -> int:
    check = "--check" in sys.argv[1:]
    DST_DIR.mkdir(parents=True, exist_ok=True)
    bad = 0
    for name in FILES:
        app_rel = f"app/src/main/java/com/yinshibai/chaoxingx/xposed/{name}"
        want = convert(name, git_short_for(app_rel))
        path = DST_DIR / name
        if check:
            have = path.read_text(encoding="utf-8") if path.exists() else ""
            if normalize_provenance(have) != normalize_provenance(want):
                print(f"DRIFT: {path.relative_to(ROOT)}（一代源码已变，请重跑 sync）")
                bad += 1
            else:
                print(f"OK: {path.relative_to(ROOT)}")
        else:
            path.write_text(want, encoding="utf-8")
            print(f"synced: {path.relative_to(ROOT)}")
    if check:
        print("RESULT: " + ("PASS" if bad == 0 else "FAIL"))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
