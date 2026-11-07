#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把 agent/core/assets/flow/ 里的「作答后流程」JS 资产生成 Kotlin 源（AnswerFlowAssets.kt）。

为什么是"构建期生成 Kotlin 源"而不是运行时读文件：流程 JS 也要在**超星进程**里跑
（dex 由 C 头 IMDCL 装载），设备上没有"仓库路径"可读，所以 JS 必须编进 dex。生成
Kotlin 常量能保证资产仍以仓库里的 `agent/core/assets/flow/*.js` + `manifest.json` 为
**单一事实来源**（改 .js → 重跑构建 → 新常量），而不是在 Kotlin 里手抄第二份。

生成前的一致性校验（任何一条失败都 FAIL 并 exit 1，别让资产静默漂移）：
  1. manifest.json 的**资产键**集合 == 目录里的 *.js 集合（`x-` 前缀键是元数据——
     如 `x-embedded`：没有独立 JS 块、内嵌在作答资产里的 save 记录——不是资产，跳过）；
  2. manifest 里每个参数对应的 `__UPPER__` 占位符都在 JS 里出现；
  3. JS 里每个 `__UPPER__` 占位符都列在 manifest 的 params 里（不留未声明的洞）；
  4. manifest.chars == 实际 JS 字符数（防手改 .js 不同步 manifest）；
  5. manifest.kind ∈ {next, save, switch_sub}；modes 非空且都在 5 模式枚举里；
  6. 片段资产（`x-fragment: true`，例如 chapter_switch.js）允许是**语句片段**而不是
     `(function` 整块 —— 但 provenance 由 gen_flow_js.py 的 `--check` 负责（还原校验），
     本脚本只管"参数/字符数/kind/modes"一致。

用法：
  python agent/tools/gen_flow_assets.py             # 默认 out/gen/cxagent/core/AnswerFlowAssets.kt
  python agent/tools/gen_flow_assets.py --out <path>
  python agent/tools/gen_flow_assets.py --check [--out <path>]   # 只校验 + 比对已生成文件是否最新
  python agent/tools/gen_flow_assets.py --assets-dir <dir>       # 换一个资产目录（闸门用临时 fixture）
"""
import json
import pathlib
import re
import sys

ROOT = pathlib.Path(__file__).resolve().parents[2]  # agent/tools -> agent -> 仓库根
ASSETS = ROOT / "agent/core/assets/flow"
OUT_DEFAULT = ROOT / "agent/core/out/gen/cxagent/core/AnswerFlowAssets.kt"

PLACEHOLDER = re.compile(r"__([A-Z0-9_]+)__")
MODES = ("exam", "homework", "chapter", "quiz", "public")
KINDS = ("next", "save", "switch_sub")


def die(msg: str) -> None:
    print("RESULT: FAIL —— " + msg)
    sys.exit(1)


def kt_string(s: str) -> str:
    """把任意文本编成 Kotlin **普通**字符串字面量（含引号）。

    与 gen_answer_assets.py 的 kt_string 同一套转义（含 `$`：Kotlin 普通字符串里
    `$` 是模板前缀，必须写成 `\\$`）——JS 里的 `$` / `$(...)` 靠这一步保真。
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


def is_meta_key(name: str) -> bool:
    """manifest 的元数据键（`x-` 前缀，例如 `x-embedded`）= 不是资产/不是 .js 文件。"""
    return name.startswith("x-")


def load_assets(assets_dir: pathlib.Path, manifest_path: pathlib.Path):
    """读 manifest + *.js，做一致性校验，返回 (manifest, [(name, js, params, kind, modes)], 合计字符数)。

    `manifest` 是**过滤掉 `x-` 元数据键**后的资产字典（生成物只认资产）。
    """
    if not manifest_path.is_file():
        die("缺 %s" % manifest_path)
    raw = json.loads(manifest_path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict) or not raw:
        die("%s 不是非空 JSON 对象" % manifest_path)
    manifest = {k: v for k, v in raw.items() if not is_meta_key(k)}
    for k, v in raw.items():
        if is_meta_key(k) and not isinstance(v, (dict, list)):
            die("%s 的元数据键 %s 必须是对象/数组（元数据不生成代码）" % (manifest_path, k))

    on_disk = {p.name for p in assets_dir.glob("*.js")}
    missing = sorted(set(manifest) - on_disk)
    extra = sorted(on_disk - set(manifest))
    if missing:
        die("manifest 里有、目录里没有的资产: %s" % missing)
    if extra:
        die("目录里有、manifest 里没有的资产: %s（先跑 gen_flow_js.py 更新 manifest）" % extra)

    assets = []
    total_chars = 0
    for name in manifest:  # JSON 对象保留插入顺序 -> 生成物顺序稳定
        info = manifest[name]
        if not isinstance(info, dict) or "params" not in info:
            die("manifest[%s] 缺 params" % name)
        for key in ("source", "line", "chars", "kind", "modes", "purpose"):
            if key not in info:
                die("manifest[%s] 缺 %s（重跑 gen_flow_js.py）" % (name, key))
        kind = info["kind"]
        if kind not in KINDS:
            die("manifest[%s].kind=%r 不在 %s 里" % (name, kind, list(KINDS)))
        modes = list(info["modes"])
        if not modes:
            die("manifest[%s].modes 为空" % name)
        unknown_modes = [m for m in modes if m not in MODES]
        if unknown_modes:
            die("manifest[%s].modes 有未知模式: %s" % (name, unknown_modes))
        if not str(info["purpose"]).strip():
            die("manifest[%s].purpose 为空" % name)

        path = assets_dir / name
        js = path.read_text(encoding="utf-8")
        params = list(info["params"])
        if len(set(params)) != len(params):
            die("%s: manifest params 有重复: %s" % (name, params))
        if int(info["chars"]) != len(js):
            die("%s: manifest.chars=%s 实际=%d（.js 与 manifest 不同步？重跑 gen_flow_js.py）"
                % (name, info["chars"], len(js)))

        declared = {p.upper() for p in params}
        found = {m.group(1) for m in PLACEHOLDER.finditer(js)}
        if found - declared:
            die("%s: JS 里有未在 manifest params 声明的占位符: %s"
                % (name, sorted(found - declared)))
        if declared - found:
            die("%s: manifest params 里的占位符在 JS 里没出现: %s"
                % (name, sorted(declared - found)))
        assets.append((name, js, params, kind, modes))
        total_chars += len(js)
    return manifest, assets, total_chars


