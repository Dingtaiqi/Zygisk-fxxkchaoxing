// ⚠️ 自动同步自 app/src/main/java/com/yinshibai/chaoxingx/xposed/UniversalAiClient.java
//    源提交 4f5d440；由 agent/tools/sync_core_sources.py 生成，勿手改（改一代源再同步）。
//    Zygisk 模块(agent/)的自有拷贝：两模块运行期互不加载，只共用这一份源码。
package cxagent.core;

import org.json.JSONArray;
import org.json.JSONObject;

import java.util.ArrayList;
import java.util.Iterator;
import java.util.List;

/**
 * 统一 AI 请求模型 + 多格式请求体/响应适配。
 *
 * <h3>为什么需要这个</h3>
 * 模块原先只有两条请求路径：
 * <ul>
 *   <li><b>标准模式</b>：OpenAI Java SDK 的 {@code chat().completions()}，写死了 Chat Completions
 *       格式，且<b>完全不支持图像</b>；</li>
 *   <li><b>自定义请求体</b>：OkHttp + 占位符模板，能带图但要用户手写 JSON。</li>
 * </ul>
 * 一旦遇到 Responses API / Anthropic Messages 这类不同格式，用户就只能手写模板，
 * 而响应解析又写死了 {@code choices[0].message.content}（外加一条 MiniMax 的
 * {@code reasoning_details} 专用后门），维护成本随格式数量线性上升。
 *
 * <h3>做法</h3>
 * 内部只认一种模型 {@link Req}（system + userText + images），
 * 由 {@link detect} 按 URL 判断目标格式，再由 {@link buildBody} 转成该格式的请求体、
 * {@link parseResponse} 把该格式的响应统一抽成纯文本字符串。
 * 加新格式只需在这两个 switch 里各加一个分支。
 *
 * <h3>兼容性约定</h3>
 * <ul>
 *   <li>URL 不含 {@code /responses}、{@code /messages} 时一律按 Chat Completions 处理，
 *       与原行为一致，现有用户的配置不受影响。</li>
 *   <li>自定义请求体路径<b>不经过本类</b>，仍然用占位符模板，保持原样。</li>
 * </ul>
 */
final class UniversalAiClient {

    private UniversalAiClient() {
    }

    /**
     * 已知的端点标记。
     *
     * <p>用于判断"用户填的是完整端点还是只有 base url"。
     * 用 contains 而非 endsWith：不少网关路径更长（如
     * {@code /compatible-mode/v1/chat/completions}、{@code /v4/chat/completions}），
     * 精确匹配会把它们误判成 base url 然后追加出双重路径。
     */
    private static final String[] ENDPOINT_MARKERS = {
            "/chat/completions", "/responses", "/messages"
    };

    /** URL 是否已指向某个具体端点（而非只是 base url） */
    static boolean hasEndpoint(String apiUrl) {
        if (apiUrl == null) {
            return false;
        }
        String u = apiUrl.toLowerCase();
        for (String m : ENDPOINT_MARKERS) {
            if (u.contains(m)) {
                return true;
            }
        }
        return false;
    }

    /**
     * 补全端点：只在用户填的是 base url 时追加该格式的默认端点。
     *
     * <p>为什么必须尊重已有端点：早期实现是"不含 {@code /chat/completions} 就追加"，
     * 于是 {@code https://api.openai.com/v1/responses} 会被改写成
     * {@code .../v1/responses/v1/chat/completions} —— 必然 404。
     * 这正是"免手写适配 Responses"必须先修掉的前置问题。
     */
    /**
     * 端点补全：`forceComplete=false` 表示用户填的就是**完整 URL**，原样（去掉尾部斜杠）使用。
     *
     * <p>为什么要有这个开关：自动判据（{@link #hasEndpoint}）对"只差一个 `/v1`"这类写法
     * 猜不出来 —— 用户填 `https://x/v1` 时既可能是 base、也可能就是完整端点；填
     * `https://x/v1/chat/completions?foo=1` 时更没法猜。所以把决定权交给用户：
     * 关闭"补全模式"= 不要再动我填的地址。
     */
    static String completeEndpoint(String apiUrl, boolean fullUrlMode) {
        return completeEndpoint(apiUrl, fullUrlMode, null);
    }

