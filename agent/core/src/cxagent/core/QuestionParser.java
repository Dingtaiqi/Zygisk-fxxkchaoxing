package cxagent.core;

import android.util.Log;

import org.json.JSONArray;
import org.json.JSONObject;
import org.jsoup.Jsoup;
import org.jsoup.nodes.Document;
import org.jsoup.nodes.Element;
import org.jsoup.nodes.Node;
import org.jsoup.nodes.TextNode;
import org.jsoup.select.Elements;

import java.util.ArrayList;
import java.util.HashMap;
import java.util.List;
import java.util.Map;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

/**
 * HTML → 题目 JSON 解析器：把一代 LSPosed 模块（{@code app/}）里**纯解析**的那部分源码抄过来。
 *
 * <p>两个模块互相独立（见 {@code agent/core/README.md}）：这里只用 java/android 平台类 +
 * 本 dex 里的类，**不加载** {@code app/} 的任何东西，不碰 libxposed / okhttp / OCR / 网络。
 *
 * <p><b>来源</b>：{@code app/src/main/java/com/yinshibai/chaoxingx/xposed/ModuleMain.java}，
 * 方法体逐行保留（只做 package/static/log 三处最小适配）。行号（一代那份文件的）：
 *
 * <pre>
 *   7376-7395  cleanStemText
 *   7398-7469  parseQuizQuestion
 *   7476-7493  extractStemImages
 *   7496-7525  determineQuizType
 *   7528-7597  parseChapterTestQuestion
 *   7599-7628  chapterTestType
 *   7631-8123  parseExamQuestion
 *   8126-8255  parseReadingComprehensionNewFormat
 *   8258-8319  extractExamOptions
 *   8454-8486  extractJsonPath
 *   8492-8515  extractGroupOcr
 *   8655-8751  parseHomeworkQuestion
 *   8754-8847  parsePublicCourseQuestion
 *   13401-13421 decodeUnicodeEscapes
 *   —— parser 依赖的小工具（同样抄自 ModuleMain）——
 *   13171-13177 extractIndexFromTitle
 *   13180-13239 inferTypeFromDOM
 *   13241-13275 extractTypeCnFromTitle
 *   13277-13316 mapType
 *   13318-13356 extractBlankCountWithJsoup
 *   13358-13399 extractOptionsWithJsoup
 *   7124-7199  入口的容器选择逻辑（{@link #parseHtml(String)}）
 * </pre>
 *
 * <p><b>适配（仅这三类）</b>：
 * <ol>
 *   <li>{@code log(Log.X, TAG, msg)} / {@code slog(Log.X, TAG, msg)} →
 *       {@code Log.X("cx-agent-parse", msg)}；</li>
 *   <li>方法改成 {@code static}（一代那版是实例方法，只为了用它的 {@code log()} 和字段）；</li>
 *   <li>没有抄任何吃 {@code Context}/okhttp/OCR/下载的 helper —— 上面这些 parser 的**方法体
 *       里一次都没引用过它们**（{@code downloadListeningAudio} / {@code downloadImageAsBase64} /
 *       {@code getImageHttpClient} / {@code recognizeImages} / {@code ImageItem} 全都不在
 *       解析路径上：听力题只取音频 objectid/filename，图片只取 URL）。所以也**不需要**
 *       空实现替身，解析天然停在"文本 / 选项 / 子题 / 图片 URL"这一层。</li>
 * </ol>
 *
 * <p><b>没抄的运行时状态</b>：{@code pendingQuestion*} / {@code sCachedHtml} / {@code sContext} /
 * {@code SpecialApiStorage} / {@code AiTarget} / {@code prefs} —— 入口 {@link #parseHtml(String)}
 * 只用局部变量，无任何静态可变状态（可重入）。
 */
final class QuestionParser {

    /** 一代的 TAG 是 "ChaoxingHook"，这里是 agent 自己的解析 TAG（logcat 过滤用）。 */
    private static final String TAG = "cx-agent-parse";

    private QuestionParser() {
    }

    // ─────────────────────────────────────────────────────────────────────
    // 入口
    // ─────────────────────────────────────────────────────────────────────

    /**
     * 把一整页 HTML 解析成第一道题的 JSON。
     *
     * <p>容器选择逻辑抄自 {@code ModuleMain.java:7124-7199}：先按选择器数出五种模式的容器
     * （章节测验 / 考试 / 公网课程 / 随堂练习 / 作业），按一代同样的优先级挑出唯一模式，
     * 然后**只对第一个容器**走一代那条回退链（例如章节测验失败回退考试解析器）。
     *
     * @param html 页面 HTML（可以是转义过的，内部会先 {@link #decodeUnicodeEscapes}）
     * @return 成功 {@code {"ok":true,"mode":"考试","containerCount":N,"question":{...}}}；
     *         失败 {@code {"ok":false,"reason":"..."}}（两种情况都是合法 JSON）
     */
    static String parseHtml(String html) {
        try {
            if (html == null || html.isEmpty()) {
                return fail("html 为空");
            }
            // 一代 parseHtmlAndSaveQuestions 第一件事就是先解一遍 Unicode 转义（ModuleMain.java:7120）
            html = decodeUnicodeEscapes(html);
            Document doc = Jsoup.parse(html);

            // ===== 通过题目容器数量判断模式（比UI类名/文字更可靠）ModuleMain.java:7124-7159 =====
            Elements examContainers = doc.select("div.singleQuesId.ans-cc-exam");
            Elements chapterTestContainers = doc.select("div.Py-mian1.singleQuesId");
            Elements quizContainers = doc.select("div.answer-item");
            Elements homeworkContainers = doc.select("div.wid750.singleQuesId, div.pad30");
            Elements publicCourseContainers = doc.select("form#submitTest");
            if (!publicCourseContainers.isEmpty()) {
                Element form = publicCourseContainers.first();
                if (form.selectFirst("div.stem") == null || form.selectFirst("ul.answerList") == null) {
                    publicCourseContainers.clear();
                }
            }

            int chapterTestCount = chapterTestContainers.size();
            int examCount = examContainers.size();
            int quizCount = quizContainers.size();
            int homeworkCount = homeworkContainers.size();
            int publicCourseCount = publicCourseContainers.size();

            String modeName;
            Elements containers;
            if (chapterTestCount > 0) {
                modeName = "章节测验";
                containers = chapterTestContainers;
            } else if (examCount > 0) {
                modeName = "考试";
                containers = examContainers;
            } else if (publicCourseCount > 0) {
                modeName = "公网课程";
                containers = publicCourseContainers;
            } else if (quizCount > 0 && quizCount >= homeworkCount) {
                modeName = "随堂练习";
                containers = quizContainers;
            } else {
                modeName = "作业";
                containers = homeworkContainers;
            }
            Log.i(TAG, "检测到" + modeName + "模式（章节测验:" + chapterTestCount + " 考试:" + examCount
                    + " 随堂练习:" + quizCount + " 作业:" + homeworkCount + "）");
            Log.i(TAG, "找到题目容器数量: " + containers.size());

            if (containers.isEmpty()) {
                return fail("未找到题目容器（章节测验:" + chapterTestCount + " 考试:" + examCount
                        + " 随堂练习:" + quizCount + " 作业:" + homeworkCount
                        + " 公网课程:" + publicCourseCount + "）");
            }

            // ===== 遍历容器逐个尝试；回退链与 ModuleMain.java:7168-7199 一致 =====
            // ⚠️ 作业页常有 2 个容器（页头/下一题区域也会命中 div.pad30）：只解析第一个会在
            //    「第一个不是题」时整体失败（2026-10-28 真机 作业 containerCount=2 踩到），必须继续试。
            Map<String, Object> question = null;
            boolean isExamMode = "考试".equals(modeName);
            for (Element container : containers) {
                question = null;
                if ("章节测验".equals(modeName)) {
                    question = parseChapterTestQuestion(container);
                    if (question == null)
                        question = parseExamQuestion(container);
                    if (question != null)
                        isExamMode = false;
                } else if ("考试".equals(modeName)) {
                    // 考试模式解析
                    question = parseExamQuestion(container);
                } else if ("随堂练习".equals(modeName)) {
                    // 随堂练习模式解析
                    question = parseQuizQuestion(container);
                    if (question == null)
                        question = parseExamQuestion(container);
                    if (question != null)
                        isExamMode = true;
                } else if ("公网课程".equals(modeName)) {
                    question = parsePublicCourseQuestion(container);
                } else {
                    // 作业模式：div.pad30 可能误匹配考试容器，失败时回退尝试考试/随堂解析器
                    question = parseHomeworkQuestion(container);
                    if (question == null)
                        question = parseExamQuestion(container);
                    if (question != null)
                        isExamMode = true;
                    if (question == null)
                        question = parseQuizQuestion(container);
                }
                if (question != null)
                    break;
            }

            if (question == null) {
                return fail("题目解析失败（mode=" + modeName
                        + " containerCount=" + containers.size() + "）");
            }

            // 与一代同样的"算不算解析到了"判据（ModuleMain.java:7201-7204）：
            // 题干非空 或 有题干图片
            Object stemObj = question.get("stem");
            Object imgsObj = question.get("stem_images");
            boolean hasStem = stemObj instanceof String && !((String) stemObj).isEmpty();
            boolean hasImgs = imgsObj instanceof List && !((List<?>) imgsObj).isEmpty();
            if (!hasStem && !hasImgs) {
                return fail("题干为空（mode=" + modeName + "）");
            }
            // 一代在循环里给每道题补这个标记（ModuleMain.java:7205），作答 JS 按它分叉
            question.put("is_exam_mode", isExamMode);

            JSONObject out = new JSONObject();
            out.put("ok", true);
            out.put("mode", modeName);
            out.put("containerCount", containers.size());
            // Map 里可能含 List<Map>，org.json 的 JSONObject(Map) + toString 能处理
            out.put("question", new JSONObject(question));
            return out.toString();
        } catch (Throwable t) {
            Log.w(TAG, "parseHtml 失败: " + t);
            return fail("解析异常: " + t);
        }
    }