def generate(assets, total_chars: int) -> str:
    kind_count = {}
    for _name, _js, _params, kind, _modes in assets:
        kind_count[kind] = kind_count.get(kind, 0) + 1
    kind_desc = ", ".join("%s=%d" % (k, kind_count[k]) for k in KINDS if k in kind_count)
    lines = [
        "// ⚠️ 生成物，勿手改：由 agent/tools/gen_flow_assets.py 从仓库资产生成。",
        "//    单一事实来源 = agent/core/assets/flow/manifest.json + 同目录 *.js；",
        "//    改资产后重跑构建（或 python agent/tools/gen_flow_assets.py）。",
        "//    本文件 = 构建产物（agent/core/out/ 已被 .gitignore 忽略），不提交。",
        "package cxagent.core",
        "",
        "/**",
        " * 作答后流程 JS 资产（由 agent/tools/gen_flow_assets.py 构建期生成）。",
        " *",
        " * - 键 = 资产文件名（`agent/core/assets/flow/` 下的 `.js`）；",
        " * - [Asset.params] = manifest.json 里声明的参数名（JS 占位符 = `__` + 参数名大写 + `__`）；",
        " * - [Asset.kind] = 用途：next=翻题 / save=保存 / switch_sub=子题切换；",
        " * - [Asset.modes] = 该资产适用的页面模式（exam/homework/chapter/quiz/public）；",
        " * - 选资产 + 填充占位符的逻辑在 [AnswerFlow]，本对象只存常量。",
        " *",
        " * ⚠️ 不要手改本文件，也不要把 JS 手抄进 Kotlin —— 改仓库里的 .js 再重跑构建。",
        " */",
        "object AnswerFlowAssets {",
        "",
        "    /** 一个作答后流程 JS 资产：脚本文本 + manifest 声明的参数/用途/适用模式。 */",
        "    class Asset(",
        "        val name: String,",
        "        val js: String,",
        "        val params: List<String>,",
        "        val kind: String,",
        "        val modes: List<String>",
        "    )",
        "",
        "    // 资产数 = %d（%s），JS 合计 %d 字符；顺序 = manifest 顺序。"
        % (len(assets), kind_desc, total_chars),
        "    // AGENTS.md 的规矩：object 的 <clinit> 里只放字面量，map/Asset 构造放 by lazy，",
        "    // 免得以后有人往初始化里加解析/IO（一抛异常整个 object 连方法一起不可用）。",
        "    val js: Map<String, Asset> by lazy {",
        "        linkedMapOf(",
    ]
    for i, (name, js, params, kind, modes) in enumerate(assets):
        sep = "," if i != len(assets) - 1 else ""
        lines.append("            %s to Asset(" % kt_string(name))
        lines.append("                %s," % kt_string(name))
        lines.append("                %s," % kt_string(js))
        if params:
            lines.append("                listOf(%s)," % ", ".join(kt_string(p) for p in params))
        else:
            lines.append("                emptyList(),")
        lines.append("                %s," % kt_string(kind))
        lines.append("                listOf(%s)" % ", ".join(kt_string(m) for m in modes))
        lines.append("            )%s" % sep)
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
    assets_dir = ASSETS
    if "--assets-dir" in argv:
        assets_dir = pathlib.Path(argv[argv.index("--assets-dir") + 1])
        if not assets_dir.is_absolute():
            assets_dir = ROOT / assets_dir
    manifest_path = assets_dir / "manifest.json"

    _manifest, assets, total_chars = load_assets(assets_dir, manifest_path)
    text = generate(assets, total_chars)
    try:
        rel_out = out.relative_to(ROOT).as_posix()
    except ValueError:
        rel_out = str(out)
    if check:
        old = out.read_text(encoding="utf-8") if out.is_file() else None
        if old != text:
            print("STALE: %s（资产已变，请重跑 gen_flow_assets.py）" % rel_out)
            print("RESULT: FAIL")
            return 1
        print("OK: %s（%d 个资产 / %d 字符）" % (rel_out, len(assets), total_chars))
        print("RESULT: PASS")
        return 0

    out.parent.mkdir(parents=True, exist_ok=True)
    # newline="\n"：生成物跨平台逐字节一致（Windows 默认会写 CRLF）。
    with open(out, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)
    print("[gen_flow_assets] assets=%d chars=%d assets_dir=%s out=%s (%d bytes)"
          % (len(assets), total_chars, assets_dir, rel_out, len(text)))
    for name, js, params, kind, modes in assets:
        print("  %s kind=%s js=%dchars params=%s modes=%s"
              % (name, kind, len(js), params, ",".join(modes)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