    static String completeEndpoint(String apiUrl, boolean fullUrlMode, Format forced) {
        if (apiUrl == null) return null;
        if (fullUrlMode) {
            String u = apiUrl.trim();
            while (u.endsWith("/")) u = u.substring(0, u.length() - 1);
            // ⚠️ 「完整 URL」模式**不是**"一个字都不改"：2026-10-19 用户填
            //     https://api.deepseek.com/anthropic（那其实是 Anthropic 的 **base**，
            //      真正的端点是 /anthropic/v1/messages）→ 原样直发 ⇒ 404。
            // 所以判据是"**带没带端点后缀**"：带了就别动，没带它就是个 base，照样补。
            if (hasEndpoint(u)) {
                return u;
            }
            return completeEndpoint(u, forced);
        }
        return completeEndpoint(apiUrl, forced);
    }

    static String completeEndpoint(String apiUrl) {
        return completeEndpoint(apiUrl, (Format) null);
    }

    static String completeEndpoint(String apiUrl, Format forced) {
        if (apiUrl == null || apiUrl.trim().isEmpty()) {
            return apiUrl;
        }
        if (hasEndpoint(apiUrl)) {
            // 已是完整端点：只去掉尾部斜杠，其余原样保留
            String u = apiUrl.trim();
            while (u.endsWith("/")) {
                u = u.substring(0, u.length() - 1);
            }
            return u;
        }
        // 只有 base url 时无法判断用户想要哪个端点，按默认补全（与原行为一致）；
        // 要换格式就让用户填完整端点。
        Format f = detect(apiUrl, forced);
        String base = apiUrl.trim();
        while (base.endsWith("/")) {
            base = base.substring(0, base.length() - 1);
        }
        String ep = endpointFor(f);
        // 默认端点是 /v1/xxx；若 base 已带版本段（如 .../v1）就不要再插一次，
        // 否则会得到 .../v1/v1/chat/completions
        if (ep.startsWith("/v1/") && base.toLowerCase().endsWith("/v1")) {
            ep = ep.substring("/v1".length());
        }
        return base + ep;
    }

    // ──────────────────────────────────────────────────────────────
    // 内部统一模型
    // ──────────────────────────────────────────────────────────────

    /** 支持的 API 格式 */
    enum Format {
        /** OpenAI / 绝大多数兼容端点：/chat/completions */
        CHAT_COMPLETIONS,
        /** OpenAI 新一代：/responses */
        OPENAI_RESPONSES,
        /** Anthropic：/v1/messages */
        ANTHROPIC_MESSAGES
    }

    /**
     * 一张待发送的图片。
     *
     * <p>{@code isUrl} 区分两种表示：图片原始 URL，或已经编码好的
     * {@code data:image/png;base64,...}。区分开是因为 Anthropic 的
     * {@code source.url} 只接受 http(s) 链接，不接受 data URI。
     */
    static final class Img {
        final String value;
        final boolean isUrl;

        Img(String value, boolean isUrl) {
            this.value = value;
            this.isUrl = isUrl;
        }

        static Img url(String u) {
            return new Img(u, true);
        }

        static Img b64(String dataUri) {
            return new Img(dataUri, false);
        }
    }

    /** 一次逻辑请求（与具体 API 格式无关） */
    static final class Req {
        String system = "";
        String userText = "";
        final List<Img> images = new ArrayList<>();

        /**
         * **上下文历史**（2026-10-19）：成对的 user(题) / assistant(答)，从旧到新。
         *
         * <p>空列表 = 老行为（单轮）。填了之后三种格式都会把它作为多轮消息插到**当前问题之前** ——
         * 具体拼法在各自的 build* 里，别在这里拼字符串（三种格式的壳完全不同）。
         */
        final List<AnswerContextStore.Msg> history = new ArrayList<>();

        /**
         * 思考强度："" = 不发（自动）、low / medium / high。
         *
         * <p>三种格式写法不同：chat → `reasoning_effort`；responses → `reasoning.effort`；
         * anthropic → `thinking: {type:"enabled", budget_tokens}`（budget 由强度映射）。
         * **默认空**：不认识这些字段的第三方网关会 400，所以"自动"就是什么都不发。
         */
        String thinkingEffort = "";

        /** 是否声明 `web_search` 工具（联网搜索模式）。 */
        boolean searchToolEnabled = false;

        /**
         * 已经发生的工具轮次（AI 调用 web_search → 我们执行 → 结果回灌）。
         *
         * <p>为什么要存在 Req 里：`buildBody` 是**无状态重建**的，每次重发都要把之前的
         * assistant(tool_calls) + tool(result) 原样带上，否则模型看到的是"孤立的一条工具结果"，
         * 部分网关会直接 400（tool_call_id 对不上）。
         */
        final List<ToolTurn> toolTurns = new ArrayList<>();

        boolean hasImages() {
            return !images.isEmpty();
        }
    }

