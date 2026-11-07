package cxagent.core;

import android.util.Log;

/**
 * 给 zygisk 壳（C，JNI）调用的入口：在超星进程里跑一轮问答。
 *
 * <p>两模块独立：这里只用 java/android 平台类 + 本模块自己的 dex 里的类；
 * 不加载 app(LSPosed 模块) 的任何东西，也不读它的配置/通道。
 */
public final class AgentBridge {

    private static final String TAG = "cx-agent-core";

    /** 图片下载的 Cookie 来源是否已接到 {@link ImageFetcher}（只接一次，见 ensureImageCookieSource）。 */
    private static volatile boolean sImageCookieWired;

    private AgentBridge() {
    }

    /**
     * 跑一轮问答（同步、阻塞；调用方必须在后台线程）。
     *
     * @param configPath   agent 自己的配置（cache/cx-config.json）
     * @param questionJson 一代契约的题目 JSON（question_type/type_cn/stem/options/...）
     * @return 成功 "HTTP=&lt;code&gt;\n&lt;content&gt;"；失败 "FAILED: &lt;异常&gt;"
     */
    public static String ask(String configPath, String questionJson) {
        long t0 = System.currentTimeMillis();
        try {
            AgentConfig cfg = AgentConfig.load(configPath);
            AgentCore.Reply r = AgentCore.ask(cfg, questionJson);
            long ms = System.currentTimeMillis() - t0;
            Log.i(TAG, "ask ok: HTTP=" + r.httpCode + " endpoint=" + r.endpoint
                    + " req=" + r.requestBytes + "B resp=" + r.text.length() + "ch " + ms + "ms");
            return "HTTP=" + r.httpCode + "\n" + r.text;
        } catch (Throwable t) {
            long ms = System.currentTimeMillis() - t0;
            Log.e(TAG, "ask failed after " + ms + "ms", t);
            return "FAILED: " + t;
        }
    }

    /**
     * 跑一轮**带图片**的问答（同步、阻塞；调用方必须在后台线程）。
     *
     * <p>和 {@link #ask} 的区别：先把题目 JSON 里 {@code stem_images} / {@code options[].images}
     * 的图片下载成 data URI，作为 image part 附在 AI 请求上（视觉模型才看得到图）。
     * 下载失败/题里没图/模型不支持视觉时退化为纯文本，返回格式与 {@link #ask} 完全一致
     * （跨 JNI 边界只返回字符串，不抛异常）。
     *
     * <p>{@code withImages} 是**调用方意愿**：C 壳把配置里的 {@code vision} 开关传这里；
     * 传 false 就等价于 {@link #ask}（图片 URL 原样留在题面文本里，旧行为）。
     *
     * @param configPath   agent 自己的配置（cache/cx-config.json）
     * @param questionJson 一代契约的题目 JSON（裸题目对象或 parseHtml 的 ok 信封都认）
     * @param withImages   是否把题里的图片随请求发给模型
     * @return 成功 "HTTP=&lt;code&gt;\n&lt;content&gt;"；失败 "FAILED: &lt;异常&gt;"
     */
    public static String askWithImages(String configPath, String questionJson, boolean withImages) {
        long t0 = System.currentTimeMillis();
        try {
            AgentConfig cfg = AgentConfig.load(configPath);
            ensureImageCookieSource();
            AgentCore.Reply r = AgentCore.ask(cfg, questionJson, withImages);
            long ms = System.currentTimeMillis() - t0;
            Log.i(TAG, "askWithImages ok: withImages=" + withImages + " HTTP=" + r.httpCode
                    + " endpoint=" + r.endpoint + " req=" + r.requestBytes + "B resp="
                    + r.text.length() + "ch " + ms + "ms");
            return "HTTP=" + r.httpCode + "\n" + r.text;
        } catch (Throwable t) {
            long ms = System.currentTimeMillis() - t0;
            Log.e(TAG, "askWithImages failed after " + ms + "ms", t);
            return "FAILED: " + t;
        }
    }

