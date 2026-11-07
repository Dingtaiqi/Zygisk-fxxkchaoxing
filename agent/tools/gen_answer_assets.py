#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把 agent/core/assets/answer/ 里的作答 JS 资产生成成 Kotlin 源（AnswerAssets.kt）。

为什么是"构建期生成 Kotlin 源"，而不是运行时读文件：
  作答 JS 要在**超星进程**里跑（dex 由 C 头 IMDCL 装载），设备上没有"仓库路径"可读，
  所以 JS 必须编进 dex。生成 Kotlin 常量可以保证资产仍然以仓库里的
  `agent/core/assets/answer/*.js` + `manifest.json` 为**单一事实来源**
  （改 .js → 重跑构建 → 新常量），而不是在 Kotlin 里手抄第二份。

生成前的一致性校验（任何一条失败都 FAIL 并 exit 1，别让资产静默漂移）：
  1. manifest.json 的键集合 == 目录里的 *.js 集合；
  2. manifest 里每个参数对应的 `__UPPER__` 占位符都在 JS 里出现；
  3. JS 里每个 `__UPPER__` 占位符都列在 manifest 的 params 里（不留未声明的洞）；
  4. manifest.chars == 实际 JS 字符数（防手改 .js 不同步 manifest）。

用法：
  python agent/tools/gen_answer_assets.py             # 默认 out/gen/cxagent/core/AnswerAssets.kt
  python agent/tools/gen_answer_assets.py --out <path>
  python agent/tools/gen_answer_assets.py --check     # 只校验 + 比对已生成文件是否最新
