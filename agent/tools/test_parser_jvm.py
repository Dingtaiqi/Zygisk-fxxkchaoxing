#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""读题 parser 的桌面 JVM 闸门（不依赖 Android/设备/超星）。

用真的 org.json + jsoup 跑 `QuestionParser.parseHtml`：
  python agent/tools/test_parser_jvm.py                    # 内建合成样本（断言 ok + mode）
  python agent/tools/test_parser_jvm.py <page.html>...     # 额外真实页面（只打印）
  python agent/tools/test_parser_jvm.py --dir <dir>        # 目录语料（递归 *.html，打印 + 汇总）
"""
import json
import pathlib
import shutil
import subprocess
import sys

ROOT = pathlib.Path(__file__).resolve().parents[2]  # agent/tools -> agent -> 仓库根
LIBS = ROOT / "agent/core/libs"
TEST = ROOT / "agent/core/test"
SRC = ROOT / "agent/core/src/cxagent/core/QuestionParser.java"
SAMPLES = ROOT / "agent/core/samples"
OUT = ROOT / "agent/core/out/jvm-test"
JSOUP = LIBS / "jsoup-1.17.2.jar"
JSON_JAR = LIBS / "json-20240303.jar"

EXPECTED = {
    "page_quiz.html": "随堂练习",
    "page_homework.html": "作业",
}


def run(cmd):
    return subprocess.run([str(c) for c in cmd], capture_output=True, text=True,
                          encoding="utf-8", errors="replace")


def main() -> int:
    args = sys.argv[1:]
    if args and args[0] == "--dir":
        if len(args) < 2:
            print("用法: test_parser_jvm.py --dir <目录>")
            return 2
        corpus = [p for p in pathlib.Path(args[1]).rglob("*.html")]
        extra = []
    else:
        corpus = []
        extra = [pathlib.Path(a) for a in args]

    for jar in (JSOUP, JSON_JAR):
        if not jar.is_file():
            print(f"RESULT: FAIL —— 缺 {jar.relative_to(ROOT)}")
            return 1
    if OUT.exists():
        shutil.rmtree(OUT)
    classes = OUT / "classes"
    classes.mkdir(parents=True, exist_ok=True)
    sep = ";" if sys.platform.startswith("win") else ":"
    cp = f"{JSOUP}{sep}{JSON_JAR}"
    sources = [TEST / "android/util/Log.java", TEST / "cxagent/core/DesktopTest.java", SRC]
    r = run(["javac", "-encoding", "UTF-8", "-cp", cp, "-d", classes] + sources)
    if r.returncode != 0:
        print("javac 失败：\n" + (r.stdout or "") + (r.stderr or ""))
        print("RESULT: FAIL")
        return 1

    def parse(html: pathlib.Path):
        out = OUT / (html.stem + ".json")
        r = run(["java", "-Dfile.encoding=UTF-8", "-cp", f"{classes}{sep}{cp}",
                 "cxagent.core.DesktopTest", html, out])
        if r.returncode != 0 or not out.is_file():
            return None, (r.stdout or "") + (r.stderr or "")
        return json.loads(out.read_text(encoding="utf-8")), ""

    if corpus:
        ok = bad = 0
        for html in sorted(corpus):
            res, err = parse(html)
            if res is None:
                print(f"FAIL {html.name}: 调用失败 {err.strip()[:200]}")
                bad += 1
                continue
            q = res.get("question", {}) if isinstance(res, dict) else {}
            if res.get("ok") is not True:
                print(f"FAIL {html.name}: ok=False reason={res.get('reason')}")
                bad += 1
                continue
            ok += 1
            print(f"OK   {html.name}: mode={res.get('mode')} "
                  f"type={q.get('question_type') or q.get('type')} "
                  f"stem={str(q.get('stem'))[:40]!r}")
        print(f"RESULT: {'PASS' if bad == 0 else 'FAIL'}  ok={ok} bad={bad} total={len(corpus)}")
        return 0 if bad == 0 else 1

    bad = 0
    for html in sorted(SAMPLES.glob("*.html")):
        res, err = parse(html)
        if res is None:
            print(f"FAIL {html.name}: {err.strip()[:300]}")
            bad += 1
            continue
        want_mode = EXPECTED.get(html.name)
        ok = res.get("ok") is True
        mode_ok = want_mode is None or res.get("mode") == want_mode
        if not (ok and mode_ok):
            print(f"FAIL {html.name}: ok={res.get('ok')} mode={res.get('mode')} 期望={want_mode}")
            bad += 1
            continue
        q = res.get("question", {})
        print(f"OK   {html.name}: mode={res.get('mode')} "
              f"type={q.get('question_type') or q.get('type')} stem={str(q.get('stem'))[:30]!r}")

    for html in extra:
        res, err = parse(html)
        if res is None:
            print(f"INFO {html.name}: 解析调用失败 {err.strip()[:200]}")
            continue
        q = res.get("question", {}) if isinstance(res, dict) else {}
        print(f"INFO {html.name}: ok={res.get('ok')} mode={res.get('mode')} "
              f"type={q.get('question_type') or q.get('type')} stem={str(q.get('stem'))[:60]!r}")

    print("RESULT: " + ("PASS" if bad == 0 else "FAIL"))
    return 0 if bad == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