    /** 失败信封（保证是合法 JSON，reason 里的引号/换行交给 org.json 转义）。 */
    private static String fail(String reason) {
        try {
            JSONObject o = new JSONObject();
            o.put("ok", false);
            o.put("reason", reason);
            return o.toString();
        } catch (Throwable t) {
            return "{\"ok\":false,\"reason\":\"unknown\"}";
        }
    }

    // ─────────────────────────────────────────────────────────────────────
    // 题干清洗 / 图片 / 题型判定
    // ─────────────────────────────────────────────────────────────────────

    // 题干清洗（对齐 ocsjs: 去题号、去分数、去题型标签、压缩空白） —— ModuleMain.java:7375-7395
    private static String cleanStemText(String stem) {
        if (stem == null || stem.isEmpty()) return "";
        String s = stem
            // 字面量转义序列 \n \t \r → 空格（JSON 解码不完整等边角情况）
            .replace("\\n", " ").replace("\\t", " ").replace("\\r", " ")
            // 所有空白字符归一化（含   = &nbsp; 等 Java \s 不匹配的 Unicode 空白）
            .replaceAll("[\\s\\u00A0\\u2000-\\u200F\\u202F\\u205F\\u3000]+", " ")
            // 题号: "1." "1、" "1。" "1)" "1）" "1:" "1,"
            .replaceAll("^\\d+[.、。）)）:,\\s]+", "")
            // 分数: "（5.0分）" "(5.0分)" "（5分）" "（5.0 分）" 等
            .replaceAll("[（(]\\d+\\.?\\d*\\s*分[）)]", "")
            // 题型标签: "【单选题】" "[多选题]" "(判断题)" "（简答题）" 等
            .replaceAll("[【\\[（(][^】\\]）)]*题[】\\]）)]", "")
            // 单独的题型文字: "单选题 " "多选题：" "判断题、" 等前缀
            .replaceAll("^(单选题|多选题|判断题|填空题|简答题|名词解释|论述题|计算题|翻译题|完形填空|阅读理解)[：:、，,\\s]*", "")
            // 二次归一化
            .replaceAll("[\\s\\u00A0\\u2000-\\u200F\\u202F\\u205F\\u3000]+", " ")
            .trim();
        return s;
    }

    /**
     * 从 Jsoup Element 中提取题干图片的 src 属性。 —— ModuleMain.java:7471-7493
     * 同时匹配带 ans-ued-img 类的图片和裸露的 &lt;img&gt; 标签（简答题常为纯图片题干）。
     * 排除 UI 按钮图标（attach-btn, pic-btn, voice-btn, noimg 等）。
     */
    private static List<String> extractStemImages(Element root) {
        List<String> urls = new ArrayList<>();
        if (root == null)
            return urls;
        // 匹配所有 img，但排除 UI 图标按钮
        Elements imgs = root.select("img");
        for (Element img : imgs) {
            String cls = img.attr("class");
            // 跳过上传附件/拍照/录音等 UI 按钮图标
            if (cls != null && (cls.contains("attach-btn") || cls.contains("pic-btn")
                    || cls.contains("voice-btn") || cls.contains("noimg")))
                continue;
            String src = img.attr("src");
            if (src != null && !src.isEmpty() && !urls.contains(src))
                urls.add(src);
        }
        return urls;
    }

    // 判断随堂练习题型 —— ModuleMain.java:7495-7525
    private static String determineQuizType(String typeText) {
        if (typeText.contains("单选")) {
            return "single_choice";
        } else if (typeText.contains("多选")) {
            return "multi_choice";
        } else if (typeText.contains("判断")) {
            return "true_false";
        } else if (typeText.contains("填空") && !typeText.contains("完形") && !typeText.contains("完型")) {
            return "fill_blank";
        } else if (typeText.contains("简答") || typeText.contains("论述")
                || typeText.contains("名词解释") || typeText.contains("计算")
                || typeText.contains("翻译") || typeText.contains("写作")) {
            return "short_answer";
        } else if (typeText.contains("完形") || typeText.contains("完型") || typeText.contains("选词")) {
            return "cloze";
        } else if (typeText.contains("阅读")) {
            return "reading_comprehension";
        } else if (typeText.contains("连线")) {
            return "matching";
        } else if (typeText.contains("排序")) {
            return "sorting";
        } else if (typeText.contains("分录")) {
            return "accounting_entry";
        } else if (typeText.contains("听力")) {
            return "listening";
        } else if (typeText.contains("共用选项")) {
            return "shared_options";
        }
        return "unknown";
    }

    // 章节测验题型 —— ModuleMain.java:7599-7628
    private static String chapterTestType(String typeText) {
        if (typeText.contains("单选"))
            return "single_choice";
        if (typeText.contains("多选"))
            return "multi_choice";
        if (typeText.contains("判断"))
            return "true_false";
        if (typeText.contains("填空") && !typeText.contains("完型") && !typeText.contains("完形"))
            return "fill_blank";
        if (typeText.contains("简答") || typeText.contains("论述")
                || typeText.contains("鉴别") || typeText.contains("辨析")
                || typeText.contains("名词解释") || typeText.contains("计算")
                || typeText.contains("翻译"))
            return "short_answer";
        if (typeText.contains("连线"))
            return "matching";
        if (typeText.contains("排序"))
            return "sorting";
        if (typeText.contains("分录"))
            return "accounting_entry";
        if (typeText.contains("完形") || typeText.contains("完型"))
            return "cloze";
        if (typeText.contains("阅读"))
            return "reading_comprehension";
        if (typeText.contains("听力"))
            return "listening";
        if (typeText.contains("共用选项"))
            return "shared_options";
        return "unknown";
    }

    // ─────────────────────────────────────────────────────────────────────
    // 三种页面各自的 parser
    // ─────────────────────────────────────────────────────────────────────

    // 解析随堂练习题目 —— ModuleMain.java:7397-7469
    private static Map<String, Object> parseQuizQuestion(Element container) {
        // 随堂练习模式
        // 题型判断通过 .gray 内的文本
        // [单选题], [多选题], [判断题], [填空题], [简答题]
        Map<String, Object> question = new HashMap<>();

        // 获取题干
        Element titleElement = container.selectFirst("div.answer-title");
        if (titleElement == null) {
            return null;
        }

        // 获取题型文本
        Element typeElement = titleElement.selectFirst("span.gray");
        String typeText = typeElement != null ? typeElement.text() : "";
        String type = determineQuizType(typeText);

        // 获取题目内容
        Element contentElement = titleElement.selectFirst("span.html-content-box");
        String stem = contentElement != null ? contentElement.text().trim() : "";

        if (stem.isEmpty()) {
            Element pElement = titleElement.selectFirst("p");
            stem = pElement != null ? pElement.text().trim() : "";
        }

        // 提取题干图片
        List<String> stemImages = extractStemImages(titleElement);
        if (!stemImages.isEmpty()) {
            question.put("stem_images", stemImages);
            // 纯图片题给占位文本
            if (stem.isEmpty())
                stem = "[图片题，内容见图片识别]";
        }

        stem = cleanStemText(stem);
        question.put("stem", stem);
        question.put("type", type);

        // 解析选项
        List<Map<String, Object>> options = new ArrayList<>();

        if ("single_choice".equals(type) || "multi_choice".equals(type) || "true_false".equals(type)) {
            // 选择题和判断题
            Elements optionItems = container.select("label.option-item");
            for (Element optionItem : optionItems) {
                Map<String, Object> option = new HashMap<>();
                Element nameElement = optionItem.selectFirst("span.option-name");
                Element contentSpan = optionItem.selectFirst("span.html-content-box");
                String name = nameElement != null ? nameElement.text().trim() : "";
                String content = contentSpan != null ? contentSpan.text().trim() : "";
                // 如果html-content-box为空，尝试直接获取文本
                if (content.isEmpty()) {
                    content = optionItem.text().trim();
                }
                option.put("name", name.replaceAll("[\\s\\u00A0\\u2000-\\u200F\\u202F\\u205F\\u3000]+", " ").trim());
                option.put("content", content.replaceAll("[\\s\\u00A0\\u2000-\\u200F\\u202F\\u205F\\u3000]+", " ").trim());
                options.add(option);
            }
        } else if ("fill_blank".equals(type)) {
            // 填空题 - 不需要解析选项
            question.put("blanks", container.select("textarea").size());
        } else if ("short_answer".equals(type)) {
            // 简答题 - 不需要解析选项
        }

        question.put("options", options);
        // 提取纯题型名（去掉方括号）
        String typeCn = typeText.replaceAll("[\\[\\]]", "").trim();
        question.put("type_cn", typeCn);
        return question;
    }

