package cxagent.core

import org.json.JSONArray
import org.json.JSONObject
import java.util.Locale

/**
 * 作答 JS 编排层：按 (mode, type) 选一个作答脚本资产，再把参数填进 `__NAME__` 占位符。
 *
 * 资产 = `agent/core/assets/answer/` 下的 `.js`（一代 ModuleMain 里抽出来的作答 JS），
 * 构建期由 `agent/tools/gen_answer_assets.py` 生成为 [AnswerAssets] 常量；
 * 本类只做"选哪个资产 + 怎么填参数"，**不保存第二份 JS 文本**。
 *
 * 另有 [plan]：#AI2 全链路用，把 (读题信封, AI 原文) 归一成作答参数计划，输出直接喂给 [build]。
 *
 * 参数契约（`paramsJson` 是 JSON 对象，键 = 资产变量名）：
 * - 字符串：原样插入（调用方给的就是 JS 字面量片段，例如 `"indicesJson": "[2,4]"`、
 *   `"answersJson": "[\"北京\",\"上海\"]"`）；
 * - 数字/布尔：`toString()` 插入（例如 `"currentQuestionIndex": 0` → `0`）；
 * - 没提供的参数用安全默认：`*Json` → `[]`、`*Index`/`*Indices` → `0`、其它 → `""`；
 * - 返回值里**不会留下**未替换的 `__X__`（manifest 漏声明也会按名字补默认）。
 *
 * 约束（见 `agent/core/README.md` 与 AGENTS.md）：
 * - 只用 `org.json`（Android 平台自带）+ 标准库；**不引 kotlin-reflect**（注入进程会闪退）；
 * - 不用 `java.util.regex`（Android 平台正则与桌面 JVM 有差异），占位符扫描手写；
 * - `<clinit>` 里只放字面量：映射表 / 占位符扫描都在函数体或 `by lazy` 里，别挪进 object 初始化。
 */
object AnswerScripts {

    /** 没有匹配资产时的返回前缀；完整返回 `NO_ASSET:<mode>/<type>`（[buildForAsset] 是 `NO_ASSET:<资产名>`）。 */
    const val NO_ASSET_PREFIX = "NO_ASSET:"

    /** 全部资产名（按 manifest 顺序；桌面闸门/排查用）。 */
    @JvmStatic
    fun assetNames(): List<String> = AnswerAssets.js.keys.toList()

    /**
     * 按资产名直接实例化（调试/测试入口；C 壳已经知道资产名时也可直接用）。
     *
     * @return 填好参数的 JS；资产名不存在时返回 `NO_ASSET:<资产名>`
     */
    @JvmStatic
    fun buildForAsset(assetName: String?, paramsJson: String?): String {
        val name = (assetName ?: "").trim()
        val asset = AnswerAssets.js[name] ?: return NO_ASSET_PREFIX + name
        return fill(asset, parseParams(paramsJson))
    }

    /**
     * 按 (mode, type) 选资产并填参数（C 壳的 `AgentBridge.buildAnswerJs` 转调这里）。
     *
     * @param mode 页面模式：`exam` / `homework` / `chapter` / `quiz` / `public`
     *             （也接受中文 `考试` / `作业` / `章节测验` / `随堂练习` / `公网课程`，大小写不敏感）
     * @param type 题型：`single_choice` / `multi_choice` / `true_false` / `fill_blank` /
     *             `short_answer` / `reading_comprehension` / `cloze` / `matching` / `sorting` /
     *             `listening` / `shared_options` / `accounting_entry`；兜底点第一个选项用 `fallback`
     * @param paramsJson 参数 JSON 对象（见类注释）；空串/`null` = 全用默认值
     * @return 填好参数的 JS；没有匹配时 `NO_ASSET:<mode>/<type>`；
     *         `paramsJson` 不是合法 JSON 对象时抛 [IllegalArgumentException]（跨 JNI 的桥会包成 `FAILED: ...`）
     */
    @JvmStatic
    fun build(mode: String?, type: String?, paramsJson: String?): String {
        val m = normalizeMode(mode)
        val t = normalizeType(type)
        val assetName = resolveAsset(m, t) ?: return NO_ASSET_PREFIX + m + "/" + t
        return fill(AnswerAssets.js.getValue(assetName), parseParams(paramsJson))
    }

