#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""AnswerScripts / 作答 JS 资产的桌面 JVM 闸门（不依赖 Android/设备/超星）。

链路：
  1) 用 agent/tools/gen_answer_assets.py 从仓库资产（manifest.json + *.js）生成 AnswerAssets.kt；
  2) 用跟 build_core.py **同一套** Kotlin 工具链定位（import build_core，别写第二份）跑 kotlinc，
     把 AnswerAssets.kt + AnswerScripts.kt + 本脚本内嵌的 TestCase.kt 编到 out/jvm-test2/classes；
  3) 用**真 org.json**（agent/core/libs/json-20240303.jar）+ 真 kotlin-stdlib 在 JVM 上跑 TestCase：
     - 生成的 JS 文本/params 与仓库 manifest+*.js 逐字节一致（生成物没漂移）；
     - 每个资产按 manifest 参数样例、以及空参数（全默认）各填一次，`__X__` 占位符都必须是 0 个；
     - mode/type → 资产映射表（含中文 mode 别名、未知 mode/type → NO_ASSET）；
     - `single_choice` 有独立资产 `11559_...`（抽取器修好后新增），5 个 mode 都映射到它，
       填参后含 `.singleoption`/`考试单选题` 片段，不再返回 NO_ASSET；
     - 参数语义：字符串原样插入、数字 toString、缺省参数安全默认；
     - 坏 paramsJson 抛异常（不静默按空参数处理）；
  4) 对每个填充后的输出跑 `node --check` 验 JS 语法（node 不在时 WARN 跳过，不冒充 PASS 证据）；
  5) C 侧纯逻辑判据（`main.cpp` 的 #ANSWERJS 多 WebView 回执聚合 / #AI2 AI 网络错误分类）：
     用 Python 镜像断言字符串判据 + 断言判据串原样出现在对应 C 函数体里（防两边漂移）。
     （C 函数本身由 `NDK clang++ -fsyntax-only main.cpp` 单独验编译，不在本脚本里跑）