    // 解析章节测验题目 (div.Py-mian1.singleQuesId) —— ModuleMain.java:7527-7597
    private static Map<String, Object> parseChapterTestQuestion(Element container) {
        // 1. 获取题型
        Element quesTypeSpan = container.selectFirst("span.quesType");
        String typeText = quesTypeSpan != null ? quesTypeSpan.text().trim() : "";
        String type = chapterTestType(typeText);
        if ("unknown".equals(type))
            return null;

        // 2. 获取题干（先提取文本，再提取图片；纯图片题干也合法）
        Element stemWrap = container.selectFirst("div.workTextWrap");
        String stem = stemWrap != null ? stemWrap.text().trim() : "";
        List<String> stemImages = extractStemImages(stemWrap != null ? stemWrap : container);
        if (stem.isEmpty() && stemImages.isEmpty())
            return null;
        // 纯图片题给占位文本
        if (stem.isEmpty() && !stemImages.isEmpty())
            stem = "[图片题，内容见图片识别]";

        // 3. 获取题号 (在 div.Py-m1-title 文本节点中)
        Element titleDiv = container.selectFirst("div.Py-m1-title");
        String indexStr = "";
        if (titleDiv != null) {
            String fullText = titleDiv.ownText().trim();
            indexStr = fullText.replaceAll("[^0-9.]", "");
        }

        Map<String, Object> question = new HashMap<>();
        stem = cleanStemText(stem);
        question.put("stem", stem);
        question.put("type", type);
        question.put("question_type", type);
        question.put("index", indexStr);
        question.put("page_mode", "chapter_test");

        // 4. 获取题号id (data属性)
        String qid = container.attr("data");
        question.put("question_id", qid);

        // 5. 解析选项/答案区
        List<Map<String, Object>> options = new ArrayList<>();
        if ("single_choice".equals(type) || "multi_choice".equals(type)
                || "true_false".equals(type)) {
            // 选择题/判断题：ul.answerList > li.clearfix
            Elements optionItems = container.select("ul.answerList li.clearfix, ul.answerList li");
            for (Element li : optionItems) {
                Map<String, Object> opt = new HashMap<>();
                Element em = li.selectFirst("em.choose-opt");
                Element desc = li.selectFirst("div.choose-desc");
                String key = em != null ? em.text().trim() : "";
                String text = desc != null ? desc.text().trim() : li.text().trim();
                opt.put("key", key);
                opt.put("text", text);
                opt.put("name", key);
                opt.put("content", text);
                options.add(opt);
            }
        } else if ("fill_blank".equals(type)) {
            // 填空题：ul.blankList2 > div.Briefanswer
            Elements blanks = container.select("ul.blankList2 div.Briefanswer");
            question.put("blank_count", blanks.size());
        }
        question.put("options", options);

        // 6. 题干图片（已在第2步提取）
        if (!stemImages.isEmpty())
            question.put("stem_images", stemImages);

        question.put("type_cn", typeText);
        return question;
    }

