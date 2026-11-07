#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""从一代 ModuleMain.java 抽「作答后模式业务流」JS -> agent/core/assets/flow/*.js。

一代作答后流程里**独立成块**的 JS 只有一段（整块抽）：
  - `autoClickNextQuestion()` 的自动下一题 JS：依次点 `#nextQuestion` ->
    `#topreview2` -> `[onclick*=getTheNextQuestion]`；**5 种页面模式共用同一段**
    （谁在页面上就点谁），所以 `modes` 写全 5 个。

第二切片是**片段抽取**（不是整块）：章节测验/复合题型里"切到第 N 个子题"没有独立
`(function` 块，它是阅读理解作答 JS 循环里的连续 5 条语句（`$('.slidescroll').hide()` …
`$('.readListNav .swiper-slide').eq(i).trigger('tap')`）。这类只允许：
  - **逐字切片**：从一代 Java 字符串拼接里按起止标记取连续字面量（解码后逐字节保留，
    含缩进/换行），不增删一个字符；
  - **循环变量参数化**：把切片里的 JS 循环变量 `i` 换成 `__INDEX__`（这是唯一允许的文本改动）；
  - **provenance 逆还原校验**：把 `__INDEX__` 换回 `i` 必须与源码切片**逐字节相同**；
  - **绝不手写 wrapper/新语句**（那等于写第二套 JS）。所以 `chapter_switch.js` 是
    "语句序列片段"，不是 `(function(){…})()` 整块 —— 能直接 `evaluateJavascript`。

保存（save）**没有可独立抽出的片段**：逐子题保存只有阅读理解的
`if (qid && typeof readComprehensionSetAnswer === 'function') readComprehensionSetAnswer(qid);`，
依赖循环上游的 `qid`，抽出来必须补参数/wrapper ⇒ 按铁律不抽，记进 manifest 顶层的
`x-embedded`（`save.chapter`），AnswerFlow.save() 继续返回 `NO_FLOW:<mode>`。

本脚本做四件事：
  1. 按 `FLOW_BLOCKS` 锚点（方法名）抽整条 `(function` 拼接块；按 `FLOW_FRAGMENTS`
     的锚点 + 起止标记抽片段（Java 变量 -> `__NAME__` 占位符 / JS 循环变量 -> 占位符，
     复用 gen_answer_js.py 的抽取器，保证与作答资产同一套规则）；
  2. 写 `agent/core/assets/flow/*.js` + `manifest.json`（source 行号/字符数/params/
     kind/modes/purpose；片段资产多 `x-fragment` / `x-embedded`；顶层 `x-embedded` 记
     "没有独立块、内嵌在作答资产里"的 save）；
    该目录由本脚本全权管理（陈旧 .js 会被删掉；`x-` 前缀的键是元数据，不是资产）；
  3. 审计：凡是出现「作答后流程标识」（翻题/保存/子题切换）的 `(function` 块，
     必须要么是本脚本抽出的 flow 块、要么在 `assets/answer/manifest.json` 里
     （= 已作为作答 JS 资产入库）。否则 FAIL —— 一代新增了独立 flow 块而这里漏抽。
  4. 片段 provenance：每次生成/`--check` 都做"`__INDEX__` → `i` 还原后逐字节等于
     源码切片"的校验，防手改切片（手改一定还原不回源码）。

用法: python agent/tools/gen_flow_js.py [--check]
      --check 只校验（资产/manifest 与一代源码一致、provenance 通过、审计通过），不改文件。