    /**
     * 思考强度 → Anthropic 的 `budget_tokens`（0 表示不开）。
     *
     * <p>Anthropic 没有 `reasoning_effort` 这种档位，只有一个 token 预算；这里按档位映射。
     * 数值是经验值：low=1024 已能显著提升推理题正确率，high=8192 适合复杂计算/长材料。
     */
    static int anthropicBudget(String effort) {
        if (effort == null) return 0;
        switch (effort) {
            case "minimal": return 1024;
            case "low": return 2048;
            case "medium": return 4096;
            case "high": return 8192;
            case "xhigh": return 12288;
            case "max": return 16384;
            default: return 0;
        }
    }

    /** 一次"AI 要搜索 → 我们给结果"的轮次。 */
    static final class ToolTurn {
        final String callId;     // chat: tool_call id；anthropic: tool_use id
        final String name;       // 目前恒为 SEARCH_TOOL_NAME
        final String args;       // 原样的 arguments JSON 字符串（chat）或 input 对象（anthropic）
        final String result;     // 我们执行后回灌的文本

        ToolTurn(String callId, String name, String args, String result) {
            this.callId = callId == null ? "" : callId;
            this.name = name == null ? SEARCH_TOOL_NAME : name;
            this.args = args == null ? "{}" : args;
            this.result = result == null ? "" : result;
        }
    }

    /** 工具名：联网搜索。两处（声明与回灌）必须用同一个常量。 */
    static final String SEARCH_TOOL_NAME = "web_search";

    /** 搜索工具的 JSON Schema（给模型看的"怎么调用"）。 */
    static String searchToolDescription() {
        return "联网搜索。当题目涉及最新事实、具体数据、课程外知识，或你不确定时应调用它；"
                + "查询词要短、具体（人名/术语/年份 + 关键词），不要整句照抄题干。";
    }

    // ──────────────────────────────────────────────────────────────
    // 格式识别
    // ──────────────────────────────────────────────────────────────

    /**
     * 按 URL 判断 API 格式。
     *
     * <p>顺序有意为之：{@code /messages} 放最前，因为 Anthropic 兼容网关常常
     * 也带 {@code /v1/} 前缀；{@code /responses} 必须在默认分支之前。
     * 未命中任何特征 → Chat Completions（覆盖绝大多数第三方兼容端点）。
     */
    static Format detect(String apiUrl) {
        return detect(apiUrl, null);
    }

    /** prefs 里的格式选择：auto（空）= 自动识别。 */
    static Format parseFormatPref(String pref) {
        if (pref == null) return null;
        switch (pref) {
            case "openai": return Format.CHAT_COMPLETIONS;
            case "anthropic": return Format.ANTHROPIC_MESSAGES;
            case "responses": return Format.OPENAI_RESPONSES;
            default: return null;
        }
    }

    /**
     * 识别格式；`forced` 非空时以用户选择为准（2026-10-19）。
     *
     * <p>为什么要能强制：只给一个 **Anthropic 原生 base url**（`https://api.anthropic.com`）
     * 时，自动判据看不出它是 Anthropic（既没 `/messages` 也没 `/anthropic`），
     * 会按 chat 补成 `/v1/chat/completions` ⇒ **404**。这种只能让用户自己说。
     */
    static Format detect(String apiUrl, Format forced) {
        if (forced != null) return forced;
        if (apiUrl == null) {
            return Format.CHAT_COMPLETIONS;
        }
        String u = apiUrl.toLowerCase();
        if (u.contains("anthropic.com")) {
            return Format.ANTHROPIC_MESSAGES;
        }
        // ⚠️ `/anthropic` 也要认（2026-10-13 用户贴 DeepSeek 文档时发现）。
        //
        // 厂商给的 **Anthropic base_url 是 `https://api.deepseek.com/anthropic`** ——
        // 它**不含 `/messages`**，所以只判 `/messages` 会把它当成 Chat Completions，
        // `completeEndpoint` 于是补成
        //     https://api.deepseek.com/anthropic/v1/chat/completions
        // 实测 **404**（正确的那个 `.../anthropic/v1/messages` 是 200）。
        //
        // 判据放这里就够：`completeEndpoint` 会拿 detect 的结果去查 endpointFor，
        // 而 Anthropic 的默认端点正是 `/v1/messages`，拼出来刚好对。
        if (u.contains("/messages") || u.contains("/anthropic")) {
            return Format.ANTHROPIC_MESSAGES;
        }
        if (u.contains("/responses")) {
            return Format.OPENAI_RESPONSES;
        }
        return Format.CHAT_COMPLETIONS;
    }

