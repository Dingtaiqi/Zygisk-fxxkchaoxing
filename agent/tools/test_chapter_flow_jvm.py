#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""章节测验模式的「作答后业务流」桌面闸门（不依赖 Android/设备/超星）。

覆盖三块：

A) **语料验证**（真实章节测验页面，只读引用、不入库）：
   用真 jsoup/org.json 跑 `QuestionParser.parseHtml`：
     - 整页信封：`ok=true`、`mode=="章节测验"`、`containerCount`（= 子题个数）；
     - 把页面里每个 `div.Py-mian1.singleQuesId` 单独再喂一次 parser：逐子题题型/选项数/
       `blank_count` —— 章节测验是「单页内联全部子题」结构，所以**子题数 = containerCount**，
       没有 `sub_questions`（那是复合题型 swiper 的字段）；
     - 语料里没有 swiper/readListNav/slidescroll ⇒ 证明 chapter_switch.js 对普通题型是
       **无害 no-op**（jQuery 空集），子题定位靠作答 JS 的 currentQuestionIndex。
   默认语料目录 = `D:\\360Downloads\\exam\\html\\无裁剪`（可用 `--corpus-dir` 或环境变量
   `CX_CHAPTER_CORPUS` 覆盖）。语料不在仓库里，缺失时 WARN 跳过 A（CI 上没有），B/C 仍必须 PASS。

B) **资产/契约**：
   - `gen_flow_js.py --check`（含片段 provenance：`__INDEX__` -> `i` 还原后逐字节等于源码切片）；
   - `chapter_switch.js`：`kind=switch_sub` / `modes=["chapter"]` / `params=["index"]` /
     语句片段（非 `(function` 整块）；测试侧**独立再解一遍**一代源码切片做 provenance 复核；
   - `manifest.json` 的 `x-embedded`：save 内嵌在作答资产（`readComprehensionSetAnswer`）+
     switch 的其它实现（完形/听力）记录，逐条与作答资产/manifest 对齐。

C) **JVM 行为**（真 org.json + android.util.Log 替身跑 AnswerFlow）：
   - `switchSubQuestion("chapter","2")` / 中文 `章节测验` / 别名 `chapter_test` / 缺省 index
     → 返回填好 `__INDEX__` 的片段、无残留占位符；index=2/3/0 逐字节等于"资产替换占位符"；
   - 其它 4 模式 → `NO_FLOW:<mode>`（不跨模式派发）；
   - `save("chapter")` → `NO_FLOW:chapter`（逐子题保存已内嵌在作答 JS）；
   - 每个输出的 JS 跑 `node --check`。

用法：
  python agent/tools/test_chapter_flow_jvm.py
  python agent/tools/test_chapter_flow_jvm.py --corpus-dir "D:\\360Downloads\\exam\\html\\无裁剪"
