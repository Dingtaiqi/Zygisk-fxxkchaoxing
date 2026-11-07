#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""闸门：把 `ai_pipeline.h` 里内嵌的 JS 模板抽出来做 `node --check`。

C 字符串转义写错（例如 JS 要 `\\n`、C 里只写 `\n`）编译期一声不吭，
到真机 `evaluateJavascript` 才回 null——2026-10-28 就这么踩过。这个闸门在电脑上兜住。
"""
import io
import json
import pathlib
import re
import subprocess
import sys

ROOT = pathlib.Path(__file__).resolve().parents[2]
HDR = ROOT / "agent/zygisk/src/ai_pipeline.h"
OUT = ROOT / "agent/core/out/jscheck"


def extract(src: str, name: str) -> str:
    m = re.search(name + r"\s*=(.*?);\n", src, re.S)
    if not m:
        raise SystemExit(f"没找到 {name}")
    parts = re.findall(r'"((?:[^"\\]|\\.)*)"', m.group(1))
    js = json.loads('"' + "".join(parts) + '"')
    if len(js) < 50:   # 抽空了也会 node --check 通过——闸门必须自己有区分能力
        raise SystemExit(f"{name} 抽出来只有 {len(js)} 字符，抽取规则失效")
    return js


def main() -> int:
    src = io.open(HDR, encoding="utf-8").read()
    names = sorted(set(re.findall(r"(AI_JS_[A-Z_]+_FMT)\s*=", src)))
    if not names:
        print("RESULT: FAIL —— ai_pipeline.h 里没找到 AI_JS_*_FMT")
        return 1
    OUT.mkdir(parents=True, exist_ok=True)
    bad = 0
    for name in names:
        js = extract(src, name).replace("%d", "0").replace("%s", "0,1")
        p = OUT / f"{name}.js"
        p.write_text(js, encoding="utf-8")
        r = subprocess.run(["node", "--check", str(p)], capture_output=True, text=True,
                           encoding="utf-8", errors="replace")
        ok = r.returncode == 0
        print(("OK   " if ok else "FAIL ") + f"{name} ({len(js)} 字符)")
        if not ok:
            bad += 1
            print((r.stdout or "") + (r.stderr or ""))
    print("RESULT: " + ("PASS" if bad == 0 else "FAIL"))
    return 0 if bad == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