    /** 该格式的默认端点（用户只填了 base url 时补全用） */
    static String endpointFor(Format f) {
        switch (f) {
            case ANTHROPIC_MESSAGES:
                return "/v1/messages";
            case OPENAI_RESPONSES:
                return "/v1/responses";
            default:
                return "/v1/chat/completions";
        }
    }

    // ──────────────────────────────────────────────────────────────
    // 图像 content part（供自定义请求体模板复用）
    // ──────────────────────────────────────────────────────────────

    /**
     * 构造该格式下的图像 content part 数组。
     *
     * <p>暴露出来是给"自定义请求体模板"用的：用户在模板里写
     * {@code "content":[{{images}},{"type":"text","text":"{{question}}"}]}，
     * 模块把 {@code {{images}}} 换成这里产出的数组，用户就不必自己拼
     * base64 / data URI 的细节，但仍完全掌控整体报文结构。
     *
     * <p>各格式的元素形状不同，不能混用：
     * <ul>
     *   <li>Chat Completions：{@code {"type":"image_url","image_url":{"url":...}}}</li>
     *   <li>Responses：{@code {"type":"input_image","image_url":"..."}}（字符串！）</li>
     *   <li>Anthropic：{@code {"type":"image","source":{...}}}</li>
     * </ul>
     */
    static JSONArray buildImagePartsJson(Format f, List<Img> images) {
        JSONArray out = new JSONArray();
        if (images == null) {
            return out;
        }
        int idx = 0;
        int ok = 0;
        for (Img img : images) {
            idx++;
            try {
                switch (f) {
                    case ANTHROPIC_MESSAGES:
                        out.put(new JSONObject()
                                .put("type", "image")
                                .put("source", anthropicSource(img)));
                        break;
                    case OPENAI_RESPONSES:
                        out.put(new JSONObject()
                                .put("type", "input_image")
                                .put("image_url", img.value));
                        break;
                    default:
                        out.put(new JSONObject()
                                .put("type", "image_url")
                                .put("image_url", new JSONObject().put("url", img.value)));
                        break;
                }
                ok++;
            } catch (Throwable t) {
                // 不静默（2026-10-19 用户要求只留日志、不做供应商差异兜底）：
                // 图片构建失败会让请求变成"纯文本"，界面上完全看不出来，必须留痕
                android.util.Log.w("UniversalAiClient", "图片 #" + idx + " 构建失败（已跳过，本次请求不带这张图）：" + t);
            }
        }
        if (idx > 0 && ok < idx) {
            android.util.Log.w("UniversalAiClient", "图片直发：" + idx + " 张里有 " + (idx - ok)
                    + " 张没发出去（格式 " + f + "）");
        }
        return out;
    }

    /** Anthropic 的 source 块：URL 与 base64 两种形态 */
    private static JSONObject anthropicSource(Img img) throws Exception {
        if (img.isUrl) {
            return new JSONObject().put("type", "url").put("url", img.value);
        }
        String v = img.value;
        String media = "image/png";
        String data = v;
        if (v.startsWith("data:")) {
            int comma = v.indexOf(',');
            int semi = v.indexOf(';');
            if (semi > 5) {
                media = v.substring(5, semi);
            }
            if (comma > 0) {
                data = v.substring(comma + 1);
            }
        }
        return new JSONObject().put("type", "base64")
                .put("media_type", media)
                .put("data", data);
    }

    // ──────────────────────────────────────────────────────────────
    // 请求体构造
    // ──────────────────────────────────────────────────────────────

    /**
     * 按格式构造请求体。
     *
     * @param f        目标格式
     * @param model    模型名
     * @param r        统一请求模型
     * @param maxToken 输出上限；<=0 表示不写该字段
     */
    static JSONObject buildBody(Format f, String model, Req r, int maxToken) throws Exception {
        switch (f) {
            case ANTHROPIC_MESSAGES:
                return buildAnthropic(model, r, maxToken);
            case OPENAI_RESPONSES:
                return buildResponses(model, r, maxToken);
            default:
                return buildChat(model, r, maxToken);
        }
    }