    /**
     * 把超星运行期 WebView 的登录 Cookie 接到 {@link ImageFetcher} 上（只接一次）。
     *
     * <p>为什么必须带 Cookie：超星图片（{@code p.ananas.chaoxing.com} 等）多数要登录态，
     * 裸 {@code HttpURLConnection} 去取常 403/302 到登录页；一代同样是用
     * {@code CookieManager} 拿 Cookie 后再下。本类跑在超星进程里，所以能直接问它要
     * （这也正是这段不放进 {@code ImageFetcher} 的原因：那一层要保持纯 Java、可桌面测）。
     *
     * <p>失败只 WARN 不拦：没有 Cookie 时能下的图照下，下不了的由
     * {@link ImageFetcher} 逐张降级（本题退化为纯文本）。
     */
    private static void ensureImageCookieSource() {
        if (sImageCookieWired) {
            return;
        }
        synchronized (AgentBridge.class) {
            if (sImageCookieWired) {
                return;
            }
            try {
                ImageFetcher.setCookieProvider(url -> {
                    try {
                        return android.webkit.CookieManager.getInstance().getCookie(url);
                    } catch (Throwable t) {
                        // WebView 未初始化时 getInstance 会抛；不带 Cookie 继续
                        return null;
                    }
                });
                sImageCookieWired = true;
            } catch (Throwable t) {
                Log.w(TAG, "图片 Cookie 通道装配失败（图片下载可能 403）: " + t);
            }
        }
    }

    /**
     * 把一页 HTML 解析成第一道题的 JSON（供 C 壳的 {@code #PARSEHTML} 触发协议调用）。
     *
     * <p>实现在 {@link QuestionParser}（源码抄自一代 {@code ModuleMain} 的纯解析方法）；
     * 这里只做异常兜底：任何 Throwable 都变成 {@code "FAILED: <异常>"} 字符串，
     * 跨 JNI 边界不抛异常（与 {@link #ask} 的返回约定一致）。
     *
     * @param html 页面 HTML（可以是 Unicode 转义过的）
     * @return 成功 {@code {"ok":true,"mode":"考试","containerCount":N,"question":{...}}}；
     *         失败 {@code {"ok":false,"reason":"..."}}；异常 {@code "FAILED: ..."}
     */
    public static String parseHtml(String html) {
        long t0 = System.currentTimeMillis();
        try {
            String json = QuestionParser.parseHtml(html);
            Log.i(TAG, "parseHtml ok: html=" + (html == null ? 0 : html.length()) + "ch out="
                    + json.length() + "ch " + (System.currentTimeMillis() - t0) + "ms");
            return json;
        } catch (Throwable t) {
            long ms = System.currentTimeMillis() - t0;
            Log.e(TAG, "parseHtml failed after " + ms + "ms", t);
            return "FAILED: " + t;
        }
    }

    /**
     * 按 (mode, type) 取一份"填好参数"的作答 JS（转调 Kotlin 实现
     * {@link AnswerScripts#build(String, String, String)}）。
     *
     * <p>为什么 Java 侧要包一层：C 壳（{@code agent/zygisk/src/main.cpp}）用
     * {@code GetStaticMethodID} 走现成的 JNI 调用模式，Kotlin 的 {@code object} 即使有
     * {@code @JvmStatic} 也建议从 Java 入口进（签名固定、异常边界统一）。
     *
     * @param mode       页面模式：exam/homework/chapter/quiz/public（也接受中文名）
     * @param type       题型：multi_choice/true_false/fill_blank/short_answer/...；
     *                   兜底点第一个选项用 fallback
     * @param paramsJson 参数 JSON 对象（键=资产变量名，值=字符串原样/数字 toString）
     * @return 成功：JS 文本（占位符已全部替换）；没有匹配资产：{@code "NO_ASSET:<mode>/<type>"}；
     *         参数/内部异常：{@code "FAILED: <异常>"}
     */
    public static String buildAnswerJs(String mode, String type, String paramsJson) {
        long t0 = System.currentTimeMillis();
        try {
            String js = AnswerScripts.build(mode, type, paramsJson);
            Log.i(TAG, "buildAnswerJs: mode=" + mode + " type=" + type + " out=" + js.length()
                    + "ch " + (System.currentTimeMillis() - t0) + "ms");
            return js;
        } catch (Throwable t) {
            long ms = System.currentTimeMillis() - t0;
            Log.e(TAG, "buildAnswerJs failed after " + ms + "ms", t);
            return "FAILED: " + t;
        }
    }

