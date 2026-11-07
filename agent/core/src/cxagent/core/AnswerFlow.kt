package cxagent.core

import android.util.Log
import org.json.JSONObject
import java.util.Locale

/**
 * 作答后业务流程编排层（翻题 / 保存 / 章节测验子题切换）。
 *
 * 资产 = `agent/core/assets/flow/` 下的 `.js`（从一代 `ModuleMain.java` 抽出来的**作答后**
 * JS），构建期由 `agent/tools/gen_flow_assets.py` 生成为 [AnswerFlowAssets] 常量；
 * 本类只做"按 (mode, 用途) 选资产 + 填参数"，**不保存第二份 JS 文本**。
 *
 * 一代的真实情况（决定 API 语义，别按"应该有"去补）：
 * - `next`（翻题）：一代有独立 JS —— `ModuleMain.autoClickNextQuestion()` 点
 *   `#nextQuestion` / `#topreview2` / `[onclick*=getTheNextQuestion]`，**5 种页面模式共用**；
 * - `switch_sub`（子题切换）：**只有章节测验用的一段片段** —— 阅读理解作答 JS 里切换
 *   swiper 子题的连续 5 条语句（`$('.slidescroll').hide()` … `.readListNav … trigger('tap')`），
 *   由 `gen_flow_js.py` **逐字切片**（`i` -> `__INDEX__`，还原校验逐字节等于源码）成
 *   `chapter_switch.js`，manifest 标 `kind=switch_sub` / `modes=["chapter"]`。它对普通章节
 *   测验题型页面（单/多选/判断/填空，单页内联 `div.Py-mian1.singleQuesId`）没有 swiper 元素
 *   ⇒ 执行时是**无害 no-op**；子题定位本来靠作答 JS 的 `currentQuestionIndex` 参数。
 *   其它模式没有该资产 ⇒ 返回 `NO_FLOW:<mode>`；
 * - `save`（保存）：一代**没有独立 JS 块** —— 逐子题保存内嵌在作答 JS 里
 *   （阅读理解的 `readComprehensionSetAnswer(qid)`；普通题型直接写 hidden input 并
 *   `dispatchEvent(new Event('change'))`）。按"不手写第二套 JS"的规矩**不抽**，
 *   记录在 `assets/flow/manifest.json` 的 `x-embedded.save.chapter`，本类对应方法返回
 *   `NO_FLOW:<mode>`（语义 = 保存已由作答 JS 自己完成）。
 *
 * 参数契约（`paramsJson` 是 JSON 对象，键 = 资产变量名；占位符 = `__` + 参数名大写 + `__`）：
 * - 数字/布尔：原样插入（`{"index":2}` -> `__INDEX__` 变成 `2`）；
 * - 字符串：按 **JSON 转义**后带引号插入（`{"name":"a\"b"}` -> `"a\"b"`），
 *   因为占位符替换的是"一代 Java 表达式"的位置，字符串必须自带 JS 字面量引号；
 * - 没提供：安全默认 `*Json` -> `[]`、`*Index`/`*Indices`/`*Count`/`*Num` -> `0`、其它 -> `""`；
 * - 返回值里**不会留下**未替换的 `__X__`（manifest 漏声明也会按名字补默认）。
 *
 * 约束（见 `agent/core/README.md` 与 AGENTS.md）：
 * - 只用 `org.json`（Android 平台自带）+ 标准库；**不引 kotlin-reflect**（注入进程会闪退）；
 * - 不用 `java.util.regex`（Android 平台正则与桌面 JVM 有差异），占位符扫描手写；
 * - `<clinit>` 里只放字面量：映射/扫描都在函数体或 `by lazy` 里，别挪进 object 初始化。
 */
object AnswerFlow {

    /** 没有对应流程资产时的返回前缀；完整返回 `NO_FLOW:<规范化 mode>`（mode 为空时是 `NO_FLOW:`）。 */
    const val NO_FLOW_PREFIX = "NO_FLOW:"

    private const val TAG = "cx-agent-core"
    private const val KIND_NEXT = "next"
    private const val KIND_SAVE = "save"
    private const val KIND_SWITCH = "switch_sub"

    /**
     * 全部流程资产名（按 manifest 顺序；桌面闸门/排查用）。
     */
    @JvmStatic
    fun assetNames(): List<String> = AnswerFlowAssets.js.keys.toList()