    /**
     * Chat Completions：{@code messages[]}，图片走 {@code content[]} 里的
     * {@code {"type":"image_url","image_url":{"url":...}}}。
     * 纯文本时 {@code content} 用字符串（更省流量，也是历史行为）。
     */
    private static JSONObject buildChat(String model, Req r, int maxToken) throws Exception {
        JSONObject body = new JSONObject();
        body.put("model", model);
        body.put("stream", false);

        JSONArray msgs = new JSONArray();
        if (r.system != null && !r.system.isEmpty()) {
            msgs.put(new JSONObject().put("role", "system").put("content", r.system));
        } else {
            // 空 system 会被**静默丢掉** —— 请求照发，但模型收到的是一个没有系统提示词的题面，
            // 输出格式全凭它自己猜。2026-10-13 用户报的"AI 请求没有系统提示词"就死在这条
            // 静默路径上：native 激活门拦下时 getSystemPromptNative() 返回空串，一路无声到这里。
            // 这里**不抛异常**（保持行为不变、也不去动 Xposed 侧的老链路），但必须留下痕迹。
            android.util.Log.w("UniversalAiClient",
                    "system prompt 为空：本次请求不会带 system 消息"
                            + "（查激活状态 / 答题提示词是否被拦）");
        }
        // 上下文历史：夹在 system 与当前问题之间（老会话 → 新问题）
        for (AnswerContextStore.Msg h : r.history) {
            msgs.put(new JSONObject().put("role", h.role).put("content", h.text));
        }
        JSONObject userMsg = new JSONObject();
        userMsg.put("role", "user");
        if (!r.hasImages()) {
            userMsg.put("content", r.userText == null ? "" : r.userText);
        } else {
            JSONArray parts = new JSONArray();
            // 文本在前：多数模型对"先给说明再给图"的指令遵循更好
            parts.put(new JSONObject().put("type", "text")
                    .put("text", r.userText == null ? "" : r.userText));
            JSONArray chatImgs = buildImagePartsJson(Format.CHAT_COMPLETIONS, r.images);
            for (int i = 0; i < chatImgs.length(); i++) {
                parts.put(chatImgs.get(i));
            }
            userMsg.put("content", parts);
        }
        msgs.put(userMsg);
        // 工具轮次：assistant(tool_calls) → tool(result)，按发生顺序原样重放
        for (ToolTurn t : r.toolTurns) {
            JSONObject asst = new JSONObject();
            asst.put("role", "assistant");
            asst.put("content", JSONObject.NULL);
            JSONArray calls = new JSONArray();
            calls.put(new JSONObject()
                    .put("id", t.callId)
                    .put("type", "function")
                    .put("function", new JSONObject()
                            .put("name", t.name)
                            .put("arguments", t.args)));
            asst.put("tool_calls", calls);
            msgs.put(asst);
            JSONObject toolMsg = new JSONObject();
            toolMsg.put("role", "tool");
            toolMsg.put("tool_call_id", t.callId);
            toolMsg.put("content", t.result);
            msgs.put(toolMsg);
        }
        body.put("messages", msgs);
        if (r.searchToolEnabled) {
            JSONObject params = new JSONObject();
            params.put("type", "object");
            JSONObject query = new JSONObject();
            query.put("type", "string");
            query.put("description", "搜索关键词");
            params.put("properties", new JSONObject().put("query", query));
            params.put("required", new JSONArray().put("query"));
            body.put("tools", new JSONArray().put(new JSONObject()
                    .put("type", "function")
                    .put("function", new JSONObject()
                            .put("name", SEARCH_TOOL_NAME)
                            .put("description", searchToolDescription())
                            .put("parameters", params))));
            body.put("tool_choice", "auto");
        }
        if (r.thinkingEffort != null && !r.thinkingEffort.isEmpty()) {
            body.put("reasoning_effort", "off".equals(r.thinkingEffort)
                    ? "none" : r.thinkingEffort);
        }
        if (maxToken > 0) {
            body.put("max_tokens", maxToken);
        }
        return body;
    }

    /**
     * OpenAI Responses API：{@code input[]}，图片走
     * {@code {"type":"input_image","image_url":...}}（注意 image_url 是<b>字符串</b>，
     * 不是 Chat Completions 里的嵌套对象，这是两者最容易写错的地方）。
     * system 放在 {@code instructions}。
     */
    private static JSONObject buildResponses(String model, Req r, int maxToken) throws Exception {
        JSONObject body = new JSONObject();
        body.put("model", model);
        body.put("stream", false);
        if (r.system != null && !r.system.isEmpty()) {
            body.put("instructions", r.system);
        }

        JSONArray input = new JSONArray();
        for (AnswerContextStore.Msg h : r.history) {
            input.put(new JSONObject().put("role", h.role)
                    .put("content", new JSONArray().put(
                            new JSONObject().put("type", "input_text").put("text", h.text))));
        }
        JSONArray content = new JSONArray();
        content.put(new JSONObject().put("type", "input_text")
                .put("text", r.userText == null ? "" : r.userText));
        JSONArray respImgs = buildImagePartsJson(Format.OPENAI_RESPONSES, r.images);
        for (int i = 0; i < respImgs.length(); i++) {
            content.put(respImgs.get(i));
        }
        input.put(new JSONObject()
                .put("role", "user")
                .put("content", content));
        body.put("input", input);

        if (r.thinkingEffort != null && !r.thinkingEffort.isEmpty()) {
            body.put("reasoning", new JSONObject().put("effort",
                    "off".equals(r.thinkingEffort) ? "none" : r.thinkingEffort));
        }
        if (maxToken > 0) {
            body.put("max_output_tokens", maxToken);
        }
        return body;
    }