用法：python agent/tools/test_answer_scripts_jvm.py
输出 RESULT: PASS/FAIL；FAIL 时退出码非 0。
"""
import os
import shutil
import subprocess
import sys
import pathlib

ROOT = pathlib.Path(__file__).resolve().parents[2]  # agent/tools -> agent -> 仓库根
CORE = ROOT / "agent/core"
TOOLS = ROOT / "agent/tools"
ASSETS = CORE / "assets/answer"
SRC_ANSWER_SCRIPTS = CORE / "src/cxagent/core/AnswerScripts.kt"
JSON_JAR = CORE / "libs/json-20240303.jar"
GEN_ASSETS_PY = TOOLS / "gen_answer_assets.py"
OUT = CORE / "out/jvm-test2"

sys.path.insert(0, str(TOOLS))
import build_core as bc  # noqa: E402  （复用 Kotlin 工具链定位 / 编译器命令，单一事实来源）

TAG = "[test_answer_scripts_jvm]"
MAIN_CPP = ROOT / "agent/zygisk/src/main.cpp"

# ── C 侧纯逻辑判据（main.cpp；Python 镜像必须与 C 源码同步）─────────────────
# 镜像 main.cpp answer_receipt_ok()：多 WebView 作答回执 → 是否算"成功命中"
RECEIPT_FAIL = ("未找到", "未匹配", "未命中", "失败", "异常", "no_", "no-", "JSERR")
RECEIPT_OK = ("已选", "已填", "AI作答", "selected")
# 镜像 main.cpp ai_failure_is_network()：AI 请求失败里哪些算网络层异常
AI_NET_MARKERS = ("UnknownHostException", "SocketTimeoutException", "ConnectException",
                  "Unable to resolve host")


def answer_receipt_ok(text):
    """Python 镜像 main.cpp 的 answer_receipt_ok()（成功/失败判据顺序也必须一致）。"""
    if not text:
        return False
    if text in ("null", "(null)"):
        return False
    if text.startswith("无"):
        return False
    if any(m in text for m in RECEIPT_FAIL):
        return False
    if any(m in text for m in RECEIPT_OK):
        return True
    return True   # 兜底：既没成功词也不像失败 → 算命中（C 侧同此约定）


def ai_failure_is_network(text):
    """Python 镜像 main.cpp 的 ai_failure_is_network()。"""
    return bool(text) and any(m in text for m in AI_NET_MARKERS)


def c_function_body(src: str, signature: str) -> str:
    """粗取 C 函数体：从函数签名到第一个顶格 '}'（够用于"判据串在不在函数里"）。"""
    i = src.find(signature)
    if i < 0:
        return ""
    j = src.find("\n}\n", i)
    return src[i:j + 3] if j >= 0 else ""


def check_c_rules() -> bool:
    """#ANSWERJS 回执聚合 / #AI2 AI 网络错误分类的纯逻辑：Python 镜像断言 + main.cpp 判据串对齐。"""
    bad = 0

    def ck(ok, msg):
        nonlocal bad
        if ok:
            print("  OK   " + msg)
        else:
            print("  FAIL " + msg)
            bad += 1

    # 真实现场（2026-10-28 作业页）：5 个 WebView 里只有题目那个命中
    receipt_cases = [
        ("作业单选题已选key=D", True),
        ("作业未找到选项 key=D", False),
        ("章节测验单选已选1", True),
        ("章节测验未找到选项", False),
        ("考试判断题已选第2个选项", True),
        ("随堂填空题已填写: 北京 (第1题)", True),
        ("章节测验填空已填2空", True),             # 是"已填"，不是"已填写"
        ("随堂简答题已填写: 答案 (第1题)", True),
        ("AI作答:填空2/2空(北京 | 2)", True),
        ("exam-selected via .singleQuesId", True),  # 一代 selectFirstOption 的英文回执
        ("随堂填空题异常: TypeError: x", False),
        ("no-option", False),
        ("no_options", False),
        ("JSERR: boom", False),
        ("null", False),
        ("(null)", False),
        ("", False),
        (None, False),
        ("无选项", False),
        ("其他自定义回执", True),                   # 兜底：非已知失败形态算命中
    ]
    for text, want in receipt_cases:
        ck(answer_receipt_ok(text) == want,
           "回执判据 %r -> %s" % (text, "命中" if want else "忽略"))

    net_cases = [
        ("FAILED: java.net.UnknownHostException: Unable to resolve host \"api.x\"", True),
        ("FAILED: java.net.SocketTimeoutException: timeout", True),
        ("FAILED: java.net.ConnectException: Failed to connect to /1.2.3.4:443", True),
        ("FAILED: Unable to resolve host", True),
        ("FAILED: java.lang.IllegalStateException: 配置不可用：缺 api_url 或 model", False),
        ("FAILED: java.io.IOException: HTTP 500", False),
        ("HTTP=200\n{}", False),
        ("", False),
        (None, False),
    ]
    for text, want in net_cases:
        ck(ai_failure_is_network(text) == want,
           "网络错误分类 %r -> %s" % ((text or "")[:64], "网络不可用" if want else "其它失败"))

    if not MAIN_CPP.is_file():
        ck(False, "缺 %s" % MAIN_CPP.relative_to(ROOT))
        return bad == 0
    src = MAIN_CPP.read_text(encoding="utf-8")
    receipt_body = c_function_body(src, "static bool answer_receipt_ok")
    net_body = c_function_body(src, "static bool ai_failure_is_network")
    ck(bool(receipt_body), "main.cpp 有 answer_receipt_ok()")
    ck(bool(net_body), "main.cpp 有 ai_failure_is_network()")
    missing = [m for m in RECEIPT_FAIL + RECEIPT_OK + ("null", "(null)", "无")
               if m not in receipt_body]
    ck(not missing, "answer_receipt_ok() 判据串与 Python 镜像一致"
                    + ("" if not missing else "，C 里缺: " + ",".join(missing)))
    missing = [m for m in AI_NET_MARKERS if m not in net_body]
    ck(not missing, "ai_failure_is_network() 判据串与 Python 镜像一致"
                    + ("" if not missing else "，C 里缺: " + ",".join(missing)))

    # 接线断言：聚合落盘/挂点/汇总单行日志/AI2 失败分类与"先落盘再分类"
    ck("/cache/cx-answer-result.json" in src, "回执聚合落盘路径 cache/cx-answer-result.json")
    missing_keys = [k for k in (r'\"ok\":', r'\"hits\":', r'\"ignored\":') if k not in src]
    ck(not missing_keys, "聚合 JSON 含 ok/hits/ignored 字段")
    ck("ans_agg_begin();" in src, "作答 JS 派发前调 ans_agg_begin()")
    ck("ans_agg_on_dispatch(ctx.found)" in src, "nativeRun 收尾记录本轮 WebView 个数")
    ck("ans_agg_on_result((int)tag, unwrapped)" in src, "cxNativeResult 收集每条回执（tag=WebView 序号）")
    ck("if (g_ansExpected < 0) return;" in src, "聚合丢弃早于派发规模确认的陈旧回执")
    ck('LOGI("ANSWERJS 汇总：ok=%s hits=%d/%d"' in src, "汇总只打一行（hits=命中/总数）")
    ck("__sync_add_and_fetch(&g_ansGot, 1)" in src, "回执计数用 __sync 原子累加")
    ck("AI2 失败 @ AI 网络不可用" in src, "#AI2 网络错误日志前缀")
    ck("AI2 失败 @ AI 请求" in src, "#AI2 其它失败日志前缀")
    i_chain = src.find("static void core_ai2_chain")
    i_dump = src.find("write_text_file(kAiTextPath", i_chain)
    i_net = src.find("AI2 失败 @ AI 网络不可用", i_chain)
    ck(i_chain >= 0 and i_dump >= 0 and i_net >= 0 and i_dump < i_net,
       "#AI2 先落盘 cache/cx-ai.txt 再判定失败分类（失败也留证）")
    return bad == 0