    // ── #AI2 全链路：AI 原文 → 作答参数（plan）──────────────────────
    //
    // #AI2 = 把已打通的两段能力串成一条链：读题（QuestionParser）→ AI（AgentBridge.ask）
    //        → 作答参数（本方法）→ 作答 JS（build + WebView.evaluateJavascript）。
    // 本方法只做"归一化"：不碰 DOM、不发请求、不保存 JS 文本。
    // 两个输入正好是前两段的产物：
    //   questionJson = QuestionParser.parseHtml() 的 ok 信封（mode 是中文 + question.question_type）；
    //   aiText       = AgentBridge.ask() 的返回（"HTTP=<code>\n<content>"，content 是 12 题型
    //                  JSON 契约 {"type":...,"answer":[...]}，可能带 ```json 围栏；
    //                  解析不出 JSON 时退化成纯文本答案，给简答/填空用）。
    // 输出 = {"mode","type","params"}，params 原样交给 build(mode,type,params) 即得作答 JS。

    /**
     * #AI2 的"回答归一化"：把 (读题信封, AI 原文) 变成 [build] 能吃的作答参数。
     *
     * <p>归一化规则（全部用 org.json + 手写扫描，不用 java.util.regex）：
     * <ul>
     *   <li>`aiText`：去掉 `HTTP=<code>\n` 前缀；剥 ` ``` ` / ` ```json ` 围栏；抠 content JSON；
     *       解析不出 JSON 时退化为纯文本答案（简答/填空用）；`FAILED:`/非 200/空正文 → error 信封。</li>
     *   <li>mode：信封里的 `mode`（中文 `考试`/`作业`/…）→ RULES 认的英文（复用 [normalizeMode] 别名）。</li>
     *   <li>type：AI content 的 `type` 优先，其次 question 的 `question_type`（兼容抄来的 `type`），
     *       最后才用调用方提示；没有匹配资产（如未知题型）→ error 信封。</li>
     *   <li>single_choice / true_false → `selectedIndex` = answer[0] 的 1-based 序号
     *       （数字或 `"A"` 字母都认；判断 1=对 / 2=错）；</li>
     *   <li>multi_choice → `indicesJson` = 1-based、排序去重的 JSON 数组字符串；</li>
     *   <li>其它题型（fill_blank / short_answer / 名词解释 / 阅读理解 / 完形 / 连线 / 排序 / 听力 /
     *       分录）→ `answersJson` = JSON 字符串数组；需要专用参数名的资产（rc/cloze/match/sort/sub）
     *       再补一份同内容参数，不改变 #ANSWERJS 的既有契约；</li>
     *   <li>所有成功结果都带 `currentQuestionIndex:"0"`（#AI2 每轮只处理页面上的第一道题）。</li>
     * </ul>
     *
     * <p>失败不抛异常（跨 JNI 边界安全），返回 `{"error":"<原因>"}`。
     *
     * @param mode         页面模式提示（C 壳经 [AgentBridge.planAnswer] 传空串；信封里有 mode 时以信封为准）
     * @param type         题型提示（最后兜底；正常情况 AI/question 里都有）
     * @param questionJson [QuestionParser] 的 ok 信封；也兼容直接传 question 对象
     * @param aiText       [AgentBridge.ask] 的返回值（可带 `FAILED:` / `HTTP=` 前缀 / ```json 围栏）
     * @return 成功 `{"mode":...,"type":...,"params":{...}}`；失败 `{"error":"..."}`
     */
    @JvmStatic
    fun plan(mode: String?, type: String?, questionJson: String?, aiText: String?): String {
        return try {
            planImpl(mode, type, questionJson, aiText)
        } catch (t: Throwable) {
            // 兜底：跨 JNI 不抛（与 build 的 FAILED: 约定互补——这里给结构化 error 信封）
            planError("plan 异常: " + t)
        }
    }

