package cxagent.core;

import android.util.Log;

import org.json.JSONArray;
import org.json.JSONObject;

import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Set;

/**
 * Zygisk 模块（agent/）自己的 AI 编排入口（stage 1/2/3）。
 *
 * <p><b>复用方式</b>：{@link UniversalAiClient} / {@link CustomBodyTemplate} 是从
 * {@code app/}（LSPosed 模块）**抄进本模块工程的源码拷贝**（sync_core_sources.py 同步）；
 * prompt 由 gen_core_prompt.py 从一代 native-lib.cpp 抽出；HTTP 是本模块自写的
 * {@link HttpTransport}。三者都编进 agent 自己的 dex —— 与 app 模块**零运行时依赖**。
 *
 * <p>stage 1 范围：单轮问答 + 两段式/自定义请求体，12 题型契约（prompt 里就有）。
 * 图片题（vision）：{@link #ask(AgentConfig, String, boolean)} —— 把题目 JSON 里
 * {@code stem_images} / {@code options[].images} 的 URL 下载成 data URI，作为 image part
 * 附在请求上（Chat / Responses / Anthropic 三种格式由 {@link UniversalAiClient#buildBody}
 * 处理，本类不重复实现格式）。
 *
 * <p>还没抄：联网搜索循环、多 AI 投票、OCS、本地缓存、上下文存储（见 README TODO）。
 */
final class AgentCore {

    private static final String TAG = "cx-agent-core";

    /** 单张图片下载超时（秒）。最坏总耗时 ≈ 张数 × 该值，调用方必须在后台线程调 {@code ask}。 */
    static final int IMAGE_TIMEOUT_SEC = 10;
    /**
     * 单张图片原始字节上限。
     *
     * <p>base64 之后体积 ×1.33，3 MB 原图 → 约 4 MB 文本，已经接近多数网关的单请求体上限；
     * 再大就跳过该张（降级），而不是把请求撑爆后整个失败。
     */
    static final int MAX_IMAGE_BYTES = 3 * 1024 * 1024;
    /** 默认最多随请求发几张图。 */
    static final int DEFAULT_MAX_IMAGES = 4;

    private AgentCore() {
    }

    /** 一次问答结果 */
    static final class Reply {
        final int httpCode;
        final String endpoint;
        final int requestBytes;
        final String text;

        Reply(int httpCode, String endpoint, int requestBytes, String text) {
            this.httpCode = httpCode;
            this.endpoint = endpoint;
            this.requestBytes = requestBytes;
            this.text = text;
        }
    }

    /**
     * 发一轮问答。{@code questionJson} 必须是一代契约里的题目 JSON
     * （question_type/type_cn/stem/options/sub_questions/passage…）。
     *
     * <p>与 stage 1 完全一致：**不碰图片**（题里的图片 URL 原样留在文本里）。
     * 要发图用 {@link #ask(AgentConfig, String, boolean)}。
     */
    static Reply ask(AgentConfig cfg, String questionJson) throws Exception {
        return ask(cfg, questionJson, false);
    }