# TestCase.kt：桌面 JVM 测试入口（生成到 out/jvm-test2/TestCase.kt，不入库）。
# 只依赖 org.json + kotlin-stdlib + AnswerAssets/AnswerScripts；不碰 android.*。
TESTCASE_KT = r'''package cxagent.core

import org.json.JSONArray
import org.json.JSONObject
import java.io.File
import kotlin.system.exitProcess

/**
 * AnswerScripts 桌面 JVM 闸门（由 agent/tools/test_answer_scripts_jvm.py 生成并运行）。
 *
 * args[0] = 仓库资产目录（manifest.json + *.js）；args[1] = 填充后 JS 的输出目录（给 node --check）。
 */
object TestCase {
    private var failures = 0
    private lateinit var assetsDir: File
    private lateinit var jsOutDir: File

    private fun check(ok: Boolean, msg: String) {
        if (ok) {
            println("OK   " + msg)
        } else {
            println("FAIL " + msg)
            failures++
        }
    }

    /** manifest 参数名 -> 样例值（JSON 数字 / JS 数组字面量字符串 / 普通字符串）。 */
    private fun sampleValue(param: String): Any {
        val lower = param.lowercase()
        return when {
            lower.endsWith("index") -> 2
            lower.endsWith("json") -> "[2,4]"
            else -> "样例"
        }
    }

    private fun manifestNames(manifest: JSONObject): List<String> {
        val names = ArrayList<String>()
        val it = manifest.keys()
        while (it.hasNext()) names.add(it.next())
        return names
    }

    private fun manifestParams(manifest: JSONObject, name: String): List<String> {
        val params = ArrayList<String>()
        val arr = manifest.getJSONObject(name).getJSONArray("params")
        for (i in 0 until arr.length()) params.add(arr.getString(i))
        return params
    }

    private fun writeJs(name: String, js: String) {
        File(jsOutDir, name).writeText(js)
    }

    private fun paramsJson(vararg pairs: Pair<String, Any>): String {
        val obj = JSONObject()
        for ((k, v) in pairs) obj.put(k, v)
        return obj.toString()
    }

    /** QuestionParser.parseHtml() 的 ok 信封（真 shape：ok/mode/containerCount/question）。 */
    private fun envelope(mode: String, qType: String, typeCn: String): String {
        val options = JSONArray()
        options.put(JSONObject().put("key", "A").put("text", "1"))
        options.put(JSONObject().put("key", "B").put("text", "2"))
        options.put(JSONObject().put("key", "C").put("text", "3"))
        options.put(JSONObject().put("key", "D").put("text", "4"))
        val question = JSONObject()
            .put("question_type", qType)
            .put("type_cn", typeCn)
            .put("stem", "1+1=?")
            .put("index", 1)
            .put("options", options)
            .put("is_exam_mode", true)
        return JSONObject()
            .put("ok", true)
            .put("mode", mode)
            .put("containerCount", 1)
            .put("question", question)
            .toString()
    }

    private fun jsonOrNull(text: String): JSONObject? = try {
        JSONObject(text)
    } catch (t: Throwable) {
        null
    }

    /**
     * plan() 断言 + 串起来验证：plan -> params -> build() -> 合法 JS（写文件给 node --check）。
     * @param wantParams 期望的 params 键值（字符串比较：数字 2 与 "2" 都算 "2"）
     * @param wantJs     生成 JS 里必须出现的关键片段
     */
    private fun checkPlanAndBuild(label: String, planJson: String, wantMode: String, wantType: String,
                                  wantParams: Map<String, String>, wantJs: List<String>) {
        val plan = jsonOrNull(planJson)
        check(plan != null, label + ": plan 是合法 JSON")
        if (plan == null) return
        check(!plan.has("error"), label + ": plan 无 error（" + plan.optString("error", "") + "）")
        check(plan.optString("mode", "") == wantMode, label + ": mode=" + wantMode)
        check(plan.optString("type", "") == wantType, label + ": type=" + wantType)
        val params = plan.optJSONObject("params")
        check(params != null, label + ": params 是 JSON 对象")
        if (params == null) return
        for ((k, v) in wantParams) {
            check(params.optString(k, "__MISSING__") == v, label + ": params." + k + "=" + v)
        }
        val js = AnswerScripts.build(plan.optString("mode"), plan.optString("type"), params.toString())
        check(!js.startsWith(AnswerScripts.NO_ASSET_PREFIX) && !js.startsWith("FAILED:"),
              label + ": params 能喂 build() 得到 JS")
        check(countPlaceholders(js) == 0, label + ": build 输出无 __X__ 残留")
        for (snippet in wantJs) check(js.contains(snippet), label + ": JS 含 " + snippet)
        val sb = StringBuilder()
        for (c in label) {
            if (c in 'A'..'Z' || c in 'a'..'z' || c in '0'..'9' || c == '-') sb.append(c)
            else if (c == ' ') sb.append('_')
        }
        writeJs("plan-" + sb.toString() + ".js", js)
    }

    private fun planErrorMessage(planJson: String): String {
        val obj = jsonOrNull(planJson)
        return if (obj == null) "<不是合法 JSON: " + planJson.take(120) + ">" else obj.optString("error", "")
    }

    /** 手写扫描 `__NAME__` 占位符个数（不用正则，镜像 AnswerScripts 的实现思路）。 */
    private fun countPlaceholders(js: String): Int {
        var count = 0
        var i = 0
        val n = js.length
        while (i + 3 < n) {
            if (js[i] == '_' && js[i + 1] == '_') {
                var j = i + 2
                while (j + 1 < n && isTokenChar(js[j]) && !(js[j] == '_' && js[j + 1] == '_')) j++
                if (j > i + 2 && j + 1 < n && js[j] == '_' && js[j + 1] == '_') {
                    count++
                    i = j + 2
                    continue
                }
            }
            i++
        }
        return count
    }

    private fun isTokenChar(c: Char): Boolean = c in 'A'..'Z' || c in '0'..'9' || c == '_'

    @JvmStatic
    fun main(args: Array<String>) {
        assetsDir = File(args[0])
        jsOutDir = File(args[1])
        jsOutDir.mkdirs()

        val manifest = JSONObject(File(assetsDir, "manifest.json").readText())
        val names = manifestNames(manifest)
        println("assets=" + names.size)
        check(AnswerScripts.assetNames().size == names.size,
              "资产数一致：AnswerAssets=" + AnswerScripts.assetNames().size + " manifest=" + names.size)

        // ── 1) 生成物没漂移 + 每个资产填完参数后不留占位符 ──
        for (name in names) {
            val asset = AnswerAssets.js[name]
            check(asset != null, "AnswerAssets 含资产 " + name)
            if (asset == null) continue
            // 资产 .js 在 Windows 上是 CRLF（gen_answer_js.py 文本模式写盘），生成物里是 LF；
            // 比较前把行尾归一成 LF —— JS 语义以 LF 版为准（manifest.chars 也是按 LF 数出来的）。
            val raw = File(assetsDir, name).readText().replace("\r\n", "\n").replace("\r", "\n")
            check(asset.js == raw, name + ": JS 文本与仓库 .js 一致（行尾归一为 LF）")
            check(asset.params == manifestParams(manifest, name), name + ": params 与 manifest 一致")

            val sample = JSONObject()
            for (p in asset.params) sample.put(p, sampleValue(p))
            val filled = AnswerScripts.buildForAsset(name, sample.toString())
            check(!filled.startsWith(AnswerScripts.NO_ASSET_PREFIX), name + ": 按资产名可实例化")
            check(countPlaceholders(filled) == 0, name + ": 样例参数填完后 __X__ 占位符=0")
            writeJs("asset-" + name, filled)

            val defaultFilled = AnswerScripts.buildForAsset(name, "{}")
            check(countPlaceholders(defaultFilled) == 0, name + ": 空参数（全默认）填完后 __X__ 占位符=0")
            writeJs("default-" + name, defaultFilled)
        }

        // ── 2) mode/type -> 资产 映射表 ──
        // 一代 executeAnswerForQuestion 只按 type 分派（JS 内部再判页面模式），
        // 所以同一个 type 在多个 mode 下应选中同一资产。
        val combos = listOf(
            Triple("exam", "single_choice", "11559_chapter_exam_public_quiz__single_judge.js"),
            Triple("homework", "single_choice", "11559_chapter_exam_public_quiz__single_judge.js"),
            Triple("exam", "multi_choice", "11708_chapter_exam_quiz__single.js"),
            Triple("homework", "multi_choice", "11708_chapter_exam_quiz__single.js"),
            Triple("chapter", "true_false", "11890_chapter_exam_public_quiz__single_judge.js"),
            Triple("homework", "fill_blank", "12125_chapter_quiz__single_blank_short.js"),
            Triple("quiz", "short_answer", "12440_quiz__short.js"),
            Triple("homework", "reading_comprehension", "12013_homework__multi_single_judge.js"),
            Triple("homework", "cloze", "12365_homework__blank_cloze.js"),
            Triple("homework", "matching", "12629_homework__matching.js"),
            Triple("homework", "sorting", "12668_homework__matching.js"),
            Triple("homework", "listening", "12708_homework__single_cloze.js"),
            Triple("homework", "shared_options", "12708_homework__single_cloze.js"),
            Triple("homework", "accounting_entry", "12769_homework__misc.js"),
            Triple("exam", "fallback", "13436_exam__single_judge.js"),
            Triple("homework", "default", "13436_exam__single_judge.js"),
        )
        for ((mode, type, assetName) in combos) {
            val built = AnswerScripts.build(mode, type, "{}")
            val want = AnswerScripts.buildForAsset(assetName, "{}")
            check(built == want, "build(" + mode + "," + type + ") -> " + assetName)
        }
        // single_choice 是 2026-10-29 补的资产（一代 11559 块，抽取器跳过拼接块里的 Java 注释后
        // 才抽全）：5 个 mode 都必须映射到它，别只映射一个模式。
        for (m in listOf("exam", "homework", "chapter", "quiz", "public")) {
            check(AnswerScripts.build(m, "single_choice", "{}") ==
                  AnswerScripts.buildForAsset("11559_chapter_exam_public_quiz__single_judge.js", "{}"),
                  "single_choice 在 " + m + " 下映射到 11559 单选择资产")
        }
        // parseHtml 的 mode 信封是中文（考试/作业/…），C 壳可能直接把中文名透传进来。
        check(AnswerScripts.build("考试", "multi_choice", "{}") ==
              AnswerScripts.build("exam", "multi_choice", "{}"), "中文 mode 别名：考试 -> exam")

        // ── 3) 参数语义 ──
        // single_choice（2026-10-29 新补的资产）：不再 NO_ASSET，参数要真的填进去
        val examSingle = AnswerScripts.build("exam", "single_choice",
            paramsJson("selectedIndex" to 2, "currentQuestionIndex" to 0))
        check(!examSingle.startsWith(AnswerScripts.NO_ASSET_PREFIX), "single_choice 不再返回 NO_ASSET")
        check(examSingle.contains("var targetIdx = 2 - 1;"), "single_choice 填进 selectedIndex=2")
        check(examSingle.contains(".singleoption"), "single_choice 输出含考试单选选择器 .singleoption")
        check(examSingle.contains("考试单选题已选第"), "single_choice 输出是单选用 JS（含'考试单选题'提示）")
        check(countPlaceholders(examSingle) == 0, "single_choice 输出无 __X__ 占位符")
        writeJs("build-exam-single.js", examSingle)

        val singleDefault = AnswerScripts.build("exam", "single_choice", "{}")
        check(singleDefault.contains("var targetIdx = 0 - 1;"), "缺省 selectedIndex -> 0")

        val examMulti = AnswerScripts.build("exam", "multi_choice",
            paramsJson("indicesJson" to "[2,4]", "currentQuestionIndex" to 0))
        check(examMulti.contains("targetIndices"), "exam/multi_choice 输出含 targetIndices 关键片段")
        check(examMulti.contains("var targetIndices = [2,4];"), "exam/multi_choice 填进 indicesJson=[2,4]")
        check(countPlaceholders(examMulti) == 0, "exam/multi_choice 输出无 __X__ 占位符")
        writeJs("build-exam-multi.js", examMulti)

        val examMultiDefault = AnswerScripts.build("exam", "multi_choice", "{}")
        check(examMultiDefault.contains("var targetIndices = [];"), "缺省 indicesJson -> []")
        check(examMultiDefault.contains("var questionIndex = 0;"), "缺省 currentQuestionIndex -> 0")

        val fb = AnswerScripts.build("作业", "fill_blank",
            paramsJson("answersJson" to "[\"北京\",\"上海\"]", "currentQuestionIndex" to 2))
        check(fb.contains("var answers = [\"北京\",\"上海\"];"), "字符串参数原样插入（填空题答案数组）")
        check(fb.contains("var questionIndex = 2;"), "数字参数 toString（currentQuestionIndex=2）")

        val upper = AnswerScripts.build("exam", "multi_choice",
            paramsJson("INDICESJSON" to "[5]", "CurrentQuestionIndex" to "1"))
        check(upper.contains("var targetIndices = [5];"), "参数键大小写不敏感")
        check(upper.contains("var questionIndex = 1;"), "字符串数字原样插入")

        // ── 4) NO_ASSET / 异常边界 ──
        check(AnswerScripts.build("practice", "multi_choice", "{}") == "NO_ASSET:practice/multi_choice",
              "未知 mode -> NO_ASSET:<mode>/<type>")
        check(AnswerScripts.build("exam", "no_such_type", "{}") == "NO_ASSET:exam/no_such_type",
              "未知 type -> NO_ASSET:<mode>/<type>")
        check(AnswerScripts.build(null, null, null) == "NO_ASSET:/", "null mode/type -> NO_ASSET:/")
        check(AnswerScripts.buildForAsset("no-such-asset.js", "{}") == "NO_ASSET:no-such-asset.js",
              "未知资产名 -> NO_ASSET:<资产名>")
        // 注：single_choice 以前是"已知缺口"（返回 NO_ASSET）；2026-10-29 补上 11559 资产后
        // 已在上面「参数语义」里改成正向断言，这里不再钉旧行为。

        var threw = false
        try {
            AnswerScripts.build("exam", "multi_choice", "not-json")
        } catch (t: Throwable) {
            threw = true
        }
        check(threw, "坏 paramsJson 抛异常（不静默按空参数处理）")
        threw = false
        try {
            AnswerScripts.build("exam", "multi_choice", "[]")
        } catch (t: Throwable) {
            threw = true
        }
        check(threw, "paramsJson 是 JSON 数组（不是对象）也抛异常")

        // ── 5) plan()：#AI2 全链路归一化（信封 + AI 原文 -> 作答参数 -> build）──
        // 输入 = QuestionParser.parseHtml() 的信封 + AgentBridge.ask() 的返回值；
        // 输出 = {"mode","type","params"}，params 必须能直接喂 build() 且 node --check 过。
        // 路径 = planAnswer 的实际调用方式：mode/type 提示传空串，全靠信封/AI 原文。
        val envExamSingle = envelope("考试", "single_choice", "单选题")
        val envExamMulti = envelope("考试", "multi_choice", "多选题")
        val envExamJudge = envelope("考试", "true_false", "判断题")
        val envHwBlank = envelope("作业", "fill_blank", "填空题")
        val envQuizShort = envelope("随堂练习", "short_answer", "简答题")

        // (1) 考试 + 单选：AI answer 用字母 "A" -> selectedIndex=1
        val pSingle = AnswerScripts.plan("", "", envExamSingle,
            "HTTP=200\n{\"type\":\"single_choice\",\"answer\":[\"A\"]}")
        checkPlanAndBuild("plan exam single A", pSingle, "exam", "single_choice",
            mapOf("selectedIndex" to "1", "currentQuestionIndex" to "0"),
            listOf("var targetIdx = 1 - 1;", ".singleoption"))
        check(pSingle.startsWith("{\"mode\":\""),
              "plan JSON 的 mode 键在最前（C 壳极简解析按先出现者取 mode/type）")

        // (2) 考试 + 多选：answer 乱序重复 [4,1,2,2] -> indicesJson 排序去重 [1,2,4]
        val pMulti = AnswerScripts.plan("", "", envExamMulti,
            "HTTP=200\n{\"type\":\"multi_choice\",\"answer\":[4,1,2,2]}")
        checkPlanAndBuild("plan exam multi", pMulti, "exam", "multi_choice",
            mapOf("indicesJson" to "[1,2,4]", "currentQuestionIndex" to "0"),
            listOf("var targetIndices = [1,2,4];"))

        // (2b) 多选 answer 用字母数组 -> [1,3]
        val pMultiLetters = AnswerScripts.plan("", "", envExamMulti,
            "HTTP=200\n{\"type\":\"multi_choice\",\"answer\":[\"A\",\"C\"]}")
        checkPlanAndBuild("plan multi letters", pMultiLetters, "exam", "multi_choice",
            mapOf("indicesJson" to "[1,3]"),
            listOf("var targetIndices = [1,3];"))

        // (3) 考试 + 判断：1=对 / 2=错（AI 契约给数字）
        val pJudge = AnswerScripts.plan("", "", envExamJudge,
            "HTTP=200\n{\"type\":\"true_false\",\"answer\":[2]}")
        checkPlanAndBuild("plan exam judge", pJudge, "exam", "true_false",
            mapOf("selectedIndex" to "2", "currentQuestionIndex" to "0"),
            listOf("var targetIdx = 2 - 1;"))

        // (4) 作业 + 填空多空：answersJson = JSON 字符串数组
        val pBlank = AnswerScripts.plan("", "", envHwBlank,
            "HTTP=200\n{\"type\":\"fill_blank\",\"answer\":[\"北京\",\"2\"]}")
        checkPlanAndBuild("plan homework blank", pBlank, "homework", "fill_blank",
            mapOf("answersJson" to "[\"北京\",\"2\"]", "currentQuestionIndex" to "0"),
            listOf("var answers = [\"北京\",\"2\"];"))

        // (5) 随堂 + 简答：AI 没按 JSON 回（纯文本）-> answersJson 单元素
        val pText = AnswerScripts.plan("", "", envQuizShort,
            "HTTP=200\n这是一段纯文本的简答答案")
        checkPlanAndBuild("plan quiz short text", pText, "quiz", "short_answer",
            mapOf("answersJson" to "[\"这是一段纯文本的简答答案\"]"),
            listOf("这是一段纯文本的简答答案"))

        // (6) AI 返回带 ```json 围栏（WebUI/模型常见格式）
        val pFence = AnswerScripts.plan("", "", envExamSingle,
            "HTTP=200\n```json\n{\"type\":\"single_choice\",\"answer\":[3]}\n```")
        checkPlanAndBuild("plan fenced json", pFence, "exam", "single_choice",
            mapOf("selectedIndex" to "3"),
            listOf("var targetIdx = 3 - 1;"))

        // (7) AI content 没有 type -> 回落 question.question_type
        val pNoAiType = AnswerScripts.plan("", "", envExamMulti,
            "HTTP=200\n{\"answer\":[2,3]}")
        checkPlanAndBuild("plan fallback question type", pNoAiType, "exam", "multi_choice",
            mapOf("indicesJson" to "[2,3]"),
            listOf("var targetIndices = [2,3];"))

        // (8) 4 参直调用法：mode/type 提示兜底（信封无 mode、question 无 type 时才用）
        val hintJson = JSONObject().put("question_type", "fill_blank").put("stem", "1+1=?").toString()
        val pHint = jsonOrNull(AnswerScripts.plan("作业", "", hintJson,
            "HTTP=200\n{\"answer\":[\"5\"]}"))
        check(pHint != null && pHint.optString("mode") == "homework"
              && pHint.optString("type") == "fill_blank",
              "plan 4 参：mode 提示（作业->homework）兜底 + question_type 作 type")
        check(pHint?.optJSONObject("params")?.optString("answersJson", "__MISSING__") == "[\"5\"]",
              "plan 4 参：answersJson=[\"5\"]")

        // (9) 纯文本兜底：AI 只回 "B"（单选）-> selectedIndex=2；多选 "A,C" -> [1,3]
        val pLooseSingle = jsonOrNull(AnswerScripts.plan("", "", envExamSingle, "HTTP=200\nB"))
        check(pLooseSingle?.optJSONObject("params")?.optString("selectedIndex", "__MISSING__") == "2",
              "plan 纯文本单选兜底：B -> selectedIndex=2")
        val pLooseMulti = jsonOrNull(AnswerScripts.plan("", "", envExamMulti, "HTTP=200\nA,C"))
        check(pLooseMulti?.optJSONObject("params")?.optString("indicesJson", "__MISSING__") == "[1,3]",
              "plan 纯文本多选兜底：A,C -> indicesJson=[1,3]")

        // (10) 失败路径：一律返回 {"error":...} 信封（不抛、不产出可派发的 params）
        val badFailed = AnswerScripts.plan("", "", envExamSingle, "FAILED: java.io.IOException: timeout")
        check(jsonOrNull(badFailed)?.has("error") == true, "AI FAILED: -> {\"error\":...}")
        check(planErrorMessage(badFailed).contains("失败"), "AI FAILED: 的 error 文案说明是 AI 请求失败")
        val badHttp = AnswerScripts.plan("", "", envExamSingle, "HTTP=500\n{\"type\":\"single_choice\",\"answer\":[1]}")
        check(jsonOrNull(badHttp)?.has("error") == true, "AI HTTP 非 200 -> {\"error\":...}")
        val badEmpty = AnswerScripts.plan("", "", envExamSingle, "HTTP=200\n")
        check(jsonOrNull(badEmpty)?.has("error") == true, "AI 只有 HTTP 头 -> {\"error\":...}")
        val badGarbage = AnswerScripts.plan("", "", envExamSingle, "HTTP=200\n既不是 JSON 也没有选项字母")
        check(jsonOrNull(badGarbage)?.has("error") == true, "AI 文本无法取序号 -> {\"error\":...}")
        val badUnknown = AnswerScripts.plan("", "", envelope("考试", "no_such_type", "???"),
            "HTTP=200\n{\"answer\":[1]}")
        check(jsonOrNull(badUnknown)?.has("error") == true, "未知题型（无资产）-> {\"error\":...}")
        val badEnvelope = AnswerScripts.plan("", "", "{not-json", "HTTP=200\n{\"answer\":[1]}")
        check(jsonOrNull(badEnvelope)?.has("error") == true, "questionJson 非法 -> {\"error\":...}")
        val badNoAnswer = AnswerScripts.plan("", "", envExamMulti,
            "HTTP=200\n{\"type\":\"multi_choice\"}")
        check(jsonOrNull(badNoAnswer)?.has("error") == true, "AI content 缺 answer -> {\"error\":...}")
        // 失败信封不能被当成 #ANSWERJS 的合法 plan（C 壳靠 error 键提前 return）
        check(jsonOrNull(badFailed)?.optString("mode", "").isNullOrEmpty() == true,
              "失败信封里没有 mode（C 壳不会把它写进 cx-answer.json）")

        // (11) 空参数/null 边界：aiText 为 null/空 -> error 信封（不崩）
        check(jsonOrNull(AnswerScripts.plan("", "", envExamSingle, null))?.has("error") == true,
              "aiText=null -> {\"error\":...}")
        check(jsonOrNull(AnswerScripts.plan("", "", null, "HTTP=200\n{}"))?.has("error") == true,
              "questionJson=null -> {\"error\":...}")

        println("TestKt: failures=" + failures)
        exitProcess(if (failures == 0) 0 else 1)
    }
}
'''


