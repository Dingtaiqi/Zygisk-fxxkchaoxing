#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""从 app/src/main/cpp/native-lib.cpp 的 C 字符串里抽 AI 系统提示词，生成 SystemPrompt.java。

单一事实来源 = native-lib.cpp（一代 app 真正发给模型的那两份 prompt，12 题型契约）。
生成目标 = agent/core/out/gen/cxagent/core/SystemPrompt.java（构建产物，不入库）。

为什么从 C 源抽而不是用手抄：
  - 一代 prompt 改了（加题型/改格式），这里重跑一次就同步；
  - 避免"第二套契约"漂移（之前的 Zygisk 版就是手写了一套 4 题型的 prompt）。

用法：
  python agent/tools/gen_core_prompt.py
  python agent/tools/gen_core_prompt.py --out <path>
"""
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[2]  # agent/tools -> agent -> 仓库根
NATIVE = ROOT / "app/src/main/cpp/native-lib.cpp"
OUT_DEFAULT = ROOT / "agent/core/out/gen/cxagent/core/SystemPrompt.java"

FUNCS = [
    ("WITH_SEARCH", "Java_com_yinshibai_chaoxingx_xposed_ModuleMain_getSystemPromptNative"),
    ("NO_SEARCH", "Java_com_yinshibai_chaoxingx_xposed_ModuleMain_getSystemPromptNoSearchNative"),
]

C_ESCAPES = {"n": "\n", "t": "\t", "r": "\r", '"': '"', "\\": "\\", "'": "'"}


def extract_prompt(text: str, marker: str) -> str:
    """定位 marker 后 `const char* prompt = "...";` 语句，拼接其中所有 C 字符串字面量。"""
    i = text.find(marker)
    if i < 0:
        raise SystemExit(f"在 native-lib.cpp 里找不到 {marker}")
    j = text.find("const char* prompt", i)
    if j < 0:
        raise SystemExit(f"{marker} 之后找不到 'const char* prompt'")
    k = text.find("=", j)
    if k < 0:
        raise SystemExit(f"{marker} 的 prompt 赋值找不到 '='")

    chunks = []
    pos = k + 1
    n = len(text)
    while pos < n:
        ch = text[pos]
        if ch == ";":  # 语句结束
            break
        if ch == '"':  # 一个字符串字面量
            pos += 1
            buf = []
            while pos < n:
                c = text[pos]
                if c == "\\":
                    nxt = text[pos + 1] if pos + 1 < n else ""
                    buf.append(C_ESCAPES.get(nxt, "\\" + nxt))
                    pos += 2
                elif c == '"':
                    pos += 1
                    break
                else:
                    buf.append(c)
                    pos += 1
            chunks.append("".join(buf))
        elif text.startswith("//", pos):  # 行注释
            nl = text.find("\n", pos)
            pos = n if nl < 0 else nl
        elif text.startswith("/*", pos):  # 块注释
            end = text.find("*/", pos + 2)
            pos = n if end < 0 else end + 2
        else:
            pos += 1
    prompt = "".join(chunks)
    if not prompt:
        raise SystemExit(f"{marker} 的 prompt 解析为空")
    return prompt


def java_escape(s: str) -> str:
    out = []
    for ch in s:
        if ch == "\\":
            out.append("\\\\")
        elif ch == '"':
            out.append('\\"')
        elif ch == "\n":
            out.append("\\n")
        elif ch == "\r":
            out.append("\\r")
        elif ch == "\t":
            out.append("\\t")
        else:
            out.append(ch)
    return "".join(out)


def main() -> int:
    out = OUT_DEFAULT
    argv = sys.argv[1:]
    if "--out" in argv:
        out = pathlib.Path(argv[argv.index("--out") + 1])

    text = NATIVE.read_text(encoding="utf-8")
    prompts = [(name, extract_prompt(text, marker)) for name, marker in FUNCS]

    lines = [
        "// ⚠️ 生成物，勿手改：由 agent/tools/gen_core_prompt.py 从",
        "//    app/src/main/cpp/native-lib.cpp 的 C 字符串抽出（一代真正发给模型的 prompt）。",
        "package cxagent.core;",
        "",
        "/** 一代的两份系统提示词（12 题型 JSON 契约）。 */",
        "final class SystemPrompt {",
        "",
        "    private SystemPrompt() {",
        "    }",
        "",
    ]
    for name, prompt in prompts:
        native_name = "getSystemPromptNative" if name == "WITH_SEARCH" else "getSystemPromptNoSearchNative"
        lines.append(f"    /** 一代 {native_name}() 原文（{len(prompt)} 字符）。 */")
        lines.append(f"    static final String {name} =")
        lines.append(f'            "{java_escape(prompt)}";')
        lines.append("")
    lines.append("}")

    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text("\n".join(lines) + "\n", encoding="utf-8")
    for name, prompt in prompts:
        print(f"{name}: {len(prompt)} 字符")
    print(f"generated: {out.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