    private fun planImpl(mode: String?, type: String?, questionJson: String?, aiText: String?): String {
        val envelopeText = (questionJson ?: "").trim()
        if (envelopeText.isEmpty()) return planError("questionJson 为空")
        val envelope = try {
            JSONObject(envelopeText)
        } catch (t: Throwable) {
            return planError("questionJson 不是合法 JSON 对象: " + t)
        }
        // QuestionParser 的失败信封是 {"ok":false,"reason":...}：别把 reason 当题目去猜
        if (!envelope.optBoolean("ok", true)) {
            return planError("读题失败: " + envelope.optString("reason", "?"))
        }
        // ok 信封 = {"ok","mode","containerCount","question"}；也兼容直接传题目对象
        val question = envelope.optJSONObject("question") ?: envelope

        // ── mode：信封里的中文 mode → RULES 认的英文（复用 normalizeMode 的别名表）──
        val normalizedMode = normalizeMode(firstNonEmpty(
            envelope.optString("mode", ""), mode ?: ""))
        if (normalizedMode.isEmpty()) return planError("无法确定页面模式（questionJson 缺 mode）")

        // ── AI 原文 → content JSON / 纯文本 ──
        val ai = parseAiText(aiText)
        if (ai.error.isNotEmpty()) return planError(ai.error)

        // ── type：AI content 优先，其次 question.question_type（兼容 question.type），最后提示 ──
        val questionType = firstNonEmpty(
            question.optString("question_type", ""), question.optString("type", ""))
        val aiType = ai.json?.optString("type", "") ?: ""
        val normalizedType = normalizeType(firstNonEmpty(aiType, questionType, type ?: ""))
        if (normalizedType.isEmpty()) {
            return planError("无法确定题型（AI content 与 question 都没有 type）")
        }
        if (resolveAsset(normalizedMode, normalizedType) == null) {
            return planError("没有匹配的作答资产: " + normalizedMode + "/" + normalizedType)
        }

        // ── params：键名/取值要符合 [build] 的参数契约（字符串原样插入 / 数字 toString）──
        val params = JSONObject()
        val answer = ai.json?.opt("answer")
        when (normalizedType) {
            "single_choice", "true_false" -> {
                var idx = firstIndex(answer)
                if (idx == null && ai.json == null) idx = looseSingleIndex(ai.plain)
                if (idx == null) {
                    return planError("AI 答案里没有可用的选项序号（" + normalizedType
                            + "；原文: " + head(answerSource(ai), 120) + "）")
                }
                params.put("selectedIndex", idx)
                params.put("currentQuestionIndex", "0")
            }
            "multi_choice" -> {
                var indices = indexList(answer)
                if (indices == null && ai.json == null) indices = looseIndexList(ai.plain)
                if (indices == null || indices.isEmpty()) {
                    return planError("AI 答案里没有可用的多选序号（multi_choice；原文: "
                            + head(answerSource(ai), 120) + "）")
                }
                params.put("indicesJson", jsonArray(indices).toString())
                params.put("currentQuestionIndex", "0")
            }
            else -> {
                val answers = answerStringList(ai)
                if (answers == null || answers.isEmpty()) {
                    return planError("AI 答案里没有可用的文本答案（" + normalizedType
                            + "；原文: " + head(answerSource(ai), 120) + "）")
                }
                val answersJson = jsonArray(answers).toString()
                params.put("answersJson", answersJson)
                params.put("currentQuestionIndex", "0")
                // 这些资产在 manifest 里的参数名不是 answersJson：同一份答案再补一份专用键。
                // 多给的键只会替换对应占位符（build 按资产 params 填），不改变既有契约。
                when (normalizedType) {
                    "reading_comprehension" -> params.put("rcAnswersJson", answersJson)
                    "cloze" -> params.put("clozeAnswersJson", answersJson)
                    "matching" -> params.put("matchAnswersJson", answersJson)
                    "sorting" -> params.put("sortAnswersJson", answersJson)
                    "listening", "shared_options" -> params.put("subAnswersJson", answersJson)
                }
            }
        }

        // C 壳（main.cpp 的极简 JSON 解析）按"先出现者"取 mode/type —— 固定 mode 在前、type 在后，
        // 别依赖 JSONObject 的键顺序（json-20240303 底层是 HashMap，顺序不保证；Android 的也不保证）。
        return "{\"mode\":" + JSONObject.quote(normalizedMode) +
                ",\"type\":" + JSONObject.quote(normalizedType) +
                ",\"params\":" + params.toString() + "}"
    }