输出 RESULT: PASS/FAIL；FAIL 时退出码非 0。
"""
import json
import os
import pathlib
import re
import shutil
import subprocess
import sys

ROOT = pathlib.Path(__file__).resolve().parents[2]  # agent/tools -> agent -> 仓库根
CORE = ROOT / "agent/core"
TOOLS = ROOT / "agent/tools"
ASSETS_FLOW = CORE / "assets/flow"
ASSETS_ANSWER = CORE / "assets/answer"
SRC_FLOW = CORE / "src/cxagent/core/AnswerFlow.kt"
SRC_MODULE_MAIN = ROOT / "app/src/main/java/com/yinshibai/chaoxingx/xposed/ModuleMain.java"
JSON_JAR = CORE / "libs/json-20240303.jar"
JSOUP_JAR = CORE / "libs/jsoup-1.17.2.jar"
LOG_STUB = CORE / "test/android/util/Log.java"
GEN_FLOW_JS = TOOLS / "gen_flow_js.py"
GEN_FLOW_ASSETS_PY = TOOLS / "gen_flow_assets.py"
README = CORE / "README.md"
OUT = CORE / "out/jvm-chapter"

CORPUS_DEFAULT = pathlib.Path(r"D:\360Downloads\exam\html\无裁剪")
META_PREFIX = "x-"
PLACEHOLDER = re.compile(r"__([A-Z0-9_]+)__")

sys.path.insert(0, str(TOOLS))
import build_core as bc  # noqa: E402  （复用 Kotlin 工具链定位，单一事实来源）
import gen_answer_js as answer_js  # noqa: E402  （Java 字符串字面量解码：provenance 复核）

TAG = "[test_chapter_flow_jvm]"

# 两份真实语料的**实测**结构（日期：2026-10-30，页面来自 D:\360Downloads\exam\html\无裁剪）。
# 期望值写死 = 漂移闸门：一代解析规则或语料变了就必须人工确认后更新这里。
CORPUS_SPECS = [
    dict(
        name="章节测验 选择多选.html",
        container_count=8,
        first_type="single_choice",
        types=["single_choice", "single_choice", "multi_choice", "multi_choice",
               "multi_choice", "multi_choice", "true_false", "true_false"],
        option_counts=[4, 3, 4, 3, 4, 4, 2, 2],
        blank_total=0,
        blank_containers=0,
    ),
    dict(
        name="章节测验 填空.html",
        container_count=10,
        first_type="multi_choice",
        types=["multi_choice", "multi_choice", "multi_choice", "single_choice",
               "fill_blank", "fill_blank", "true_false", "true_false",
               "true_false", "true_false"],
        option_counts=[4, 4, 4, 4, 0, 0, 2, 2, 2, 2],
        blank_total=2,
        blank_containers=2,
    ),
]

# 桌面临时 Java 探针（生成到 out/，不入库）：整页 parseHtml + 逐子题容器单独 parseHtml。
# 逐子题再喂一次 parser 是"结构合理"的最强证据：章节测验每个 div.Py-mian1.singleQuesId
# 就是一个独立子题（题型/选项/空数都能解出来），不是 swiper 子题。
PROBE_JAVA = r'''package cxagent.core;

import java.io.FileOutputStream;
import java.io.OutputStream;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Paths;
import org.json.JSONArray;
import org.json.JSONObject;
import org.jsoup.Jsoup;
import org.jsoup.nodes.Document;
import org.jsoup.nodes.Element;
import org.jsoup.select.Elements;

/** 章节测验语料探针（由 agent/tools/test_chapter_flow_jvm.py 生成到 out/，只用于桌面闸门）。 */
public final class ChapterProbe {
    private ChapterProbe() {}

    public static void main(String[] args) throws Exception {
        if (args.length < 2) {
            System.err.println("usage: ChapterProbe <page.html> <out.json>");
            System.exit(2);
        }
        String html = new String(Files.readAllBytes(Paths.get(args[0])), StandardCharsets.UTF_8);
        JSONObject out = new JSONObject();
        out.put("envelope", new JSONObject(QuestionParser.parseHtml(html)));
        Document doc = Jsoup.parse(html);
        Elements containers = doc.select("div.Py-mian1.singleQuesId");
        out.put("raw_container_count", containers.size());
        JSONArray arr = new JSONArray();
        for (int i = 0; i < containers.size(); i++) {
            Element c = containers.get(i);
            String page = "<html><body><form id=\"form1\"><div class=\"zquestions\">"
                    + c.outerHtml() + "</div></form></body></html>";
            JSONObject row = new JSONObject();
            row.put("index", i);
            row.put("question_id", c.attr("data"));
            try {
                JSONObject env = new JSONObject(QuestionParser.parseHtml(page));
                row.put("ok", env.optBoolean("ok"));
                row.put("mode", env.optString("mode"));
                JSONObject q = env.optJSONObject("question");
                if (q != null) {
                    row.put("question_type", q.optString("question_type"));
                    row.put("type_cn", q.optString("type_cn"));
                    row.put("blank_count", q.optInt("blank_count", -1));
                    row.put("options", q.has("options") && q.optJSONArray("options") != null
                            ? q.optJSONArray("options").length() : 0);
                    row.put("stem", q.optString("stem"));
                }
            } catch (Throwable t) {
                row.put("error", String.valueOf(t));
            }
            arr.put(row);
        }
        out.put("containers", arr);
        try (OutputStream os = new FileOutputStream(args[1])) {
            os.write(out.toString().getBytes(StandardCharsets.UTF_8));
        }
    }
}
'''

# AnswerFlow 桌面 JVM 测试入口（生成到 out/，不入库）。
TESTCASE_KT = r'''package cxagent.core

import java.io.File
import kotlin.system.exitProcess

/** 章节测验作答后流程的 AnswerFlow 桌面断言（由 agent/tools/test_chapter_flow_jvm.py 生成）。 */
object TestCaseCh {
    private var checks = 0
    private var failures = 0
    private lateinit var jsOutDir: File

    private fun check(ok: Boolean, msg: String) {
        checks++
        if (ok) println("OK   " + msg) else {
            println("FAIL " + msg)
            failures++
        }
    }

    private fun brief(s: String, max: Int = 160): String {
        val t = s.replace("\n", "\\n")
        return if (t.length <= max) t else t.substring(0, max) + "...(" + t.length + "ch)"
    }

    private fun expectEq(want: String, got: String, msg: String) {
        checks++
        if (want == got) println("OK   " + msg) else {
            println("FAIL " + msg + "（want=" + brief(want) + " got=" + brief(got) + "）")
            failures++
        }
    }

    private fun placeholders(js: String): List<String> {
        val out = ArrayList<String>()
        var i = 0
        val n = js.length
        while (i + 3 < n) {
            if (js[i] == '_' && js[i + 1] == '_') {
                var j = i + 2
                while (j + 1 < n && isTokenChar(js[j]) && !(js[j] == '_' && js[j + 1] == '_')) j++
                if (j > i + 2 && j + 1 < n && js[j] == '_' && js[j + 1] == '_') {
                    out.add(js.substring(i + 2, j))
                    i = j + 2
                    continue
                }
            }
            i++
        }
        return out
    }

    private fun isTokenChar(c: Char): Boolean =
        c in 'A'..'Z' || c in '0'..'9' || c == '_'

    private fun hasPlaceholder(js: String): Boolean = placeholders(js).isNotEmpty()

    private fun writeJs(name: String, js: String) {
        File(jsOutDir, name).writeText(js, Charsets.UTF_8)
    }

    @JvmStatic
    fun main(args: Array<String>) {
        if (args.size < 2) {
            println("usage: TestCaseCh <assets/flow> <js-out>")
            println("TestCh: checks=0 failures=1")
            exitProcess(2)
        }
        val assetsDir = File(args[0])
        jsOutDir = File(args[1])
        jsOutDir.mkdirs()
        val raw = File(assetsDir, "chapter_switch.js").readText(Charsets.UTF_8)
        check(AnswerFlow.assetNames().contains("chapter_switch.js"),
            "AnswerFlow 资产含 chapter_switch.js（switch_sub）")
        check(!raw.startsWith("(function"),
            "chapter_switch.js 是逐字语句片段（不是 (function 整块）")

        // ── chapter / 中文 / 别名 / 缺省 index：都是同一片段、index 逐字节填进 __INDEX__ ──
        val js2 = AnswerFlow.switchSubQuestion("chapter", "2")
        expectEq(raw.replace("__INDEX__", "2"), js2,
            "switchSubQuestion(chapter, 2) 逐字节填参")
        check(!hasPlaceholder(js2), "switchSubQuestion(chapter, 2) 输出无 __X__ 残留")
        check(js2.contains("eq(2)"), "switchSubQuestion(chapter, 2) 把 2 填进 eq()")
        check(js2.contains(".readListNav .swiper-slide"), "片段含 readListNav 子题导航")
        check(js2.contains("trigger('tap')"), "片段含 trigger('tap')（与用户点击同路径）")
        expectEq(js2, AnswerFlow.switchSubQuestion("章节测验", "2"),
            "中文 mode 章节测验 -> 同一片段")
        expectEq(js2, AnswerFlow.switchSubQuestion("chapter_test", "2"),
            "别名 chapter_test -> 同一片段")
        expectEq(js2, AnswerFlow.switchSubQuestion("  CHAPter  ", "2"),
            "大小写/空白不敏感")
        expectEq(raw.replace("__INDEX__", "0"), AnswerFlow.switchSubQuestion("chapter", null),
            "缺省 index -> __INDEX__ 填默认 0")
        expectEq(raw.replace("__INDEX__", "3"), AnswerFlow.switchSubQuestion("chapter", "3"),
            "index=3 逐字节填参")
        check(!hasPlaceholder(AnswerFlow.switchSubQuestion("chapter", null)),
            "缺省 index 输出无 __X__ 残留")

        // ── 其它 4 模式：没有独立块 -> NO_FLOW（不跨模式派发）──
        for (pair in listOf("exam" to "考试", "homework" to "作业",
                "quiz" to "随堂练习", "public" to "公网课程")) {
            expectEq("NO_FLOW:" + pair.first, AnswerFlow.switchSubQuestion(pair.first, "2"),
                "switchSubQuestion(" + pair.first + ") -> NO_FLOW（不跨模式派发）")
            expectEq("NO_FLOW:" + pair.first, AnswerFlow.switchSubQuestion(pair.second, "2"),
                "switchSubQuestion(" + pair.second + ") 中文 -> NO_FLOW")
        }

        // ── save：一代没有独立块（逐子题保存内嵌在作答 JS）-> 明确 NO_FLOW ──
        expectEq("NO_FLOW:chapter", AnswerFlow.save("chapter"),
            "save(chapter) -> NO_FLOW:chapter（保存已内嵌在作答 JS）")
        expectEq("NO_FLOW:chapter", AnswerFlow.save("章节测验"),
            "save(章节测验) -> NO_FLOW:chapter")
        check(!hasPlaceholder(AnswerFlow.save("chapter")), "save 输出无 __X__ 残留")

        writeJs("chapter_switch_index0.js", AnswerFlow.switchSubQuestion("chapter", null))
        writeJs("chapter_switch_index2.js", js2)
        writeJs("chapter_switch_zh3.js", AnswerFlow.switchSubQuestion("章节测验", "3"))
        println("TestCh: checks=" + checks + " failures=" + failures)
        exitProcess(if (failures == 0) 0 else 1)
    }
}
'''


def run(cmd, what: str, capture: bool = False) -> subprocess.CompletedProcess:
    print(TAG + " run: " + what)
    r = subprocess.run(
        [str(c) for c in cmd],
        capture_output=capture,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if r.returncode != 0:
        out = ((r.stdout or "") + "\n" + (r.stderr or "")) if capture else ""
        print(TAG + " FAIL: " + what + "（exit %d）" % r.returncode)
        if out.strip():
            print(out.strip()[:6000])
        sys.exit(1)
    return r


def node_check(files, label: str):
    """对一组 JS 文件跑 node --check，返回 (ok, 失败列表)。"""
    node = shutil.which("node")
    files = [f for f in files if pathlib.Path(f).is_file()]
    if node is None:
        print(TAG + " WARN: 没找到 node，跳过 " + label + " 的 node --check"
              "（语法闸门未跑，别把本结果当语法证据）")
        return False, []
    bad = []
    for f in files:
        nr = subprocess.run([node, "--check", str(f)], capture_output=True,
                            text=True, encoding="utf-8", errors="replace")
        if nr.returncode != 0:
            msg = ((nr.stderr or "") + (nr.stdout or "")).strip().replace("\n", " ")[:400]
            bad.append((pathlib.Path(f).name, msg))
    ver = subprocess.run([node, "--version"], capture_output=True, text=True).stdout.strip()
    print(TAG + " " + label + " node --check: %d/%d OK（node %s）"
          % (len(files) - len(bad), len(files), ver))
    for name, msg in bad:
        print("  FAIL node --check " + name + ": " + msg)
    return not bad, bad


def decode_source_slice(src_text: str) -> str:
    """把一段 Java 字符串拼接源码解码成 JS 文本（provenance 复核的独立实现）。"""
    i = src_text.find('"')
    if i < 0:
        raise ValueError("源码切片里没有 Java 字符串字面量")
    parts = []
    while i < len(src_text):
        c = src_text[i]
        if c in " \t\r\n":
            i += 1
            continue
        if src_text.startswith("//", i):
            j = src_text.find("\n", i + 2)
            i = len(src_text) if j < 0 else j + 1
            continue
        if c == '"':
            s, i = answer_js.read_java_literal(src_text, i)
            parts.append(s)
            continue
        if c == "+":
            i += 1
            continue
        raise ValueError("源码切片里出现非字面量 token: %r" % src_text[i:i + 40])
    return "".join(parts)


def resolve_corpus_dir() -> pathlib.Path:
    argv = sys.argv[1:]
    if "--corpus-dir" in argv:
        return pathlib.Path(argv[argv.index("--corpus-dir") + 1])
    env = os.environ.get("CX_CHAPTER_CORPUS", "").strip()
    if env:
        return pathlib.Path(env)
    return CORPUS_DEFAULT


# ── B) 资产/契约（Python 侧独立复查）─────────────────────────────────

def check_flow_assets() -> bool:
    checks = 0
    bad = 0

    def ck(ok, msg):
        nonlocal checks, bad
        checks += 1
        if ok:
            print("  OK   " + msg)
        else:
            print("  FAIL " + msg)
            bad += 1

    # 0) 抽取器 --check（含 provenance/审计；这是仓库侧唯一的"资产来源"判据）
    r = subprocess.run([sys.executable, str(GEN_FLOW_JS), "--check"],
                       capture_output=True, text=True, encoding="utf-8", errors="replace")
    out = ((r.stdout or "") + (r.stderr or "")).strip()
    ck(r.returncode == 0 and "RESULT: PASS" in out,
       "gen_flow_js.py --check PASS（资产逐字节来自一代源码 + provenance + 漏抽审计）")
    for line in out.splitlines():
        if "provenance" in line or "x-embedded" in line:
            print("    " + line)

    raw_manifest = json.loads((ASSETS_FLOW / "manifest.json").read_text(encoding="utf-8"))
    meta = {k: v for k, v in raw_manifest.items() if k.startswith(META_PREFIX)}
    manifest = {k: v for k, v in raw_manifest.items() if not k.startswith(META_PREFIX)}
    on_disk = {p.name for p in ASSETS_FLOW.glob("*.js")}
    ck(set(manifest) == on_disk, "manifest 资产键集合 == assets/flow/*.js（%d 个）" % len(on_disk))
    ck("chapter_switch.js" in manifest, "有 chapter_switch.js（章节测验子题切换）")
    ck("next_question.js" in manifest, "有 next_question.js（翻题，未被本切片破坏）")

    src = SRC_MODULE_MAIN.read_text(encoding="utf-8")
    src_lines = src.splitlines()
    if "chapter_switch.js" in manifest:
        info = manifest["chapter_switch.js"]
        js = (ASSETS_FLOW / "chapter_switch.js").read_text(encoding="utf-8")
        ck(info.get("kind") == "switch_sub", "chapter_switch.js kind=switch_sub")
        ck(list(info.get("modes") or []) == ["chapter"], "chapter_switch.js modes=['chapter']")
        ck(list(info.get("params") or []) == ["index"], "chapter_switch.js params=['index']")
        ck(bool(info.get("x-fragment")), "chapter_switch.js 标了 x-fragment（语句片段）")
        semb = info.get("x-embedded") or {}
        ck(len(semb.get("also_embedded_in") or []) == 2,
           "资产条目 x-embedded 记录完形/听力两处 style.display 实现（未抽）")
        ck("no-op" in str(semb.get("note", "")),
           "资产条目 x-embedded 说明普通章节测验无害 no-op")
        ck(str((semb.get("source_block") or {}).get("asset", ""))
           .endswith("12013_homework__multi_single_judge.js"),
           "资产条目 x-embedded 记录宿主作答资产（阅读理解 12013）")
        ck(not js.startswith("(function"), "chapter_switch.js 不是 (function 整块（逐字片段）")
        ck(info.get("chars") == len(js), "manifest.chars == chapter_switch.js 字符数（%d）" % len(js))
        ck(js.count("__INDEX__") == 3, "片段里 __INDEX__ 出现 3 次（eq(i) × 3）")
        for marker in (".slidescroll", ".readListNav .swiper-slide", "trigger('tap')"):
            ck(marker in js, "片段含一代语句标识 " + marker)
        line = int(info.get("line", 0))
        end_line = int(info.get("end_line", 0))
        ck((line, end_line) == (12022, 12026),
           "片段源行 12022:12026（ModuleMain.java 阅读理解块先 hide 再 eq(i) tap）")
        ck(0 < line <= end_line <= len(src_lines), "片段 line/end_line 在源码范围内")
        # provenance 独立复核：测试侧现解源码切片 -> __INDEX__ 还原成 i -> 逐字节等于资产
        try:
            text = decode_source_slice("\n".join(src_lines[line - 1:end_line]))
            ck(js.replace("__INDEX__", "i") == text,
               "provenance：__INDEX__ -> i 还原后逐字节等于源码切片")
            ck(text.count("eq(i)") == 3, "源码切片里 eq(i) 恰好 3 次（参数化无损）")
            ck(text.count("\n") == 5, "源码切片 = 5 条语句（5 个换行）")
        except ValueError as e:
            ck(False, "provenance 复核失败: %s" % e)

    # x-embedded：没有独立块的 save 记录 + switch 的其它实现（逐条与作答资产对齐）
    emb = meta.get("x-embedded") or {}
    ck(isinstance(emb, dict) and int(emb.get("schema", 0)) >= 1,
       "manifest 顶层有 x-embedded（内嵌在作答资产里的流程记录，schema>=1）")
    answer_manifest = json.loads((ASSETS_ANSWER / "manifest.json").read_text(encoding="utf-8"))
    save_ch = ((emb.get("save") or {}).get("chapter") or {})
    host = save_ch.get("asset", "")
    ck(host in answer_manifest, "x-embedded.save.chapter 宿主是已入库作答资产：" + host)
    if host in answer_manifest:
        host_js = (ASSETS_ANSWER / host).read_text(encoding="utf-8")
        for marker in (save_ch.get("markers") or []):
            ck(marker in host_js, "save 内嵌标识在宿主作答资产里：" + marker)
        sline = int(save_ch.get("line", 0))
        ck(0 < sline <= len(src_lines) and "readComprehensionSetAnswer" in src_lines[sline - 1],
           "save 内嵌源行指向 readComprehensionSetAnswer（line=%d）" % sline)
        ck("wrapper" in str(save_ch.get("note", "")), "save 记录写清后续方案（参数化 wrapper）")
    sw_emb = emb.get("switch_sub") or {}
    src_block = sw_emb.get("source_block") or {}
    ck(src_block.get("asset") == host,
       "switch 片段宿主与 save 内嵌宿主是同一份作答资产（阅读理解 12013）")
    also = sw_emb.get("also_embedded_in") or []
    ck(len(also) == 2, "x-embedded.switch_sub 记录完形/听力两处 style.display 实现（未抽）")
    for row in also:
        ck(row.get("asset") in answer_manifest and int(row.get("source_block_line", 0)) > 0,
           "其它实现记录合法：%s" % row.get("asset"))
    ck("no-op" in str(sw_emb.get("note", "")), "switch 记录说明普通题型无害 no-op")

    # README 锚点：章节测验流 + C 壳待接建议（Lead 复核项）
    readme = README.read_text(encoding="utf-8")
    for anchor in ("chapter_switch.js", "#CHAPTER", "NO_FLOW", "x-embedded"):
        ck(anchor in readme, "README 有章节测验流文档锚点 " + anchor)

    print(TAG + " 资产/契约断言：%d 项检查，%d 项失败" % (checks, bad))
    return bad == 0


# ── A) 语料验证（真 jsoup/org.json，QuestionParser）──────────────────

def check_corpus(corpus_dir: pathlib.Path, classes: pathlib.Path, classpath: str) -> bool:
    checks = 0
    bad = 0

    def ck(ok, msg):
        nonlocal checks, bad
        checks += 1
        if ok:
            print("  OK   " + msg)
        else:
            print("  FAIL " + msg)
            bad += 1

    sep = os.pathsep
    for spec in CORPUS_SPECS:
        html_path = corpus_dir / spec["name"]
        if not html_path.is_file():
            print("  FAIL 语料缺失：%s" % html_path)
            bad += 1
            continue
        out = OUT / (html_path.stem + ".json")
        run(["java", "-Dfile.encoding=UTF-8", "-cp", f"{classes}{sep}{classpath}",
             "cxagent.core.ChapterProbe", html_path, out],
            "语料探针 " + spec["name"])
        data = json.loads(out.read_text(encoding="utf-8"))
        env = data.get("envelope") or {}
        q = env.get("question") or {}
        html = html_path.read_text(encoding="utf-8", errors="replace")

        # A1) 整页信封
        ck(env.get("ok") is True, spec["name"] + ": parseHtml ok=true")
        ck(env.get("mode") == "章节测验", spec["name"] + ": mode=章节测验（实际 %r）"
           % env.get("mode"))
        ck(env.get("containerCount") == spec["container_count"],
           spec["name"] + ": containerCount/sub_questions=%d（子题数 = 内联容器数）"
           % spec["container_count"])
        ck(q.get("question_type") == spec["first_type"],
           spec["name"] + ": 首题 question_type=%s" % spec["first_type"])
        ck(q.get("page_mode") == "chapter_test", spec["name"] + ": page_mode=chapter_test")
        ck(q.get("is_exam_mode") is False, spec["name"] + ": is_exam_mode=false")
        ck(bool(str(q.get("question_id", "")).strip()),
           spec["name"] + ": 首题 question_id 非空（%r）" % q.get("question_id"))
        ck(isinstance(q.get("options"), list) and len(q["options"]) == spec["option_counts"][0],
           spec["name"] + ": 首题选项数=%d" % spec["option_counts"][0])
        ck("sub_questions" not in q,
           spec["name"] + ": 章节测验无 sub_questions 字段（子题=独立内联容器，不是 swiper 子题）")
        ck("blank_count" not in q,
           spec["name"] + ": 首题是选择题 ⇒ 无 blank_count（blank_count 只在填空题出现）")
        print("    %s: ok=%s mode=%s containerCount=%s 首题 type=%s type_cn=%s options=%d id=%s"
              % (spec["name"], env.get("ok"), env.get("mode"), env.get("containerCount"),
                 q.get("question_type"), q.get("type_cn"),
                 len(q.get("options") or []), q.get("question_id")))

        # A2) 逐子题容器单独 parse：题型序列/选项数/空数（结构合理性的最强证据）
        rows = data.get("containers") or []
        ck(data.get("raw_container_count") == spec["container_count"],
           spec["name"] + ": 页面里 div.Py-mian1.singleQuesId 数=%d" % spec["container_count"])
        ck(len(rows) == spec["container_count"],
           spec["name"] + ": 逐子题解析条数=%d" % spec["container_count"])
        types, opts, blanks = [], [], 0
        for i, row in enumerate(rows):
            ck(row.get("ok") is True and row.get("mode") == "章节测验",
               spec["name"] + " 子题#%d: ok=true / mode=章节测验" % (i + 1))
            types.append(row.get("question_type"))
            opts.append(row.get("options"))
            blank = int(row.get("blank_count", -1))
            if row.get("question_type") == "fill_blank":
                blanks += max(blank, 0)
                ck(blank >= 1, spec["name"] + " 子题#%d: 填空题 blank_count=%d（≥1）"
                   % (i + 1, blank))
            else:
                ck(blank == -1, spec["name"] + " 子题#%d: 非填空题无 blank_count" % (i + 1))
        ck(types == spec["types"], spec["name"] + ": 逐子题题型序列 == %s" % spec["types"])
        ck(opts == spec["option_counts"],
           spec["name"] + ": 逐子题选项数序列 == %s" % spec["option_counts"])
        ck(blanks == spec["blank_total"],
           spec["name"] + ": 填空题 blank 合计=%d" % spec["blank_total"])
        print("    逐子题：type=%s options=%s blank_total=%d"
              % (types, opts, blanks))

        # A3) 语料实证：普通章节测验页面没有 swiper/子题导航 ⇒ chapter_switch.js 是无害 no-op
        ck("swiper-slide" not in html and "readListNav" not in html
           and "slidescroll" not in html,
           spec["name"] + ": 页面无 swiper-slide/readListNav/slidescroll"
           "（chapter_switch.js 在此为无害 no-op，子题定位靠 currentQuestionIndex）")
        ck("Py-mian1 singleQuesId" in html and 'class="answerList' in html,
           spec["name"] + ": 章节测验容器特征（div.Py-mian1.singleQuesId + ul.answerList）")
        ck(html.count('<ul class="blankList2">') == spec["blank_containers"],
           spec["name"] + ": ul.blankList2 容器数=%d（填空题容器）" % spec["blank_containers"])

    print(TAG + " 语料断言：%d 项检查，%d 项失败" % (checks, bad))
    return bad == 0


# ── C) JVM 行为（AnswerFlow）───────────────────────────────────────

def check_flow_jvm(tc, stub_out: pathlib.Path) -> bool:
    sep = os.pathsep
    # 1) 生成 AnswerFlowAssets.kt（--out 到闸门自己的 out），并验生成器确定性
    gen_kt = OUT / "gen/cxagent/core/AnswerFlowAssets.kt"
    run([sys.executable, GEN_FLOW_ASSETS_PY, "--out", gen_kt],
        "gen_flow_assets.py（生成 AnswerFlowAssets.kt）")
    run([sys.executable, GEN_FLOW_ASSETS_PY, "--check", "--out", gen_kt],
        "gen_flow_assets.py --check（生成器确定性）")

    # 2) kotlinc：AnswerFlowAssets(生成) + AnswerFlow.kt + TestCaseCh.kt
    test_kt = OUT / "TestCaseCh.kt"
    test_kt.write_text(TESTCASE_KT, encoding="utf-8", newline="\n")
    classes = OUT / "flow-classes"
    classes.mkdir(parents=True, exist_ok=True)
    cp = sep.join([str(JSON_JAR), str(tc.stdlib), str(stub_out)])
    run(tc.compiler_command() + [
        "-no-stdlib",
        "-jvm-target", "1.8",
        "-classpath", cp,
        "-d", classes,
        str(gen_kt),
        str(SRC_FLOW),
        str(test_kt),
    ], "kotlinc（AnswerFlowAssets + AnswerFlow + TestCaseCh）")

    # 3) 跑 JVM 断言
    js_out = OUT / "js"
    js_out.mkdir(parents=True, exist_ok=True)
    java_cp = sep.join([str(classes), cp])
    r = subprocess.run(
        ["java", "-Dfile.encoding=UTF-8", "-Dstdout.encoding=UTF-8", "-Dstderr.encoding=UTF-8",
         "-cp", java_cp, "cxagent.core.TestCaseCh", str(ASSETS_FLOW), str(js_out)],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    out = ((r.stdout or "") + (r.stderr or "")).strip()
    for line in out.splitlines():
        print("  " + line)
    m = re.search(r"TestCh: checks=(\d+) failures=(\d+)", out)
    jvm_ok = (r.returncode == 0 and m is not None and m.group(2) == "0"
              and int(m.group(1)) >= 20)
    if not jvm_ok:
        print(TAG + " FAIL —— AnswerFlow JVM 断言失败（章节测验 switch/save 行为）")
    return jvm_ok


def main() -> int:
    for path in (ASSETS_FLOW / "manifest.json", SRC_FLOW, LOG_STUB, JSON_JAR, JSOUP_JAR,
                 GEN_FLOW_JS, GEN_FLOW_ASSETS_PY, SRC_MODULE_MAIN):
        if not path.is_file():
            print(TAG + " FAIL —— 缺 " + str(path.relative_to(ROOT)))
            print("RESULT: FAIL")
            return 1

    tc = bc.find_kotlin_toolchain()
    print(TAG + " kotlin: " + bc.kotlin_compiler_version(tc))
    print(TAG + " kotlin stdlib: " + str(tc.stdlib))

    if OUT.exists():
        shutil.rmtree(OUT)
    OUT.mkdir(parents=True, exist_ok=True)

    # ── B) 资产/契约 ──
    print(TAG + " ── B) 资产/契约（chapter_switch.js + manifest x-embedded + provenance）──")
    assets_ok = check_flow_assets()

    # ── A) 语料（真 jsoup/org.json；语料不入库，缺失时跳过）──
    corpus_dir = resolve_corpus_dir()
    corpus_ok = None
    if not corpus_dir.is_dir():
        print(TAG + " WARN: 语料目录不存在，跳过语料断言：" + str(corpus_dir))
        print(TAG + "       （语料不入库；用 --corpus-dir 或 CX_CHAPTER_CORPUS 指定目录）")
    else:
        print(TAG + " ── A) 语料验证（QuestionParser，真 jsoup/org.json）──")
        print(TAG + " 语料目录：" + str(corpus_dir))
        stub_out = OUT / "stub-classes"
        stub_out.mkdir(parents=True, exist_ok=True)
        run(["javac", "-encoding", "UTF-8", "-d", stub_out, LOG_STUB],
            "javac（android.util.Log JVM 替身）")
        probe_root = OUT / "probe-gen/cxagent/core"
        probe_root.mkdir(parents=True, exist_ok=True)
        probe_java = probe_root / "ChapterProbe.java"
        probe_java.write_text(PROBE_JAVA, encoding="utf-8", newline="\n")
        parser_classes = OUT / "parser-classes"
        parser_classes.mkdir(parents=True, exist_ok=True)
        classpath = os.pathsep.join([str(JSOUP_JAR), str(JSON_JAR)])
        run(["javac", "-encoding", "UTF-8", "-cp", classpath, "-d", parser_classes,
             str(LOG_STUB),
             str(CORE / "src/cxagent/core/QuestionParser.java"),
             str(probe_java)],
            "javac（QuestionParser + ChapterProbe）")
        corpus_ok = check_corpus(corpus_dir, parser_classes, classpath)

    # ── C) JVM 行为 ──
    print(TAG + " ── C) AnswerFlow JVM 行为（switchSubQuestion chapter / save NO_FLOW）──")
    stub_out = OUT / "stub-classes"
    stub_out.mkdir(parents=True, exist_ok=True)
    if not (stub_out / "android/util/Log.class").is_file():
        run(["javac", "-encoding", "UTF-8", "-d", stub_out, LOG_STUB],
            "javac（android.util.Log JVM 替身）")
    flow_ok = check_flow_jvm(tc, stub_out)

    # ── node --check：原始片段 + 填好 index 的输出 ──
    js_out = OUT / "js"
    raw_asset = ASSETS_FLOW / "chapter_switch.js"
    filled = sorted(js_out.glob("*.js"))
    node_ok, _bad = node_check([raw_asset] + filled, "chapter_switch")

    ok = assets_ok and flow_ok and node_ok and (corpus_ok is not False)
    print(TAG + " 汇总：资产/契约=%s 语料=%s JVM行为=%s node=%s"
          % ("PASS" if assets_ok else "FAIL",
             "SKIP（语料不存在）" if corpus_ok is None else ("PASS" if corpus_ok else "FAIL"),
             "PASS" if flow_ok else "FAIL",
             "PASS" if node_ok else "FAIL"))
    print("RESULT: " + ("PASS" if ok else "FAIL"))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
