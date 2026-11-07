#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""作答后业务流程（AnswerFlow + agent/core/assets/flow）的桌面 JVM 闸门（不依赖 Android/设备/超星）。

链路：
  1) 跑 `gen_flow_js.py --check`：资产与一代 ModuleMain.java 一致（逐字节）、manifest 一致，
     且「作答后流程标识（翻题/保存/子题切换）」只出现在已抽 flow 块或已入库的作答资产里
     （= 一代没有漏抽的独立流程块）；
  2) Python 侧独立复查 manifest：键集合 == *.js、chars、source 行号锚点、kind/modes、参数；
  3) 用 `gen_flow_assets.py --out <闸门 out>` 生成 AnswerFlowAssets.kt，再 `--check` 验生成器确定性；
  4) 用跟 build_core.py **同一套** Kotlin 工具链定位（import build_core，别写第二份）跑 kotlinc，
     把生成的 AnswerFlowAssets.kt + AnswerFlow.kt + 本脚本内嵌的 TestCase.kt 编到
     `out/jvm-flow/classes`（**真 org.json** + `android.util.Log` JVM 替身 + kotlin-stdlib）；
  5) 跑 TestCase，断言：
     - next()：5 模式（中/英 + 别名/大小写/空白）都返回一代 auto-next JS，输出无 `__X__`；
     - switchSubQuestion()：只有 **chapter** 有资产（chapter_switch.js，逐字片段，
       `i` -> `__INDEX__`）⇒ chapter/章节测验 返回填好 index 的片段，其它 4 模式继续
       `NO_FLOW:<mode>`（不跨模式派发）；chapters 的 index 填充端到端验（eq(2)/eq(3)）；
     - save()：一代保存内嵌在作答 JS（manifest `x-embedded.save.chapter` 记录宿主作答资产/
       源码行）⇒ 所有模式明确返回 `NO_FLOW:<mode>`（不是没实现完）；
     - 参数填充契约：数字原样、字符串 JSON 转义带引号、缺省 0/""/*Json->[]、绝不残留 `__X__`；
     - buildForAsset(资产名) 与仓库 .js 逐字节一致（生成物没漂移）；
     - 未知 mode/资产名 -> NO_FLOW；坏 paramsJson 抛异常；
  6) **fixture 分支**（只在 out/ 下，不入库/不进 dex）：仓库里 save 没有资产、switch_sub
     只有 chapter-only 片段。用临时 flow 资产（save.js + 全模式 switch_sub.js，带 `__INDEX__`）
     重新生成一份 AnswerFlowAssets 再跑同一套 TestCase —— 证明"有 save/全模式 switch_sub 资产时"
     选资产与 index 填充都按契约工作（与仓库资产形态解耦）；
  7) 每个填好的 JS 写文件跑 `node --check`（真资产 + fixture 两轮都跑）；
  8) Python 侧接线断言：AgentBridge 新入口/现有签名、build_core.py 的 flow 资产生成接线、
     README 的 flow 文档锚点（C 壳待接 `#NEXTJS`）。

用法：python agent/tools/test_flow_jvm.py
输出 RESULT: PASS/FAIL；FAIL 时退出码非 0。
"""
import os
import json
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
SRC_BRIDGE = CORE / "src/cxagent/core/AgentBridge.java"
SRC_BUILD_CORE = TOOLS / "build_core.py"
SRC_MODULE_MAIN = ROOT / "app/src/main/java/com/yinshibai/chaoxingx/xposed/ModuleMain.java"
JSON_JAR = CORE / "libs/json-20240303.jar"
LOG_STUB = CORE / "test/android/util/Log.java"
GEN_FLOW_JS = TOOLS / "gen_flow_js.py"
GEN_FLOW_ASSETS_PY = TOOLS / "gen_flow_assets.py"
README = CORE / "README.md"
OUT = CORE / "out/jvm-flow"

MODES = ["exam", "homework", "chapter", "quiz", "public"]
KINDS = ("next", "save", "switch_sub")
PLACEHOLDER = re.compile(r"__([A-Z0-9_]+)__")

sys.path.insert(0, str(TOOLS))
import build_core as bc  # noqa: E402  （复用 Kotlin 工具链定位 / 编译器命令，单一事实来源）
import gen_answer_js as answer_js  # noqa: E402  （片段 provenance 复核：Java 字符串字面量解码）

TAG = "[test_flow_jvm]"


def decode_source_slice(src_text: str) -> str:
    """把一段 Java 字符串拼接源码（字面量 + `+` + 空白/行注释）解码成 JS 文本。

    用途 = 片段资产的 **provenance 独立复核**：把测试侧从一代源码现解出来的文本，
    与"`__INDEX__` 还原成 `i`"后的资产 JS 逐字节比较（不依赖 gen_flow_js 的实现）。
    """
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

# TestCase.kt：桌面 JVM 测试入口（生成到 out/jvm-flow/TestCase.kt，不入库）。
# 只依赖 org.json + kotlin-stdlib + AnswerFlow/AnswerFlowAssets；不碰 android.*（Log 用替身）。
TESTCASE_KT = r'''package cxagent.core

import org.json.JSONObject
import java.io.File
import kotlin.system.exitProcess

/**
 * AnswerFlow / 流程资产桌面 JVM 闸门（由 agent/tools/test_flow_jvm.py 生成并运行）。
 *
 * args[0] = 仓库流程资产目录（manifest.json + *.js）；args[1] = 输出 JS 的目录（给 node --check）。
 */
object TestCase {
    private var checks = 0
    private var failures = 0
    private lateinit var assetsDir: File
    private lateinit var jsOutDir: File