    /**
     * Anthropic Messages：{@code system} 是顶层独立字段（不在 messages 里），
     * 图片走 {@code {"type":"image","source":{"type":"base64"|"url",...}}}。
     *
     * <p>base64 的 data URI 必须先拆成 media_type + data 两段，
     * Anthropic 不接受 data URI 直接塞进去。
     */
    private static JSONObject buildAnthropic(String model, Req r, int maxToken) throws Exception {
        JSONObject body = new JSONObject();
        body.put("model", model);
        if (r.system != null && !r.system.isEmpty()) {
            body.put("system", r.system);
        }
        boolean thinkingOff = "off".equals(r.thinkingEffort);
        if (thinkingOff) {
            body.put("thinking", new JSONObject().put("type", "disabled"));
        }
        int budget = anthropicBudget(r.thinkingEffort);
        // Anthropic 的 max_tokens 必须 > budget_tokens，否则直接 400
        int outTokens = maxToken > 0 ? maxToken : 4096;
        if (budget > 0) {
            outTokens = Math.max(outTokens, budget + 2048);
            body.put("thinking", new JSONObject()
                    .put("type", "enabled")
                    .put("budget_tokens", budget));
        }
        body.put("max_tokens", outTokens);

        JSONArray content = new JSONArray();
        JSONArray anthImgs = buildImagePartsJson(Format.ANTHROPIC_MESSAGES, r.images);
        for (int i = 0; i < anthImgs.length(); i++) {
            content.put(anthImgs.get(i));
        }
        content.put(new JSONObject().put("type", "text")
                .put("text", r.userText == null ? "" : r.userText));

        JSONArray anthMsgs = new JSONArray();
        for (AnswerContextStore.Msg h : r.history) {
            anthMsgs.put(new JSONObject().put("role", h.role)
                    .put("content", new JSONArray().put(
                            new JSONObject().put("type", "text").put("text", h.text))));
        }
        anthMsgs.put(new JSONObject().put("role", "user").put("content", content));
        // 工具轮次：assistant(tool_use) → user(tool_result)
        for (ToolTurn t : r.toolTurns) {
            JSONArray asstContent = new JSONArray();
            asstContent.put(new JSONObject()
                    .put("type", "tool_use")
                    .put("id", t.callId)
                    .put("name", t.name)
                    .put("input", new JSONObject(t.args)));
            anthMsgs.put(new JSONObject().put("role", "assistant").put("content", asstContent));
            JSONArray resultContent = new JSONArray();
            resultContent.put(new JSONObject()
                    .put("type", "tool_result")
                    .put("tool_use_id", t.callId)
                    .put("content", t.result));
            anthMsgs.put(new JSONObject().put("role", "user").put("content", resultContent));
        }
        body.put("messages", anthMsgs);
        if (r.searchToolEnabled) {
            body.put("tools", new JSONArray().put(new JSONObject()
                    .put("name", SEARCH_TOOL_NAME)
                    .put("description", searchToolDescription())
                    .put("input_schema", new JSONObject()
                            .put("type", "object")
                            .put("properties", new JSONObject().put("query",
                                    new JSONObject().put("type", "string")
                                            .put("description", "搜索关键词")))
                            .put("required", new JSONArray().put("query")))));
        }
        return body;
    }

    /** 一次工具调用解析结果（无调用时返回 null）。 */
    static final class ToolCall {
        final String id;
        final String name;
        final String args;

        ToolCall(String id, String name, String args) {
            this.id = id == null ? "" : id;
            this.name = name == null ? "" : name;
            this.args = args == null ? "{}" : args;
        }
    }

