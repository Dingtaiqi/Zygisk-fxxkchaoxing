// ⚠️ 自动同步自 app/src/main/java/com/yinshibai/chaoxingx/xposed/CustomBodyTemplate.java
//    源提交 d969105；由 agent/tools/sync_core_sources.py 生成，勿手改（改一代源再同步）。
//    Zygisk 模块(agent/)的自有拷贝：两模块运行期互不加载，只共用这一份源码。
package cxagent.core;

import org.json.JSONArray;
import org.json.JSONObject;

import java.util.List;

/**
 * 自定义请求体模板的占位符替换。
 *
 * <p>从 {@code ModuleMain.sendToAIWithCustomBodyImages} 抽出来，理由有二：
 * <ol>
 *   <li><b>可测</b>：纯字符串/JSON 变换，不碰 Android，能直接单测。
 *       这条路径涉及"哨兵替换 + JSON 合法性校验"，是最容易写错的地方，
 *       留在 Activity 血统的类里没法验证。</li>
 *   <li><b>职责清晰</b>：ModuleMain 只负责发请求，模板语义归这里。</li>
 * </ol>
 *
 * <h3>为什么要"哨兵替换"</h3>
 * 文本占位符（{@code {{model}}} 等）是 JSON 感知替换的，只能写入字符串；
 * 而图像 content part 必须是一个<b>对象数组</b>。若直接把数组文本塞进字符串值，
 * 会得到 {@code "content":"[{...}]"} 这种模型不认的报文。
 * 因此先把 {@code {{images}}} 换成唯一哨兵，序列化后在<b>字符串层面</b>
 * 把哨兵替换成真实 JSON 数组，并重新校验整体仍是合法 JSON。
 */
final class CustomBodyTemplate {

    private CustomBodyTemplate() {
    }

    static final String P_IMAGES = "{{images}}";
    static final String P_IMAGE_URL = "{{image_url}}";
    static final String P_MODEL = "{{model}}";
    static final String P_SYSTEM = "{{system_prompt}}";
    static final String P_QUESTION = "{{question}}";

    /** 模板是否声明了图像占位符 */
    static boolean hasImagePlaceholder(String template) {
        return template != null
                && (template.contains(P_IMAGES) || template.contains(P_IMAGE_URL));
    }

    /**
     * 渲染模板。
     *
     * @param template 用户模板
     * @param format   目标 API 格式，决定图像 part 的形状
     * @param model    模型名
     * @param system   system prompt
     * @param question 题目 JSON
     * @param images   待插入图片；可为空
     * @return 最终请求体字符串
     * @throws Exception 替换后不是合法 JSON（通常是用户把 {{images}} 写进了引号里）
     */
    static String render(String template, UniversalAiClient.Format format,
            String model, String system, String question,
            List<UniversalAiClient.Img> images) throws Exception {

        String sentinel = "__CXIMG_" + System.nanoTime() + "__";

        // 位置校验必须在"原始模板"上做：{{images}} 必须是独立的数组元素。
        // 若写成 "{{images}}"（带引号）或嵌在字符串里，替换后数组会落进字符串内部，
        // 报文模型不认。序列化之后再判断很难准确——JSONObject 对非法裸 token 会
        // 自动补引号，与"用户自己写了引号"在输出上几乎一样，无法区分。
        if (template.contains(P_IMAGES) && !isPlainArrayElement(template, P_IMAGES)) {
            throw new Exception("自定义请求体与 " + P_IMAGES
                    + " 组合后不是合法 JSON，请把 " + P_IMAGES
                    + " 直接放在数组位置（不要加引号）");
        }

        String work = template.replace(P_IMAGES, sentinel);

        if (work.contains(P_IMAGE_URL)) {
            work = work.replace(P_IMAGE_URL, firstUrl(images));
        }

        JSONObject json = new JSONObject(work);
        replace(json, P_MODEL, model);
        replace(json, P_SYSTEM, system);
        replace(json, P_QUESTION, question);
        String out = json.toString();

        if (out.contains(sentinel)) {
            JSONArray parts = UniversalAiClient.buildImagePartsJson(format, images);
            // 注意：哨兵是"裸"地处在数组位置，JSONObject 序列化时会把它当成
            // 非法 token 并补上引号，于是 out 里出现的是 "SENTINEL"（带引号）。
            // 必须把引号一并吃掉，否则会把 JSON 数组塞进字符串里 → 报文非法。
            String quoted = "\"" + sentinel + "\"";
            if (out.contains(quoted)) {
                out = out.replace(quoted, parts.toString());
            } else {
                // 兜底：某些实现可能不补引号
                out = out.replace(sentinel, parts.toString());
            }
            // 多张图时注入结果形如 "content":[[img1,img2],{text}] —— 内层数组是多余的，
            // 会变成"数组套数组"，模型不认。这里把元素为数组的数组就地摊平。
            try {
                JSONObject parsed = new JSONObject(out);
                flattenNestedArrays(parsed);
                out = parsed.toString();
            } catch (Exception e) {
                throw new Exception("自定义请求体与 " + P_IMAGES
                        + " 组合后不是合法 JSON，请把 " + P_IMAGES
                        + " 直接放在数组位置（不要加引号）");
            }
        }
        return out;
    }