    /**
     * 翻到下一题（对应一代 `autoClickNextQuestion()` 的 JS）。
     *
     * @param mode 页面模式：`exam` / `homework` / `chapter` / `quiz` / `public`
     *             （也接受中文 `考试` / `作业` / `章节测验` / `随堂练习` / `公网课程`，大小写不敏感）
     * @return 可直接 `WebView.evaluateJavascript` 的 JS；没有对应资产时 `NO_FLOW:<mode>`
     */
    @JvmStatic
    fun next(mode: String?): String = flow(mode, KIND_NEXT, null)

    /**
     * 保存当前答案。
     *
     * <p>一代没有独立的"保存"JS（保存动作内嵌在作答 JS 里，见类注释）⇒ 当前实现对所有模式
     * 返回 `NO_FLOW:<mode>`；这是**明确语义**，不是没实现完：保存已由作答 JS 自己完成
     * （普通题型写 hidden input + `dispatchEvent(change)`，阅读理解循环里
     * `readComprehensionSetAnswer(qid)`），C 壳看到 `NO_FLOW:` 就别派发。
     * "没有独立块、内嵌在哪份作答资产"的证据在 `assets/flow/manifest.json` 的
     * `x-embedded.save.chapter`（由 `gen_flow_js.py` 生成并逐条校验）。
     *
     * @param mode 页面模式（同上）
     * @return 保存 JS；没有对应资产时 `NO_FLOW:<mode>`
     */
    @JvmStatic
    fun save(mode: String?): String = flow(mode, KIND_SAVE, null)

    /**
     * 章节测验子题切换到第 [index] 个子题。
     *
     * <p>一代有**一段可逐字切片的独立语句序列**（阅读理解作答 JS 里的 swiper 子题切换，
     * 源行 12022-12026），已抽成 `chapter_switch.js`（`kind=switch_sub`、`modes=["chapter"]`、
     * 参数 `index`，`i` -> `__INDEX__`，provenance 在 `gen_flow_js.py --check` 里逐字节校验）。
     * 所以：
     * - `mode=chapter`（含中文 `章节测验`、别名 `chapter_test`）→ 返回填好 [index] 的片段；
     * - 其它模式没有该资产 → `NO_FLOW:<mode>`（不编造，也不把章节片段派发到别的页面）；
     * - 普通章节测验题型页面（单/多选/判断/填空）无 swiper 元素，该片段是**无害 no-op**；
     *   真正"选第 N 个子题"仍由作答 JS 的参数 `currentQuestionIndex`（`ctContainers[questionIndex]`）
     *   完成 —— 本方法只负责复合题型（阅读理解）的可见子题切换。
     *
     * <p>[index] 按 [fillJs] 的规则填进 `__INDEX__`：数字字符串原样（`"2"` -> `2`）、
     * 其它按 JSON 字符串（`"a"` -> `"a"`）、缺省用默认值 `0`。
     *
     * @param mode  页面模式（同上）
     * @param index 子题序号（从 0 起；null/空 = 用默认值 0）
     * @return 子题切换片段 JS；没有对应资产时 `NO_FLOW:<mode>`
     */
    @JvmStatic
    fun switchSubQuestion(mode: String?, index: String?): String {
        val raw = (index ?: "").trim()
        if (raw.isEmpty()) {
            // 缺省 index：不传参数，由 fill 用默认值（`__INDEX__` -> 0）
            return flow(mode, KIND_SWITCH, null)
        }
        val paramsJson = if (isIntegerLiteral(raw)) {
            "{\"index\":" + raw + "}"
        } else {
            // 字符串分支：交给 org.json 做转义，parseParams 里再包成 JS 字面量
            JSONObject().put("index", raw).toString()
        }
        return flow(mode, KIND_SWITCH, paramsJson)
    }

    /**
     * 按资产名直接实例化（调试/测试入口；C 壳已经知道资产名时也可直接用）。
     *
     * @return 填好参数的 JS；资产名不存在时 `NO_FLOW:<资产名>`
     */
    @JvmStatic
    fun buildForAsset(assetName: String?, paramsJson: String?): String {
        val name = (assetName ?: "").trim()
        val asset = AnswerFlowAssets.js[name] ?: return NO_FLOW_PREFIX + name
        return fill(asset.js, asset.params, parseParams(paramsJson))
    }

    /**
     * 把参数填进任意 JS 模板，规则与资产填充完全一致（调试/测试入口）。
     *
     * <p>占位符从模板里现扫（不依赖 manifest）；替换后**保证不残留** `__X__`。
     *
     * @param js         JS 模板文本（null -> 返回空串）
     * @param paramsJson 参数 JSON 对象（null/空串 = 全用默认值）；
     *                   不是合法 JSON 对象时抛 [IllegalArgumentException]（与 [buildForAsset] 一致）
     */
    @JvmStatic
    fun fillJs(js: String?, paramsJson: String?): String {
        val text = js ?: ""
        if (text.isEmpty()) return ""
        return fill(text, findPlaceholders(text), parseParams(paramsJson))
    }