    /**
     * #AI2 全链路的中间一步：把 (读题信封, AI 原文) 归一成作答参数计划
     * {@code {"mode":...,"type":...,"params":{...}}}（转调 Kotlin
     * {@link AnswerScripts#plan(String, String, String, String)}）。
     *
     * <p>mode/type 提示传空串：Kotlin 侧优先从 questionJson 信封（mode）与 AI content
     * （type，其次 question.question_type）里取 —— C 壳的 #AI2 不需要自己解析这两个字段。
     * 输出就是 C 壳落盘到 {@code cache/cx-answer.json}、再交给 {@link #buildAnswerJs}
     * 的那份计划。
     *
     * @param questionJson 一代 {@link QuestionParser#parseHtml} 的 ok 信封（含 mode/question）
     * @param aiText       {@link #ask} 的返回值（"HTTP=&lt;code&gt;\n&lt;content&gt;" 或 "FAILED: ..."）
     * @return 成功 plan JSON；失败 {@code {"error":"..."}}（Kotlin 已兜住），
     *         异常 {@code "FAILED: ..."}（本方法再兜一层 Throwable，跨 JNI 不抛）
     */
    public static String planAnswer(String questionJson, String aiText) {
        long t0 = System.currentTimeMillis();
        try {
            String json = AnswerScripts.plan("", "", questionJson, aiText);
            Log.i(TAG, "planAnswer ok: q=" + (questionJson == null ? 0 : questionJson.length())
                    + "ch ai=" + (aiText == null ? 0 : aiText.length()) + "ch out=" + json.length()
                    + "ch " + (System.currentTimeMillis() - t0) + "ms");
            return json;
        } catch (Throwable t) {
            long ms = System.currentTimeMillis() - t0;
            Log.e(TAG, "planAnswer failed after " + ms + "ms", t);
            return "FAILED: " + t;
        }
    }

    // ── 作答后流程（第一切片：翻题 / 保存 / 章节测验子题切换）────────────────
    //
    // 转调 Kotlin 实现 AnswerFlow：按 mode 从构建期生成的 flow 资产（assets/flow/*.js，
    // 由 agent/tools/gen_flow_assets.py 生成成 AnswerFlowAssets 常量）里选 JS。
    // 没有对应资产时返回 "NO_FLOW:<mode>"（一代没有独立 save/子题切换 JS 时这是**明确
    // 语义**，C 壳看到前缀就别派发，别当异常）。
    //
    // C 壳将来接的 JNI 签名（GetStaticMethodID；方法名与签名一旦发布就别改）：
    //   cxagent.core.AgentBridge.nextJs      (Ljava/lang/String;)Ljava/lang/String;
    //   cxagent.core.AgentBridge.saveJs      (Ljava/lang/String;)Ljava/lang/String;
    //   cxagent.core.AgentBridge.switchSubJs (Ljava/lang/String;Ljava/lang/String;)Ljava/lang/String;

    /**
     * 作答后"翻到下一题"的 JS（转调 {@link AnswerFlow#next(String)}）。
     *
     * @param mode 页面模式：exam/homework/chapter/quiz/public（也接受中文名）
     * @return 可直接 evaluateJavascript 的 JS；没有对应资产 {@code "NO_FLOW:<mode>"}；
     *         内部异常 {@code "FAILED: <异常>"}（跨 JNI 不抛）
     */
    public static String nextJs(String mode) {
        long t0 = System.currentTimeMillis();
        try {
            String js = AnswerFlow.next(mode);
            Log.i(TAG, "nextJs: mode=" + mode + " prefix=" + jsPrefix(js) + " out=" + js.length()
                    + "ch " + (System.currentTimeMillis() - t0) + "ms");
            return js;
        } catch (Throwable t) {
            long ms = System.currentTimeMillis() - t0;
            Log.e(TAG, "nextJs failed after " + ms + "ms", t);
            return "FAILED: " + t;
        }
    }

    /**
     * 作答后"保存当前答案"的 JS（转调 {@link AnswerFlow#save(String)}）。
     *
     * <p>一代没有独立的保存 JS（保存内嵌在作答 JS 里）⇒ 目前所有模式都返回
     * {@code "NO_FLOW:<mode>"}；这是明确语义，不是异常。
     *
     * @param mode 页面模式（同上）
     * @return 保存 JS；没有对应资产 {@code "NO_FLOW:<mode>"}；异常 {@code "FAILED: ..."}
     */
    public static String saveJs(String mode) {
        long t0 = System.currentTimeMillis();
        try {
            String js = AnswerFlow.save(mode);
            Log.i(TAG, "saveJs: mode=" + mode + " prefix=" + jsPrefix(js) + " out=" + js.length()
                    + "ch " + (System.currentTimeMillis() - t0) + "ms");
            return js;
        } catch (Throwable t) {
            long ms = System.currentTimeMillis() - t0;
            Log.e(TAG, "saveJs failed after " + ms + "ms", t);
            return "FAILED: " + t;
        }
    }