    /**
     * 从响应体里取**第一个**工具调用（chat: tool_calls[0]；anthropic: content[] 里的 tool_use）。
     *
     * <p>只取第一个：我们不并发执行多个搜索（同一轮多搜会把 token 和风控一起放大），
     * 多出来的调用会在下一轮被模型重新发起。
     */
    static ToolCall parseToolCall(Format f, String body) {
        if (body == null || body.isEmpty()) return null;
        try {
            JSONObject root = new JSONObject(body);
            if (f == Format.ANTHROPIC_MESSAGES) {
                JSONArray content = root.optJSONArray("content");
                if (content == null) return null;
                for (int i = 0; i < content.length(); i++) {
                    JSONObject blk = content.optJSONObject(i);
                    if (blk == null) continue;
                    if (!"tool_use".equals(blk.optString("type"))) continue;
                    JSONObject input = blk.optJSONObject("input");
                    return new ToolCall(blk.optString("id"), blk.optString("name"),
                            input == null ? "{}" : input.toString());
                }
                return null;
            }
            JSONArray choices = root.optJSONArray("choices");
            if (choices == null || choices.length() == 0) return null;
            JSONObject msg = choices.optJSONObject(0) == null ? null
                    : choices.optJSONObject(0).optJSONObject("message");
            if (msg == null) return null;
            JSONArray calls = msg.optJSONArray("tool_calls");
            if (calls == null || calls.length() == 0) return null;
            JSONObject call = calls.optJSONObject(0);
            if (call == null) return null;
            JSONObject fn = call.optJSONObject("function");
            if (fn == null) return null;
            return new ToolCall(call.optString("id"), fn.optString("name"),
                    fn.optString("arguments", "{}"));
        } catch (Throwable ignored) {
            return null;
        }
    }

    /** 从工具参数里取 query（两种格式的 args 都是 JSON 对象）。 */
    static String toolQuery(String args) {
        try {
            return new JSONObject(args == null ? "{}" : args).optString("query", "");
        } catch (Throwable ignored) {
            return "";
        }
    }

    // ──────────────────────────────────────────────────────────────
    // 响应解析
    // ──────────────────────────────────────────────────────────────

    /**
     * 把响应统一抽成纯文本，按优先级尝试：
     * <ol>
     *   <li>该格式的标准路径；</li>
     *   <li>常见推理模型的旁路字段（{@code reasoning_content} / {@code reasoning}）；</li>
     *   <li>深度搜索兜底（覆盖 MiniMax 的 {@code reasoning_details} 等历史后门）。</li>
     * </ol>
     * 第 3 步替代了原先硬编码的 MiniMax 专用分支，且对新供应商自动生效。
     */
    static String parseResponse(Format f, String responseBody) {
        if (responseBody == null || responseBody.isEmpty()) {
            return "";
        }
        JSONObject json;
        try {
            json = new JSONObject(responseBody);
        } catch (Exception e) {
            return "";
        }

        // ① 格式标准路径
        String text = null;
        switch (f) {
            case ANTHROPIC_MESSAGES:
                text = fromAnthropic(json);
                break;
            case OPENAI_RESPONSES:
                text = fromResponses(json);
                break;
            default:
                text = fromChat(json);
                break;
        }
        if (notBlank(text)) {
            return text.trim();
        }

        // ② 推理模型旁路字段
        String reasoning = firstNonBlankSibling(json,
                "reasoning_content", "reasoning", "thinking");
        if (notBlank(reasoning)) {
            return reasoning.trim();
        }

        // ③ 深度搜索兜底
        text = deepFindText(json);
        return text == null ? "" : text.trim();
    }

    /** Chat Completions: choices[0].message.content */
    private static String fromChat(JSONObject json) {
        try {
            JSONArray choices = json.optJSONArray("choices");
            if (choices == null || choices.length() == 0) {
                return null;
            }
            JSONObject msg = choices.getJSONObject(0).optJSONObject("message");
            if (msg == null) {
                return null;
            }
            String c = msg.optString("content", "");
            return notBlank(c) ? c : null;
        } catch (Throwable t) {
            return null;
        }
    }

    /**
     * Responses API: 首选 {@code output_text}（部分网关会直接给出），
     * 否则走 {@code output[].type=="message".content[].type=="output_text".text}。
     */
    private static String fromResponses(JSONObject json) {
        try {
            // ① 有些网关/聚合层会直接把最终文本放在顶层 output_text
            String direct = json.optString("output_text", "");
            if (notBlank(direct)) {
                return direct;
            }
            JSONArray output = json.optJSONArray("output");
            if (output == null) {
                return null;
            }
            StringBuilder sb = new StringBuilder();
            for (int i = 0; i < output.length(); i++) {
                JSONObject item = output.optJSONObject(i);
                if (item == null) {
                    continue;
                }
                // ② 跳过 reasoning item —— 它的 content 里是 reasoning_text（思维链），
                // 绝不能当答案。DeepSeek 的 Responses 响应会同时给出
                // {"type":"reasoning", content:[{type:"reasoning_text",...}]}
                // 和 {"type":"message", content:[{type:"output_text",...}]}，
                // 早先按"有 text 就拼"的写法会把思维链和答案连成一串。
                if (isReasoningItem(item)) {
                    continue;
                }
                JSONArray parts = item.optJSONArray("content");
                if (parts == null) {
                    continue;
                }
                for (int j = 0; j < parts.length(); j++) {
                    JSONObject p = parts.optJSONObject(j);
                    if (p == null) {
                        continue;
                    }
                    // ③ 只认 output_text；没有 type 字段时才宽松取 text
                    String type = p.optString("type", "");
                    if (type.contains("reasoning")) {
                        continue;
                    }
                    if (!type.isEmpty() && !"output_text".equals(type)) {
                        continue;
                    }
                    String t = p.optString("text", "");
                    if (notBlank(t)) {
                        sb.append(t);
                    }
                }
            }
            return sb.length() == 0 ? null : sb.toString();
        } catch (Throwable t) {
            return null;
        }
    }