    // 解析考试题目 —— ModuleMain.java:7630-8123
    private static Map<String, Object> parseExamQuestion(Element container) {
        // 考试模式：首先尝试通过type值判断题型，更可靠
        // type值: 0=单选, 1=多选, 2=填空, 3=判断, 4=简答
        String typeValue = null;
        String typeName = null;
        String questionId = null;

        // 优先通过 questionId 定位题目，然后获取对应的 type885997759 字段
        Element questionIdInput = container.selectFirst("input[name='questionId']");
        if (questionIdInput != null) {
            questionId = questionIdInput.val();
            if (questionId != null && !questionId.isEmpty()) {
                // 查找对应的 type 字段
                Element typeInput = container.selectFirst("input[name='type" + questionId + "']");
                if (typeInput != null) {
                    typeValue = typeInput.val();
                    // 获取题型名称
                    Element typeNameInput = container.selectFirst("input[name='typeName" + questionId + "']");
                    if (typeNameInput != null) {
                        typeName = typeNameInput.val();
                    }
                }
            }
        }

        // 如果通过questionId无法获取，尝试通过name属性匹配（跳过 name="type"）
        if (typeValue == null) {
            Elements typeInputs = container.select("input[name^='type']");
            for (Element input : typeInputs) {
                String name = input.attr("name");
                // 跳过 name="type"（试卷级别的type），匹配 name="type数字" 格式
                if (name.length() > 4 && name.startsWith("type") && Character.isDigit(name.charAt(4))) {
                    typeValue = input.val();
                    Element typeNameInput = container.selectFirst("input[name='typeName" + name.substring(4) + "']");
                    if (typeNameInput != null) {
                        typeName = typeNameInput.val();
                    }
                    break;
                }
            }
        }

        // 根据type值确定题目类型
        String type = null;
        String typeCn = null; // 用于extractExamOptions
        if (typeValue != null) {
            switch (typeValue) {
                case "0":
                    type = "single_choice";
                    typeCn = "单选题";
                    break;
                case "1":
                    type = "multi_choice";
                    typeCn = "多选题";
                    break;
                case "2":
                    type = "fill_blank";
                    typeCn = "填空题";
                    break;
                case "3":
                    type = "true_false";
                    typeCn = "判断题";
                    break;
                case "4":
                    type = "short_answer";
                    typeCn = (typeName != null) ? typeName : "简答题";
                    break;
                case "5":
                    type = "short_answer";
                    typeCn = (typeName != null) ? typeName : "名词解释";
                    break;
                case "6":
                    type = "short_answer";
                    typeCn = (typeName != null) ? typeName : "论述题";
                    break;
                case "7":
                    type = "short_answer";
                    typeCn = (typeName != null) ? typeName : "计算题";
                    break;
                case "8": // 辨析题等
                    type = "short_answer";
                    typeCn = (typeName != null) ? typeName : "简答题";
                    break;
                case "9":
                    type = "accounting_entry";
                    typeCn = (typeName != null) ? typeName : "分录题";
                    break;
                case "10": // 旧：计算题 → 简答
                    type = "short_answer";
                    typeCn = (typeName != null) ? typeName : "计算题";
                    break;
                case "11":
                    type = "matching";
                    typeCn = (typeName != null) ? typeName : "连线题";
                    break;
                case "13":
                    type = "sorting";
                    typeCn = (typeName != null) ? typeName : "排序题";
                    break;
                case "14":
                    type = "cloze";
                    typeCn = (typeName != null) ? typeName : "完型填空";
                    break;
                case "15":
                    type = "reading_comprehension";
                    typeCn = (typeName != null) ? typeName : "阅读理解";
                    break;
                case "18": // 口语题：放弃
                    type = "speaking";
                    typeCn = "口语题";
                    break;
                case "19":
                    type = "listening";
                    typeCn = (typeName != null) ? typeName : "听力题";
                    break;
                case "20":
                    type = "shared_options";
                    typeCn = (typeName != null) ? typeName : "共用选项题";
                    break;
                case "24": // 旧：完形填空
                    type = "cloze";
                    typeCn = "完形填空";
                    break;
                case "26": // 写作题（纯textarea，无UEditor）
                    type = "short_answer";
                    typeCn = (typeName != null) ? typeName : "写作题";
                    break;
            }
        }

        // 如果typeCn仍为null，但typeName不为null，则使用typeName
        if (typeCn == null && typeName != null) {
            typeCn = typeName;
            type = mapType(typeCn);
        }

        // 从 div.tit h3 提取题型名（比 type 数值更准确，如"翻译题"type=4但标题写翻译题）
        Element h3 = container.selectFirst("div.tit h3");
        if (h3 != null) {
            String h3Text = h3.text().trim();
            // "名词解释（共1题，5.0分）" → "名词解释"
            String titTypeCn = h3Text.replaceAll("[（(].*", "").trim();
            if (!titTypeCn.isEmpty() && !titTypeCn.equals(typeCn) && !titTypeCn.equals("未知")) {
                String mappedType = mapType(titTypeCn);
                if (!"unknown".equals(mappedType)) {
                    typeCn = titTypeCn;
                    type = mappedType;
                }
            }
        }

        // 如果仍无法确定，从DOM结构推断（比标题更可靠）
        if (type == null || "unknown".equals(type)) {
            type = inferTypeFromDOM(container);
            typeCn = type;
        }

        if (type == null || "unknown".equals(type))
            return null;

        // 提取题号和题干
        // 兼容：1) div.tit p{题干} 可能有多段 2) div.tit 题目文本直接作为文本节点
        String stem = "";
        // 提取 stem 中的图片 URL
        List<String> stemImages = new ArrayList<>();
        Element titElement = container.selectFirst("div.tit");
        if (titElement != null)
            stemImages = extractStemImages(titElement);
        Elements pElems = container.select("div.tit p");
        if (!pElems.isEmpty()) {
            StringBuilder sb = new StringBuilder();
            for (Element p : pElems) {
                String text = p.text().trim();
                if (!text.isEmpty()) {
                    if (sb.length() > 0)
                        sb.append("\n");
                    sb.append(text);
                }
            }
            stem = sb.toString();
        }
        // 题干也可能在 div.tit 的直接文本节点中，始终收集，拼在p标签内容前面
        if (titElement != null) {
            StringBuilder sb2 = new StringBuilder();
            for (Node node : titElement.childNodes()) {
                if (node instanceof TextNode) {
                    String text = ((TextNode) node).text().trim();
                    if (!text.isEmpty())
                        sb2.append(text);
                }
            }
            String textNodeStem = sb2.toString();
            if (!textNodeStem.isEmpty()) {
                stem = stem.isEmpty() ? textNodeStem : textNodeStem + "\n" + stem;
            }
        }
        stem = stem.replaceAll("[\\s\\u00A0\\u2000-\\u200F\\u202F\\u205F\\u3000]+", " ").replaceAll("^\\d+\\.", "").trim();

        // 提取题号
        int index = 1;
        Element progress = container.selectFirst("div.answerProgress span");
        if (progress != null) {
            String progressText = progress.text().trim();
            String[] parts = progressText.split("/");
            if (parts.length > 0) {
                try {
                    index = Integer.parseInt(parts[0]);
                } catch (Exception e) {
                }
            }
        }

        Map<String, Object> question = new HashMap<>();
        question.put("index", index);
        stem = cleanStemText(stem);
        question.put("stem", stem);
        // 纯图片题：stem 为空但 stem_images 非空，给占位文本
        if (stem.isEmpty() && !stemImages.isEmpty()) {
            stem = "[图片题，内容见图片识别]";
            stem = cleanStemText(stem);
            question.put("stem", stem);
        }
        if (!stemImages.isEmpty())
            question.put("stem_images", stemImages);

        if ("fill_blank".equals(type)) {
            // 填空题：查找 textarea 或 input
            int blankCount = 0;
            Elements textareas = container.select("textarea[name^=answer], textarea[name^=my-content]");
            Elements inputs = container.select("input[name^=answer]");
            blankCount = Math.max(textareas.size(), inputs.size());
            if (blankCount == 0) {
                // 备用：查找富文本编辑器
                Elements editors = container.select("div.editorItem");
                blankCount = editors.size();
            }
            question.put("question_type", "fill_blank");
            question.put("blank_count", blankCount > 0 ? blankCount : 1);
        } else if ("short_answer".equals(type) || "speaking".equals(type)) {
            // 简答题 / 口语题（口语题放弃，按简答处理）
            question.put("question_type", type);
        } else if ("accounting_entry".equals(type)) {
            // 分录题：多个填空（completionList + editorItem）
            question.put("question_type", "accounting_entry");
            int blankCount = 0;
            Elements completionLists = container.select("div.completionList");
            blankCount = completionLists.size();
            if (blankCount == 0) {
                Elements textareas = container.select("textarea[name^=answer" + (questionId != null ? questionId : "") + "]");
                blankCount = textareas.size();
            }
            question.put("blank_count", blankCount > 0 ? blankCount : 1);
        } else if ("matching".equals(type)) {
            // 连线题：匹配选择
            question.put("question_type", "matching");
            // 解析第1组和第2组的选项
            List<Map<String, String>> leftItems = new ArrayList<>();
            List<Map<String, String>> rightItems = new ArrayList<>();
            Elements matchLists = container.select("div.matchList");
            if (matchLists.size() >= 2) {
                // 第1组
                Elements leftLis = matchLists.get(0).select("li.clearfix");
                for (Element li : leftLis) {
                    Map<String, String> item = new HashMap<>();
                    Element span = li.selectFirst("span.zm_barhr");
                    item.put("index", span != null ? span.attr("data") : "");
                    item.put("text", li.selectFirst("div p") != null ? li.selectFirst("div p").text().trim() : li.text().trim());
                    leftItems.add(item);
                }
                // 第2组
                Elements rightLis = matchLists.get(1).select("li.clearfix");
                for (Element li : rightLis) {
                    Map<String, String> item = new HashMap<>();
                    Element span = li.selectFirst("span.zm_barhr");
                    item.put("index", span != null ? span.attr("data") : "");
                    item.put("text", li.selectFirst("div p") != null ? li.selectFirst("div p").text().trim() : li.text().trim());
                    rightItems.add(item);
                }
            }
            question.put("left_items", leftItems);
            question.put("right_items", rightItems);
            Log.i(TAG, "【连线题·解析】第1组=" + leftItems.size() + "项, 第2组=" + rightItems.size() + "项");
        } else if ("sorting".equals(type)) {
            // 排序题
            question.put("question_type", "sorting");
            List<Map<String, String>> sortItems = new ArrayList<>();
            Elements matchLists = container.select("div.matchList");
            if (!matchLists.isEmpty()) {
                Elements lis = matchLists.first().select("li.clearfix");
                for (Element li : lis) {
                    Map<String, String> item = new HashMap<>();
                    Element span = li.selectFirst("span.zm_barhr");
                    String key = span != null ? span.text().replace(".", "").trim() : "";
                    item.put("key", key);
                    item.put("text", li.selectFirst("div p") != null ? li.selectFirst("div p").text().trim() : li.text().trim());
                    sortItems.add(item);
                }
            }
            question.put("sort_items", sortItems);
            // 统计排序位置数
            Elements positions = container.select("div.sortQuestion div.item");
            question.put("position_count", positions.size());
            Log.i(TAG, "【排序题·解析】选项=" + sortItems.size() + "项, 位置=" + positions.size() + "个");
        } else if ("listening".equals(type)) {
            // 听力题：音频 + 子题（swiper单选）
            question.put("question_type", "listening");
            // 提取音频 objectid
            Element audioIframe = container.selectFirst("iframe.ans-insertaudio-module");
            if (audioIframe != null) {
                String objectId = audioIframe.attr("data");
                String audioFilename = audioIframe.attr("filename");
                question.put("audio_objectid", objectId);
                question.put("audio_filename", audioFilename);
                Log.i(TAG, "【听力题·解析】音频objectid=" + objectId + ", filename=" + audioFilename);
            }
            // 解析子题（同阅读理解新格式，swiper中的单选题）
            List<Map<String, Object>> subQuestions = parseReadingComprehensionNewFormat(container, questionId);
            question.put("sub_questions", subQuestions);
            Log.i(TAG, "【听力题·解析】共提取 " + subQuestions.size() + " 个子题");
        } else if ("shared_options".equals(type)) {
            // 共用选项题：共享选项 + swiper子题
            question.put("question_type", "shared_options");
            // 解析共享选项（在 B-info 后面的 p 标签中）
            List<Map<String, String>> sharedOptions = new ArrayList<>();
            Element bInfo = container.selectFirst("p.B-info");
            if (bInfo != null) {
                Element parent = bInfo.parent();
                Elements optionPs = parent.select("> p");
                boolean afterBInfo = false;
                for (Element p : optionPs) {
                    if (p == bInfo) { afterBInfo = true; continue; }
                    if (afterBInfo && p.text().trim().matches("^[A-Z]\\..*")) {
                        Map<String, String> opt = new HashMap<>();
                        String text = p.text().trim();
                        String key = text.substring(0, 1);
                        String content = text.substring(1).replaceFirst("^\\s*\\.?\\s*", "").trim();
                        opt.put("key", key);
                        opt.put("text", content);
                        opt.put("name", key);
                        opt.put("content", content);
                        sharedOptions.add(opt);
                    }
                }
            }
            question.put("shared_options_list", sharedOptions);
            Log.i(TAG, "【共用选项题·解析】共享选项=" + sharedOptions.size() + "个");
            // 解析子题
            List<Map<String, Object>> subQuestions = parseReadingComprehensionNewFormat(container, questionId);
            question.put("sub_questions", subQuestions);
            Log.i(TAG, "【共用选项题·解析】共提取 " + subQuestions.size() + " 个子题");
        } else if ("cloze".equals(type)) {
            // 完形填空：解析各个空位的选项（每个空位相当于一道单选题）
            question.put("question_type", "cloze");
            List<Map<String, Object>> subQuestions = new ArrayList<>();
            // 新格式：clozeTextNewQuesItem（swiper slide）
            Elements newSlides = container.select("div.clozeTextNewQuesItem");
            if (!newSlides.isEmpty()) {
                for (Element slide : newSlides) {
                    Map<String, Object> subQ = new HashMap<>();
                    subQ.put("index", String.valueOf(subQuestions.size() + 1));
                    List<Map<String, String>> subOptions = new ArrayList<>();
                    Elements opts = slide.select("div.clozeTextNew.answerList.radioList");
                    for (Element opt : opts) {
                        Map<String, String> optMap = new HashMap<>();
                        Element keySpan = opt.selectFirst("span.No");
                        Element infoDiv = opt.selectFirst("div.answerInfo");
                        String name = keySpan != null ? keySpan.text().trim() : "";
                        String content = infoDiv != null ? infoDiv.text().trim() : "";
                        if (!name.isEmpty()) {
                            optMap.put("key", name);
                            optMap.put("text", content);
                            optMap.put("name", name);
                            optMap.put("content", content);
                            subOptions.add(optMap);
                        }
                    }
                    subQ.put("options", subOptions);
                    subQuestions.add(subQ);
                }
                question.put("blank_count", subQuestions.size());
                Log.i(TAG, "【完形填空·新格式】共提取 " + subQuestions.size() + " 个空位");
            } else {
                // 旧格式：fillinBlanksChooseName
                Elements blanks = container.select("span.fillinBlanks");
                int blankCount = blanks.size();
                if (blankCount == 0) {
                    blanks = container.select("i.circleNum");
                    blankCount = blanks.size();
                }
                question.put("blank_count", blankCount > 0 ? blankCount : 1);
                Elements slides = container.select("div.swiper-slide.fillinBlanksChooseName");
                Log.i(TAG, "【完形填空·旧格式】找到 " + slides.size() + " 个 swiper-slide");
                for (Element slide : slides) {
                    String itemName = slide.attr("data-itemname");
                    Map<String, Object> subQ = new HashMap<>();
                    subQ.put("index", itemName);
                    List<Map<String, String>> subOptions = new ArrayList<>();
                    Elements answerList = slide.select("div.answerList.radioList.fillinBlanksChoose");
                    for (Element ans : answerList) {
                        Map<String, String> opt = new HashMap<>();
                        Element keySpan = ans.selectFirst("span.No");
                        Element infoP = ans.selectFirst("div.answerInfo p");
                        String name = keySpan != null ? keySpan.text().trim() : "";
                        String content = infoP != null ? infoP.text().trim() : "";
                        if (!name.isEmpty()) {
                            opt.put("key", name);
                            opt.put("text", content);
                            opt.put("name", name);
                            opt.put("content", content);
                            subOptions.add(opt);
                        }
                    }
                    subQ.put("options", subOptions);
                    subQuestions.add(subQ);
                }
                Log.i(TAG, "【完形填空·旧格式】共提取 " + subQuestions.size() + " 个空位的选项");
            }
            question.put("sub_questions", subQuestions);
        } else if ("reading_comprehension".equals(type)) {
            // 阅读理解：题干即文章 + 多个子题
            question.put("question_type", "reading_comprehension");
            question.put("passage", stem);
            // 先尝试新格式（swiper + readCompreHension-childType）
            List<Map<String, Object>> rcSubQuestions = parseReadingComprehensionNewFormat(container, questionId);
            if (!rcSubQuestions.isEmpty()) {
                question.put("sub_questions", rcSubQuestions);
                Log.i(TAG, "【阅读理解·新格式】共提取 " + rcSubQuestions.size() + " 个子题");
            } else {
                // 旧格式：ul.answerList
                Elements rcAnswerLists = container.select("ul.answerList");
                Log.i(TAG, "【阅读理解·旧格式】找到 " + rcAnswerLists.size() + " 个 answerList（子题）");
                for (Element answerList : rcAnswerLists) {
                    Map<String, Object> subQ = new HashMap<>();
                    String qText = answerList.parent() != null ? answerList.parent().text().trim() : "";
                    Elements subOpts = answerList
                            .select("li.clearfix.single.workWrap, div.singleChoice, label.option-item");
                    for (Element opt : subOpts) {
                        String optText = opt.text().trim();
                        if (!optText.isEmpty())
                            qText = qText.replace(optText, "");
                    }
                    qText = qText.replaceAll("[\\s\\u00A0\\u2000-\\u200F\\u202F\\u205F\\u3000]+", " ").trim();
                    subQ.put("question", qText.isEmpty() ? "(题干)" : qText);
                    List<Map<String, String>> options = new ArrayList<>();
                    Elements optionLis = answerList.select("li.clearfix.single.workWrap");
                    if (optionLis.isEmpty())
                        optionLis = answerList.select("div.singleChoice, label.option-item");
                    for (Element optLi : optionLis) {
                        Map<String, String> opt = new HashMap<>();
                        String key = "";
                        String text = "";
                        Element keyEm = optLi.selectFirst("em.clearfixP.custom-style");
                        if (keyEm != null) {
                            key = keyEm.attr("data").trim();
                        }
                        if (key.isEmpty()) {
                            Element keySpan = optLi.selectFirst("span.No");
                            if (keySpan != null) {
                                key = keySpan.attr("orichoice");
                                if (key.isEmpty())
                                    key = keySpan.text().trim();
                            }
                        }
                        Element textDiv = optLi.selectFirst("div.type14 cc p, div.answerInfo");
                        if (textDiv != null)
                            text = textDiv.text().trim();
                        else
                            text = optLi.text().trim();
                        if (!key.isEmpty()) {
                            String cleanText = text.replaceAll("[\\s\\u00A0\\u2000-\\u200F\\u202F\\u205F\\u3000]+", " ").trim();
                            opt.put("key", key);
                            opt.put("text", cleanText);
                            opt.put("name", key);
                            opt.put("content", cleanText);
                            options.add(opt);
                        }
                    }
                    subQ.put("options", options);
                    rcSubQuestions.add(subQ);
                }
                question.put("sub_questions", rcSubQuestions);
                Log.i(TAG, "【阅读理解·旧格式】共提取 " + rcSubQuestions.size() + " 个子题");
            }
        } else {
            // 选择题和判断题
            List<Map<String, String>> options = extractExamOptions(container, typeCn);
            question.put("question_type", type);
            question.put("options", options);
        }

        question.put("type_cn", typeCn);
        return question;
    }