    /**
     * 章节测验子题切换到第 {@code index} 个子题的 JS（转调
     * {@link AnswerFlow#switchSubQuestion(String, String)}）。
     *
     * <p>一代没有独立的子题切换 JS（swiper 切换内嵌在作答 JS 里）⇒ 目前所有模式都返回
     * {@code "NO_FLOW:<mode>"}；若将来抽到 switch_sub 资产，index 会按参数契约填入。
     *
     * @param mode  页面模式（同上）
     * @param index 子题序号（从 0 起；null/空 = 用默认值 0）
     * @return 子题切换 JS；没有对应资产 {@code "NO_FLOW:<mode>"}；异常 {@code "FAILED: ..."}
     */
    public static String switchSubJs(String mode, String index) {
        long t0 = System.currentTimeMillis();
        try {
            String js = AnswerFlow.switchSubQuestion(mode, index);
            Log.i(TAG, "switchSubJs: mode=" + mode + " index=" + index + " prefix=" + jsPrefix(js)
                    + " out=" + js.length() + "ch " + (System.currentTimeMillis() - t0) + "ms");
            return js;
        } catch (Throwable t) {
            long ms = System.currentTimeMillis() - t0;
            Log.e(TAG, "switchSubJs failed after " + ms + "ms", t);
            return "FAILED: " + t;
        }
    }

    // ── 应用内悬浮窗（HUD；第一切片，实现在 CxHud）────────────────────────
    //
    // C 壳在**主线程**（main.cpp 的 nativeRunImpl）从 WindowManagerGlobal.mViews 里
    // 挑出"含 WebView 的根 ViewGroup"，再用下面三个入口挂/改/摘 HUD。
    // JNI 签名（C 侧 GetStaticMethodID；发布后别改）：
    //   cxagent.core.AgentBridge.hudShow   (Landroid/view/ViewGroup;Ljava/lang/String;)Z
    //   cxagent.core.AgentBridge.hudHide   ()Z
    //   cxagent.core.AgentBridge.hudToggle (Landroid/view/ViewGroup;Ljava/lang/String;)Z
    //
    // 为什么要这一层（与 ask/parseHtml 同一个理由）：跨 JNI 边界**只返回 boolean、
    // 不抛异常**；HUD 挂不上绝不能影响读题/作答（注入进程里任何 Throwable 都是闪退风险）。
    // 不需要 SYSTEM_ALERT_WINDOW：View 是加进宿主已有的 DecorView，不是系统级悬浮窗。

    /**
     * 显示/更新 HUD（幂等；换窗口时自动挂到新 DecorView）。
     *
     * @param root 当前窗口根 ViewGroup（含 WebView 的那个；null = 失败）
     * @param text 状态文字（null/空 → 默认文案）
     * @return true = 已显示/已更新
     */
    public static boolean hudShow(android.view.ViewGroup root, String text) {
        try {
            boolean ok = CxHud.attach(root, text);
            if (ok) {
                Log.i(TAG, "hudShow ok: text=" + (text == null ? 0 : text.length()) + "ch");
            } else {
                Log.w(TAG, "hudShow 失败（CxHud.attach 返回 false）");
            }
            return ok;
        } catch (Throwable t) {
            Log.w(TAG, "hudShow 异常（只 WARN，不影响作答）", t);
            return false;
        }
    }

    /**
     * 移除 HUD（幂等）。
     *
     * @return true = 本来挂着、已移除；false = 本来就没挂/移除失败
     */
    public static boolean hudHide() {
        try {
            boolean ok = CxHud.detach();
            Log.i(TAG, "hudHide: " + (ok ? "已移除" : "本来没挂"));
            return ok;
        } catch (Throwable t) {
            Log.w(TAG, "hudHide 异常", t);
            return false;
        }
    }

    /**
     * 切换 HUD 显隐（音量键组合键用）。
     *
     * @param root 未挂载时需要挂到的根 ViewGroup
     * @param text 未挂载/重新显示时用的文案
     * @return true = 操作后**正在显示**
     */
    public static boolean hudToggle(android.view.ViewGroup root, String text) {
        try {
            boolean visible = CxHud.toggle(root, text);
            Log.i(TAG, "hudToggle: 现在显示=" + visible);
            return visible;
        } catch (Throwable t) {
            Log.w(TAG, "hudToggle 异常", t);
            return false;
        }
    }

    /** 日志用：返回值前 12 字符（NO_FLOW:/FAILED: 一眼能看出来，又不刷屏）。 */
    private static String jsPrefix(String js) {
        if (js == null) {
            return "null";
        }
        return js.length() <= 12 ? js : js.substring(0, 12);
    }
}