    // ── 选资产 / 填参数 ──────────────────────────────────────────

    private fun flow(mode: String?, kind: String, paramsJson: String?): String {
        val normalized = normalizeMode(mode)
        val asset = findAsset(normalized, kind)
        if (asset == null) {
            Log.w(TAG, "AnswerFlow: 没有 " + kind + " 流程资产（mode=" + (mode ?: "")
                    + " -> " + normalized + "），返回 " + NO_FLOW_PREFIX + normalized)
            return NO_FLOW_PREFIX + normalized
        }
        return fill(asset.js, asset.params, parseParams(paramsJson))
    }

    /** 按 (mode, 用途) 选第一个匹配资产（顺序 = manifest 顺序；同 kind/mode 出现多个时先者优先）。 */
    private fun findAsset(mode: String, kind: String): AnswerFlowAssets.Asset? {
        if (mode.isEmpty()) return null
        for (asset in AnswerFlowAssets.js.values) {
            if (asset.kind == kind && asset.modes.contains(mode)) return asset
        }
        return null
    }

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

    private fun isIntegerLiteral(text: String): Boolean {
        if (text.isEmpty()) return false
        var i = 0
        if (text[0] == '-') {
            if (text.length < 2) return false
            i = 1
        }
        while (i < text.length) {
            if (text[i] !in '0'..'9') return false
            i++
        }
        return true
    }

    /**
     * `paramsJson` -> 大写名字 -> 原始 JS 文本片段。
     *
     * - 数字/布尔：`toString()` 原样（`{"index":2}` -> `2`）；
     * - 字符串：JSON 转义后带双引号（`{"name":"a\"b"}` -> `"a\"b"`）；
     * - `null` 值：空串（占位符替换为空，调用方自己保证语义）。
     */
    private fun parseParams(paramsJson: String?): Map<String, String> {
        val text = (paramsJson ?: "").trim()
        if (text.isEmpty()) return emptyMap()
        // 不静默把坏参数当"没提供"：一次参数拼错会得到一份"看起来正常但全默认"的 JS。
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
                value is String -> jsonQuote(value)
                else -> value.toString()             // 数字/布尔原样
            }
        }
        return out
    }

    private fun fill(js: String, declared: List<String>, provided: Map<String, String>): String {
        var out = js
        for (param in declared) {
            val marker = "__" + param.uppercase(Locale.ROOT) + "__"
            if (!out.contains(marker)) continue // manifest 声明了但 JS 里没有：生成器已拦，这里双保险
            out = out.replace(marker, provided[param.uppercase(Locale.ROOT)] ?: defaultValue(param))
        }
        // 兜底：JS 里还有 manifest 没声明的占位符（资产/manifest 漂移）——按名字给默认，
        // 绝不把 `__X__` 留给页面 JS 当变量名（那是 ReferenceError/静默不翻页）。
        for (token in findPlaceholders(out)) {
            out = out.replace("__" + token + "__", provided[token] ?: defaultValue(token))
        }
        return out
    }

    /** 没提供参数时的安全默认：JSON -> `[]`、序号类 -> `0`、其它字符串 -> `""`。 */
    private fun defaultValue(param: String): String {
        val upper = param.uppercase(Locale.ROOT)
        return when {
            upper.endsWith("JSON") -> "[]"
            upper.endsWith("INDEX") || upper.endsWith("INDICES") ||
                    upper.endsWith("COUNT") || upper.endsWith("NUM") -> "0"
            else -> "\"\""
        }
    }

    /** JSON 字符串转义（不引 java.util.regex / 第三方库；控制字符 -> `\uXXXX`）。 */
    private fun jsonQuote(value: String): String {
        val sb = StringBuilder(value.length + 2)
        sb.append('"')
        for (ch in value) {
            when (ch) {
                '"' -> sb.append("\\\"")
                '\\' -> sb.append("\\\\")
                '\n' -> sb.append("\\n")
                '\r' -> sb.append("\\r")
                '\t' -> sb.append("\\t")
                '\b' -> sb.append("\\b")
                '\u000C' -> sb.append("\\f")
                else -> if (ch < ' ') {
                    sb.append("\\u")
                    val hex = Integer.toHexString(ch.code)
                    var pad = 4 - hex.length
                    while (pad > 0) {
                        sb.append('0')
                        pad--
                    }
                    sb.append(hex)
                } else {
                    sb.append(ch)
                }
            }
        }
        sb.append('"')
        return sb.toString()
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