    /** AI 原文解析结果：[json] 非空 = 拿到了 12 题型契约 JSON；否则 [plain] 是纯文本答案。 */
    private class AiText(val json: JSONObject?, val plain: String, val error: String)

    /** 解析 [AgentBridge.ask] 的返回值（HTTP 前缀 / FAILED / ``` 围栏 / 纯文本）。 */
    private fun parseAiText(aiText: String?): AiText {
        val raw = (aiText ?: "").trim()
        if (raw.isEmpty()) return AiText(null, "", "AI 原文为空（ask 返回空串）")
        if (raw.startsWith("FAILED:")) return AiText(null, "", "AI 请求失败: " + head(raw, 200))
        var body = raw
        if (raw.startsWith("HTTP=")) {
            val nl = raw.indexOf('\n')
            if (nl < 0) return AiText(null, "", "AI 原文缺正文（HTTP=" + raw.substring(5).trim() + "）")
            val code = raw.substring(5, nl).trim()
            if (code.isNotEmpty() && code != "200") return AiText(null, "", "AI 返回 HTTP " + code)
            body = raw.substring(nl + 1).trim()
        }
        if (body.isEmpty()) return AiText(null, "", "AI 正文为空（只有 HTTP 头）")
        val unfenced = stripCodeFence(body)
        for (candidate in arrayOf(body, unfenced)) {
            val obj = tryParseJsonObject(candidate)
            if (obj != null) return AiText(obj, unfenced, "")
        }
        // 正文里夹了说明文字（"答案如下：" + JSON）时，抠第一个括号配对的 JSON 对象再试
        val extracted = extractFirstJsonObject(unfenced) ?: extractFirstJsonObject(body)
        if (extracted != null) {
            val obj = tryParseJsonObject(extracted)
            if (obj != null) return AiText(obj, unfenced, "")
        }
        return AiText(null, unfenced, "")
    }

    /** 去掉 ```json ... ``` / ``` ... ``` 围栏，返回里面那段（没有围栏就原样返回）。 */
    private fun stripCodeFence(text: String): String {
        val open = text.indexOf("```")
        if (open < 0) return text
        val firstNl = text.indexOf('\n', open + 3)
        if (firstNl < 0) return text
        val bodyStart = firstNl + 1
        val close = text.indexOf("```", bodyStart)
        val body = if (close >= 0) text.substring(bodyStart, close) else text.substring(bodyStart)
        return body.trim()
    }

    /** 从一段文本里抠第一个"括号配对完整"的 JSON 对象原文（手写扫描：不用 java.util.regex）。 */
    private fun extractFirstJsonObject(text: String): String? {
        var start = -1
        var i = 0
        while (i < text.length) {
            if (text[i] == '{') {
                start = i
                break
            }
            i++
        }
        if (start < 0) return null
        var depth = 0
        var inStr = false
        var esc = false
        var j = start
        while (j < text.length) {
            val c = text[j]
            if (inStr) {
                if (esc) esc = false
                else if (c == '\\') esc = true
                else if (c == '"') inStr = false
            } else if (c == '"') {
                inStr = true
            } else if (c == '{') {
                depth++
            } else if (c == '}') {
                depth--
                if (depth == 0) return text.substring(start, j + 1)
            }
            j++
        }
        return null
    }

    private fun tryParseJsonObject(text: String): JSONObject? {
        val t = text.trim()
        if (t.isEmpty() || t[0] != '{') return null
        return try {
            JSONObject(t)
        } catch (t2: Throwable) {
            null
        }
    }

    private fun planError(reason: String): String {
        val o = JSONObject()
        o.put("error", reason)
        return o.toString()
    }

    private fun firstNonEmpty(vararg values: String): String {
        for (v in values) {
            val t = v.trim()
            if (t.isNotEmpty()) return t
        }
        return ""
    }

    private fun head(text: String, max: Int): String =
        if (text.length <= max) text else text.substring(0, max) + "..."

    private fun answerSource(ai: AiText): String {
        val json = ai.json ?: return ai.plain
        if (!json.has("answer")) return json.toString()
        return json.opt("answer")?.toString() ?: "null"
    }

    /** answer 数组 → 第一个非 null 元素；不是数组就原样返回。 */
    private fun firstValue(value: Any?): Any? {
        if (value !is JSONArray) return value
        for (i in 0 until value.length()) {
            val v = value.opt(i)
            if (v != null && v !== JSONObject.NULL) return v
        }
        return null
    }