"""
import collections
import io
import json
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[2]  # agent/tools -> agent -> 仓库根
TOOLS = ROOT / "agent/tools"
sys.path.insert(0, str(TOOLS))
import gen_answer_js as answer_js  # noqa: E402  （复用同一套 Java 字符串拼接块抽取器）

SRC_REL = "app/src/main/java/com/yinshibai/chaoxingx/xposed/ModuleMain.java"
SRC = ROOT / SRC_REL
DST = ROOT / "agent/core/assets/flow"
MANIFEST = DST / "manifest.json"
ANSWER_MANIFEST = ROOT / "agent/core/assets/answer/manifest.json"

# 5 种页面模式（与 AnswerScripts / QuestionParser 的 mode 枚举一致；中文别名在 Kotlin 侧统一）。
MODES = ["exam", "homework", "chapter", "quiz", "public"]
# flow 资产的用途分类：next=翻题 / save=保存 / switch_sub=章节测验子题切换。
KINDS = ("next", "save", "switch_sub")
# manifest 里的元数据键前缀（不是资产文件；gen_flow_assets.py / test_flow_jvm.py 都会跳过）。
META_PREFIX = "x-"

# 每个要抽的**整块**：锚点 = 一代源码里的方法签名（不要写死行号：行号会随一代改动漂移）。
# `must_contain` 是抽取后的硬校验，防「锚点还在但方法体被换成别的东西」。
FLOW_BLOCKS = [
    dict(
        name="next_question.js",
        kind="next",
        anchor="private void autoClickNextQuestion(WebView webView)",
        must_contain=("getTheNextQuestion", "nextQuestion", "topreview2"),
        modes=list(MODES),
        purpose="自动下一题（作答后翻题）：依次点 #nextQuestion / #topreview2 / "
                "[onclick*=getTheNextQuestion]；考试/作业/章节测验/随堂/公网 通用",
    ),
]

# 每个要抽的**片段**（逐字切片 + 循环变量参数化；见模块 docstring）。
# 锚点 = 该片段所在分支的 Java 源码串（稳定、唯一）；start/end_marker = 片段首/末语句
# （在**解码后的 JS**里匹配；起止所在的 Java 字符串字面量会被完整解码，逐字节进资产）。
FLOW_FRAGMENTS = [
    dict(
        name="chapter_switch.js",
        kind="switch_sub",
        # 片段宿主分支：阅读理解作答 JS（复合题型的新格式 swiper 子题）
        anchor='case "reading_comprehension": {',
        start_marker="$('.slidescroll').hide();",
        end_marker="$('.readListNav .swiper-slide').eq(i).trigger('tap');",
        # (JS 局部循环变量, 占位符参数名)
        js_param=("i", "index"),
        param_occurrences=3,  # eq(i) 出现 3 次；源码变化会让这个断言先红
        must_contain=(".slidescroll", ".readListNav", "trigger('tap')", "__INDEX__"),
        modes=["chapter"],
        purpose="章节测验子题切换（切到第 N 个子题）：把 div.swiper-slide.slidescroll 的"
                "第 N 个 show 出来、同步 readListNav 高亮并 trigger('tap')；逐字切片自阅读理解"
                "作答 JS 的循环（i->__INDEX__），普通章节测验题型页面无 swiper ⇒ 无害 no-op",
        embedded_note="这段 swiper 子题切换原始实现内嵌在阅读理解作答资产（12013）的循环里；"
                      "完形填空（12365）/听力·共用选项（12708）用 style.display 版本，实现不同、未抽；"
                      "章节测验普通题型（单/多选/判断/填空）是单页内联容器，无 swiper ⇒ 本片段为无害 no-op，"
                      "子题定位靠作答 JS 的 currentQuestionIndex 参数（ctContainers[questionIndex]）",
    ),
]

# 没有独立块、内嵌在作答资产里的 save：`x-embedded.save.chapter`（生成时逐条校验）。
# 逐子题保存 = 阅读理解循环里的 readComprehensionSetAnswer(qid)（12090-12092）。
SAVE_EMBEDDED = dict(
    marker="readComprehensionSetAnswer",
    start_marker="if (qid && typeof readComprehensionSetAnswer",
    note="逐子题保存 readComprehensionSetAnswer(qid) 内嵌在阅读理解作答 JS 的循环里"
         "（qid 来自循环上游的 document.querySelector('input[name=questionId]')），"
         "抽成独立 flow 资产必须补 __QID__ 参数/handler wrapper = 手写第二套 JS，"
         "按铁律不抽 ⇒ AnswerFlow.save('chapter') 返回 NO_FLOW:chapter（作答 JS 自身已保存）。"
         "后续方案（需 Lead 决定）：允许'参数化 wrapper'后从作答资产切出，"
         "或在 C 壳侧把 qid 当参数传入 saveJs。",
)

# 「作答后流程」标识 -> 哪个环节。用于审计：这些标识若出现在 `(function` 块里，
# 该块必须已经是我们抽出的 flow 块，或已作为作答资产入库（内嵌在作答 JS 里）。
EMBEDDED_AUDIT = {
    "next": ("getTheNextQuestion", "nextQuestion", "topreview2"),
    "save": ("connLineSetAnswer", "sortQuestionSetAnswer", "readComprehensionSetAnswer",
             "fireAnswerChangeEvent", "writingAnswerStr"),
    "switch_sub": ("swiper-slide.slidescroll", "readListNav", "trigger('tap')"),
}


def die(msg: str) -> None:
    print("RESULT: FAIL —— " + msg)
    sys.exit(1)


def read_src() -> str:
    if not SRC.is_file():
        die("缺一代源码 %s" % SRC_REL)
    return io.open(SRC, encoding="utf-8").read()


def sub_js_identifier(js: str, name: str, marker: str):
    """把 JS 里**独立的标识符** `name` 换成 `marker`（只允许这种参数化）。

    逐字符扫描标识符（`[A-Za-z0-9_$]`），只替换 token 完全等于 `name` 的位置；
    返回 (新文本, 替换次数)。调用方用 `param_occurrences` 钉住次数，
    用"还原后逐字节等于源码切片"钉住合法性（见 extract_fragment）。
    """
    out = []
    i = 0
    n = len(js)
    count = 0

    def is_ident(ch: str) -> bool:
        return ch.isalnum() or ch in "_$"

    while i < n:
        if is_ident(js[i]):
            j = i + 1
            while j < n and is_ident(js[j]):
                j += 1
            token = js[i:j]
            if token == name:
                out.append(marker)
                count += 1
            else:
                out.append(token)
            i = j
            continue
        out.append(js[i])
        i += 1
    return "".join(out), count


def decode_concat_region(src: str, start: int, end_marker: str):
    """从 start（Java 字符串字面量的**开引号**）解码连续拼接字面量，直到解码文本包含
    `end_marker` 的那个字面量为止（含该字面量）。返回 (js, 该字面量结束位置)。

    与 gen_answer_js.extract_js 同一读取规则（跳过 `+`/空白/Java 注释），但不把 Java
    变量变占位符 —— 片段只允许"JS 循环变量参数化"这一种改动。
    """
    i = start
    parts = []
    while i < len(src):
        c = src[i]
        if c in " \t\r\n":
            i += 1
            continue
        if src.startswith("//", i):
            j = src.find("\n", i + 2)
            i = len(src) if j < 0 else j + 1
            continue
        if src.startswith("/*", i):
            j = src.find("*/", i + 2)
            if j < 0:
                raise ValueError("拼接区域里的块注释未闭合")
            i = j + 2
            continue
        if c == '"':
            s, i = answer_js.read_java_literal(src, i)
            parts.append(s)
            if end_marker in "".join(parts):
                return "".join(parts), i
            continue
        if c == "+":
            i += 1
            continue
        raise ValueError("拼接区域里出现非字符串/加号 token: %r" % src[i:i + 60])
    raise ValueError("拼接到源码结尾都没遇到 end_marker")


def extract_fragment(src: str, spec: dict):
    """按锚点 + 起止标记抽一条**逐字片段**，返回 (start_line, end_line, js, params, block_line)。"""
    a = src.find(spec["anchor"])
    if a < 0:
        die("片段锚点找不到（一代源码已改？）: %s" % spec["anchor"])
    k = src.find(spec["start_marker"], a)
    if k < 0:
        die("%s: 锚点之后找不到 start_marker %r" % (spec["name"], spec["start_marker"]))
    q = src.rfind('"', a, k)  # start_marker 所在 Java 字符串字面量的开引号
    if q < 0:
        die("%s: 找不到 start_marker 所在字面量的开引号" % spec["name"])
    if "\n" in src[q + 1:k]:
        die("%s: start_marker 跨行了（抽取规则失效）" % spec["name"])
    try:
        text, end = decode_concat_region(src, q, spec["end_marker"])
    except ValueError as e:
        die("%s: 解码拼接区域失败: %s" % (spec["name"], e))
    start_line = src.count("\n", 0, q) + 1
    end_line = src.count("\n", 0, end) + 1
    # 片段必须落在某个 `(function` 块里（审计/宿主作答资产推导都依赖这一点）
    block_start = src.rfind('"(function', 0, q)
    if block_start < 0:
        die("%s: 片段前面没有 (function 块（抽取规则失效）" % spec["name"])
    _js, _params, block_end = answer_js.extract_js(src, block_start)
    if not (block_start <= q < block_end):
        die("%s: 片段不在最近的 (function 块体内（锚点/抽取规则失效）" % spec["name"])
    block_line = src.count("\n", 0, block_start) + 1

    # ── 唯一允许的文本改动：JS 循环变量 -> 占位符 ──
    param, placeholder_name = spec["js_param"]
    marker = "__" + placeholder_name.upper() + "__"
    js, count = sub_js_identifier(text, param, marker)
    if count != spec["param_occurrences"]:
        die("%s: 循环变量 %r 出现 %d 次 != 期望 %d 次（一代源码已改？）"
            % (spec["name"], param, count, spec["param_occurrences"]))
    restored = js.replace(marker, param)
    if restored != text:
        die("%s: provenance 失败 —— %s 还原成 %r 后与源码切片不逐字节相同"
            % (spec["name"], marker, param))
    missing = [m for m in spec["must_contain"] if m not in js]
    if missing:
        die("%s: 切片缺关键标识 %s（一代源码被改？）" % (spec["name"], missing))
    if len(js) < 100:
        die("%s: 切片只有 %d 字符（抽取规则失效）" % (spec["name"], len(js)))
    return start_line, end_line, js, [placeholder_name], block_line


def build_fragments(src: str):
    """返回 [(name, info, js, params)]（片段资产；manifest 顺序接在整块资产之后）。"""
    out = []
    for spec in FLOW_FRAGMENTS:
        start_line, end_line, js, params, block_line = extract_fragment(src, spec)
        info = {
            "source": SRC_REL,
            "line": start_line,
            "end_line": end_line,
            "chars": len(js),
            "params": params,
            "kind": spec["kind"],
            "modes": list(spec["modes"]),
            "purpose": spec["purpose"],
            "x-fragment": True,
            "x-provenance": {
                "anchor": spec["anchor"],
                "start_marker": spec["start_marker"],
                "end_marker": spec["end_marker"],
                "restore": "%s -> %r" % ("__" + spec["js_param"][1].upper() + "__",
                                         spec["js_param"][0]),
                "rule": "逐字切片（Java 字符串拼接解码）+ 仅 JS 循环变量参数化；"
                        "还原后逐字节等于源码切片（--check 每次校验）",
                "source_block_line": block_line,
            },
        }
        out.append((spec["name"], info, js, params, spec, block_line))
    return out


def iter_blocks_with_pos(src: str):
    """遍历所有 `(function` 块，返回 [(line, end_line, js, start_pos, end_pos)]。"""
    out = []
    pos = 0
    while True:
        k = src.find('"(function', pos)
        if k < 0:
            return out
        try:
            js, _params, end = answer_js.extract_js(src, k)
        except ValueError:
            pos = k + 1
            continue
        out.append((src.count("\n", 0, k) + 1, src.count("\n", 0, max(end - 1, k)) + 1,
                    js, k, end))
        pos = max(end, k + 1)


def iter_all_blocks(src: str):
    """遍历源码里所有 `(function` 字符串拼接块（不过滤长度），返回 [(行号, js)]。"""
    return [(line, js) for line, _end_line, js, _s, _e in iter_blocks_with_pos(src)]


def load_answer_manifest():
    if not ANSWER_MANIFEST.is_file():
        die("缺 %s（审计/内嵌记录需要：判断流程标识是否已内嵌在作答资产里）"
            % ANSWER_MANIFEST.relative_to(ROOT))
    answer = json.loads(ANSWER_MANIFEST.read_text(encoding="utf-8"))
    lines = {int(info["line"]): name for name, info in answer.items()}
    return answer, lines


def build_switch_embedded(src: str, fragment: dict, answer_lines: dict) -> dict:
    """生成 `x-embedded` 里的 switch_sub 记录：宿主作答资产 + 其它内嵌实现（逐条校验）。"""
    spec, block_line = fragment["spec"], fragment["block_line"]
    if block_line not in answer_lines:
        die("%s: 片段宿主块 line %d 不在作答资产 manifest 里（先跑 gen_answer_js.py）"
            % (spec["name"], block_line))
    host = answer_lines[block_line]
    host_js = (ROOT / "agent/core/assets/answer" / host).read_text(encoding="utf-8")
    if ".readListNav" not in host_js:
        die("%s: 宿主作答资产 %s 里没有 .readListNav（manifest 行号漂移？）" % (spec["name"], host))

    blocks = iter_blocks_with_pos(src)
    lines = src.splitlines()
    siblings = []
    for line, end_line, js, _s, _e in blocks:
        if line == block_line:
            continue
        if ".readListNav" not in js:
            continue
        if line not in answer_lines:
            die("含 .readListNav 的块 line %d 不在作答资产 manifest 里（审计漏了？）" % line)
        hits = [i + 1 for i in range(line - 1, min(end_line, len(lines))) if ".readListNav" in lines[i]]
        siblings.append({
            "asset": answer_lines[line],
            "source_block_line": line,
            "source_lines": hits,
            "impl": "style.display（与抽取的 jQuery hide/show 版本实现不同，未抽）",
        })
    return {
        "source_block": {"asset": host, "source_block_line": block_line},
        "also_embedded_in": siblings,
        "note": spec["embedded_note"],
    }


def build_save_embedded(src: str, answer_lines: dict) -> dict:
    """生成 `x-embedded.save.chapter`：逐子题保存内嵌在作答资产里（逐条校验）。"""
    lines = src.splitlines()
    start = None
    for i, text in enumerate(lines):
        if SAVE_EMBEDDED["start_marker"] in text:
            start = i
            break
    if start is None:
        die("save 内嵌记录：源码里找不到 start_marker %r" % SAVE_EMBEDDED["start_marker"])
    if SAVE_EMBEDDED["marker"] not in "\n".join(lines[start:start + 3]):
        die("save 内嵌记录：%r 后 3 行里没有 %r"
            % (SAVE_EMBEDDED["start_marker"], SAVE_EMBEDDED["marker"]))
    # 该段所在的 `(function` 块 = 宿主作答资产
    pos = sum(len(t) + 1 for t in lines[:start])
    block_start = src.rfind('"(function', 0, pos)
    if block_start < 0:
        die("save 内嵌记录：找不到所在 (function 块")
    _js, _p, block_end = answer_js.extract_js(src, block_start)
    if not (block_start <= pos < block_end):
        die("save 内嵌记录：片段不在最近的 (function 块体内")
    block_line = src.count("\n", 0, block_start) + 1
    if block_line not in answer_lines:
        die("save 内嵌记录：宿主块 line %d 不在作答资产 manifest 里" % block_line)
    return {
        "chapter": {
            "asset": answer_lines[block_line],
            "source": SRC_REL,
            "line": start + 1,
            "end_line": start + 3,
            "markers": [SAVE_EMBEDDED["marker"]],
            "note": SAVE_EMBEDDED["note"],
        }
    }


def extract_flow_block(src: str, spec: dict):
    """按方法锚点抽一条 JS 拼接块，返回 (起始行号, 结束行号, js, params)。"""
    a = src.find(spec["anchor"])
    if a < 0:
        die("锚点找不到（一代源码已改？）: %s" % spec["anchor"])
    k = src.find('"(function', a)
    if k < 0:
        die("%s 方法里没找到 \"(function JS 字面量" % spec["name"])
    # 块必须落在该方法体内：下一个 private 方法起点之前。
    nxt = src.find("\n    private ", a + len(spec["anchor"]))
    if nxt >= 0 and k > nxt:
        die("%s: 锚点方法后的第一条 JS 块已越过下一个方法（锚点/抽取规则失效）" % spec["name"])
    line = src.count("\n", 0, k) + 1
    js, params, end = answer_js.extract_js(src, k)
    end_line = src.count("\n", 0, end) + 1
    if not js.startswith("(function"):
        die("%s: 抽到的块不是以 (function 开头的整块 JS" % spec["name"])
    if len(js) < 100:
        die("%s: 抽到的 JS 只有 %d 字符，抽取规则失效" % (spec["name"], len(js)))
    missing = [m for m in spec["must_contain"] if m not in js]
    if missing:
        die("%s: 抽到的 JS 缺关键标识 %s（一代源码被改？）" % (spec["name"], missing))
    return line, end_line, js, params


def build_assets(src: str):
    """返回 manifest 顺序的 [(name, info, js, params)]（整块资产）。"""
    assets = []
    seen_lines = set()
    for spec in FLOW_BLOCKS:
        line, end_line, js, params = extract_flow_block(src, spec)
        if line in seen_lines:
            die("%s: 与其它 flow 块抽到同一行（锚点重复？）" % spec["name"])
        seen_lines.add(line)
        info = {
            "source": SRC_REL,
            "line": line,
            "end_line": end_line,
            "chars": len(js),
            "params": params,
            "kind": spec["kind"],
            "modes": list(spec["modes"]),
            "purpose": spec["purpose"],
        }
        assets.append((spec["name"], info, js, params))
    return assets


def audit_embedded(src: str, flow_lines: set):
    """审计「作答后流程标识」：只能出现在已抽 flow 块或已入库的作答资产块里。

    返回 (ok, embedded, unknown)：
      embedded = ["<环节>: <资产名> (line N) <- 标识"]（内嵌在作答资产里，正常）
      unknown  = ["<环节>: line N <- 标识"]（独立/未知块，必须人工确认并抽成 flow 资产）
    """
    _answer, answer_lines = load_answer_manifest()
    blocks = iter_all_blocks(src)
    embedded, unknown = [], []
    seen = set()
    for group in sorted(EMBEDDED_AUDIT):
        markers = EMBEDDED_AUDIT[group]
        for line, js in blocks:
            hits = [m for m in markers if m in js]
            if not hits:
                continue
            key = (group, line)
            if key in seen:
                continue
            seen.add(key)
            if line in flow_lines:
                continue  # 本脚本抽出的 flow 块，正常
            if line in answer_lines:
                embedded.append("%s: %s (line %d) <- %s"
                                % (group, answer_lines[line], line, ",".join(hits)))
            else:
                unknown.append("%s: line %d <- %s" % (group, line, ",".join(hits)))
    return (not unknown), embedded, unknown


def build_manifest(src: str):
    """返回 (manifest OrderedDict, 资产列表；每个资产 = (name, info, js, params, extra))。"""
    _answer, answer_lines = load_answer_manifest()
    assets = []  # [(name, info, js, params)]
    entries = []  # 与 assets 同序，供打印
    for name, info, js, params in build_assets(src):
        assets.append((name, info, js, params))
        entries.append((name, info, js, params, False))
    fragments = build_fragments(src)
    switch_embedded = None
    for name, info, js, params, spec, block_line in fragments:
        if spec["kind"] == "switch_sub":
            switch_embedded = build_switch_embedded(
                src, dict(spec=spec, block_line=block_line), answer_lines)
            # 资产条目上也挂一份 x-embedded（Lead 要求的"同时用于阅读理解/完形/听力、
            # 对普通章节测验无害 no-op"说明）：man 里自解释，不靠翻顶层元数据。
            info["x-embedded"] = switch_embedded
        assets.append((name, info, js, params))
        entries.append((name, info, js, params, True))
    save_embedded = build_save_embedded(src, answer_lines)

    manifest = collections.OrderedDict()
    for name, info, _js, _params in assets:
        manifest[name] = info
    manifest["x-embedded"] = collections.OrderedDict([
        ("schema", 1),
        ("note", "没有独立 JS 块、内嵌在作答资产里的作答后流程记录（gen_flow_js.py 生成并逐条校验）"),
        ("save", save_embedded),
        ("switch_sub", switch_embedded),
    ])
    return manifest, entries


def main() -> int:
    check = "--check" in sys.argv[1:]
    src = read_src()
    manifest, entries = build_manifest(src)
    asset_names = [name for name in manifest if not name.startswith(META_PREFIX)]
    flow_lines = {manifest[name]["line"] for name in asset_names if not manifest[name].get("x-fragment")}

    ok, embedded, unknown = audit_embedded(src, flow_lines)
    if unknown:
        for row in unknown:
            print("FAIL 未抽取的独立流程 JS 块: " + row)
        die("发现一代有独立流程块没被 FLOW_BLOCKS/FLOW_FRAGMENTS 覆盖（先人工确认，再加抽取 spec；"
            "不要手写 JS）")

    expected = set(asset_names)
    bad = 0
    total_chars = sum(manifest[name]["chars"] for name in asset_names)
    text = json.dumps(manifest, ensure_ascii=False, indent=2) + "\n"

    if check:
        old_text = io.open(MANIFEST, encoding="utf-8").read() if MANIFEST.is_file() else None
        if old_text != text:
            print("DRIFT manifest.json（重跑 gen_flow_js.py）")
            bad += 1
        for name, _info, js, _params, _frag in entries:
            p = DST / name
            old = io.open(p, encoding="utf-8").read() if p.is_file() else None
            if old != js:
                print("DRIFT " + name)
                bad += 1
        if DST.is_dir():
            for p in sorted(DST.glob("*.js")):
                if p.name not in expected:
                    print("DRIFT 多余资产 " + p.name + "（重跑 gen_flow_js.py 会删掉）")
                    bad += 1
    else:
        DST.mkdir(parents=True, exist_ok=True)
        for p in sorted(DST.glob("*.js")):
            if p.name not in expected:
                p.unlink()
                print("removed stale: " + p.name)
        for name, _info, js, _params, _frag in entries:
            with open(DST / name, "w", encoding="utf-8", newline="\n") as f:
                f.write(js)
        with open(MANIFEST, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)

    print("[gen_flow_js] blocks=%d fragments=%d chars=%d dest=%s"
          % (sum(1 for e in entries if not e[4]), sum(1 for e in entries if e[4]),
             total_chars, DST.relative_to(ROOT).as_posix()))
    for name, info, _js, _params, frag in entries:
        print("  %s line=%d:%d kind=%s chars=%d params=%s modes=%s%s"
              % (name, info["line"], info["end_line"], info["kind"], info["chars"],
                 info["params"], ",".join(info["modes"]), " fragment" if frag else ""))
        print("    purpose: " + info["purpose"])
    switch = manifest["x-embedded"]["switch_sub"]
    frag = manifest.get("chapter_switch.js") or {}
    print("[gen_flow_js] 片段 provenance：__INDEX__ -> i 还原后逐字节等于源码切片（line %s:%s）"
          % (frag.get("line", "?"), frag.get("end_line", "?")))
    if switch:
        print("[gen_flow_js] x-embedded: switch_sub 宿主=%s(line %d) 其它实现=%d 处；save.chapter 内嵌=%s(line %d)"
              % (switch["source_block"]["asset"], switch["source_block"]["source_block_line"],
                 len(switch["also_embedded_in"]),
                 manifest["x-embedded"]["save"]["chapter"]["asset"],
                 manifest["x-embedded"]["save"]["chapter"]["line"]))
    print("[gen_flow_js] 审计：流程标识只出现在 flow 块 + 作答资产内（无未抽独立块）")
    for row in embedded:
        print("  embedded " + row)
    print("RESULT: " + ("PASS" if bad == 0 else "FAIL"))
    return 0 if bad == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