    // 解析新格式阅读理解/听力题/共用选项题的swiper子题 —— ModuleMain.java:8125-8255
    private static List<Map<String, Object>> parseReadingComprehensionNewFormat(Element container, String parentQid) {
        List<Map<String, Object>> subQuestions = new ArrayList<>();
        // 查找 readCompreHension-childType / childId 隐藏域
        Elements childTypes = container.select("input[name=readCompreHension-childType]");
        Elements childIds = container.select("input[name=readCompreHension-childId]");
        if (childTypes.isEmpty()) return subQuestions;

        // 所有 swiper-slide 子题
        Elements allSlides = container.select("div.swiper-slide.slidescroll");
        int slideIdx = 0;
        for (int ci = 0; ci < childTypes.size(); ci++) {
            String childType = childTypes.get(ci).val();
            String childId = childIds.size() > ci ? childIds.get(ci).val() : "";

            // 找到对应的 swiper-slide
            Element slide = null;
            if (slideIdx < allSlides.size()) {
                // 按 data-itemId 匹配
                for (int s = slideIdx; s < allSlides.size(); s++) {
                    Element sld = allSlides.get(s);
                    String itemId = sld.attr("data-itemId");
                    if (itemId != null && itemId.equals(childId)) {
                        slide = sld;
                        slideIdx = s + 1;
                        break;
                    }
                }
                // 如果没匹配到，按顺序取
                if (slide == null && slideIdx < allSlides.size()) {
                    slide = allSlides.get(slideIdx);
                    slideIdx++;
                }
            }
            if (slide == null) continue;

            Map<String, Object> subQ = new HashMap<>();
            subQ.put("child_id", childId);

            // 提取子题题干
            Element h3 = slide.selectFirst("h3.tit");
            if (h3 != null) {
                Element em = h3.selectFirst("em");
                String qText = em != null ? h3.text().replace(em.text(), "").trim() : h3.text().trim();
                subQ.put("question", qText);
                subQ.put("child_type_label", em != null ? em.text().trim() : "");
            }

            // 根据子题类型解析选项
            switch (childType) {
                case "0": { // 单选题
                    subQ.put("child_type", "single_choice");
                    List<Map<String, String>> options = new ArrayList<>();
                    Elements opts = slide.select("div.child-singleChoice");
                    if (opts.isEmpty()) opts = slide.select("div.answerList.radioList");
                    for (Element opt : opts) {
                        Map<String, String> optMap = new HashMap<>();
                        Element keySpan = opt.selectFirst("span.No");
                        Element infoDiv = opt.selectFirst("div.answerInfo");
                        String key = keySpan != null ? keySpan.text().trim() : "";
                        String text = infoDiv != null ? infoDiv.text().replaceAll("[\\s\\u00A0\\u2000-\\u200F\\u202F\\u205F\\u3000]+", " ").trim() : "";
                        if (!key.isEmpty()) {
                            optMap.put("key", key);
                            optMap.put("text", text);
                            optMap.put("name", key);
                            optMap.put("content", text);
                            options.add(optMap);
                        }
                    }
                    subQ.put("options", options);
                    break;
                }
                case "1": { // 多选题
                    subQ.put("child_type", "multi_choice");
                    List<Map<String, String>> options = new ArrayList<>();
                    Elements opts = slide.select("div.child-mulChoice");
                    if (opts.isEmpty()) opts = slide.select("div.answerList.checkList");
                    for (Element opt : opts) {
                        Map<String, String> optMap = new HashMap<>();
                        Element keySpan = opt.selectFirst("span.No");
                        Element infoDiv = opt.selectFirst("div.answerInfo");
                        String key = keySpan != null ? keySpan.text().trim() : "";
                        String text = infoDiv != null ? infoDiv.text().replaceAll("[\\s\\u00A0\\u2000-\\u200F\\u202F\\u205F\\u3000]+", " ").trim() : "";
                        if (!key.isEmpty()) {
                            optMap.put("key", key);
                            optMap.put("text", text);
                            optMap.put("name", key);
                            optMap.put("content", text);
                            options.add(optMap);
                        }
                    }
                    subQ.put("options", options);
                    break;
                }
                case "2": { // 填空题
                    subQ.put("child_type", "fill_blank");
                    Elements completions = slide.select("div.completionList");
                    subQ.put("blank_count", completions.size() > 0 ? completions.size() : 1);
                    break;
                }
                case "3": { // 判断题
                    subQ.put("child_type", "true_false");
                    List<Map<String, String>> options = new ArrayList<>();
                    Elements opts = slide.select("div.child-trueOrFalse");
                    if (opts.isEmpty()) opts = slide.select("div.answerList.judgeList");
                    for (Element opt : opts) {
                        Map<String, String> optMap = new HashMap<>();
                        Element keySpan = opt.selectFirst("span.No");
                        Element infoDiv = opt.selectFirst("div.answerInfo");
                        String key = keySpan != null ? keySpan.text().trim() : "";
                        String text = infoDiv != null ? infoDiv.text().trim() : "";
                        if (!key.isEmpty()) {
                            optMap.put("key", key);
                            optMap.put("text", text);
                            optMap.put("name", key);
                            optMap.put("content", text);
                            options.add(optMap);
                        }
                    }
                    subQ.put("options", options);
                    break;
                }
                case "4": { // 简答题
                    subQ.put("child_type", "short_answer");
                    break;
                }
            }
            subQuestions.add(subQ);
        }
        return subQuestions;
    }