    /** 单个值 → 1-based 选项序号（数字 / "2" / "A" / true=1, false=2）。 */
    private fun indexOfValue(value: Any?): Int? = when (value) {
        null, JSONObject.NULL -> null
        is Number -> value.toInt().takeIf { it >= 1 }
        is Boolean -> if (value) 1 else 2
        is String -> {
            val t = value.trim()
            when {
                t.length == 1 && t[0] in 'A'..'Z' -> t[0] - 'A' + 1
                t.length == 1 && t[0] in 'a'..'z' -> t[0] - 'a' + 1
                else -> t.toIntOrNull()?.takeIf { it >= 1 }
            }
        }
        else -> null
    }

    /** 单选/判断：取 answer 的第一个 1-based 序号。 */
    private fun firstIndex(answer: Any?): Int? = indexOfValue(firstValue(answer))

    /** 多选 answer → 排序去重的 1-based 序号列表（数组 / "[1,3]" / "A,C" / "AC"）。 */
    private fun indexList(answer: Any?): List<Int>? {
        val raw = ArrayList<Int>()
        when (answer) {
            null, JSONObject.NULL -> return null
            is JSONArray -> {
                for (i in 0 until answer.length()) {
                    val idx = indexOfValue(answer.opt(i))
                    if (idx != null) raw.add(idx)
                }
            }
            is String -> {
                val t = answer.trim()
                if (t.startsWith("[")) {
                    val arr = try {
                        JSONArray(t)
                    } catch (t2: Throwable) {
                        null
                    }
                    if (arr == null) return null
                    for (i in 0 until arr.length()) {
                        val idx = indexOfValue(arr.opt(i))
                        if (idx != null) raw.add(idx)
                    }
                } else {
                    val loose = looseIndexList(t) ?: return null
                    raw.addAll(loose)
                }
            }
            else -> {
                val idx = indexOfValue(answer)
                if (idx != null) raw.add(idx)
            }
        }
        if (raw.isEmpty()) return null
        return distinctSorted(raw)
    }

    private fun distinctSorted(values: List<Int>): List<Int> {
        val out = ArrayList<Int>()
        for (v in values) if (!out.contains(v)) out.add(v)
        out.sort()
        return out
    }

    /** 纯文本兜底（AI 没按 JSON 回）：单个字母/数字 → 1-based 序号；只用于单选/判断。 */
    private fun looseSingleIndex(text: String): Int? {
        val t = text.trim()
        if (t.length != 1) return null
        val c = t[0]
        return when {
            c in 'A'..'Z' -> c - 'A' + 1
            c in 'a'..'z' -> c - 'a' + 1
            c in '1'..'9' -> c - '0'
            else -> null
        }
    }

    /**
     * 纯文本兜底：多选序号。只接受"选项字母/数字 + 常见分隔符"，
     * 避免把一句英文里的字母当成选项（例如 "The answer is B" 直接拒绝）。
     */
    private fun looseIndexList(text: String): List<Int>? {
        val t = text.trim()
        if (t.isEmpty() || t.length > 24) return null
        for (c in t) {
            val allowed = c in 'A'..'Z' || c in 'a'..'z' || c in '0'..'9' ||
                    c == ' ' || c == ',' || c == '\t' || c == ';' || c == '/' ||
                    c == '和' || c == '、' || c == '，' || c == '；'
            if (!allowed) return null
        }
        val out = ArrayList<Int>()
        for (c in t) {
            when {
                c in 'A'..'Z' -> out.add(c - 'A' + 1)
                c in 'a'..'z' -> out.add(c - 'a' + 1)
            }
        }
        if (out.isEmpty()) {
            for (c in t) if (c in '1'..'9') out.add(c - '0')
        }
        if (out.isEmpty()) return null
        return distinctSorted(out)
    }