def run(cmd, what: str, capture: bool = False) -> subprocess.CompletedProcess:
    print(f"{TAG} run: {what}")
    r = subprocess.run(
        [str(c) for c in cmd],
        capture_output=capture,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if r.returncode != 0:
        out = ((r.stdout or "") + "\n" + (r.stderr or "")) if capture else ""
        print(f"{TAG} FAIL: {what}（exit {r.returncode}）")
        if out.strip():
            print(out.strip()[:4000])
        sys.exit(1)
    return r


def main() -> int:
    if not JSON_JAR.is_file():
        print(f"{TAG} FAIL —— 缺 {JSON_JAR.relative_to(ROOT)}（桌面 JVM 用真 org.json，仓库里有）")
        print("RESULT: FAIL")
        return 1
    if not SRC_ANSWER_SCRIPTS.is_file():
        print(f"{TAG} FAIL —— 缺 {SRC_ANSWER_SCRIPTS.relative_to(ROOT)}")
        print("RESULT: FAIL")
        return 1

    tc = bc.find_kotlin_toolchain()
    version = bc.kotlin_compiler_version(tc)
    print(f"{TAG} kotlin: {version}")
    print(f"{TAG} kotlin stdlib: {tc.stdlib}")

    if OUT.exists():
        shutil.rmtree(OUT)
    OUT.mkdir(parents=True, exist_ok=True)

    # 1) 生成 AnswerAssets.kt（从仓库资产 -> Kotlin 常量）
    gen_kt = OUT / "gen/cxagent/core/AnswerAssets.kt"
    run([sys.executable, GEN_ASSETS_PY, "--out", gen_kt], "gen_answer_assets.py（生成 AnswerAssets.kt）")

    # 2) 写 TestCase.kt（内嵌模板；不入库）
    test_kt = OUT / "TestCase.kt"
    test_kt.write_text(TESTCASE_KT, encoding="utf-8", newline="\n")

    # 3) kotlinc：AnswerAssets(生成) + AnswerScripts.kt + TestCase.kt
    classes = OUT / "classes"
    classes.mkdir(parents=True, exist_ok=True)
    sep = os.pathsep
    # 桌面 JVM 上 org.json 来自仓库 jar（android.jar 里的那份跑不了）；不引 grep-reflect 等。
    cp = sep.join([str(JSON_JAR), str(tc.stdlib)])
    kotlinc = tc.compiler_command() + [
        "-no-stdlib",
        "-jvm-target", "1.8",
        "-classpath", cp,
        "-d", str(classes),
        str(gen_kt),
        str(SRC_ANSWER_SCRIPTS),
        str(test_kt),
    ]
    run(kotlinc, "kotlinc（AnswerAssets + AnswerScripts + TestCase）")

    # 4) 跑 TestCase（真 org.json + stdlib）
    js_out = OUT / "js"
    js_out.mkdir(parents=True, exist_ok=True)
    java_cp = sep.join([str(classes), cp])
    r = subprocess.run(
        ["java", "-Dfile.encoding=UTF-8", "-Dstdout.encoding=UTF-8", "-Dstderr.encoding=UTF-8",
         "-cp", java_cp, "cxagent.core.TestCase", str(ASSETS), str(js_out)],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    test_out = ((r.stdout or "") + (r.stderr or "")).strip()
    for line in test_out.splitlines():
        print("  " + line)
    test_ok = r.returncode == 0 and "TestKt: failures=0" in test_out

    # 5) node --check 每个填充后的 JS
    js_files = sorted(js_out.glob("*.js"))
    node = shutil.which("node")
    node_bad = []
    if node is None:
        print(f"{TAG} WARN: 没找到 node，跳过 node --check（语法闸门未跑，别把本结果当成语法证据）")
    else:
        for f in js_files:
            nr = subprocess.run([node, "--check", str(f)], capture_output=True,
                                text=True, encoding="utf-8", errors="replace")
            if nr.returncode != 0:
                msg = ((nr.stderr or "") + (nr.stdout or "")).strip().replace("\n", " ")[:400]
                node_bad.append((f.name, msg))
        for name, msg in node_bad:
            print(f"  FAIL node --check {name}: {msg}")
        print(f"{TAG} node --check: {len(js_files) - len(node_bad)}/{len(js_files)} OK"
              f"（node {subprocess.run([node, '--version'], capture_output=True, text=True).stdout.strip()}）")

    # 6) C 侧纯逻辑判据（回执聚合 / AI 网络错误分类）：Python 镜像 + main.cpp 判据串对齐
    print(f"{TAG} C 侧判据（answer_receipt_ok / ai_failure_is_network）：")
    c_rules_ok = check_c_rules()
    print(f"{TAG} C 侧判据：{'PASS' if c_rules_ok else 'FAIL'}")

    expect_min = 2 * len(list(ASSETS.glob("*.js")))
    ok = test_ok and not node_bad and len(js_files) >= expect_min and c_rules_ok
    if len(js_files) < expect_min:
        print(f"  FAIL 输出文件数 {len(js_files)} < {expect_min}（TestCase 没跑完整？）")
    print("RESULT: " + ("PASS" if ok else "FAIL"))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