    // 提取考试选项（含图片 URL） —— ModuleMain.java:8257-8319
    private static List<Map<String, String>> extractExamOptions(Element container, String typeCn) {
        List<Map<String, String>> options = new ArrayList<>();

        String optionClass;
        if (typeCn != null && typeCn.contains("多选")) {
            optionClass = "mulChoice";
        } else if (typeCn != null && typeCn.contains("判断")) {
            optionClass = "trueOrFalse";
        } else {
            if (container.select("div.judgeoption").size() > 0) {
                optionClass = "judgeoption";
            } else if (container.select("div.singleChoice").size() > 0) {
                optionClass = "singleChoice";
            } else if (container.select("div.mulChoice").size() > 0) {
                optionClass = "mulChoice";
            } else {
                optionClass = "singleChoice";
            }
        }

        Elements answerDivs = container.select("div." + optionClass);
        if (answerDivs.isEmpty() && optionClass.equals("trueOrFalse")) {
            answerDivs = container.select("div.judgeoption");
        }
        for (Element ans : answerDivs) {
            Element keySpan = ans.selectFirst("span.No");
            if (keySpan == null)
                continue;
            String key = keySpan.attr("orichoice");
            if (key == null || key.isEmpty())
                key = keySpan.text().trim();

            String text = "";
            List<String> optImgUrls = new ArrayList<>();
            Element descElem = ans.selectFirst("div.answerInfo");
            if (descElem != null) {
                text = descElem.text()
                    .replace("\\n", " ").replace("\\t", " ").replace("\\r", " ")
                    .replaceAll("[\\s\\u00A0\\u2000-\\u200F\\u202F\\u205F\\u3000]+", " ").trim();
                // 提取选项中的图片
                Elements imgs = descElem.select("img.ans-ued-img");
                for (Element img : imgs) {
                    String src = img.attr("src");
                    if (src != null && !src.isEmpty())
                        optImgUrls.add(src);
                }
            }

            Map<String, String> option = new HashMap<>();
            option.put("key", key);
            option.put("text", text
                    .replace("\\n", " ").replace("\\t", " ").replace("\\r", " ")
                    .replaceAll("[\\s\\u00A0\\u2000-\\u200F\\u202F\\u205F\\u3000]+", " ").trim());
            if (!optImgUrls.isEmpty()) {
                // JSON 数组字符串存储，后续 OCR 后替换为文本
                option.put("images", new org.json.JSONArray(optImgUrls).toString());
            }
            options.add(option);
        }

        return options;
    }

    // 解析作业题目（保持原有逻辑） —— ModuleMain.java:8654-8751
    private static Map<String, Object> parseHomeworkQuestion(Element container) {
        Element titType = container.selectFirst("h2.titType");
        if (titType == null)
            return null;
        String titleText = titType.text().trim();
        int index = extractIndexFromTitle(titleText);
        String typeCn = extractTypeCnFromTitle(titleText);
        String type = mapType(typeCn);

        Element stemElem = container.selectFirst("div.ans-cc.timuStyle");
        String stem = stemElem != null ? stemElem.text().trim() : "";

        Map<String, Object> question = new HashMap<>();
        question.put("index", index);
        stem = cleanStemText(stem);
        question.put("stem", stem);

        // 提取题干图片（extractStemImages 已同时处理 ans-ued-img 和裸露 img 标签）
        List<String> stemImages = extractStemImages(container);
        if (!stemImages.isEmpty()) {
            question.put("stem_images", stemImages);
            // 纯图片题给占位文本
            if (stem.isEmpty()) {
                stem = "[图片题，内容见图片识别]";
                stem = cleanStemText(stem);
                question.put("stem", stem);
            }
        }

        if ("fill_blank".equals(type)) {
            int blankCount = extractBlankCountWithJsoup(container);
            question.put("question_type", "fill_blank");
            question.put("blank_count", blankCount);
        } else if ("reading_comprehension".equals(type)) {
            // 阅读理解：含一篇阅读文章 + 多个子题（单选）
            question.put("question_type", "reading_comprehension");
            // 提取阅读文章（div.stem中的正文，与stem不同）
            Element passageElem = container.selectFirst("div.stem div.ans-cc.fontLabel.workWrap");
            String passage = passageElem != null ? passageElem.text().trim() : "";
            question.put("passage", passage);
            Log.i(TAG, "【阅读理解·解析】passage长度=" + passage.length() + " chars");
            // 提取所有子题
            List<Map<String, Object>> subQuestions = new ArrayList<>();
            Elements answerLists = container.select("ul.answerList");
            Log.i(TAG, "【阅读理解·解析】找到 " + answerLists.size() + " 个 answerList（子题）");
            for (Element answerList : answerLists) {
                Map<String, Object> subQ = new HashMap<>();
                // 子题题干
                Element qTextElem = answerList.selectFirst("li.ignoreli div.ans-cc.fontLabel.workWrap");
                String qText = qTextElem != null ? qTextElem.text().trim() : "";
                subQ.put("question", qText);
                Log.i(TAG, "【阅读理解·解析】子题: " + (qText.length() > 80 ? qText.substring(0, 80) + "..." : qText));
                // 子题选项
                List<Map<String, String>> options = new ArrayList<>();
                Elements optionLis = answerList.select("li.clearfix.single.workWrap");
                for (Element optLi : optionLis) {
                    Map<String, String> opt = new HashMap<>();
                    Element keyEm = optLi.selectFirst("em.clearfixP.custom-style");
                    Element textDiv = optLi.selectFirst("div.type14 cc p");
                    String key = keyEm != null ? keyEm.attr("data").trim() : "";
                    String text = textDiv != null ? textDiv.text().trim() : "";
                    if (!key.isEmpty()) {
                        opt.put("key", key);
                        opt.put("text", text);
                        opt.put("name", key);
                        opt.put("content", text);
                        String textTrunc = text.length() > 60 ? text.substring(0, 60) + "..." : text;
                        Log.i(TAG, "【阅读理解·解析】  选项 " + key + ": " + textTrunc);
                        options.add(opt);
                    }
                }
                subQ.put("options", options);
                subQuestions.add(subQ);
            }
            question.put("sub_questions", subQuestions);
            Log.i(TAG, "【阅读理解·解析】共提取 " + subQuestions.size() + " 个子题");
        } else {
            List<Map<String, String>> options = extractOptionsWithJsoup(container, typeCn);
            // 作业选项乱序：按 orichoice 排序 (A→B→C→D...)，保证 AI 看到的是固定顺序
            if (!options.isEmpty() && options.get(0).containsKey("key")) {
                java.util.Collections.sort(options, (a, b) -> {
                    String ka = a.get("key");
                    String kb = b.get("key");
                    if (ka == null)
                        return 1;
                    if (kb == null)
                        return -1;
                    return ka.compareTo(kb);
                });
            }
            question.put("question_type", type);
            question.put("options", options);
        }

        question.put("type_cn", typeCn);
        return question;
    }