    /**
     * fill_blank / short_answer 等：AI content.answer（数组/字符串）→ 字符串数组；
     * AI 没给 JSON 时用纯文本单元素（契约：简答/填空可以是一整段文本）。
     */
    private fun answerStringList(ai: AiText): List<String>? {
        val json = ai.json
        if (json == null) {
            val p = ai.plain.trim()
            return if (p.isEmpty()) null else listOf(p)
        }
        if (!json.has("answer") || json.isNull("answer")) return null
        val out = ArrayList<String>()
        when (val answer = json.opt("answer")) {
            is JSONArray -> {
                for (i in 0 until answer.length()) {
                    val s = answerText(answer.opt(i))
                    if (s != null) out.add(s)
                }
            }
            else -> {
                val s = answerText(answer)
                if (s != null) out.add(s)
            }
        }
        return if (out.isEmpty()) null else out
    }

    private fun answerText(value: Any?): String? = when (value) {
        null, JSONObject.NULL -> null
        is String -> value
        is Number -> numberText(value)
        is Boolean -> if (value) "对" else "错"
        else -> value.toString()
    }

    /** 数字答案转成"人写的"字符串：2.0 → "2"（填空里别出现 2.0）。 */
    private fun numberText(n: Number): String {
        val d = n.toDouble()
        val l = n.toLong()
        return if (d == l.toDouble()) l.toString() else n.toString()
    }

    private fun jsonArray(values: List<*>): JSONArray {
        val arr = JSONArray()
        for (v in values) arr.put(v)
        return arr
    }

    // ── 资产选择 ──────────────────────────────────────────────────
    //
    // 为什么是"type（× 5 个 mode）→ 资产"：
    //   一代 `ModuleMain.executeAnswerForQuestion(WebView, String type, List)` 就是一个
    //   `switch (type)`，**只按题型**挑 JS；页面是章节测验/考试/随堂/作业由 JS 自己在页面里
    //   判（isChapterTest / isExamMode / isQuizMode / isPublicCourseMode）。所以资产本身对 5 种
    //   模式都适用，这里把每个 type 展开到 5 个 mode ——保留 mode 维度是为了：
    //   ① 未知 mode 直接 NO_ASSET（别拿作业页资产去猜别的页面）；
    //   ② 将来某个模式需要专用资产时，只改这张表加一条 `"<mode>/<type>"` 覆盖，不动 [build]。

    private class Rule(val type: String, val asset: String)

    private val MODES: List<String> by lazy {
        listOf("exam", "homework", "chapter", "quiz", "public")
    }

    private val RULES: List<Rule> by lazy {
        listOf(
            // 11559/11708/11890/12125/12440 的 JS 内部有 chapter/exam/quiz/public/homework 分支。
            // 11559 是 single_choice：一代源码里这段拼接中间夹了一行 Java 注释，
            // 老版 gen_answer_js.py 会在这里截断；抽取器修好后它才成为独立资产（见 README）。
            Rule("single_choice", "11559_chapter_exam_public_quiz__single_judge.js"),
            Rule("multi_choice", "11708_chapter_exam_quiz__single.js"),
            Rule("true_false", "11890_chapter_exam_public_quiz__single_judge.js"),
            Rule("fill_blank", "12125_chapter_quiz__single_blank_short.js"),
            Rule("short_answer", "12440_quiz__short.js"),
            // 作业/新格式页面（swiper、连线、排序、完形、听力、分录）的专用资产。
            Rule("reading_comprehension", "12013_homework__multi_single_judge.js"),
            Rule("cloze", "12365_homework__blank_cloze.js"),
            Rule("matching", "12629_homework__matching.js"),
            Rule("sorting", "12668_homework__matching.js"),
            Rule("listening", "12708_homework__single_cloze.js"),
            Rule("shared_options", "12708_homework__single_cloze.js"),
            Rule("accounting_entry", "12769_homework__misc.js"),
            // 一代 selectFirstOption()（考试/作业"点第一个选项"兜底）。**不自动兜底**：
            // 未知题型宁可返回 NO_ASSET 让 C 壳决定，也不拿"随便选一个"糊上去。
            Rule("fallback", "13436_exam__single_judge.js"),
            Rule("select_first_option", "13436_exam__single_judge.js"),
            Rule("default", "13436_exam__single_judge.js"),
        )
    }