    /**
     * 发一轮问答；{@code withImages=true} 时把题里的图片一起发给视觉模型。
     *
     * <p>行为约定（失败只降级、不报错）：
     * <ul>
     *   <li>题目 JSON 里没有 {@code stem_images}/{@code options[].images}（或解析失败）→ 纯文本；</li>
     *   <li>最多 {@link #DEFAULT_MAX_IMAGES} 张，按"题干图在前、选项图在后"的顺序取；</li>
     *   <li>逐张下载（每张超时 {@link #IMAGE_TIMEOUT_SEC}s、上限 {@link #MAX_IMAGE_BYTES}B），
     *       失败的跳过；全失败 → 纯文本；</li>
     *   <li>只要题目里**有图**，文本里的图片字段（{@code stem_images} / 选项 {@code images}）
     *       就会被剥掉 —— 图已经作为 image part 单独发送（或全失败降级）；把无用 URL 留在
     *       题面里会误导模型（一代 2026-10-16 的教训：模型/用户都以为"图已经给了"）。</li>
     * </ul>
     *
     * <p>三种 API 格式的 image part 形状由 {@link UniversalAiClient#buildBody} /
     * {@link CustomBodyTemplate} 生成，本方法只负责"收集 URL → 下载 → 塞进 Req.images"。
     *
     * <p><b>线程</b>：会做最多 N 次 HTTP 下载（每张最多 10 秒），调用方必须在后台线程调用。
     *
     * @param withImages 调用方（C 壳）的意愿；真正是否发得出去还取决于下载结果与模型是否支持视觉
     */
    static Reply ask(AgentConfig cfg, String questionJson, boolean withImages) throws Exception {
        if (!cfg.isUsable()) {
            throw new IllegalStateException("配置不可用：缺 api_url 或 model");
        }
        UniversalAiClient.Format fmt = UniversalAiClient.detect(cfg.apiUrl);
        String endpoint = UniversalAiClient.completeEndpoint(cfg.apiUrl);

        // 先收集/下载图片（只在主动要求时；失败一律返回空列表，不影响文本链路）
        String userText = questionJson;
        List<UniversalAiClient.Img> images = new ArrayList<>();
        if (withImages && questionJson != null && !questionJson.isEmpty()) {
            ImagePlan plan = loadQuestionImages(questionJson, DEFAULT_MAX_IMAGES);
            if (plan.total > 0) {
                // 题里有图：无论下载成功几张都剥掉文本里的图片字段（理由见方法 javadoc）
                userText = stripImageFields(questionJson);
                images = plan.images;
            }
        }

        String body;
        if (!cfg.promptTpl.isEmpty()) {
            // 自定义请求体模板（{{system_prompt}}/{{question}}/{{model}}，与一代同语义；
            // 图片用 {{images}}/{{image_url}} 占位符，见 CustomBodyTemplate）
            if (!images.isEmpty() && !CustomBodyTemplate.hasImagePlaceholder(cfg.promptTpl)) {
                Log.w(TAG, "自定义请求体模板没有 {{images}}/{{image_url}} 占位符："
                        + images.size() + " 张图不会随请求发送（改模板或关掉 vision）");
            } else if (!images.isEmpty() && cfg.promptTpl.contains(CustomBodyTemplate.P_IMAGE_URL)
                    && !cfg.promptTpl.contains(CustomBodyTemplate.P_IMAGES)) {
                // 本链路统一下载成 base64（超星图要登录态，直传 URL 模型端多半取不到）；
                // {{image_url}} 只认"原始 URL 形态"，base64 图会渲染成空串 —— 留证据别静默。
                Log.w(TAG, "自定义请求体模板只用了 {{image_url}}：本链路把图下载成 base64，"
                        + "该占位符会是空串；请改用 {{images}}（数组形态）");
            }
            body = CustomBodyTemplate.render(cfg.promptTpl, fmt, cfg.model,
                    SystemPrompt.NO_SEARCH, userText, images);
        } else {
            UniversalAiClient.Req req = new UniversalAiClient.Req();
            req.system = SystemPrompt.NO_SEARCH;
            req.userText = userText;
            req.thinkingEffort = cfg.effort;
            if (!images.isEmpty()) {
                req.images.addAll(images);
            }
            // maxToken<=0 = 不写该字段（推理模型别限 max_tokens，一代的结论）
            body = UniversalAiClient.buildBody(fmt, cfg.model, req, 0).toString();
        }

        HttpTransport.Result r = HttpTransport.post(fmt, endpoint, cfg.apiKey, body);
        return new Reply(r.httpCode, endpoint,
                body.getBytes(StandardCharsets.UTF_8).length, r.text);
    }

    // ──────────────────────────────────────────────────────────────
    // 图片：收集 → 下载
    // ──────────────────────────────────────────────────────────────

    /** 本次图片收集/下载的中间结果。 */
    private static final class ImagePlan {
        /**
         * 显式包级构造器：不写的话隐式构造器是 private，javac 会为"外部类访问私有嵌套类的私有
         * 构造器"生成一个合成的 {@code AgentCore$1} 参数类（多 ~200B dex，且没有任何用处）。
         */
        ImagePlan() {
        }

        /** 实际尝试下载的张数（已按 maxImages 截断；0 = 题里没图 / JSON 解析失败）。 */
        int total;
        /** 下载成功的图（data URI 形态，供 UniversalAiClient.Img.b64）。 */
        final List<UniversalAiClient.Img> images = new ArrayList<>();
        /** 成功图片的原始字节合计数（只用于日志）。 */
        long bytes;
    }

    /**
     * 从题目 JSON 里收集图片 URL 并逐张下载。
     *
     * <p>兼容两种外层形态：裸题目对象（#AI2 实际传的）与 {@code parseHtml} 的 ok 信封
     * （{@code {"ok":true,...,"question":{...}}}）。
     *
     * @param maxImages 最多下载几张
     * @return 永不 null；题里没图/JSON 坏掉时为 total=0 的空结果
     */
    private static ImagePlan loadQuestionImages(String questionJson, int maxImages) {
        ImagePlan plan = new ImagePlan();
        List<String> urls;
        try {
            urls = collectImageUrls(new JSONObject(questionJson));
        } catch (Throwable t) {
            // 题目 JSON 坏掉时按纯文本继续（绝不让"图片功能"把答题链带崩）
            Log.w(TAG, "题目 JSON 解析失败，跳过图片：" + t);
            return plan;
        }
        if (urls.isEmpty()) {
            return plan;
        }
        int limit = Math.min(urls.size(), Math.max(1, maxImages));
        if (urls.size() > limit) {
            Log.i(TAG, "图片：题目共 " + urls.size() + " 张，只取前 " + limit + " 张");
        }
        for (int i = 0; i < limit; i++) {
            String url = urls.get(i);
            // 失败原因（HTTP 码/超限/非图片/异常）由 ImageFetcher 打 WARN，这里不重复刷屏
            String dataUri = ImageFetcher.fetchDataUri(url, IMAGE_TIMEOUT_SEC, MAX_IMAGE_BYTES);
            if (dataUri == null) {
                continue;
            }
            plan.images.add(UniversalAiClient.Img.b64(dataUri));
            plan.bytes += rawSizeOfDataUri(dataUri);
        }
        plan.total = limit;
        Log.i(TAG, "图片：下载 " + plan.images.size() + "/" + plan.total
                + " 张（共 " + plan.bytes + " 字节）");
        if (plan.images.isEmpty()) {
            Log.w(TAG, "图片：" + plan.total + " 张全部下载失败/不是图片，本题按纯文本发送（模型看不到图）");
        }
        return plan;
    }

