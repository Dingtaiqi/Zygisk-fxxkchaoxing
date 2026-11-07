#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""从一代 LSPosed 模块的 ModuleMain.java 抽内嵌 JS → agent 自己的 js 资产（v2）。

一代没有独立 .js；JS 由 Java 字符串字面量 + Java 变量拼接而成，例如：
    String js = "(function(){\\n" + "var targetIndices = " + indicesJson + ";\\n" + ...
本脚本把整条拼接语句还原：字面量原样拼接，Java 变量替换为 __NAME__ 占位符，
参数清单写进 manifest.json。资产入库（单一事实来源 = 一代源码，--check 防漂移）。

用法: python agent/tools/gen_answer_js.py [--check]
"""
import io
import json
import pathlib
import re
import sys

ROOT = pathlib.Path(__file__).resolve().parents[2]
SRC = ROOT / "app/src/main/java/com/yinshibai/chaoxingx/xposed/ModuleMain.java"
DST = ROOT / "agent/core/assets/answer"
MANIFEST = DST / "manifest.json"

IDENT = re.compile(r"[A-Za-z_$][A-Za-z0-9_$]*")


def read_java_literal(text: str, i: int):
    """text[i] == '"'，返回 (解码后的字符串, 结束位置)。"""
    assert text[i] == '"'
    j = i + 1
    out = []
    while j < len(text):
        c = text[j]
        if c == "\\":
            e = text[j + 1]
            if e == "n":
                out.append("\n")
            elif e == "t":
                out.append("\t")
            elif e == "r":
                out.append("\r")
            elif e == "b":
                out.append("\b")
            elif e == "f":
                out.append("\f")
            elif e == "u":
                out.append(chr(int(text[j + 2:j + 6], 16)))
                j += 4
            else:
                out.append(e)   # \" \\ \' \/
            j += 2
            continue
        if c == '"':
            return "".join(out), j + 1
        out.append(c)
        j += 1
    raise ValueError("unterminated literal")


def extract_js(text: str, start: int):
    """从 start（第一个字面量）开始吃一条拼接语句，返回 (js, params, end)。

    拼接块里允许夹 Java 注释（行注释 `//` 或块注释 `/* */`）——一代源码里就有，
    例如 ModuleMain.java:11562 的 `// iframe穿透查找章节测验容器` 就夹在单选 JS 的
    两条字符串之间。注释不是 JS 内容：**跳过它继续拼接**，既不拼进 JS，也不能当成
    「不是字符串/加号」而提前结束（11559 那段单选 JS 以前就是这么被截断、进而被
    400 字符阈值过滤掉的）。
    """
    i = start
    js = []
    params = []
    while i < len(text):
        c = text[i]
        if c in " \t\r\n":
            i += 1
            continue
        # Java 注释：跳过（注意先判断注释，再判断其它符号；字符串内部的 "//" 不受影响，
        # 因为字面量是一整段读走的）。
        if text.startswith("//", i):
            j = text.find("\n", i + 2)
            i = len(text) if j < 0 else j + 1
            continue
        if text.startswith("/*", i):
            j = text.find("*/", i + 2)
            if j < 0:
                raise ValueError("拼接块里的块注释未闭合（/* 没有配对的 */）")
            i = j + 2
            continue
        if c == '"':
            s, i = read_java_literal(text, i)
            js.append(s)
            continue
        if c == "+":
            i += 1
            continue
        if c == ";":
            return "".join(js), params, i + 1
        m = IDENT.match(text, i)
        if m:
            name = m.group(0)
            js.append("__" + name.upper() + "__")
            params.append(name)
            i = m.end()
            continue
        return "".join(js), params, i   # 无法识别（正常不会发生），提前结束
    return "".join(js), params, i


def collect_blocks(src: str):
    """找出所有含 "(function" 的拼接语句，返回 [(起始行号, js, params)]。"""
    blocks = []
    pos = 0
    while True:
        k = src.find('"(function', pos)
        if k < 0:
            break
        line_no = src.count("\n", 0, k) + 1
        js, params, end = extract_js(src, k)
        if len(js) > 400:
            blocks.append((line_no, js, params))
        pos = max(end, k + 1)
    return blocks


def guess_kind(js: str) -> str:
    modes = []
    if "isChapterTest" in js or "Py-mian1.singleQuesId" in js:
        modes.append("chapter")
    if "isExamMode" in js or "ans-cc-exam" in js:
        modes.append("exam")
    if "isPublicCourseMode" in js:
        modes.append("public")
    if "isQuizMode" in js or "vm.quizList" in js:
        modes.append("quiz")
    if not modes:
        modes.append("homework")
    types = []
    for t in ("multi", "single", "judge", "blank", "short", "reading", "listening",
              "cloze", "sorting", "matching", "shared", "accounting", "speaking"):
        if re.search(t, js, re.I):
            types.append(t)
    return "_".join(modes) + "__" + ("_".join(types[:3]) if types else "misc")


def main() -> int:
    check = "--check" in sys.argv[1:]
    src = io.open(SRC, encoding="utf-8").read()
    blocks = collect_blocks(src)
    if len(blocks) < 5:
        print(f"RESULT: FAIL —— 只抽到 {len(blocks)} 块（抽取规则失效）")
        return 1
    DST.mkdir(parents=True, exist_ok=True)
    manifest = {}
    bad = 0
    total = 0
    for line_no, js, params in blocks:
        name = f"{line_no:05d}_{guess_kind(js)}.js"
        total += len(js)
        manifest[name] = {"source": "ModuleMain.java", "line": line_no,
                          "chars": len(js), "params": params}
        if check:
            p = DST / name
            old = io.open(p, encoding="utf-8").read() if p.is_file() else None
            if old != js:
                print(f"DRIFT {name}")
                bad += 1
        else:
            io.open(DST / name, "w", encoding="utf-8").write(js)
    if not check:
        io.open(MANIFEST, "w", encoding="utf-8").write(
            json.dumps(manifest, ensure_ascii=False, indent=2) + "\n")
    print(f"blocks={len(blocks)} chars={total} dest={DST.relative_to(ROOT)}")
    for name, info in manifest.items():
        print(f"  {name} line={info['line']} chars={info['chars']} params={info['params']}")
    print("RESULT: " + ("PASS" if bad == 0 else "FAIL"))
    return 0 if bad == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