    // 解析公网课程题目（网页版超星作业/测验，每页一道题） —— ModuleMain.java:8753-8847
    private static Map<String, Object> parsePublicCourseQuestion(Element container) {
        Map<String, Object> question = new HashMap<>();

        // 从 div.stem span 提取题型
        Element typeSpan = container.selectFirst("div.stem span");
        String typeText = typeSpan != null ? typeSpan.text().trim() : "";
        String type = "unknown";
        if (typeText.contains("单选题")) {
            type = "single_choice";
        } else if (typeText.contains("多选题")) {
            type = "multi_choice";
        } else if (typeText.contains("判断题")) {
            type = "true_false";
        } else if (typeText.contains("填空题")) {
            type = "fill_blank";
        } else if (typeText.contains("简答题")) {
            type = "short_answer";
        }

        // 从 div.stem div.ans-cc 提取题干
        Element stemElem = container.selectFirst("div.stem div.ans-cc");
        String stem = stemElem != null ? stemElem.text().trim() : "";
        // 提取题干图片
        List<String> stemImages = extractStemImages(stemElem != null ? stemElem : container.selectFirst("div.stem"));

        stem = cleanStemText(stem);
        question.put("stem", stem);
        if (!stemImages.isEmpty()) {
            question.put("stem_images", stemImages);
            if (stem.isEmpty()) {
                stem = "[图片题，内容见图片识别]";
                stem = cleanStemText(stem);
                question.put("stem", stem);
            }
        }
        question.put("question_type", type);
        question.put("page_mode", "public_course");

        // 解析选项：ul.answerList > li，每个 li 中有 em（选项名）和 p（选项内容）
        if ("single_choice".equals(type) || "multi_choice".equals(type) || "true_false".equals(type)) {
            List<Map<String, String>> options = new ArrayList<>();
            Elements optionLis = container.select("ul.answerList li");
            for (Element li : optionLis) {
                Element em = li.selectFirst("em");
                // 选项内容在 p 标签中（跳过空的 p）
                String content = "";
                Elements ps = li.select("p");
                for (Element p : ps) {
                    String text = p.text().trim();
                    if (!text.isEmpty()) {
                        content = text;
                        break;
                    }
                }
                String name = em != null ? em.text().trim() : "";
                if (!name.isEmpty()) {
                    Map<String, String> option = new HashMap<>();
                    option.put("key", name);
                    option.put("text", content.replaceAll("[\\s\\u00A0\\u2000-\\u200F\\u202F\\u205F\\u3000]+", " ").trim());
                    // 提取选项中的图片
                    List<String> optImgUrls = new ArrayList<>();
                    Elements imgs = li.select("img.ans-ued-img");
                    for (Element img : imgs) {
                        String src = img.attr("src");
                        if (src != null && !src.isEmpty())
                            optImgUrls.add(src);
                    }
                    if (!optImgUrls.isEmpty()) {
                        option.put("images", new org.json.JSONArray(optImgUrls).toString());
                    }
                    options.add(option);
                }
            }
            question.put("options", options);
        } else if ("fill_blank".equals(type)) {
            // 填空题：统计空白数量
            Elements blanks = container.select("input[name^=blank]");
            int blankCount = blanks.size();
            if (blankCount == 0) {
                Elements textareas = container.select("textarea[name^=blank]");
                blankCount = textareas.size();
            }
            question.put("blank_count", blankCount > 0 ? blankCount : 1);
        }

        // 获取 answer input ID（用于提交时标识题目）
        Element answerInput = container.selectFirst("input.answerInput");
        if (answerInput != null) {
            question.put("answer_input_id", answerInput.attr("id"));
        }

        question.put("type_cn", typeText);
        return question;
    }

    // ─────────────────────────────────────────────────────────────────────
    // 纯字符串 / JSON 工具（也抄自 ModuleMain）
    // ─────────────────────────────────────────────────────────────────────

    // 按路径从 JSON 提取值，支持: data.text / choices[0].message.content / data.answers[1]
    // —— ModuleMain.java:8453-8486
    private static String extractJsonPath(JSONObject root, String path) {
        try {
            Object current = root;
            String[] parts = path.split("\\.");
            for (String part : parts) {
                int bracket = part.indexOf('[');
                String key;
                Integer index = null;
                if (bracket > 0) {
                    key = part.substring(0, bracket);
                    String idxStr = part.substring(bracket + 1, part.indexOf(']', bracket));
                    try {
                        index = Integer.parseInt(idxStr);
                    } catch (NumberFormatException e) {
                    }
                } else {
                    key = part;
                }
                if (current instanceof JSONObject) {
                    current = ((JSONObject) current).opt(key);
                } else if (current instanceof JSONArray && index != null) {
                    current = ((JSONArray) current).opt(index);
                } else {
                    return "";
                }
                if (current == null)
                    return "";
            }
            return current.toString();
        } catch (Exception e) {
            return "";
        }
    }

    // 从整段 OCR 结果中提取某组图片的内容 —— ModuleMain.java:8488-8515
    // 格式: [题干图1] 第一行文字 ← 标签行
    // 续行文字 ← 无标签续行，同属该组
    // [选项A图1] 选项文字 ← 下一个标签行，截止
    private static String extractGroupOcr(String fullOcr, String groupPrefix) {
        StringBuilder sb = new StringBuilder();
        String[] lines = fullOcr.split("\n");
        boolean inGroup = false;
        for (String line : lines) {
            // 只有 [题干 或 [选项 开头的才是我们的程序标签
            boolean isLabel = line.startsWith("[题干") || line.startsWith("[选项");
            if (isLabel) {
                if (line.startsWith("[" + groupPrefix)) {
                    inGroup = true;
                    int idx = line.indexOf("] ");
                    if (idx > 0)
                        sb.append(line.substring(idx + 2)).append("\n");
                    else
                        sb.append(line).append("\n");
                } else {
                    inGroup = false;
                }
            } else if (inGroup) {
                sb.append(line).append("\n");
            }
        }
        return sb.toString().trim();
    }

    // 把文本里的 Unicode 转义（反斜杠 + u + 4 位十六进制）解成字符 —— ModuleMain.java:13401-13421
    // （一代在 Jsoup.parse 前先走一遍；注意这里不能用反斜杠-u 的字面写法写注释，javac 会把它当转义）
    private static String decodeUnicodeEscapes(String input) {
        if (input == null)
            return "";
        StringBuilder sb = new StringBuilder();
        Pattern pattern = Pattern.compile("\\\\u([0-9a-fA-F]{4})");
        Matcher matcher = pattern.matcher(input);
        int lastIndex = 0;
        while (matcher.find()) {
            sb.append(input, lastIndex, matcher.start());
            String hex = matcher.group(1);
            try {
                int codePoint = Integer.parseInt(hex, 16);
                sb.append((char) codePoint);
            } catch (NumberFormatException e) {
                sb.append(matcher.group());
            }
            lastIndex = matcher.end();
        }
        sb.append(input, lastIndex, input.length());
        return sb.toString();
    }