    /**
     * 从题目对象里按顺序收集图片 URL：题干在前、选项在后，去重。
     *
     * <p>字段形态按 {@link QuestionParser} 的实际输出兼容：
     * {@code stem_images} 是 JSON 数组；{@code options[].images} 是**“JSON 数组的字符串”**
     * （QuestionParser 里 {@code new JSONArray(urls).toString()}），也兼容真正的数组。
     */
    private static List<String> collectImageUrls(JSONObject root) {
        JSONObject question = root.optJSONObject("question"); // parseHtml 的 ok 信封
        if (question == null) {
            question = root;
        }
        Set<String> urls = new LinkedHashSet<>();
        addImageUrls(urls, question.opt("stem_images"));
        JSONArray options = question.optJSONArray("options");
        if (options != null) {
            for (int i = 0; i < options.length(); i++) {
                JSONObject opt = options.optJSONObject(i);
                if (opt != null) {
                    addImageUrls(urls, opt.opt("images"));
                }
            }
        }
        return new ArrayList<>(urls);
    }

    /** 把"数组 / JSON 数组字符串 / 单个 URL 字符串"统一展开进 {@code out}。 */
    private static void addImageUrls(Set<String> out, Object raw) {
        if (raw == null) {
            return;
        }
        if (raw instanceof JSONArray) {
            JSONArray arr = (JSONArray) raw;
            for (int i = 0; i < arr.length(); i++) {
                addImageUrl(out, arr.optString(i, ""));
            }
            return;
        }
        if (raw instanceof String) {
            String s = ((String) raw).trim();
            if (s.isEmpty()) {
                return;
            }
            // QuestionParser 的 options[].images 是"JSON 数组的字符串"
            if (s.startsWith("[")) {
                try {
                    addImageUrls(out, new JSONArray(s));
                    return;
                } catch (Throwable ignored) {
                    // 不是合法数组就按单个 URL 处理
                }
            }
            addImageUrl(out, s);
        }
    }

    private static void addImageUrl(Set<String> out, String url) {
        if (url == null) {
            return;
        }
        String u = url.trim();
        if (!u.isEmpty()) {
            out.add(u);
        }
    }

    /**
     * 剥掉题目 JSON 里的图片字段（{@code stem_images} 与每个选项的 {@code images}）。
     *
     * <p>保留其他所有字段与顺序无关（org.json 的 JSONObject 底层是 HashMap，键顺序本就不保证；
     * 调用方按 key 读）。解析失败时原样返回（后续仍按纯文本发送）。
     */
    private static String stripImageFields(String questionJson) {
        try {
            JSONObject root = new JSONObject(questionJson);
            JSONObject question = root.optJSONObject("question");
            boolean changed = false;
            if (question != null) {
                changed = question.remove("stem_images") != null;
                changed |= stripOptionImages(question);
            } else {
                question = root;
                changed = question.remove("stem_images") != null;
                changed |= stripOptionImages(question);
            }
            return changed ? root.toString() : questionJson;
        } catch (Throwable t) {
            Log.w(TAG, "题目 JSON 解析失败，图片字段未剥离（按原文发送）：" + t);
            return questionJson;
        }
    }

    private static boolean stripOptionImages(JSONObject question) {
        boolean changed = false;
        JSONArray options = question.optJSONArray("options");
        if (options != null) {
            for (int i = 0; i < options.length(); i++) {
                JSONObject opt = options.optJSONObject(i);
                if (opt != null && opt.remove("images") != null) {
                    changed = true;
                }
            }
        }
        return changed;
    }

    /** data URI 里 base64 段换算成的原始字节数（日志用；'=' 填充带来的误差 ≤2B/张）。 */
    private static long rawSizeOfDataUri(String dataUri) {
        int comma = dataUri.indexOf(',');
        if (comma < 0) {
            return 0;
        }
        long b64 = dataUri.length() - comma - 1L;
        return b64 * 3 / 4;
    }
}