    private val EN_MODES = listOf("exam", "homework", "chapter", "quiz", "public")
    private val ZH_MODES = listOf("考试", "作业", "章节测验", "随堂练习", "公网课程")
    private val ALL_MODES = listOf("exam", "homework", "chapter", "quiz", "public")
    private val KINDS = listOf("next", "save", "switch_sub")

    private fun check(ok: Boolean, msg: String) {
        checks++
        if (ok) {
            println("OK   " + msg)
        } else {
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
        if (want == got) {
            println("OK   " + msg)
        } else {
            println("FAIL " + msg + "（want=" + brief(want) + " got=" + brief(got) + "）")
            failures++
        }
    }

    // ── 占位符扫描（与 AnswerFlow 内部同一规则：手写，不用正则）──
    private fun placeholders(js: String): List<String> {
        val out = ArrayList<String>()
        var i = 0
        val n = js.length
        while (i + 3 < n) {
            if (js[i] == '_' && js[i + 1] == '_') {
                var j = i + 2
                while (j + 1 < n && isTokenChar(js[j]) && !(js[j] == '_' && js[j + 1] == '_')) {
                    j++
                }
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

    /** manifest 顶层 `x-` 前缀键是元数据（如 x-embedded：内嵌在作答资产里的 save 记录），不是资产。 */
    private fun isMetaKey(name: String): Boolean = name.startsWith("x-")

    private fun manifestNameSet(manifest: JSONObject): Set<String> {
        val out = LinkedHashSet<String>()
        val it = manifest.keys()
        while (it.hasNext()) {
            val name = it.next()
            if (!isMetaKey(name)) out.add(name)
        }
        return out
    }

    private fun jsonStringList(obj: JSONObject, key: String): List<String> {
        val arr = obj.optJSONArray(key) ?: return emptyList()
        val out = ArrayList<String>()
        for (i in 0 until arr.length()) out.add(arr.optString(i, ""))
        return out
    }

    private fun pickAsset(manifest: JSONObject, kind: String): String? {
        val it = manifest.keys()
        while (it.hasNext()) {
            val name = it.next()
            if (isMetaKey(name)) continue
            if (manifest.getJSONObject(name).optString("kind") == kind) return name
        }
        return null
    }

    private fun readAssetJs(name: String): String =
        File(assetsDir, name).readText(Charsets.UTF_8)

    /** save/switch_sub：按 manifest 的 modes **逐模式**断言（该模式有资产就返回资产，没有就明确 NO_FLOW）。 */
    private fun checkKind(manifest: JSONObject, kind: String, call: (String) -> String) {
        val asset = pickAsset(manifest, kind)
        if (asset == null) {
            for (i in EN_MODES.indices) {
                val en = EN_MODES[i]
                val zh = ZH_MODES[i]
                expectEq("NO_FLOW:" + en, call(en), kind + "(" + en + ") -> NO_FLOW（一代无独立块）")
                expectEq("NO_FLOW:" + en, call(zh), kind + "(" + zh + ") 中文别名 -> NO_FLOW")
                check(!hasPlaceholder(call(en)), kind + "(" + en + ") 输出无 __X__ 残留")
            }
            return
        }
        val info = manifest.getJSONObject(asset)
        val params = jsonStringList(info, "params").map { it.lowercase() }
        val assetModes = jsonStringList(info, "modes")
        val paramsJson = if (kind == "switch_sub" && params.contains("index")) {
            "{\"index\":2}"
        } else {
            null
        }
        val want = AnswerFlow.buildForAsset(asset, paramsJson)
        check(!hasPlaceholder(want), kind + " 资产填参后无 __X__ 残留")
        if (params.contains("index")) {
            // 与资产形态无关的强断言：填参结果 == 把资产里的 __INDEX__ 逐字节换成 2
            //（仓库里是 chapter_switch.js 片段，fixture 分支是另一份临时资产）
            val raw = readAssetJs(asset)
            check(raw.contains("__INDEX__"), kind + " 资产里有 __INDEX__ 占位符")
            expectEq(raw.replace("__INDEX__", "2"), want,
                kind + " 资产把 index=2 逐字节填进 __INDEX__")
        }
        for (i in EN_MODES.indices) {
            val en = EN_MODES[i]
            val zh = ZH_MODES[i]
            if (assetModes.contains(en)) {
                expectEq(want, call(en), kind + "(" + en + ") 返回资产 JS（填参规则一致）")
                expectEq(want, call(zh), kind + "(" + zh + ") 中文别名 -> 同一资产")
            } else {
                expectEq("NO_FLOW:" + en, call(en),
                    kind + "(" + en + ") 该模式没有独立资产 -> NO_FLOW（不跨模式派发）")
                expectEq("NO_FLOW:" + en, call(zh),
                    kind + "(" + zh + ") 中文别名 -> NO_FLOW")
            }
            check(!hasPlaceholder(call(en)), kind + "(" + en + ") 输出无 __X__ 残留")
        }
        writeJs("build_" + kind + ".js", want)
    }

    @JvmStatic
    fun main(args: Array<String>) {
        if (args.size < 2) {
            println("usage: TestCase <assets/flow> <js-out>")
            println("TestKt: checks=0 failures=1")
            exitProcess(2)
        }
        assetsDir = File(args[0])
        jsOutDir = File(args[1])
        if (!assetsDir.isDirectory) {
            println("FAIL 资产目录不存在: " + args[0])
            println("TestKt: checks=1 failures=1")
            exitProcess(2)
        }
        jsOutDir.mkdirs()
        val manifest = JSONObject(File(assetsDir, "manifest.json").readText(Charsets.UTF_8))

        // ── A) 生成物 ↔ 仓库资产一致（单一事实来源 = assets/flow/*.js + manifest.json）──
        val names = AnswerFlow.assetNames()
        val manifestNames = manifestNameSet(manifest)
        check(names.isNotEmpty(), "assetNames() 非空（" + names.size + " 个资产）")
        check(names.toSet() == manifestNames, "assetNames() == manifest 键集合")
        for (name in manifestNames) {
            val info = manifest.getJSONObject(name)
            val repoJs = readAssetJs(name)
            val declaredList = jsonStringList(info, "params")
            val built = AnswerFlow.buildForAsset(name, null)
            if (declaredList.isEmpty()) {
                expectEq(repoJs, built, "buildForAsset(" + name + ") == 仓库 .js")
            } else {
                // 有参数的资产：默认填充会替换占位符，逐字节比较不成立；改验"无残留 + 长度合理"。
                check(!hasPlaceholder(built), name + ": buildForAsset 默认填充后无 __X__ 残留")
                check(built.length <= repoJs.length + 8, name + ": buildForAsset 输出长度合理")
            }
            check(info.getInt("chars") == repoJs.length, name + ": manifest.chars == .js 字符数")
            check(!hasPlaceholder(built), name + ": buildForAsset 输出无 __X__ 残留")
            if (info.optBoolean("x-fragment", false)) {
                // 片段资产（chapter_switch.js）：逐字切片 + 循环变量参数化，是**语句序列**，
                // 不是 (function 整块；provenance 由 gen_flow_js.py --check + Python 侧复核。
                check(!repoJs.startsWith("(function"),
                    name + ": 片段资产是语句序列（不是 (function 整块）")
                check(repoJs.contains("__INDEX__"), name + ": 片段资产含循环变量占位 __INDEX__")
            } else {
                check(repoJs.startsWith("(function"), name + ": 资产是以 (function 开头的整块 JS")
            }
            val kind = info.optString("kind")
            check(KINDS.contains(kind), name + ": kind 合法（" + kind + "）")
            val modes = jsonStringList(info, "modes")
            check(modes.isNotEmpty() && modes.all { ALL_MODES.contains(it) }, name + ": modes 合法")
            val declared = declaredList.map { it.uppercase() }.toSet()
            check(placeholders(repoJs).toSet() == declared, name + ": JS 占位符 == manifest.params")
        }

        // ── B) next()：5 模式（中/英）都返回一代 auto-next JS ──
        val nextAsset = pickAsset(manifest, "next")
        check(nextAsset != null, "有 kind=next 资产（作答后翻题）")
        if (nextAsset != null) {
            val nextJs = readAssetJs(nextAsset)
            check(nextJs.contains("getTheNextQuestion"), "next 资产含 getTheNextQuestion 入口")
            check(nextJs.contains("nextQuestion"), "next 资产含 #nextQuestion 入口")
            check(nextJs.contains("topreview2"), "next 资产含 #topreview2 入口")
            val distinct = LinkedHashSet<String>()
            for (i in EN_MODES.indices) {
                val en = EN_MODES[i]
                val zh = ZH_MODES[i]
                val jsEn = AnswerFlow.next(en)
                expectEq(nextJs, jsEn, "next(" + en + ") 返回一代 auto-next JS（逐字节）")
                check(!hasPlaceholder(jsEn), "next(" + en + ") 输出无 __X__ 占位符")
                val jsZh = AnswerFlow.next(zh)
                expectEq(nextJs, jsZh, "next(" + zh + ") 中文别名 -> 同一资产")
                check(!hasPlaceholder(jsZh), "next(" + zh + ") 输出无 __X__ 占位符")
                writeJs("next_" + en + ".js", jsEn)
                writeJs("next_zh_" + en + ".js", jsZh)
                distinct.add(jsEn)
            }
            check(distinct.size == 1, "5 模式共用同一段 auto-next JS（页面元素判定在 JS 内部）")
            expectEq(nextJs, AnswerFlow.next("  EXAM  "), "next 大小写/空白不敏感（  EXAM  ）")
            expectEq(nextJs, AnswerFlow.next("chapter_test"), "next 别名 chapter_test -> chapter")
            expectEq(nextJs, AnswerFlow.next("public_course"), "next 别名 public_course -> public")
            writeJs("build_next.js", AnswerFlow.buildForAsset(nextAsset, null))
        }

        // ── C) save() / switchSubQuestion()：有独立资产就填参，没有就明确 NO_FLOW（不编造）──
        checkKind(manifest, "save") { m -> AnswerFlow.save(m) }
        checkKind(manifest, "switch_sub") { m -> AnswerFlow.switchSubQuestion(m, "2") }
        // 缺省 index：有 switch_sub 资产时按参数契约填默认值；没有时明确 NO_FLOW。
        val switchAsset = pickAsset(manifest, "switch_sub")
        if (switchAsset == null) {
            expectEq("NO_FLOW:chapter", AnswerFlow.switchSubQuestion("chapter", null),
                "switchSubQuestion 缺省 index 也是 NO_FLOW（无资产时不编造）")
            expectEq("NO_FLOW:chapter", AnswerFlow.switchSubQuestion("章节测验", ""),
                "switchSubQuestion 空 index / 中文 mode -> NO_FLOW:chapter")
        } else {
            val jsNull = AnswerFlow.switchSubQuestion("chapter", null)
            check(!hasPlaceholder(jsNull), "switchSubQuestion 缺省 index 输出无占位符")
            expectEq(AnswerFlow.buildForAsset(switchAsset, null), jsNull,
                "switchSubQuestion 缺省 index = 参数默认值填充（同一套 fill 规则）")
            // chapter_switch.js 的唯一参数 = index：端到端验 index 真的填进了 __INDEX__。
            val rawSwitch = readAssetJs(switchAsset)
            val js2 = AnswerFlow.switchSubQuestion("chapter", "2")
            expectEq(rawSwitch.replace("__INDEX__", "2"), js2,
                "switchSubQuestion(chapter, 2) == 资产里的 __INDEX__ 逐字节换成 2")
            check(!hasPlaceholder(js2), "switchSubQuestion(chapter, 2) 输出无 __X__ 残留")
            val jsZh = AnswerFlow.switchSubQuestion("章节测验", "3")
            expectEq(rawSwitch.replace("__INDEX__", "3"), jsZh,
                "switchSubQuestion(章节测验, 3) 中文别名 + index=3")
            expectEq(js2, AnswerFlow.switchSubQuestion("CHAPter", "2"),
                "switchSubQuestion 大小写不敏感（CHAPter）")
            writeJs("switch_chapter_2.js", js2)
            writeJs("switch_chapter_zh_3.js", jsZh)
        }

        // ── D) 边界：未知/空 mode、未知资产名 ──
        expectEq("NO_FLOW:", AnswerFlow.next(""), "next(\"\") -> NO_FLOW:")
        expectEq("NO_FLOW:", AnswerFlow.next(null), "next(null) -> NO_FLOW:")
        expectEq("NO_FLOW:no_such_mode", AnswerFlow.next("no_such_mode"),
            "未知 mode -> NO_FLOW:<mode>")
        expectEq("NO_FLOW:", AnswerFlow.save(null), "save(null) -> NO_FLOW:")
        expectEq("NO_FLOW:no_such.js", AnswerFlow.buildForAsset("no_such.js", null),
            "未知资产名 -> NO_FLOW:<资产名>")

        // ── E) 参数填充契约（fillJs 与资产填充同一套规则）──
        // 数字原样 / 字符串 JSON 转义带引号 / 缺省 *Json -> [] / 绝不残留 __X__
        val tmpl = "(function(){var i=__INDEX__;var s=__NAME__;var a=__LISTJSON__;return i;})();"
        val escaped = "\"a\\\"b\\nc\""
        val filled = AnswerFlow.fillJs(tmpl, "{\"index\":2,\"name\":\"a\\\"b\\nc\"}")
        expectEq("(function(){var i=2;var s=" + escaped + ";var a=[];return i;})();", filled,
            "fillJs：数字原样 / 字符串 JSON 转义带引号 / 缺省 *Json -> []")
        check(!hasPlaceholder(filled), "fillJs 输出无 __X__ 残留")
        check(!filled.contains("\n"), "fillJs 字符串里的换行被转义（没把真换行塞进 JS）")
        writeJs("fill_whole.js", filled)

        val defaults = AnswerFlow.fillJs(tmpl, null)
        expectEq("(function(){var i=0;var s=\"\";var a=[];return i;})();", defaults,
            "fillJs(null 参数)：缺省 序号 0 / 字符串 \"\" / JSON []")
        writeJs("fill_defaults.js", defaults)

        expectEq("var x=\"\";", AnswerFlow.fillJs("var x=__WHATEVER__;", "{}"),
            "未声明参数（任意名字）也按默认填充，不残留占位符")
        expectEq("var i=3;", AnswerFlow.fillJs("var i=__INDEX__;", "{\"index\":3}"),
            "数字 JSON 值原样（3 -> 3）")
        expectEq("var f=true;", AnswerFlow.fillJs("var f=__FLAG__;", "{\"flag\":true}"),
            "布尔 JSON 值原样（true -> true）")
        expectEq("var s=\"北京\";", AnswerFlow.fillJs("var s=__NAME__;", "{\"name\":\"北京\"}"),
            "字符串 JSON 值带引号插入（北京 -> \"北京\"）")
        expectEq("", AnswerFlow.fillJs(null, null), "fillJs(null) -> 空串")
        var threw = false
        try {
            AnswerFlow.fillJs("var i=__INDEX__;", "not-json")
        } catch (t: Throwable) {
            threw = true
        }
        check(threw, "坏 paramsJson 抛异常（不静默按空参数处理）")
        threw = false
        try {
            AnswerFlow.fillJs("var i=__INDEX__;", "[]")
        } catch (t: Throwable) {
            threw = true
        }
        check(threw, "paramsJson 是 JSON 数组（不是对象）也抛异常")

        println("TestKt: checks=" + checks + " failures=" + failures)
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
            print(out.strip()[:4000])
        sys.exit(1)
    return r


def node_check(js_dir: pathlib.Path, label: str):
    """对目录下所有 *.js 跑 node --check，返回 (ok, 文件数, 失败列表)。"""
    files = sorted(js_dir.glob("*.js"))
    node = shutil.which("node")
    if node is None:
        print(TAG + " WARN: 没找到 node，跳过 " + label + " 的 node --check"
              "（语法闸门未跑，别把本结果当语法证据）")
        return False, len(files), []
    bad = []
    for f in files:
        nr = subprocess.run([node, "--check", str(f)], capture_output=True,
                            text=True, encoding="utf-8", errors="replace")
        if nr.returncode != 0:
            msg = ((nr.stderr or "") + (nr.stdout or "")).strip().replace("\n", " ")[:400]
            bad.append((f.name, msg))
    ver = subprocess.run([node, "--version"], capture_output=True, text=True).stdout.strip()
    print(TAG + " " + label + " node --check: %d/%d OK（node %s）"
          % (len(files) - len(bad), len(files), ver))
    for name, msg in bad:
        print("  FAIL node --check " + name + ": " + msg)
    return not bad, len(files), bad


# fixture 专用的临时资产（**只写在 out/ 下，不入库/不进 dex**）：
# 仓库里 save 没有资产（一代保存内嵌在作答 JS 里）、switch_sub 只有 chapter-only 的逐字片段；
# 但"有 save / 全模式 switch_sub 资产时"的选资产 + index 填充契约仍需端到端验证 ——
# 用临时资产跑同一套 TestCase 即可，不用在仓库里编造资产。
FIXTURE_SAVE_JS = "(function(){return 'fixture-save';})();"
FIXTURE_SWITCH_JS = "(function(){var idx=__INDEX__;return 'fixture-sub:'+idx;})();"


def write_fixture_assets(assets_dir: pathlib.Path) -> int:
    """在 out/ 下造一份临时 flow 资产（fixture save/switch_sub **排最前** + 真资产），返回资产数。

    fixture 排最前的理由：TestCase 的 `pickAsset()` 取 manifest 顺序里第一个同 kind 资产；
    仓库里已有 chapter-only 的 switch_sub 片段，若真资产排前面，fixture 分支就验证不到
    "临时全模式 switch_sub 的 index 填充"了。
    """
    assets_dir.mkdir(parents=True, exist_ok=True)
    repo_manifest = json.loads((ASSETS_FLOW / "manifest.json").read_text(encoding="utf-8"))
    fixture = {}
    for name, js, params, kind in (
            ("save.js", FIXTURE_SAVE_JS, [], "save"),
            ("switch_sub.js", FIXTURE_SWITCH_JS, ["index"], "switch_sub")):
        with open(assets_dir / name, "w", encoding="utf-8", newline="") as f:
            f.write(js)
        fixture[name] = {
            "source": "agent/tools/test_flow_jvm.py（桌面闸门 fixture，不入库/不进 dex）",
            "line": 0,
            "end_line": 0,
            "chars": len(js),
            "params": params,
            "kind": kind,
            "modes": list(MODES),
            "purpose": "fixture：验证 AnswerFlow 的参数填充契约（仓库里没有该资产的独立块）",
        }
    for name, info in repo_manifest.items():
        if name.startswith("x-"):
            fixture[name] = dict(info)  # 元数据键原样带上：验证生成器/TestCase 都会跳过它
            continue
        js = (ASSETS_FLOW / name).read_text(encoding="utf-8")
        with open(assets_dir / name, "w", encoding="utf-8", newline="") as f:
            f.write(js)
        fixture[name] = dict(info)
    text = json.dumps(fixture, ensure_ascii=False, indent=2) + "\n"
    with open(assets_dir / "manifest.json", "w", encoding="utf-8", newline="\n") as f:
        f.write(text)
    return sum(1 for n in fixture if not n.startswith("x-"))


def check_python_rules() -> bool:
    """Python 侧独立复查（不再依赖被测 Kotlin 代码）+ 接线断言。返回是否全过。"""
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

    # 1) 资产/manifest 与一代源码锚点（`x-` 前缀键 = 元数据，不是资产文件）
    raw_manifest = json.loads((ASSETS_FLOW / "manifest.json").read_text(encoding="utf-8"))
    ck(isinstance(raw_manifest, dict) and bool(raw_manifest), "manifest.json 是非空 JSON 对象")
    ck(all(isinstance(v, dict) for v in raw_manifest.values()),
       "manifest 每个顶层值都是对象")
    meta = {k: v for k, v in raw_manifest.items() if k.startswith("x-")}
    manifest = {k: v for k, v in raw_manifest.items() if not k.startswith("x-")}
    ck(set(raw_manifest) == set(manifest) | set(meta),
       "manifest 顶层键 = 资产 + x- 元数据（无其它形态）")
    on_disk = {p.name for p in ASSETS_FLOW.glob("*.js")}
    ck(set(manifest) == on_disk, "manifest 资产键集合 == assets/flow/*.js（%d 个）" % len(on_disk))
    src = SRC_MODULE_MAIN.read_text(encoding="utf-8")
    src_lines = src.splitlines()
    for name, info in manifest.items():
        path = ASSETS_FLOW / name
        js = path.read_text(encoding="utf-8")
        for key in ("source", "line", "end_line", "chars", "params", "kind", "modes", "purpose"):
            ck(key in info, name + " 的 manifest 有 " + key)
        ck(info.get("source") == "app/src/main/java/com/yinshibai/chaoxingx/xposed/ModuleMain.java",
           name + ": source 指向一代 ModuleMain.java")
        ck(info.get("chars") == len(js), name + ": manifest.chars == .js 字符数")
        line = int(info.get("line", 0))
        end_line = int(info.get("end_line", 0))
        fragment = bool(info.get("x-fragment"))
        if fragment:
            # 片段资产 = 逐字切片 + JS 循环变量参数化；不是 (function 整块。
            ck(not js.startswith("(function"), name + ": 片段资产是语句序列（非 (function 整块）")
            ck("__INDEX__" in js, name + ": 片段资产含循环变量占位 __INDEX__")
            ck(0 < line <= end_line <= len(src_lines),
               name + ": 片段 line/end_line 在源码范围内（%d:%d）" % (line, end_line))
            # provenance 独立复核：测试侧从源码现解 Java 字面量 -> 把 __INDEX__ 还原成 i
            # 必须逐字节等于资产 .js（与 gen_flow_js.py 的校验互为独立实现）。
            try:
                text = decode_source_slice("\n".join(src_lines[line - 1:end_line]))
                restored = js.replace("__INDEX__", "i")
                ck(restored == text, name + ": provenance（__INDEX__ -> i 还原后逐字节等于源码切片）")
                ck(text.count("eq(i)") == 3, name + ": 源码切片里 eq(i) 出现 3 次（参数化完整）")
            except ValueError as e:
                ck(False, name + ": provenance 复核失败: %s" % e)
        else:
            ck(js.startswith("(function"), name + ": 资产是以 (function 开头的整块 JS")
            ck(0 < line <= len(src_lines) and '"(function' in src_lines[line - 1],
               name + ": manifest.line 指向一代源码里的 (function 块（line=%d）" % line)
            ck(line <= end_line <= len(src_lines), name + ": line <= end_line 且在源码范围内")
        ck(info.get("kind") in KINDS, name + ": kind ∈ %s" % list(KINDS))
        modes = list(info.get("modes") or [])
        ck(bool(modes) and all(m in MODES for m in modes), name + ": modes 都是 5 模式之一")
        ck(bool(str(info.get("purpose", "")).strip()), name + ": 有 purpose 描述")
        declared = {p.upper() for p in (info.get("params") or [])}
        found = {m.group(1) for m in PLACEHOLDER.finditer(js)}
        ck(found == declared, name + ": JS 占位符 == manifest.params（%s）" % sorted(declared))

    # 2) 资产清单（漂移闸门：新增/删除 save、switch_sub 资产必须人工确认后更新文档+断言）
    kinds = [info.get("kind") for info in manifest.values()]
    ck("next" in kinds, "有 next（翻题）资产")
    next_modes = set()
    for info in manifest.values():
        if info.get("kind") == "next":
            next_modes |= set(info.get("modes") or [])
    ck(next_modes == set(MODES), "next 资产覆盖全部 5 模式（%s）" % sorted(next_modes))
    ck("save" not in kinds,
       "没有 save 资产（一代保存内嵌在作答 JS；x-embedded.save.chapter 记录宿主作答资产）")
    switch_assets = [n for n, i in manifest.items() if i.get("kind") == "switch_sub"]
    ck(len(switch_assets) == 1, "只有一个 switch_sub 资产（章节测验子题切换片段）：%s"
       % switch_assets)
    sjs = ""
    if switch_assets:
        sinfo = manifest[switch_assets[0]]
        ck(list(sinfo.get("modes") or []) == ["chapter"],
           "switch_sub 资产 modes == ['chapter']（其它模式继续 NO_FLOW，不跨模式派发）")
        ck(bool(sinfo.get("x-fragment")), "switch_sub 是片段资产（x-fragment=true）")
        sjs = (ASSETS_FLOW / switch_assets[0]).read_text(encoding="utf-8")
        for marker in (".readListNav", ".slidescroll", "trigger('tap')"):
            ck(marker in sjs, "switch_sub 片段含 swiper 切换标识 " + marker)

    # 3) flow 资产里不能混入作答/保存逻辑（next 只含翻题；switch 片段只含 swiper 切换）
    next_js = "\n".join((ASSETS_FLOW / n).read_text(encoding="utf-8")
                        for n, i in manifest.items() if i.get("kind") == "next")
    for marker in ("getTheNextQuestion", "nextQuestion", "topreview2"):
        ck(marker in next_js, "next 资产含翻题入口 " + marker)
    all_js = "\n".join((ASSETS_FLOW / n).read_text(encoding="utf-8") for n in manifest)
    for marker in ("connLineSetAnswer", "fireAnswerChangeEvent"):
        ck(marker not in all_js, "flow 资产没混入保存逻辑（" + marker + "）")
    ck(("swiper-slide" in all_js) == bool(switch_assets),
       "swiper-slide 只出现在 switch_sub 片段里（有资产才出现）")
    ck(next_js.count("swiper-slide") == 0, "next 资产里没有 swiper 切换逻辑")

    # 3b) x-embedded：没有独立块的 save + 片段宿主作答资产（机器可校验，防手写记录漂移）
    emb = meta.get("x-embedded") or {}
    ck(isinstance(emb, dict) and int(emb.get("schema", 0)) >= 1,
       "manifest 顶层有 x-embedded（schema>=1：内嵌在作答资产里的流程记录）")
    answer_manifest = json.loads((ASSETS_ANSWER / "manifest.json").read_text(encoding="utf-8"))
    save_ch = ((emb.get("save") or {}).get("chapter") or {})
    host = save_ch.get("asset", "")
    ck(host in answer_manifest, "x-embedded.save.chapter.asset 是已入库作答资产：" + host)
    if host in answer_manifest:
        host_js = (ASSETS_ANSWER / host).read_text(encoding="utf-8")
        for marker in (save_ch.get("markers") or []):
            ck(marker in host_js, "x-embedded.save 的 marker 在宿主作答资产里：" + marker)
        sline = int(save_ch.get("line", 0))
        ck(0 < sline <= len(src_lines) and "readComprehensionSetAnswer" in src_lines[sline - 1],
           "x-embedded.save.line 指向一代源码里的逐子题保存调用（line=%d）" % sline)
        ck(bool(str(save_ch.get("note", "")).strip()), "x-embedded.save 有 note（后续方案说明）")
    sw_emb = emb.get("switch_sub") or {}
    ck((sw_emb.get("source_block") or {}).get("asset") in answer_manifest,
       "x-embedded.switch_sub.source_block 是已入库作答资产")
    also = sw_emb.get("also_embedded_in") or []
    ck(len(also) >= 2, "x-embedded.switch_sub 记录完形/听力两处 style.display 实现（未抽）")
    for row in also:
        ck(row.get("asset") in answer_manifest and int(row.get("source_block_line", 0)) > 0,
           "x-embedded.switch_sub 其它实现记录合法：%s" % row.get("asset"))

    # 4) AnswerFlow.kt：API/约束
    flow_src = SRC_FLOW.read_text(encoding="utf-8")
    for sig in ("fun next(mode: String?): String",
                "fun save(mode: String?): String",
                "fun switchSubQuestion(mode: String?, index: String?): String",
                "fun buildForAsset(assetName: String?, paramsJson: String?): String",
                "fun fillJs(js: String?, paramsJson: String?): String",
                "const val NO_FLOW_PREFIX = \"NO_FLOW:\""):
        ck(sig in flow_src, "AnswerFlow 有 " + sig)
    for banned in ("import kotlin.reflect", "kotlinx.coroutines", "okhttp",
                   "import java.util.regex"):
        ck(banned not in flow_src, "AnswerFlow 不用 " + banned)
    ck("@JvmStatic" in flow_src, "AnswerFlow 的公开方法带 @JvmStatic（C 壳/Java 入口）")

    # 5) AgentBridge 接线：新入口 + 现有签名没被破坏
    bridge = SRC_BRIDGE.read_text(encoding="utf-8")
    for sig in ("public static String nextJs(String mode)",
                "public static String saveJs(String mode)",
                "public static String switchSubJs(String mode, String index)"):
        ck(sig in bridge, "AgentBridge 有 " + sig)
    for sig in ("public static String ask(",
                "public static String askWithImages(",
                "public static String parseHtml(",
                "public static String buildAnswerJs(",
                "public static String planAnswer("):
        ck(sig in bridge, "AgentBridge 现有签名未破坏：" + sig)
    for jni_name, jni_sig in (
            ("AgentBridge.nextJs", "(Ljava/lang/String;)Ljava/lang/String;"),
            ("AgentBridge.saveJs", "(Ljava/lang/String;)Ljava/lang/String;"),
            ("AgentBridge.switchSubJs",
             "(Ljava/lang/String;Ljava/lang/String;)Ljava/lang/String;")):
        ck(jni_name in bridge and jni_sig in bridge,
           "AgentBridge 里有 C 壳 JNI 签名说明：" + jni_name)

    # 6) build_core.py 接线：flow 资产生成 + --no-sync/--emit-header 行为不变
    build_src = SRC_BUILD_CORE.read_text(encoding="utf-8")
    ck("gen_flow_assets.py" in build_src, "build_core.py 引用 gen_flow_assets.py")
    ck("def step_flow_assets()" in build_src, "build_core.py 有 step_flow_assets()")
    ck("step_answer_assets()\n    step_flow_assets()\n    step_kotlinc(" in build_src,
       "build_core.py 在 kotlinc 之前生成 flow 资产")
    ck('"--no-sync"' in build_src, "build_core.py 仍支持 --no-sync")
    ck('"--emit-header"' in build_src, "build_core.py 仍支持 --emit-header")

    # 7) README 文档锚点（C 壳待接 #NEXTJS）
    readme = README.read_text(encoding="utf-8")
    for anchor in ("assets/flow", "AnswerFlow", "nextJs", "#NEXTJS", "test_flow_jvm.py",
                   "NO_FLOW"):
        ck(anchor in readme, "README 有 flow 文档锚点 " + anchor)

    print(TAG + " Python 侧断言：%d 项检查，%d 项失败" % (checks, bad))
    return bad == 0


def main() -> int:
    # 前置：仓库文件/工具
    for path in (ASSETS_FLOW / "manifest.json", SRC_FLOW, SRC_BRIDGE, LOG_STUB,
                 JSON_JAR, GEN_FLOW_JS, GEN_FLOW_ASSETS_PY, SRC_MODULE_MAIN):
        if not path.is_file():
            print(TAG + " FAIL —— 缺 " + str(path.relative_to(ROOT)))
            print("RESULT: FAIL")
            return 1
    if not ASSETS_ANSWER.is_dir():
        print(TAG + " FAIL —— 缺 agent/core/assets/answer（gen_flow_js 的审计需要它）")
        print("RESULT: FAIL")
        return 1

    tc = bc.find_kotlin_toolchain()
    print(TAG + " kotlin: " + bc.kotlin_compiler_version(tc))
    print(TAG + " kotlin stdlib: " + str(tc.stdlib))

    if OUT.exists():
        shutil.rmtree(OUT)
    OUT.mkdir(parents=True, exist_ok=True)

    # 1) 资产防漂移 + 漏抽审计（gen_flow_js --check）
    r = subprocess.run([sys.executable, str(GEN_FLOW_JS), "--check"],
                       capture_output=True, text=True, encoding="utf-8", errors="replace")
    out = ((r.stdout or "") + (r.stderr or "")).strip()
    for line in out.splitlines():
        print("  " + line)
    drift_ok = r.returncode == 0 and "RESULT: PASS" in out
    # 2) Python 侧独立复查 + 接线断言
    py_ok = check_python_rules()

    # 3) 生成 AnswerFlowAssets.kt（--out 到闸门自己的 out），并验生成器确定性
    gen_kt = OUT / "gen/cxagent/core/AnswerFlowAssets.kt"
    run([sys.executable, GEN_FLOW_ASSETS_PY, "--out", gen_kt],
        "gen_flow_assets.py（生成 AnswerFlowAssets.kt）")
    run([sys.executable, GEN_FLOW_ASSETS_PY, "--check", "--out", gen_kt],
        "gen_flow_assets.py --check（生成器确定性）")

    # 4) 编 android.util.Log 替身（AnswerFlow 用 Log.w 记 NO_FLOW）
    stub_out = OUT / "stub-classes"
    stub_out.mkdir(parents=True, exist_ok=True)
    run(["javac", "-encoding", "UTF-8", "-d", stub_out, LOG_STUB],
        "javac（android.util.Log JVM 替身）")

    # 5) 写 TestCase.kt 并 kotlinc 编 AnswerFlowAssets + AnswerFlow + TestCase
    test_kt = OUT / "TestCase.kt"
    test_kt.write_text(TESTCASE_KT, encoding="utf-8", newline="\n")
    classes = OUT / "classes"
    classes.mkdir(parents=True, exist_ok=True)
    sep = os.pathsep
    # 桌面 JVM 上 org.json 来自仓库 jar（android.jar 里那份是 stub 跑不了）。
    cp = sep.join([str(JSON_JAR), str(tc.stdlib), str(stub_out)])
    run(tc.compiler_command() + [
        "-no-stdlib",
        "-jvm-target", "1.8",
        "-classpath", cp,
        "-d", classes,
        str(gen_kt),
        str(SRC_FLOW),
        str(test_kt),
    ], "kotlinc（AnswerFlowAssets + AnswerFlow + TestCase）")

    # 6) 跑 TestCase（真 org.json + stdlib + Log 替身）
    js_out = OUT / "js"
    js_out.mkdir(parents=True, exist_ok=True)
    java_cp = sep.join([str(classes), cp])
    r = subprocess.run(
        ["java", "-Dfile.encoding=UTF-8", "-Dstdout.encoding=UTF-8", "-Dstderr.encoding=UTF-8",
         "-cp", java_cp, "cxagent.core.TestCase", str(ASSETS_FLOW), str(js_out)],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    test_out = ((r.stdout or "") + (r.stderr or "")).strip()
    for line in test_out.splitlines():
        print("  " + line)
    jvm_checks = 0
    m = re.search(r"TestKt: checks=(\d+) failures=(\d+)", test_out)
    if m:
        jvm_checks = int(m.group(1))
    test_ok = r.returncode == 0 and "failures=0" in (m.group(0) if m else "")
    expect_min_checks = 80
    if jvm_checks < expect_min_checks:
        print(TAG + " FAIL —— JVM 断言只有 %d 项 < %d（TestCase 没跑完整？）"
              % (jvm_checks, expect_min_checks))
        test_ok = False

    # 7) node --check 每个填好的 JS（真资产）
    node_ok, node_files, node_bad = node_check(js_out, "真资产")
    # 期望输出文件数：5 en next + 5 zh next + build_next + fill_whole + fill_defaults = 13
    expect_min_files = 13
    files_ok = node_files >= expect_min_files
    if not files_ok:
        print(TAG + " FAIL —— 输出 JS 文件数 %d < %d（TestCase 没跑完整？）"
              % (node_files, expect_min_files))

    # 8) fixture 分支（只在 out/ 下，不入库/不进 dex）：仓库里没有 save/switch_sub 资产
    #    （一代没有独立块），用临时资产证明"将来抽到子题切换资产时 index 会被正确填入"。
    fixture_root = OUT / "fixture"
    fixture_assets = fixture_root / "assets"
    n_fixture = write_fixture_assets(fixture_assets)
    print(TAG + " fixture：临时 flow 资产 %d 个（真 next + fixture save/switch_sub，不入库）"
          % n_fixture)
    fixture_kt = fixture_root / "gen/cxagent/core/AnswerFlowAssets.kt"
    run([sys.executable, GEN_FLOW_ASSETS_PY, "--assets-dir", fixture_assets,
         "--out", fixture_kt],
        "gen_flow_assets.py --assets-dir（fixture：save/switch_sub）")
    fixture_classes = fixture_root / "classes"
    fixture_classes.mkdir(parents=True, exist_ok=True)
    run(tc.compiler_command() + [
        "-no-stdlib", "-jvm-target", "1.8", "-classpath", cp,
        "-d", fixture_classes, str(fixture_kt),
    ], "kotlinc（fixture AnswerFlowAssets.kt）")
    fixture_js = fixture_root / "js"
    fixture_js.mkdir(parents=True, exist_ok=True)
    # 关键：fixture_classes 排在真 classes **之前**，让 fixture 的 AnswerFlowAssets 生效。
    fixture_cp = sep.join([str(fixture_classes), str(classes), cp])
    r = subprocess.run(
        ["java", "-Dfile.encoding=UTF-8", "-Dstdout.encoding=UTF-8", "-Dstderr.encoding=UTF-8",
         "-cp", fixture_cp, "cxagent.core.TestCase", str(fixture_assets), str(fixture_js)],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    fix_out = ((r.stdout or "") + (r.stderr or "")).strip()
    # 只打印关键行（index 填充/保存分支/失败/汇总），避免刷屏
    for line in fix_out.splitlines():
        if (line.startswith("FAIL") or "TestKt:" in line or "switch_sub(" in line
                or "switchSubQuestion" in line or "save(" in line):
            print("  " + line)
    m = re.search(r"TestKt: checks=(\d+) failures=(\d+)", fix_out)
    fixture_checks = int(m.group(1)) if m else 0
    fixture_ok = (r.returncode == 0 and m is not None and m.group(2) == "0"
                  and fixture_checks >= 60)
    if not fixture_ok:
        print(TAG + " FAIL —— fixture 分支失败（switch_sub index 填充/资产选择）；完整输出：")
        print(fix_out[:6000])
    fixture_node_ok, fixture_node_files, _fix_bad = node_check(fixture_js, "fixture")
    fixture_files_ok = fixture_node_files >= expect_min_files
    if not fixture_files_ok:
        print(TAG + " FAIL —— fixture 输出 JS 文件数 %d < %d"
              % (fixture_node_files, expect_min_files))

    ok = (drift_ok and py_ok and test_ok and node_ok and not node_bad and files_ok
          and fixture_ok and fixture_node_ok and fixture_files_ok)
    print(TAG + " 汇总：资产防漂移=%s Python 断言=%s JVM(真资产)=%s（%d 项断言）"
          " fixture(switch_sub index)=%s（%d 项断言）node=%d/%d + %d/%d 文件"
          % ("PASS" if drift_ok else "FAIL", "PASS" if py_ok else "FAIL",
             "PASS" if test_ok else "FAIL", jvm_checks,
             "PASS" if fixture_ok else "FAIL", fixture_checks,
             node_files - len(node_bad), node_files,
             fixture_node_files - len(_fix_bad), fixture_node_files))
    print("RESULT: " + ("PASS" if ok else "FAIL"))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