    // ─────────────────────────────────────────────────────────────────────
    // 题型/计数小工具（parser 依赖，抄自 ModuleMain 的"辅助方法"段）
    // ─────────────────────────────────────────────────────────────────────

    // —— ModuleMain.java:13171-13177
    private static int extractIndexFromTitle(String titleText) {
        Pattern pattern = Pattern.compile("^(\\d+)");
        Matcher matcher = pattern.matcher(titleText);
        if (matcher.find())
            return Integer.parseInt(matcher.group(1));
        return -1;
    }

    /** 根据题目容器的DOM结构推断题型，比标题文本更可靠 —— ModuleMain.java:13179-13239 */
    private static String inferTypeFromDOM(Element container) {
        // 0. 连线题：有 matchingBox
        if (!container.select("div.matchingBox").isEmpty()) {
            // 区分连线题和排序题
            if (!container.select("div.sortQuestion").isEmpty())
                return "sorting";
            if (!container.select("div.connectionLine").isEmpty())
                return "matching";
        }

        // 1. 多选题：有复选框容器或 input[type=checkbox]
        Elements checkContainers = container.select("div.multiChoice, div.checkboxList");
        if (!checkContainers.isEmpty())
            return "multi_choice";
        Elements checkboxes = container.select("input[type=checkbox]");
        if (checkboxes.size() > 1)
            return "multi_choice";

        // 2. 单选题/判断题：有单选项容器或 input[type=radio]
        Elements radioContainers = container.select("div.singleChoice, div.radioList");
        Elements radios = container.select("input[type=radio]");
        if (!radioContainers.isEmpty() || !radios.isEmpty()) {
            // 判断题只有两个选项(对/错、正确/错误)
            if (radios.size() == 2) {
                return "true_false";
            }
            if (radioContainers.size() == 2) {
                return "true_false";
            }
            return "single_choice";
        }

        // 3. 填空题：有 blankNum 输入域
        Elements blankInputs = container.select("input[name^=blankNum]");
        if (!blankInputs.isEmpty())
            return "fill_blank";

        // 4. 有编辑器/文本框 → 简答类
        Elements editors = container.select("div.editorContainer, div.jdt");
        if (!editors.isEmpty())
            return "short_answer";
        Elements textareas = container.select("textarea");
        if (!textareas.isEmpty())
            return "short_answer";

        // 5. 共用选项题：有 readingComprehension + B-info
        if (!container.select("div.readingComprehension").isEmpty()
                && !container.select("p.B-info").isEmpty())
            return "shared_options";

        // 6. 听力题：有音频iframe
        if (!container.select("iframe.ans-insertaudio-module").isEmpty())
            return "listening";

        // 7. 完型填空新格式
        if (!container.select("div.clozeTextNew").isEmpty())
            return "cloze";

        return "unknown";
    }

    // —— ModuleMain.java:13241-13275
    private static String extractTypeCnFromTitle(String titleText) {
        if (titleText.contains("单选题"))
            return "单选题";
        if (titleText.contains("多选题"))
            return "多选题";
        if (titleText.contains("填空题"))
            return "填空题";
        if (titleText.contains("判断题"))
            return "判断题";
        if (titleText.contains("简答题"))
            return "简答题";
        if (titleText.contains("完形填空") || titleText.contains("选词填空"))
            return "完形填空";
        if (titleText.contains("阅读理解"))
            return "阅读理解";
        if (titleText.contains("连线题"))
            return "连线题";
        if (titleText.contains("排序题"))
            return "排序题";
        if (titleText.contains("分录题"))
            return "分录题";
        if (titleText.contains("听力题"))
            return "听力题";
        if (titleText.contains("共用选项"))
            return "共用选项题";
        if (titleText.contains("口语题"))
            return "口语题";
        if (titleText.contains("翻译"))
            return "翻译题";
        if (titleText.contains("鉴别题") || titleText.contains("辨析题")
                || titleText.contains("论述题") || titleText.contains("简析题")
                || titleText.contains("名词解释") || titleText.contains("计算题"))
            return "简答题";
        return "未知";
    }

    // —— ModuleMain.java:13277-13316
    private static String mapType(String typeCn) {
        switch (typeCn) {
            case "单选题":
                return "single_choice";
            case "多选题":
                return "multi_choice";
            case "填空题":
                return "fill_blank";
            case "判断题":
                return "true_false";
            case "简答题":
            case "鉴别题":
            case "辨析题":
            case "论述题":
            case "简析题":
            case "名词解释题":
            case "名词解释":
            case "计算题":
            case "翻译题":
            case "摘要翻译":
            case "写作题":
                return "short_answer";
            case "分录题":
                return "accounting_entry";
            case "连线题":
                return "matching";
            case "排序题":
                return "sorting";
            case "完形填空":
                return "cloze";
            case "阅读理解":
                return "reading_comprehension";
            case "听力题":
                return "listening";
            case "共用选项题":
                return "shared_options";
            default:
                return "unknown";
        }
    }

    // —— ModuleMain.java:13318-13356
    private static int extractBlankCountWithJsoup(Element container) {
        // 方法1：通过 input[name^=blankNum] 获取填空数量（考试模式）
        Elements blankInputs = container.select("input[name^=blankNum]");
        if (!blankInputs.isEmpty()) {
            String value = blankInputs.first().val();
            Pattern p = Pattern.compile("(\\d+)");
            Matcher m = p.matcher(value);
            if (m.find())
                return Integer.parseInt(m.group(1));
        }

        // 方法2：统计所有可能的填空输入框（作业模式）
        // 作业填空题可能使用多个 input[name^=blank] 或 textarea[name^=blank]
        Elements blankFields = container.select("input[name^=blank], textarea[name^=blank]");
        if (!blankFields.isEmpty()) {
            return blankFields.size();
        }

        // 方法3：统计 UEditor 容器数量（作业模式使用 UEditor）
        Elements ueditorContainers = container.select("div.ueditor-container");
        if (!ueditorContainers.isEmpty()) {
            return ueditorContainers.size();
        }

        // 方法4：通过下划线计数（备用）
        Element stemElem = container.selectFirst("div.ans-cc.timuStyle");
        if (stemElem != null) {
            String stem = stemElem.text();
            int count = 0, idx = stem.indexOf("____");
            while (idx != -1) {
                count++;
                idx = stem.indexOf("____", idx + 1);
            }
            if (count > 0)
                return count;
        }

        return 0;
    }

    // —— ModuleMain.java:13358-13399
    private static List<Map<String, String>> extractOptionsWithJsoup(Element container, String typeCn) {
        List<Map<String, String>> options = new ArrayList<>();
        Elements answerDivs = container.select("div.Answer, div.clearfix.Answer");
        for (Element ans : answerDivs) {
            Element keySpan = ans.selectFirst("span.check, span.choose, span.dxcheck");
            if (keySpan == null)
                continue;
            // 乱序时真实 key 在 orichoice 属性，显示文本是打乱的
            String key = keySpan.attr("orichoice");
            if (key == null || key.isEmpty())
                key = keySpan.text().trim();
            String text = "";
            if (typeCn.equals("判断题")) {
                Element p = ans.selectFirst("p");
                if (p != null)
                    text = p.text().replaceAll("[\\s\\u00A0\\u2000-\\u200F\\u202F\\u205F\\u3000]+", " ").trim();
            } else {
                Element desc = ans.selectFirst("div.centerSpan");
                if (desc != null)
                    text = desc.text().replaceAll("[\\s\\u00A0\\u2000-\\u200F\\u202F\\u205F\\u3000]+", " ").trim();
            }
            // 提取选项中的图片
            List<String> optImgUrls = new ArrayList<>();
            Elements imgs = ans.select("img.ans-ued-img");
            for (Element img : imgs) {
                String src = img.attr("src");
                if (src != null && !src.isEmpty())
                    optImgUrls.add(src);
            }

            Map<String, String> option = new HashMap<>();
            option.put("key", key);
            option.put("text", text
                    .replace("\\n", " ").replace("\\t", " ").replace("\\r", " ")
                    .replaceAll("[\\s\\u00A0\\u2000-\\u200F\\u202F\\u205F\\u3000]+", " ").trim());
            if (!optImgUrls.isEmpty()) {
                option.put("images", new org.json.JSONArray(optImgUrls).toString());
            }
            options.add(option);
        }
        return options;
    }
}