    /** item 是否属于"思维过程"（type 或 role 命中 reasoning/thinking） */
    private static boolean isReasoningItem(JSONObject item) {
        String type = item.optString("type", "").toLowerCase();
        if (type.contains("reasoning") || type.contains("thinking")) {
            return true;
        }
        String phase = item.optString("phase", "").toLowerCase();
        return phase.contains("reasoning") || phase.contains("thinking");
    }

    /** Anthropic: content[] 里 type=="text" 的拼接 */
    private static String fromAnthropic(JSONObject json) {
        try {
            JSONArray content = json.optJSONArray("content");
            if (content == null) {
                return null;
            }
            StringBuilder sb = new StringBuilder();
            for (int i = 0; i < content.length(); i++) {
                JSONObject p = content.optJSONObject(i);
                if (p == null) {
                    continue;
                }
                // 跳过 extended thinking 块（Anthropic 用 type=thinking、字段名 thinking），
                // 只取真正的文本块
                String type = p.optString("type", "").toLowerCase();
                if (type.contains("thinking") || type.contains("reasoning")) {
                    continue;
                }
                String t = p.optString("text", "");
                if (notBlank(t)) {
                    sb.append(t);
                }
            }
            return sb.length() == 0 ? null : sb.toString();
        } catch (Throwable t) {
            return null;
        }
    }

    /** 在 JSON 顶层的常见字段里找第一个非空字符串 */
    private static String firstNonBlankSibling(JSONObject json, String... keys) {
        for (String k : keys) {
            String v = json.optString(k, "");
            if (notBlank(v)) {
                return v;
            }
        }
        return null;
    }

    /** 遍历深度上限，避免异常结构导致爆栈 */
    private static final int MAX_DEPTH = 12;

    /** 已知的"文本内容"字段名，按可信度排序 */
    private static final String[] TEXT_KEYS = {
            "content", "text", "output_text", "reasoning_content", "reasoning", "message"
    };

    /**
     * 深度搜索第一个含文本的字段。
     *
     * <p>兜底用：当所有已知路径都不匹配时（新供应商、非常规包装），
     * 仍能从响应里挖出答案。优先命中 {@link #TEXT_KEYS} 里的键。
     */
    private static String deepFindText(Object node) {
        return deepFindText(node, 0, null);
    }

    private static String deepFindText(Object node, int depth, String hintKey) {
        if (node == null || depth > MAX_DEPTH) {
            return null;
        }
        if (node instanceof JSONObject) {
            JSONObject o = (JSONObject) node;
            // 先看当前层有没有已知文本键
            for (String k : TEXT_KEYS) {
                if (o.has(k)) {
                    Object v = o.opt(k);
                    if (v instanceof String && notBlank((String) v)) {
                        return (String) v;
                    }
                }
            }
            // 再看该层所有值
            for (Iterator<String> it = o.keys(); it.hasNext(); ) {
                String k = it.next();
                String r = deepFindText(o.opt(k), depth + 1, k);
                if (r != null) {
                    return r;
                }
            }
            return null;
        }
        if (node instanceof JSONArray) {
            JSONArray a = (JSONArray) node;
            for (int i = 0; i < a.length(); i++) {
                String r = deepFindText(a.opt(i), depth + 1, hintKey);
                if (r != null) {
                    return r;
                }
            }
            return null;
        }
        // 裸字符串：只有键名像文本时才认，避免误抓 id/role/finish_reason
        if (node instanceof String && hintKey != null && looksLikeTextKey(hintKey)) {
            String s = (String) node;
            return notBlank(s) ? s : null;
        }
        return null;
    }

    private static boolean looksLikeTextKey(String key) {
        for (String k : TEXT_KEYS) {
            if (k.equals(key)) {
                return true;
            }
        }
        return false;
    }

    private static boolean notBlank(String s) {
        return s != null && !s.trim().isEmpty();
    }
}