"""
import json
import pathlib
import re
import sys

ROOT = pathlib.Path(__file__).resolve().parents[2]  # agent/tools -> agent -> 仓库根
ASSETS = ROOT / "agent/core/assets/answer"
MANIFEST = ASSETS / "manifest.json"
OUT_DEFAULT = ROOT / "agent/core/out/gen/cxagent/core/AnswerAssets.kt"

PLACEHOLDER = re.compile(r"__([A-Z0-9_]+)__")


def die(msg: str) -> None:
    print(f"RESULT: FAIL —— {msg}")
    sys.exit(1)


def kt_string(s: str) -> str:
    """把任意文本编成 Kotlin **普通**字符串字面量（含引号）。

    注意转义 `$`：Kotlin 普通字符串里 `$` 是模板前缀，必须写成 `\\$`；
    JS 里大量出现的 `$` / `$(...)` / `.find(...)` 都靠这一步保真。
    """
    out = []
    for ch in s:
        o = ord(ch)
        if ch == "\\":
            out.append("\\\\")
        elif ch == '"':
            out.append('\\"')
        elif ch == "$":
            out.append("\\$")
        elif ch == "\n":
            out.append("\\n")
        elif ch == "\r":
            out.append("\\r")
        elif ch == "\t":
            out.append("\\t")
        elif ch == "\b":
            out.append("\\b")
        elif ch == "\f":
            out.append("\\f")
        elif o < 0x20:
            out.append("\\u%04x" % o)
        else:
            out.append(ch)
    return '"' + "".join(out) + '"'


def load_assets():
    """读 manifest + *.js，做一致性校验，返回 [(name, js, params)]（manifest 顺序）。"""
    if not MANIFEST.is_file():
        die(f"缺 {MANIFEST.relative_to(ROOT)}")
    manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))
    if not isinstance(manifest, dict) or not manifest:
        die(f"{MANIFEST.relative_to(ROOT)} 不是非空 JSON 对象")

    on_disk = {p.name for p in ASSETS.glob("*.js")}
    missing = sorted(set(manifest) - on_disk)
    extra = sorted(on_disk - set(manifest))
    if missing:
        die(f"manifest 里有、目录里没有的资产: {missing}")
    if extra:
        die(f"目录里有、manifest 里没有的资产: {extra}（先跑 gen_answer_js.py 更新 manifest）")

    assets = []
    total_chars = 0
    for name in manifest:  # JSON 对象保留插入顺序 -> 生成物顺序稳定
        info = manifest[name]
        if not isinstance(info, dict) or "params" not in info:
            die(f"manifest[{name}] 缺 params")
        path = ASSETS / name
        js = path.read_text(encoding="utf-8")
        params = list(info["params"])
        if len(set(params)) != len(params):
            die(f"{name}: manifest params 有重复: {params}")
        if "chars" in info and int(info["chars"]) != len(js):
            die(f"{name}: manifest.chars={info['chars']} 实际={len(js)}"
                f"（.js 与 manifest 不同步？重跑 gen_answer_js.py）")

        declared = {p.upper() for p in params}
        found = {m.group(1) for m in PLACEHOLDER.finditer(js)}
        if found - declared:
            die(f"{name}: JS 里有未在 manifest params 声明的占位符: {sorted(found - declared)}")
        if declared - found:
            die(f"{name}: manifest params 里的占位符在 JS 里没出现: {sorted(declared - found)}")
        assets.append((name, js, params))
        total_chars += len(js)
    return manifest, assets, total_chars


def generate(manifest, assets, total_chars: int) -> str:
    names = ", ".join(a[0] for a in assets)
    lines = [
        "// ⚠️ 生成物，勿手改：由 agent/tools/gen_answer_assets.py 从仓库资产生成。",
        "//    单一事实来源 = agent/core/assets/answer/manifest.json + 同目录 *.js；",
        "//    改资产后重跑构建（或 python agent/tools/gen_answer_assets.py）。",
        f"//    本文件 = 构建产物（agent/core/out/ 已被 .gitignore 忽略），不提交。",
        "package cxagent.core",
        "",
        "/**",
        " * 作答 JS 资产（由 agent/tools/gen_answer_assets.py 构建期生成）。",
        " *",
        " * - 键 = 资产文件名（`agent/core/assets/answer/` 下的 `.js`）；",
        " * - [Asset.params] = manifest.json 里声明的参数名（JS 占位符 = `__` + 参数名大写 + `__`）；",
        " * - 选择资产 + 填充占位符的逻辑在 [AnswerScripts]，本对象只存常量。",
        " *",
        " * ⚠️ 不要手改本文件，也不要把 JS 手抄进 Kotlin —— 改仓库里的 .js 再重跑构建。",
        " */",
        "object AnswerAssets {",
        "",
        "    /** 一个作答 JS 资产：脚本文本 + manifest 声明的参数名。 */",
        "    class Asset(val name: String, val js: String, val params: List<String>)",
        "",
        f"    // 资产数 = {len(assets)}，JS 合计 {total_chars} 字符；顺序 = manifest 顺序。",
        "    // AGENTS.md 的规矩：object 的 <clinit> 里只放字面量，map/Asset 构造放 by lazy，",
        "    // 免得以后有人往初始化里加解析/IO（一抛异常整个 object 连方法一起不可用）。",
        "    val js: Map<String, Asset> by lazy {",
        "        linkedMapOf(",
    ]
    for i, (name, js, params) in enumerate(assets):
        sep = "," if i != len(assets) - 1 else ""
        lines.append(f"            {kt_string(name)} to Asset(")
        lines.append(f"                {kt_string(name)},")
        lines.append(f"                {kt_string(js)},")
        if params:
            plist = ", ".join(kt_string(p) for p in params)
            lines.append(f"                listOf({plist})")
        else:
            lines.append("                emptyList()")
        lines.append(f"            ){sep}")
    lines += [
        "        )",
        "    }",
        "}",
        "",
    ]
    return "\n".join(lines)


def main() -> int:
    argv = sys.argv[1:]
    check = "--check" in argv
    out = OUT_DEFAULT
    if "--out" in argv:
        out = pathlib.Path(argv[argv.index("--out") + 1])
        if not out.is_absolute():
            out = ROOT / out

    manifest, assets, total_chars = load_assets()
    text = generate(manifest, assets, total_chars)
    rel_out = out.relative_to(ROOT) if out.is_relative_to(ROOT) else out
    if check:
        old = out.read_text(encoding="utf-8") if out.is_file() else None
        if old != text:
            print(f"STALE: {rel_out}（资产已变，请重跑 gen_answer_assets.py）")
            print("RESULT: FAIL")
            return 1
        print(f"OK: {rel_out}（{len(assets)} 个资产 / {total_chars} 字符）")
        print("RESULT: PASS")
        return 0

    out.parent.mkdir(parents=True, exist_ok=True)
    # newline="\n"：生成物跨平台逐字节一致（Windows 默认会写 CRLF）。
    with open(out, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)
    print(f"[gen_answer_assets] assets={len(assets)} chars={total_chars} "
          f"out={rel_out} ({len(text)} bytes)")
    for name, js, params in assets:
        print(f"  {name} js={len(js)}chars params={params}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