    /**
     * 判断占位符在<b>原始模板</b>里是否是一个独立的数组元素（形如 {@code [{{images}}, ...]}）。
     *
     * <p>合法：{@code "content":[{{images}},{"type":"text"...}]}
     * <br>非法：{@code "content":"{{images}}"}（带引号）
     * <br>非法：{@code "content":"前缀{{images}}后缀"}（嵌在字符串里）
     *
     * <p>判据是 {@code {{images}}} 的前一个非空白字符必须是 {@code [} 或 {@code ,}
     * ——这两种才是数组元素的起始位置。
     */
    private static boolean isPlainArrayElement(String template, String placeholder) {
        int idx = template.indexOf(placeholder);
        if (idx < 0) {
            return false;
        }
        for (int i = idx - 1; i >= 0; i--) {
            char c = template.charAt(i);
            // 跳过空白（空格 0x20 / 制表 0x09 / 回车 0x0D / 换行 0x0A）
            if (c == 0x20 || c == 0x09 || c == 0x0D || c == 0x0A) {
                continue;
            }
            return c == '[' || c == ',';
        }
        return false;
    }

    /**
     * 递归摊平"元素是数组的数组"。
     *
     * <p>只摊平<b>元素本身是数组</b>的那种（{@code [[a,b],c]} → {@code [a,b,c]}），
     * 不影响正常的对象数组。这是 {@code {{images}}} 占位符的收尾处理。
     */
    private static void flattenNestedArrays(Object node) {
        if (node instanceof JSONObject) {
            JSONObject o = (JSONObject) node;
            for (java.util.Iterator<String> it = o.keys(); it.hasNext(); ) {
                String k = it.next();
                Object v = o.opt(k);
                if (v instanceof JSONArray) {
                    JSONArray flat = flattenArray((JSONArray) v);
                    try {
                        o.put(k, flat);
                    } catch (Exception ignored) {
                    }
                    flattenNestedArrays(flat);
                } else if (v instanceof JSONObject) {
                    flattenNestedArrays(v);
                }
            }
        } else if (node instanceof JSONArray) {
            for (int i = 0; i < ((JSONArray) node).length(); i++) {
                Object v = ((JSONArray) node).opt(i);
                if (v instanceof JSONObject || v instanceof JSONArray) {
                    flattenNestedArrays(v);
                }
            }
        }
    }

    /** 把数组里"元素为数组"的项展开一层 */
    private static JSONArray flattenArray(JSONArray in) {
        boolean needs = false;
        for (int i = 0; i < in.length(); i++) {
            if (in.opt(i) instanceof JSONArray) {
                needs = true;
                break;
            }
        }
        if (!needs) {
            return in;
        }
        JSONArray out = new JSONArray();
        for (int i = 0; i < in.length(); i++) {
            Object v = in.opt(i);
            if (v instanceof JSONArray) {
                JSONArray inner = (JSONArray) v;
                for (int j = 0; j < inner.length(); j++) {
                    out.put(inner.opt(j));
                }
            } else {
                out.put(v);
            }
        }
        return out;
    }

    /** 第一张"URL 形态"的图；没有则空串 */
    private static String firstUrl(List<UniversalAiClient.Img> images) {
        if (images == null) {
            return "";
        }
        for (UniversalAiClient.Img img : images) {
            if (img != null && img.isUrl) {
                return img.value;
            }
        }
        return "";
    }

    /**
     * JSON 感知的占位符替换（与原 ModuleMain.replacePlaceholders 行为一致）。
     *
     * <p>逐字段递归；只有字符串值参与替换，因此不会破坏已有 JSON 转义。
     */
    static void replace(Object obj, String placeholder, String value) {
        if (obj instanceof JSONObject) {
            JSONObject o = (JSONObject) obj;
            for (java.util.Iterator<String> it = o.keys(); it.hasNext(); ) {
                String key = it.next();
                Object val = o.opt(key);
                if (val instanceof String) {
                    String str = (String) val;
                    if (str.contains(placeholder)) {
                        try {
                            o.put(key, str.replace(placeholder, value == null ? "" : value));
                        } catch (Exception ignored) {
                        }
                    }
                } else {
                    replace(val, placeholder, value);
                }
            }
        } else if (obj instanceof JSONArray) {
            JSONArray a = (JSONArray) obj;
            for (int i = 0; i < a.length(); i++) {
                replace(a.opt(i), placeholder, value);
            }
        }
    }
}