    private val TABLE: Map<String, String> by lazy {
        val table = LinkedHashMap<String, String>(MODES.size * RULES.size)
        for (mode in MODES) {
            for (rule in RULES) {
                val key = mode + "/" + rule.type
                if (table.containsKey(key)) {
                    // 同一 mode/type 只能有一个资产；重复说明规则表写错了。
                    throw IllegalStateException("重复的资产映射: " + key)
                }
                table[key] = rule.asset
            }
        }
        table
    }

    private fun resolveAsset(mode: String, type: String): String? =
        TABLE[mode + "/" + type]

    private fun normalizeMode(mode: String?): String {
        val raw = (mode ?: "").trim()
        if (raw.isEmpty()) return ""
        return when (raw.lowercase(Locale.ROOT)) {
            "exam", "考试" -> "exam"
            "homework", "作业" -> "homework"
            "chapter", "chapter_test", "章节测验" -> "chapter"
            "quiz", "随堂练习" -> "quiz"
            "public", "public_course", "公网课程" -> "public"
            else -> raw.lowercase(Locale.ROOT)
        }
    }

    private fun normalizeType(type: String?): String {
        val raw = (type ?: "").trim().lowercase(Locale.ROOT)
        return if (raw.isEmpty()) raw else raw.replace('-', '_')
    }

    // ── 参数解析 / 占位符填充 ─────────────────────────────────────

    /**
     * `paramsJson` → 大写名字 → 原始 JS 文本片段。
     *
     * 键统一转大写是为了匹配占位符：JS 里的占位符 = `__` + Java 变量名大写 + `__`
     * （`indicesJson` → `__INDICESJSON__`）。
     */
    private fun parseParams(paramsJson: String?): Map<String, String> {
        val text = (paramsJson ?: "").trim()
        if (text.isEmpty()) return emptyMap()
        // 不静默把坏参数当"没提供"：否则一次参数拼错只会得到一份"看起来正常但全空"的 JS。
        // 抛给调用方（跨 JNI 的 AgentBridge.buildAnswerJs 会包成 FAILED: ...，跟 ask/parseHtml 一致）。
        val obj = try {
            JSONObject(text)
        } catch (t: Throwable) {
            throw IllegalArgumentException("paramsJson 不是合法 JSON 对象: " + t, t)
        }
        val out = LinkedHashMap<String, String>()
        val keys = obj.keys()
        while (keys.hasNext()) {
            val key = keys.next()
            val value = obj.opt(key)
            out[key.uppercase(Locale.ROOT)] = when {
                value == null || value === JSONObject.NULL -> ""
                value is String -> value                     // 字符串原样插入（调用方给的是 JS 片段）
                else -> value.toString()                     // 数字/布尔按 toString（数字要求见任务契约）
            }
        }
        return out
    }

    private fun fill(asset: AnswerAssets.Asset, provided: Map<String, String>): String {
        var js = asset.js
        for (param in asset.params) {
            val marker = "__" + param.uppercase(Locale.ROOT) + "__"
            if (!js.contains(marker)) continue // manifest 声明了但 JS 里没有：生成器已拦，这里双保险
            val value = provided[param.uppercase(Locale.ROOT)] ?: defaultValue(param)
            js = js.replace(marker, value)
        }
        // 兜底：JS 里还有 manifest 没声明的占位符（资产/manifest 漂移）——按名字给默认，
        // 绝不把 `__X__` 留给页面 JS 当变量名（那是 ReferenceError/静默不答题）。
        for (token in findPlaceholders(js)) {
            js = js.replace("__" + token + "__", provided[token] ?: defaultValue(token))
        }
        return js
    }

    /** 没提供参数时的安全默认：JSON 数组 / 数字 / 空字符串。 */
    private fun defaultValue(param: String): String {
        val upper = param.uppercase(Locale.ROOT)
        return when {
            upper.endsWith("JSON") -> "[]"    // 现有 *Json 参数都是 JSON 数组（indices/answers/rcAnswers/...）
            upper.endsWith("INDEX") || upper.endsWith("INDICES") -> "0"
            else -> "\"\""
        }
    }

    /**
     * 找出 JS 里所有 `__NAME__` 占位符的 NAME（手写扫描，不用正则：见类注释）。
     *
     * NAME 允许 `A-Z0-9_`，但遇到 `__` 就停（所以 `__FOO_BAR__` 里的单个下划线不会吞掉结尾）。
     */
    private fun findPlaceholders(js: String): List<String> {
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
}
