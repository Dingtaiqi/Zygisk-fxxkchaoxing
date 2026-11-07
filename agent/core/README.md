# agent/core —— Zygisk 模块自有的 AI 业务层（stage 1/2/3）

> 这是 `agent/`（KSU/Zygisk 模块）**自己的**业务层，不是 `app/`（LSPosed 模块）的运行时依赖。
> 两个模块互相独立：这里只是把一代 `app/` 里已经验证过的**源码/文本资产抄过来**，
> 编成 agent 自己的 dex（`agent-core.jar` / `classes.dex`）。
> ⚠️ 不要载 `app/` 的 APK/dex、不要用 `io.github.libxposed`、不要读一代的
> `xposed_config`/RemotePreferences —— 那些都要求 LSPosed 运行时，本模块没有。

## 抄了什么（来源与同步方式）

| 本目录文件 | 来源（app/，一代） | 同步方式 |
|---|---|---|
| `src/cxagent/core/UniversalAiClient.java` | `app/src/main/java/com/yinshibai/chaoxingx/xposed/UniversalAiClient.java` | `agent/tools/sync_core_sources.py`（只改 package + 加来源头） |
| `src/cxagent/core/CustomBodyTemplate.java` | 同名 `xposed/CustomBodyTemplate.java` | 同上 |
| `assets/answer/*.js` + `assets/answer/manifest.json` | `xposed/ModuleMain.java` 里的作答 JS 字符串拼接块（12 块；manifest 记来源行号/字符数/参数名） | `agent/tools/gen_answer_js.py`（从一代源码反抽，`--check` 防漂移） |
| `assets/flow/*.js` + `assets/flow/manifest.json` | `xposed/ModuleMain.java` 里**作答后流程**的独立 JS：① 整块（`autoClickNextQuestion` 的自动下一题，1 块）；② 逐字**片段**（章节测验子题切换 `chapter_switch.js`，阅读理解块 12022-12026 的 5 条语句，`i` → `__INDEX__`）。manifest 记来源行号/字符数/参数名/kind/modes/purpose；`x-fragment`/`x-provenance` 标记片段，顶层 `x-embedded` 记"没有独立块、内嵌在作答资产里"的 save（见下文「章节测验子题切换/保存」） | `agent/tools/gen_flow_js.py`（从一代源码反抽：整块 + 逐字切片 provenance + 漏抽审计，`--check` 防漂移） |
| `src/cxagent/core/QuestionParser.java` | `xposed/ModuleMain.java` 的**纯解析**方法（`cleanStemText` 7376 / `parseQuizQuestion` 7398 / `extractStemImages` 7476 / `determineQuizType` 7496 / `parseChapterTestQuestion` 7528 / `chapterTestType` 7599 / `parseExamQuestion` 7631 / `parseReadingComprehensionNewFormat` 8126 / `extractExamOptions` 8258 / `extractJsonPath` 8454 / `extractGroupOcr` 8492 / `parseHomeworkQuestion` 8655 / `parsePublicCourseQuestion` 8754 / `decodeUnicodeEscapes` 13401 + 辅助 `extractIndexFromTitle` 13171 / `inferTypeFromDOM` 13180 / `extractTypeCnFromTitle` 13241 / `mapType` 13277 / `extractBlankCountWithJsoup` 13318 / `extractOptionsWithJsoup` 13358 + 入口容器选择 7124-7199） | **手工抄**（方法体逐行保留，只改 package/static/log；行号写在文件头注释里） |
| `out/gen/cxagent/core/SystemPrompt.java` | `app/src/main/cpp/native-lib.cpp` 的 `getSystemPromptNative` / `getSystemPromptNoSearchNative` 两份 C 字符串（12 题型 JSON 契约） | `agent/tools/gen_core_prompt.py`（构建期生成，不入库） |
| `out/gen/cxagent/core/AnswerAssets.kt` | 本目录 `assets/answer/` 的 JS + manifest（作为 Kotlin 常量编进 dex） | `agent/tools/gen_answer_assets.py`（构建期生成，不入库；改 .js 后重跑构建） |
| `out/gen/cxagent/core/AnswerFlowAssets.kt` | 本目录 `assets/flow/` 的 JS + manifest（作答后流程 JS，编进 dex） | `agent/tools/gen_flow_assets.py`（构建期生成，不入库；改 .js 后重跑构建） |

第三方 jar（随仓库提交，保证复现）：

| 文件 | 用途 | 许可证 |
|---|---|---|
| `libs/jsoup-1.17.2.jar` | 读题 parser 的 HTML 解析（`QuestionParser`）。版本与一代一致；构建脚本用**相对仓库路径** `agent/core/libs/jsoup-1.17.2.jar` 定位，javac 的 `-classpath` 与 d8 的输入列表都带上它，所以它会一起进 `classes.dex`（不需要设备上有第二个 jar） | **MIT**（jsoup.org，Copyright © 2009-2024 Jonathan Hedley） |
| `libs/json-20240303.jar` | **只给桌面 JVM 测试用**（`agent/tools/test_parser_jvm.py`、`agent/tools/test_answer_scripts_jvm.py`）。dex 里用 Android 平台的 `org.json`，**不要**把它加进 d8 输入；随仓库提交保证不联网也能跑闸门 | 公有领域/JSON License（org.json） |

测试夹具与桌面闸门（不入 dex）：

| 路径 | 说明 |
|---|---|
| `samples/page_quiz.html`、`samples/page_homework.html` | 两种页面模式的**合成** HTML 夹具（随堂练习/作业），JVM 闸门断言 `ok:true` |
| `test/android/util/Log.java`、`test/cxagent/core/DesktopTest.java` | 桌面 JVM 测试替身/入口（`android.util.Log` 是 stub，JVM 上换掉） |
| `agent/tools/test_parser_jvm.py` | 闸门：真 jsoup + 真 org.json 跑 `QuestionParser`，**不依赖设备** |
| `agent/tools/test_answer_scripts_jvm.py` | 闸门：真 org.json + kotlin-stdlib 跑 `AnswerScripts`，每个资产填完参数后断言占位符=0，再对输出跑 `node --check`，**不依赖设备** |
| `agent/tools/test_flow_jvm.py` | 闸门：真 org.json + `android.util.Log` JVM 替身 + kotlin-stdlib 跑 `AnswerFlow`，断言 5 模式的 next / save / 子题切换语义（chapter 有 switch_sub 片段、其它模式 NO_FLOW）、参数填充契约、流程资产防漂移，再对输出跑 `node --check`，**不依赖设备** |
| `agent/tools/test_chapter_flow_jvm.py` | 闸门：章节测验作答后业务流 —— 真 jsoup/org.json 跑 `QuestionParser` 解两份真实章节测验语料（`mode=章节测验`、子题数 8/10、逐子题题型/选项/空数），再跑 `AnswerFlow` 验 `switchSubQuestion("chapter", index)` 填参与其它模式 `NO_FLOW`、`save("chapter")` 仍 `NO_FLOW`，并对 `chapter_switch.js` 做 provenance 复核 + `node --check` |
| `agent/tools/test_vision_jvm.py` | 闸门：起本地 HTTP server，真 JVM 跑 `ImageFetcher` + `AgentCore`，断言三种 API 格式的图片请求体，**不依赖设备/外网/真实 AI** |

自己写的（不属于抄）：

| 文件 | 作用 |
|---|---|
| `AnswerScripts.kt`（Kotlin） | 作答 JS 编排层：按 `(mode, type)` 从构建期生成的资产常量里选 JS，并把参数填进 `__X__` 占位符；另含 #AI2 用的 `plan()`（回答归一化：读题信封 + AI 原文 → 作答参数，详见下文「作答 JS 编排层 / #AI2 回答归一化」） |
| `AnswerFlow.kt`（Kotlin） | 作答后业务流程编排层：按 `(mode, 用途)` 从 flow 资产常量里选 JS（`next` / `save` / `switchSubQuestion`），并把参数填进 `__X__` 占位符；章节测验的子题切换有独立片段资产（`chapter_switch.js`），保存仍返回 `NO_FLOW:<mode>`（内嵌在作答 JS 里，manifest `x-embedded` 记录）——详见下文「作答后业务流程（AnswerFlow）」 |
| `AnswerContextStore.java` | 一代同名类的最小兼容壳（只提供 `Msg` 类型；stage 1 不启用上下文） |
| `HttpTransport.java` | 传输层：HttpURLConnection 版；语义照 `AiTransport.java`（按格式鉴权、非 2xx 抛错、成功走 `parseResponse`）。**不引 okhttp/Kotlin** |
| `ImageFetcher.java` | 图片下载 → data URI：纯 Java（HttpURLConnection）、Cookie 依赖注入、UA/Referer、**魔数校验**（jpeg/png/gif/webp）、大小上限、LRU 缓存；失败一律 null + WARN（不抛异常）。语义照一代同名类，传输层从 okhttp 换成 HttpURLConnection |
| `AgentConfig.java` | 读 agent 自己的 `cache/cx-config.json`（api_url/api_key/model/effort/prompt_tpl/q_len） |
| `AgentCore.java` | 编排：`detect` 格式 → `buildBody`（或自定义模板）→ HTTP → `parseResponse`；**图片题**走 `ask(cfg, questionJson, withImages)`（收集/下载/注入 image part，见下文「图片题（vision）」）。两参重载保持 stage 1 行为不变 |
| `Main.java` | 设备冒烟入口（app_process 跑，验证 prompt+client+HTTP 闭环） |

## 构建

```powershell
python agent/tools/build_core.py
# 产物：agent/core/out/agent-core.jar（内含 classes.dex）、out/classes、out/dex
# 也支持：--no-sync（不重跑 source sync）、--min-api 24、--emit-header
# 构建顺序：sync → 生成 SystemPrompt.java → 生成 AnswerAssets.kt → 生成 AnswerFlowAssets.kt
#          → kotlinc（.kt → out/classes）→ javac（.java，classpath 含 out/classes）
#          → d8（classes + jsoup.jar + kotlin-stdlib.jar → classes.dex）→ 打 jar
```

依赖：

- JDK（17 实测可用）+ Android SDK 的 `android.jar` / `d8`（build-tools）；
- 仓库内的 `libs/jsoup-1.17.2.jar`（读题 parser 用，随仓库提交；缺了构建会直接报错）；
- **Kotlin 工具链**（不引 Gradle，见下）。

SDK 定位顺序：`ANDROID_HOME`/`ANDROID_SDK_ROOT` → `local.properties` 的 `sdk.dir`
→ `%LOCALAPPDATA%\Android\Sdk` → `D:\Android\SDK` → `C:\Android\Sdk`。

### Kotlin 编译链（不引 Gradle）

`agent/core/src/**/*.kt` 由 `java -cp <kotlin-compiler-embeddable.jar;...> org.jetbrains.kotlin.cli.jvm.K2JVMCompiler`
直接编译（`-jvm-target 1.8`、`-no-stdlib` + 显式 `-classpath android.jar;jsoup;kotlin-stdlib`），
`build_core.py` 自动定位工具链，顺序：

1. `KOTLIN_HOME` → 指向 kotlinc 解压目录（`lib/` 下有 `kotlin-compiler.jar`、`kotlin-stdlib.jar`…），最推荐；
2. `KOTLIN_COMPILER_JAR` / `KOTLIN_STDLIB_JAR` 直接指 jar（其余依赖从 Gradle 缓存补）；
3. `%USERPROFILE%\.gradle\caches\modules-2\files-2.1`：挑一个 `kotlin-compiler-embeddable` +
   同版本 `kotlin-stdlib` + `kotlin-reflect` 都齐的最高版本（Android 工程跑过一次 Gradle 构建通常就有）。

实测（本机）：`kotlinc-jvm 2.2.20 (JRE 17.0.18+8)`、`kotlin-stdlib-2.2.20.jar`
（全部来自 Gradle 缓存）。构建输出会打印编译器版本 / stdlib 路径 / 工具链来源，以及
**dex 与 jar 的大小变化**。

**哪些 jar 进 dex、哪些只给编译器进程**（这条别搞反，是注入进程稳定性的一部分）：

| jar | 进 dex？ | 用途 |
|---|---|---|
| `kotlin-stdlib-*.jar` | **是**（唯一的 Kotlin 输入） | Kotlin 运行期标准库（注入进程只有一个 IMDCL，没有第二个 classloader 找它） |
| `kotlin-compiler-embeddable-*.jar` | 否 | 构建期的编译器本体 |
| `kotlin-reflect-*.jar` | **绝不**（AGENTS.md 铁律） | 只给编译器的 java 进程；进了 dex 会让注入进程闪退（宿主资源遮蔽 → `AssertionError`，`catch (Exception)` 兜不住） |
| `kotlinx-coroutines-core-jvm-*.jar`、`annotations-*.jar` | 否 | 只给编译器的 java 进程（K2 编译器自己要用，不是我们代码的依赖） |

所以 `agent/core/src/**/*.kt` 里**只能写 stdlib + org.json**，不许 `import kotlinx.coroutines.*` /
`kotlin.reflect.*` 等。dex 侧可以这样验（`dexdump` 输出里没有 `kotlin/reflect/jvm|full` 的类
= 没打进 kotlin-reflect，只有 stdlib 自带的 `kotlin.reflect.KClass` 这类接口）：

```powershell
D:\Android\SDK\build-tools\36.1.0\dexdump.exe agent/core/out/dex/classes.dex | Select-String 'kotlin/reflect/(jvm|full)/'
```

闸门（检查抄过来的源码/资产是否与一代漂移）：

```powershell
python agent/tools/sync_core_sources.py --check   # 期望 RESULT: PASS
python agent/tools/gen_answer_js.py --check       # 期望 RESULT: PASS（作答 JS 资产与一代 ModuleMain 一致）
python agent/tools/gen_flow_js.py --check         # 期望 RESULT: PASS（流程 JS 资产一致 + 片段 provenance + 无漏抽独立流程块）
python agent/tools/gen_answer_assets.py --check   # 期望 RESULT: PASS（生成的 AnswerAssets.kt 是否最新）
python agent/tools/gen_flow_assets.py --check     # 期望 RESULT: PASS（生成的 AnswerFlowAssets.kt 是否最新；`x-` 元数据键不生成代码）
python agent/tools/test_parser_jvm.py             # 期望 RESULT: PASS（桌面 JVM 跑读题 parser，不依赖设备）
python agent/tools/test_answer_scripts_jvm.py     # 期望 RESULT: PASS（桌面 JVM 跑 AnswerScripts + node --check）
python agent/tools/test_flow_jvm.py               # 期望 RESULT: PASS（桌面 JVM 跑 AnswerFlow + node --check）
python agent/tools/test_chapter_flow_jvm.py       # 期望 RESULT: PASS（章节测验语料 + switch/save 业务流；语料缺失时 WARN 跳过语料段）
python agent/tools/test_vision_jvm.py             # 期望 RESULT: PASS（桌面 JVM + 本地 HTTP server 验图片下载与三种格式的图片请求体）
# 也可传真实页面 HTML 观察解析结果（只打印、不断言）：
python agent/tools/test_parser_jvm.py <page.html>...
```

## 设备冒烟（stage 1，不走超星进程）

```powershell
# 1. 把构建产物、配置、样例题推到设备（config 用 agent 自己的 cx-config.json；
#    设备上在 /data/data/com.chaoxing.mobile/cache/cx-config.json）
adb shell "mkdir -p /data/local/tmp/cx-agent-core"
adb push agent/core/out/agent-core.jar /data/local/tmp/cx-agent-core/agent-core.jar
adb shell "su -c 'cp /data/data/com.chaoxing.mobile/cache/cx-config.json /sdcard/cx-config.json'"
adb pull /sdcard/cx-config.json agent/core/out/cx-config.json
adb push agent/core/out/cx-config.json /data/local/tmp/cx-agent-core/config.json
adb push agent/core/out/question.json  /data/local/tmp/cx-agent-core/question.json

# 2. 用 app_process 跑（shell uid；只验证 prompt/client/HTTP）
adb shell "cd /data/local/tmp/cx-agent-core && app_process -Djava.class.path=agent-core.jar /system/bin cxagent.core.Main config.json question.json result.txt"

# 3. 看输出：HTTP=200 + CONTENT 是 {"type":..., "answer":...} 即通过
adb shell "cat /data/local/tmp/cx-agent-core/result.txt"
```

样例题（`question.json`，一代契约）：

```json
{"question_type":"single_choice","type_cn":"单选题","stem":"1+1=?","options":[{"key":"A","text":"1"},{"key":"B","text":"2"},{"key":"C","text":"3"},{"key":"D","text":"4"}]}
```

## 已接入 zygisk（stage 2，2026-10-28 真机验证）

`python agent/tools/build_core.py --emit-header` 会把 dex 生成为
`agent/zygisk/src/cx_dex_core.h`（生成物，`.gitignore` 忽略；`agent/build.sh` 会自动跑这一步）。
zygisk 壳在超星进程里用第二个 `InMemoryDexClassLoader` 装载 `cxagent.core.AgentBridge`，
触发协议：

```
写 /data/data/com.chaoxing.mobile/cache/cx-trigger，内容是：
#CORETEST
{"question_type":"single_choice","type_cn":"单选题","stem":"1+1=?","options":[...]}
```

- 第二行起是一代契约的题目 JSON；不带题目则用内置 1+1 样例题；
- 结果看 `adb logcat -s cx-agent`（`CORE RESULT`）和 `cache/cx-core.log`；
- 实测（75a0ad，重启后注入 chaoxing pid 17917）：`agent-core 已装载（IMDCL，35288 字节）`
  → `HTTP=200`；single → `{"type":"single_choice","answer":[2]}`、
  fill_blank → `{"type":"fill_blank","answer":["北京","2"]}`。
  ⚠️ 那是**只有 stage 1/2 类**时的 dex（35288 字节）。加入读题 parser + jsoup 之后
  dex 变成 **423420 字节**、`agent-core.jar` 187972 字节；**接入 Kotlin 之后**（kotlin-stdlib
  一起进 dex）是 dex **2855292 字节**、`agent-core.jar` 917983 字节（+2431872 字节，x6.74）。
  日志里的字节数变了是正常的，C 壳那份 `cx_dex_core.h` 需要重新 `--emit-header`
  （`agent/build.sh` 会做；dex 变大后这个头文件也变大）。
  ⚠️ 2855292 字节是**只有 stage 1/2/3a + AnswerScripts（12 个资产）**、还没接 C 壳触发的版本。
  **接入图片题（vision）之后**（`ImageFetcher` + `AgentCore` 图片收集 + `AgentBridge.askWithImages`）
  dex 是 **2876796 字节**、`agent-core.jar` **928291 字节**（相对上一轮 +10452 / +4054，
  2026-10-30 构建）。C 壳的 `cx_dex_core.h` 需重新 `--emit-header`（`agent/build.sh` 会做）。
  **接入作答后流程（AnswerFlow + flow 资产）之后** dex 是 **2885988 字节**、
  `agent-core.jar` **931262 字节**（相对上一轮 +9192 / +2971，2026-10-30 构建；
  dex 增量主要是 `AnswerFlow` 的字符串扫描/JSON 填充代码 + 357 字符的 auto-next JS 常量）。

## 读题 parser：HTML → 题目 JSON

`QuestionParser`（源码抄自一代 `ModuleMain` 的纯解析方法，行号见文件头注释）只做
"HTML → 第一道题的结构化 JSON"，**不发请求、不下载图片/音频、不做 OCR**：
听力题只取音频 `objectid`/`filename`，图片题只取 `img src` 的 URL。
（图片 URL 的**下载**在 `AgentCore` 的 vision 路径里，见下节「图片题（vision）」——
parser 与下载刻意分层：解析不碰网络，才能用桌面 JVM 闸门单独验。）

Java 侧入口（`AgentBridge`，public，给 JNI 调）：

```java
String json = AgentBridge.parseHtml(html);   // 失败/异常都不抛，返回字符串
```

返回两种 JSON 信封 + 一种异常串（**键顺序不保证** —— `org.json` 的 `JSONObject` 底层是 `HashMap`，
按 key 读，别按位置/顺序解析）：

```json
{"ok":true,"mode":"考试","containerCount":1,"question":{"index":1,"stem":"1+1=?","type_cn":"单选题","question_type":"single_choice","options":[{"key":"A","text":"1"}],"is_exam_mode":true}}
{"ok":false,"reason":"未找到题目容器（章节测验:0 考试:0 随堂练习:0 作业:0 公网课程:0）"}
"FAILED: java.lang.Throwable..."
```

模式判定与一代一致（`ModuleMain.java:7124-7199`）：先数五种容器
（`div.Py-mian1.singleQuesId` 章节测验 / `div.singleQuesId.ans-cc-exam` 考试 /
`form#submitTest` 公网课程 / `div.answer-item` 随堂练习 / `div.wid750.singleQuesId, div.pad30` 作业），
按 章节测验 → 考试 → 公网课程 → 随堂练习（`quizCount >= homeworkCount`）→ 作业 的优先级取一个模式，
然后**只解析第一个容器**，走一代那条解析器回退链（章节测验/随堂练习/作业 失败时回退考试解析器，
作业最后再回退随堂练习解析器）。

⚠️ C 壳侧的 `#PARSEHTML` 触发协议由 Lead 在 `agent/zygisk/src/main.cpp` 里接（不在本目录范围内）。

## 图片题（vision）：图片下载 → data URI → image part

一条只在**主动要求**时才走的支路：`AgentCore.ask(cfg, questionJson, withImages=true)`。
老的 `ask(cfg, questionJson)`（2 参）**完全不变**（不碰图片、题面里 URL 原样发）。

```java
// AgentBridge（public，给 C 壳 JNI 调）：withImages 是"调用方意愿"
String raw = AgentBridge.askWithImages(configPath, questionJson, withImages);
// 返回约定与 ask 完全一致："HTTP=<code>\n<content>" / "FAILED: ..."（跨 JNI 不抛异常）
```

C 壳已有配置项 `vision`（`agent/zygisk/src/cx_config.h` 的 `cxConfig.vision`，KSU WebUI 写
`cx-config.json`）；**接法**就是把 `aiCfg.vision` 当第三个参数传进来（`main.cpp` 属 Lead 范围，
本目录只提供 Java 入口）。`withImages=false` 时行为等价于旧 `ask`。

### 数据流

```text
questionJson（裸题目对象，或 parseHtml 的 {"ok":true,...,"question":{...}} 信封）
  └─ 收集 URL：question.stem_images[]（题干图，JSON 数组）
               + question.options[].images（选项图；QuestionParser 给的是“JSON 数组的字符串”，
                 此处两种形态都认）→ 按出现顺序去重
       └─ 最多 4 张（DEFAULT_MAX_IMAGES；题干图在前、选项图在后）
            └─ ImageFetcher.fetchDataUri(url, 10s, 3MB) —— 逐张下载成 data:image/...;base64,...
                 └─ UniversalAiClient.Img.b64(dataUri) 塞进 Req.images
                      └─ UniversalAiClient.buildBody（或 CustomBodyTemplate）按格式生成 image part
```

- **三种格式的 image part 全部由 `UniversalAiClient` 已有逻辑生成**，本目录不重复实现：
  Chat `{"type":"image_url","image_url":{"url":dataURI}}`；
  Responses `{"type":"input_image","image_url":dataURI}`（`image_url` 是**字符串**）；
  Anthropic `{"type":"image","source":{"type":"base64","media_type":...,"data":...}}`。
- **自定义请求体模板**（`prompt_tpl`）里写 `{{images}}`（数组位置）即可注入 image part；
  `{{image_url}}` 是"原始链接"占位符，而本链路统一下载成 base64（超星图要登录态，直传 URL
  模型端多半取不到）⇒ 只写 `{{image_url}}` 会渲染成空串，此时会打 WARN。模板完全没写占位符时
  图片不发（同样打 WARN，不静默丢）。
- **题里有图就剥掉文本里的图片字段**（`stem_images` / 选项 `images`）：图已经作为 image part
  单独发送（或全失败降级）；把无用 URL 留在题面里会误导模型（一代 2026-10-16 的教训：
  模型/用户都以为"图已经给了"）。**只在 3 参入口 + 题里确实有图时**才剥，2 参老路径不动。
- 并发/线程：`ask` 里最多 N 次 HTTP 下载（每张最多 10s），**调用方必须在后台线程**
  （C 壳的 `#CORETEST`/`#AI2` 都跑在 poller 线程，不在主线程）。

### ImageFetcher（`src/cxagent/core/ImageFetcher.java`，纯 Java）

语义照一代 `app/.../xposed/ImageFetcher.java`（Cookie 依赖注入、UA/Referer、MIME 判定），
但传输层换成 **HttpURLConnection**（dex 不引 okhttp），并补了四道判据：

| 项 | 规则 |
|---|---|
| 返回 | 成功 `data:<mime>;base64,<...>`；失败/非图片/超限/异常一律 `null` + `Log.w`（**从不抛异常**） |
| 校验 | HTTP 2xx → 大小上限 → **文件魔数**（jpeg/png/gif/webp）。MIME 以魔数为准、content-type 只进 WARN 文案：超星 403 错误页常回 `image/*`/`text/html` 的 HTML |
| 大小 | `maxBytes`（`AgentCore` 传 3 MB）。先看 Content-Length，**再在流式读取时逐块累加**（防"声明很小、实际很大"）；超限立即放弃 |
| 超时 | `timeoutSec`（`AgentCore` 传 10s）同时用于 connect/read；≤0 用 10、>60 夹到 60 |
| Cookie | `setCookieProvider(...)` 依赖注入。`AgentBridge` 首次 `askWithImages` 时接上**超星进程的 `android.webkit.CookieManager`**（超星图多在登录态后，裸连常 403）；`ImageFetcher` 本身不碰 Android（除 `Log`），所以能桌面测 |
| 其它头 | `User-Agent` + 同站 `Referer`（`https://mooc1-api.chaoxing.com/`，与一代一致）；跟随 302 |
| 缓存 | 成功结果进 **LRU**：最多 20 条、总字节预算 8 MB（只按条数限的话最坏 20×3MB 会顶爆宿主内存）；失败不缓存 |
| 直通 | 已是 `data:` 开头的地址原样返回（不再发一次网络） |

### 字段形态（QuestionParser 的真实输出）

```json
{"question_type":"single_choice","stem":"看图选答案",
 "stem_images":["https://p.ananas.chaoxing.com/xxx.jpg"],
 "options":[{"key":"A","text":"","images":"[\"https://.../a.jpg\"]"}]}
```

⚠️ `options[].images` 是**字符串**（内容是 JSON 数组），不是数组本身 —— 这是 `QuestionParser`
按一代写法 `new JSONArray(urls).toString()` 存进去的；`AgentCore.addImageUrls` 对"数组 /
JSON 数组字符串 / 单个 URL"三种形态都做兼容。

### 日志（logcat `-s cx-agent-core`，排查用）

| 场景 | 日志 |
|---|---|
| 成功（下载了几张） | `图片：下载 N/M 张（共 X 字节）`（N=成功数，M=本次尝试数；X=原始字节合计） |
| 题里图多于上限 | `图片：题目共 X 张，只取前 M 张` |
| 全部失败（降级） | `图片：M 张全部下载失败/不是图片，本题按纯文本发送（模型看不到图）` |
| 单张失败原因 | `ImageFetcher` 的 WARN：`HTTP 403` / `超过大小上限` / `非图片响应（content-type=...）` / `图片下载异常` |
| 模板没占位符 | `自定义请求体模板没有 {{images}}/{{image_url}} 占位符：N 张图不会随请求发送` |

### 限制（已知边界，别当 bug）

- **只有视觉模型看得到图**：`model` 必须支持 image part（如 gpt-4o / qwen-vl / deepseek-vl 等）。
  纯文本模型收到 image part 会 400 —— 所以 `withImages` 由调用方按配置开关决定，默认路径不带图。
- **最多 4 张**（`AgentCore.DEFAULT_MAX_IMAGES`）。一代的"一屏多图只发第一张"是 a11y 截屏链路的
  边界，本链路走 DOM 里的 URL，能带多张但仍限 4 张（token/流量）。
- **单张超时 10s、上限 3 MB**；超时/超限/非图片/403 都**跳过该张**，不重试。
- 题里没图 / JSON 解析失败 / 下载全失败 → **静默降级为纯文本**，HTTP/答题链不受影响。
- 每次调用最多 4 次图片下载 = 最坏 ~40s（后台线程）；C 壳的一次性触发有 60s busy 自愈兜底。
- 没接 OCR：不把图转文字；也没接"图片转 data URI 后走 a11y 截屏"那条链路。
- `img_max` **暂未做成配置项**（固定 4）。要做成可配置需要改 `AgentConfig`（当前不在本轮改动范围），
  或由 C 壳/WebUI 把张数传进 `AgentCore`；`vision` 开关本身 C 壳已有（见上）。

### 桌面闸门（`agent/tools/test_vision_jvm.py`，不依赖设备/外网/真实 AI）

```powershell
python agent/tools/test_vision_jvm.py     # 期望 RESULT: PASS（当前 40 项 JVM 断言 + 65 项 Python 断言）
```

- 起一个**本地 HTTP server**（随机端口）：提供 1x1 PNG（真实字节）、jpeg/gif/webp 魔数样本、
  404、HTML 错误页、超大图（有/无 Content-Length 两种）、302、要 Cookie/要 UA+Referer 的图；
  再收 POST 请求体并回**假 200 JSON**（三种格式各一份）——所以不碰真实供应商、不需要 API Key。
- 真 `org.json` + 仓库的 `android.util.Log` JVM 替身编译 `ImageFetcher` + `AgentCore` 等源码
  （`out/jvm-vision/`，生成物不入库），断言：
  - 下载成功 → data URI 前缀/MIME/base64 与 Python 侧逐字节一致（覆盖 base64 三种余数）；
  - 404 / 超限 / HTML 页 / 非 http(s) → null；302 / data URI 直通 / UA+Referer / Cookie 注入正确；
  - LRU 缓存（同 URL 第二次 server 计数不变）与 8 线程并发安全；
  - `AgentCore` 组装出的**请求体本身**：Chat/Responses/Anthropic 三种 image part 形状与顺序、
    system prompt/鉴权头、题面图片字段已剥离、最多 4 张、ok 信封形态、自定义模板 `{{images}}`、
    图片全失败降级、2 参老入口行为兼容；
  - 日志契约 `图片：下载 N/M 张（共 X 字节）` 与降级 WARN。

⚠️ **真机还没验**：本轮不 adb（按任务约定）。设备上需补的两条：① `#CORETEST` 带一道真图片题
（配置 `vision:1`）看 `图片：下载 N/4 张` + AI 答案是否真的看图；② 确认 `CookieManager` 注入
在超星进程里能拿到 cookie（日志里失败会退化成 `HTTP 403`，此时图片题按纯文本作答）。

## 作答 JS 编排层（AnswerScripts，Kotlin；桌面已验证）

stage 3b 的第一块：把一代抽出来的 12 个作答 JS 资产接成**可调用的一层** ——
输入 `(mode, type, paramsJson)`，输出一份参数已填好的 JS（可直接交给
`WebView.evaluateJavascript`）。**只做"选资产 + 填参数"，不发请求、不碰 DOM。**

### 资产链路（单一事实来源 = 仓库文件）

```text
app/.../ModuleMain.java 的字符串拼接块
  └─ gen_answer_js.py ──► agent/core/assets/answer/*.js + manifest.json        （入库）
                          └─ gen_answer_assets.py（构建期）──► out/gen/cxagent/core/AnswerAssets.kt
                                                                  └─ kotlinc ──► dex 里的 Kotlin 常量
```

- 改作答 JS 要改**一代源码**再跑 `gen_answer_js.py`（`--check` 是漂移闸门），不要手改资产；
- `AnswerAssets.kt` 由 `build_core.py` 自动生成，**不要手改**；manifest 里每个资产的 `params`
  就是占位符清单（占位符 = `__` + 参数名大写 + `__`，例如 `indicesJson` → `__INDICESJSON__`）。

### API

```java
// Java 侧（给 C 壳的 JNI 入口；AgentBridge 里）
String js = AgentBridge.buildAnswerJs(mode, type, paramsJson);   // 签名见下
```

```kotlin
// Kotlin 侧
AnswerScripts.build("exam", "multi_choice", "{\"indicesJson\":\"[2,4]\",\"currentQuestionIndex\":0}")
AnswerScripts.buildForAsset("11708_chapter_exam_quiz__single.js", paramsJson)  // 已知资产名时
AnswerScripts.assetNames()                                                    // 12 个资产名（manifest 顺序）

// #AI2 用的回答归一化（见下节）：展开 = {"mode","type","params"} / {"error":"..."}
AnswerScripts.plan("", "", questionParserEnvelope, agentBridgeAskReturnText)
```

`mode`：`exam` / `homework` / `chapter` / `quiz` / `public`（也接受中文
`考试`/`作业`/`章节测验`/`随堂练习`/`公网课程`，大小写不敏感）。`type` 见下表。

返回：填好参数的 JS；没有匹配 → `"NO_ASSET:<mode>/<type>"`；参数不是合法 JSON 对象时
`AgentBridge.buildAnswerJs` 包成 `"FAILED: ..."`（跨 JNI 不抛异常，与 `ask`/`parseHtml` 一致）。

C 壳用的 JNI 签名（`GetStaticMethodID`）：

```text
cxagent.core.AgentBridge.buildAnswerJs
(Ljava/lang/String;Ljava/lang/String;Ljava/lang/String;)Ljava/lang/String;
```

### 资产映射表（`AnswerScripts.kt` 的 RULES）

| type | 资产 | 说明 |
|---|---|---|
| `single_choice` | `11559_chapter_exam_public_quiz__single_judge.js` | `selectedIndex`；章节测验/考试/公网课程/随堂/作业全分支（2026-10-29 补，见下） |
| `multi_choice` | `11708_chapter_exam_quiz__single.js` | `indicesJson` 数组 → `targetIndices`；章节测验/考试/随堂/作业分支 |
| `true_false` | `11890_chapter_exam_public_quiz__single_judge.js` | `selectedIndex`；含公网课程分支 |
| `fill_blank` | `12125_chapter_quiz__single_blank_short.js` | `answersJson` 数组 + `currentQuestionIndex` |
| `short_answer` | `12440_quiz__short.js` | `answersJson`；随堂 + 考试/作业编辑器回退 |
| `reading_comprehension` | `12013_homework__multi_single_judge.js` | `rcAnswersJson` |
| `cloze` | `12365_homework__blank_cloze.js` | `clozeAnswersJson` |
| `matching` | `12629_homework__matching.js` | `matchAnswersJson` |
| `sorting` | `12668_homework__matching.js` | `sortAnswersJson` |
| `listening` / `shared_options` | `12708_homework__single_cloze.js` | `subAnswersJson` |
| `accounting_entry` | `12769_homework__misc.js` | `answersJson` |
| `fallback` / `select_first_option` / `default` | `13436_exam__single_judge.js` | 一代 `selectFirstOption()` 兜底（点第一个选项）。**不自动兜底**：未知题型返回 NO_ASSET，由 C 壳决定 |

映射是 `type × 5 个 mode` 全展开的：一代 `ModuleMain.executeAnswerForQuestion(...)` 的
`switch (type)` 只按题型分派，页面模式是 JS 自己在页面里判（`isChapterTest`/`isExamMode`/…）；
未知 mode 直接 `NO_ASSET:...`，将来某个模式要换专用资产时在 RULES 里加一条覆盖即可。

**`single_choice` 资产是 2026-10-29 补的**（之前只能 `NO_ASSET`）：一代 11559 行那段单选 JS
的拼接中间夹了一行 Java 注释（`// iframe穿透查找章节测验容器`），老版 `extract_js()` 遇到
非"字符串/加号"就提前结束，只抽到 107 字符（< 400 被阈值过滤掉）。修好的抽取器会**跳过
拼接块里的 Java 行注释/块注释**（不把注释文字拼进 JS），于是这段被完整抽出为
`11559_chapter_exam_public_quiz__single_judge.js`（源行 11559、5670 字符、params
`selectedIndex`/`currentQuestionIndex`），并映射到 `single_choice` 的 5 个 mode。

> ⚠️ 资产名后缀由 `gen_answer_js.py` 的 `guess_kind()` 按内容猜，和真实题型不一定字面一致
> （11559 和 11890 的名字都带 `single_judge`，因为都含 `singleQuesId`/`judgeoption` 字样）；
> **以 `AnswerScripts.kt` 的 RULES 映射为准**，别按文件名推断题型。

### 参数契约（`paramsJson`）

| 值 | 行为 | 例子 |
|---|---|---|
| 字符串 | **原样**插入（调用方给的就是 JS 字面量片段） | `{"indicesJson": "[2,4]"}` → `var targetIndices = [2,4];` |
| 数字/布尔 | `toString()` | `{"currentQuestionIndex": 0}` → `var questionIndex = 0;` |
| 没提供 | 安全默认：`*Json` → `[]`、`*Index`/`*Indices` → `0`、其它 → `""` | |
| 键名 | 大小写不敏感（内部统一转大写匹配占位符） | `INDICESJSON` 也行 |
| 不是 JSON 对象 | 抛 `IllegalArgumentException`（不静默按空参数处理） | `"not-json"` / `"[]"` |

返回值里**不会**留下未替换的 `__X__`（manifest 漏声明的占位符也会按名字补默认）。

### 桌面闸门

```powershell
python agent/tools/test_answer_scripts_jvm.py     # 期望 RESULT: PASS
# 它做：
#  - 真 org.json + kotlin-stdlib 在 JVM 上编 AnswerAssets（生成的）+ AnswerScripts + TestCase 并跑；
#  - 每个资产的 JS 文本/params 与仓库 manifest+*.js 一致（生成物没漂移）；
#  - 每个资产按 manifest 参数样例、空参数各填一次：__X__ 占位符必须 0 个；
#  - exam/multi_choice 输出含 targetIndices；字符串原样/数字 toString/缺省默认值语义；
#  - single_choice 不再 NO_ASSET：5 个 mode 都映射到 `11559_...`，填参后含 `.singleoption`；
#  - 未知 mode/type -> NO_ASSET:<mode>/<type>；坏 paramsJson 抛异常；
#  - plan()（#AI2 归一化）：考试单选(字母 A->1)、多选(乱序去重)、判断、填空多空、简答纯文本、
#    ```json 围栏、AI 缺 type 回落 question_type、4 参提示兜底、纯文本单/多选兜底；
#    每个成功 plan 的 params 再喂 build()，断言能生成合法 JS 且无 __X__ 残留；
#    失败路径（FAILED:/HTTP 非 200/空正文/取不到答案/未知题型/坏信封/空入参）一律 {"error":...}；
#  - C 侧纯逻辑判据（Python 镜像 + main.cpp 判据串对齐）：#ANSWERJS 多 WebView 回执判据
#    （已选/已填/AI作答/selected vs 未找到/no_/无/null/异常/JSERR）、#AI2 AI 网络错误分类
#    （UnknownHostException/SocketTimeoutException/ConnectException/Unable to resolve host）；
#    另断言聚合落盘路径/JSON 字段/挂点/单行汇总日志/"先落盘 cx-ai.txt 再分类"等接线。
#  - 每个填好的输出再跑 `node --check`（node 不在时 WARN 跳过）。
```

C 壳（`main.cpp`）本身不在这个 Python 闸门里编译，验收时单独跑宿主 NDK 语法检查：

```powershell
# 期望 exit 0（只有 ai_pipeline.h 的既有 -Wformat-extra-args warning；不改那个文件）
& "$env:NDK\toolchains\llvm\prebuilt\windows-x86_64\bin\aarch64-linux-android24-clang++.cmd" `
  -std=c++17 -fsyntax-only -Iagent/zygisk/src agent/zygisk/src/main.cpp
```

## 作答后业务流程（AnswerFlow；翻题 / 章节测验子题切换 / 保存）

stage 3b 的第二块：把一代「作答之后」的模式业务流接成**可调用的一层** ——
输入 `mode`，输出一份可直接交给 `WebView.evaluateJavascript` 的 JS。**只做"选资产 + 填参数"**，
不发请求、不碰 DOM；翻题/保存/切子题的时机由 C 壳决定（`#NEXTJS` 已接，`#CHAPTER` 待接，见文末）。

### 一代的真实情况（决定 API 语义，别按"应该有"去补）

| 用途 | 一代有没有独立 JS | 证据 | 本层行为 |
|---|---|---|---|
| `next` 翻题 | **有整块**：`ModuleMain.autoClickNextQuestion()`（源行 7321-7328、357 字符）依次点 `#nextQuestion` → `#topreview2` → `[onclick*=getTheNextQuestion]`；**5 种页面模式共用** | `assets/flow/next_question.js`（manifest 记 source 行号/字符数） | 5 模式（含中文别名）都返回这段 JS |
| `switch_sub` 子题切换 | **有片段**（但只对复合题型）：阅读理解作答 JS 循环里的 swiper 切换 5 条语句（源行 12022-12026、341 字符，`i` → `__INDEX__`） | `assets/flow/chapter_switch.js`（`x-fragment`/`x-provenance`；逐字切片 + 还原校验） | **只有 `chapter`** 返回填好 index 的片段；其它 4 模式 `NO_FLOW:<mode>` |
| `save` 保存 | **没有**：保存内嵌在作答 JS 里（普通题型写 hidden input + `dispatchEvent(change)`；阅读理解的 `readComprehensionSetAnswer(qid)`；连线/排序的 `connLineSetAnswer`/`sortQuestionSetAnswer`） | `assets/answer/` 的作答资产 + `assets/flow/manifest.json` 的 `x-embedded.save.chapter`（记录宿主作答资产/源行） | `NO_FLOW:<mode>`（保存已由作答 JS 自己完成） |

**片段抽取规则**（`gen_flow_js.py` 的 `FLOW_FRAGMENTS`；这是唯一的"从作答 JS 里取一段"的口子）：
逐字切片一代 Java 字符串拼接里连续的若干条语句（不增删一个字符）+ **只允许把 JS 循环变量
参数化**（`i` → `__INDEX__`）+ **provenance 逆还原校验**（`__INDEX__` → `i` 必须逐字节等于
源码切片，`--check` 每次跑）；**不写 wrapper、不补新语句**。`chapter_switch.js` 因此是
"语句序列片段"（不是 `(function(){…})()` 整块）。

**为什么普通章节测验也要这个片段**：两份真实语料（`章节测验 选择多选` / `章节测验 填空`）都是
**单页内联全部子题**（`div.Py-mian1.singleQuesId` ×8/×10，无 swiper/readListNav）—— 子题定位
本来靠作答 JS 的参数 `currentQuestionIndex`（`ctContainers[questionIndex]`），所以该片段对普通
题型是**无害 no-op**（jQuery 空集）；只有章节测验里出现复合题型（阅读理解 swiper 子题）时，
它才真的切换可见子题。完形/听力用的是 `style.display` 版本（实现不同，记录在
`x-embedded.switch_sub.also_embedded_in`，未抽）。

**保存为什么不抽**：逐子题保存只有阅读理解的 `if (qid && typeof readComprehensionSetAnswer ===
'function') readComprehensionSetAnswer(qid);`，`qid` 来自循环上游 —— 抽成独立 flow 资产必须补
`__QID__` 参数/handler wrapper = 手写第二套 JS（违反铁律）。按任务 fallback 记进 manifest
`x-embedded.save.chapter`，`AnswerFlow.save()` 维持 `NO_FLOW`。**后续方案（需 Lead 决定）**：
允许"参数化 wrapper"后从作答资产切出，或 C 壳把 `qid` 当参数传给 `saveJs`。

`gen_flow_js.py --check` 的**漏抽审计**仍保证：将来一代真出现独立流程块时闸门会红
（流程标识出现在既不是 flow 资产、也不在 `assets/answer/manifest.json` 里的块 → FAIL）。

### 资产链路（单一事实来源 = 仓库文件）

```text
app/.../ModuleMain.java 的字符串拼接块
  └─ gen_flow_js.py ──► agent/core/assets/flow/*.js + manifest.json        （入库）
                        └─ gen_flow_assets.py（构建期）──► out/gen/cxagent/core/AnswerFlowAssets.kt
                                                              └─ kotlinc ──► dex 里的 Kotlin 常量
```

- 改流程 JS 要改**一代源码**再跑 `gen_flow_js.py`（`--check` 是漂移闸门），不要手改资产
  （片段资产手改一定过不了 provenance 逆还原）；
- `AnswerFlowAssets.kt` 由 `build_core.py` 自动生成，**不要手改**；manifest 的 `kind`
  （`next`/`save`/`switch_sub`）与 `modes`（适用页面模式）是 Kotlin 选资产的唯一依据 ——
  将来抽到 save/switch_sub 资产**不用改 Kotlin**，补 `gen_flow_js.py` 的 spec + manifest 即可；
- manifest 里 `x-` 前缀的顶层键是**元数据**（`x-embedded`：内嵌在作答资产里的流程记录），
  不是资产文件，`gen_flow_assets.py` / Kotlin 生成物都跳过它（不占 dex）。

### API

```kotlin
// Kotlin 侧
AnswerFlow.next("exam")                            // 自动下一题 JS（5 模式通用）
AnswerFlow.save("homework")                        // "NO_FLOW:homework"（保存内嵌在作答 JS）
AnswerFlow.switchSubQuestion("chapter", "2")       // 章节测验子题切换片段（__INDEX__ -> 2）
AnswerFlow.switchSubQuestion("章节测验", "3")      // 中文 mode -> 同一片段（eq(3)）；其它模式 NO_FLOW
AnswerFlow.buildForAsset("next_question.js", null) // 已知资产名时（调试/排查）
AnswerFlow.fillJs("var i=__INDEX__;", "{\"index\":2}")   // -> "var i=2;"（参数契约单测入口）
AnswerFlow.assetNames()                            // flow 资产名（manifest 顺序）
```

```java
// Java 侧（给 C 壳的 JNI 入口；AgentBridge 里）
String js = AgentBridge.nextJs(mode);
String js = AgentBridge.saveJs(mode);
String js = AgentBridge.switchSubJs(mode, index);
```

`next` 的返回值可直接 `evaluateJavascript`；没有对应资产 → `"NO_FLOW:<规范化 mode>"`
（`mode` 为空时是 `"NO_FLOW:"`）—— 这是**明确语义**，C 壳看到前缀就别派发，别当异常。
内部异常被 `AgentBridge` 包成 `"FAILED: ..."`（跨 JNI 不抛，与 `ask`/`parseHtml` 一致）。

C 壳用的 JNI 签名（`GetStaticMethodID`，**还没接**，见「状态与 TODO」）：

```text
cxagent.core.AgentBridge.nextJs      (Ljava/lang/String;)Ljava/lang/String;
cxagent.core.AgentBridge.saveJs      (Ljava/lang/String;)Ljava/lang/String;
cxagent.core.AgentBridge.switchSubJs (Ljava/lang/String;Ljava/lang/String;)Ljava/lang/String;
```

### 参数契约（`paramsJson`）

| 值 | 行为 | 例子 |
|---|---|---|
| 数字/布尔 | **原样**插入 | `{"index":2}` → `__INDEX__` 变成 `2` |
| 字符串 | **JSON 转义后带引号**插入（占位符替换的是"一代 Java 表达式"的位置，字符串要自带 JS 字面量引号） | `{"name":"a\"b"}` → `"a\"b"` |
| 没提供 | 安全默认：`*Json` → `[]`、`*Index`/`*Indices`/`*Count`/`*Num` → `0`、其它 → `""` | `switchSubQuestion(mode, null)` 时 `__INDEX__` → `0` |
| 键名 | 大小写不敏感（内部统一转大写匹配占位符） | `INDEX` 也行 |
| 不是 JSON 对象 | 抛 `IllegalArgumentException`（不静默按空参数处理） | `"not-json"` / `"[]"` |

返回值里**不会**留下未替换的 `__X__`（manifest 漏声明的占位符也会按名字补默认）。
⚠️ 与作答 JS 的参数契约**不同**：`AnswerScripts` 的字符串参数是"原样插入的 JS 片段"，
`AnswerFlow` 的字符串参数是"数据"，由本层负责 JSON 转义 + 加引号（两种语义各有用途，别混）。

### 桌面闸门

```powershell
python agent/tools/test_flow_jvm.py     # 期望 RESULT: PASS（当前 101 项真资产 + 117 项 fixture JVM 断言 + 98 项 Python 断言 + 16/17 个 node --check）
# - gen_flow_js.py --check（资产与一代逐字节一致 + 片段 provenance + 漏抽审计）；
# - 真 org.json + android.util.Log JVM 替身跑 AnswerFlow：5 模式中/英文 next 都是同一段
#   一代 auto-next JS、输出无 __X__；switchSubQuestion 只有 chapter 有资产（填参后逐字节 =
#   "资产里的 __INDEX__ 换成 2"），其它 4 模式明确 NO_FLOW；save 对所有模式明确 NO_FLOW；
# - **fixture 分支**（临时资产只写 out/，不入库/不进 dex）：fixture 的 save/全模式 switch_sub
#   排最前，验证"有 save 资产 / 全模式 switch_sub 资产时"选资产与 index 填充都按契约工作
#   （与仓库里的 chapter-only 片段形态解耦；缺省 index 填 0）；
# - 参数填充契约：数字原样 / 字符串 JSON 转义 / 缺省 0/""/*Json->[] / 绝不残留 __X__ / 坏参数抛异常；
# - buildForAsset 与仓库 .js 逐字节一致（无参资产）；未知 mode/资产名 -> NO_FLOW；
# - 每个填好的 JS 写文件跑 node --check（真资产 + fixture 两轮）；
# - Python 侧独立 provenance 复核（现解一代 Java 字面量 -> __INDEX__ 还原成 i -> 逐字节比）；
# - 接线断言：AgentBridge 新入口 + 现有签名未破坏、build_core.py 在 kotlinc 前生成 flow 资产、
#   README 的 #NEXTJS 锚点。

python agent/tools/test_chapter_flow_jvm.py   # 期望 RESULT: PASS（36 项资产/契约 + 72 项语料 + 24 项 JVM + 4 个 node --check）
# 见上文「章节测验子题切换/保存」；语料目录不存在时只 WARN 跳过语料段。
```

### 与 C 壳的边界（`#NEXTJS` 已接；`#CHAPTER switch <index>` 待接）

C 壳 `main.cpp` 的链路：作答完成 → `#NEXTJS` 一次性触发（`g_busy=0`，不占 AI 流水锁）→
mode 取值顺序 = **触发文件第二行**（`#NEXTJS\nhomework`，调试用）> `cache/cx-answer.json` 的 `mode`
（与 `#ANSWERJS` 同一份极简解析）→ `AgentBridge.nextJs(mode)` → 写 `g_jsPayload` → 主线程派发。
`NO_FLOW:`/`FAILED:` 前缀只 WARN 不派发（`saveJs` 现在永远是 `NO_FLOW:` 属**预期**；
`switchSubJs` 只有 `chapter` 有 JS，其它模式 `NO_FLOW:` 也属预期）；
派发回执复用 `#ANSWERJS` 的多 WebView 聚合（`cache/cx-answer-result.json`；`next_question.js` /
`chapter_switch.js` 无返回值 → 回执 `null` 计入 ignored、`ok=false` 属预期，不代表动作失败）。

**待接（`main.cpp` 属 Lead 范围）：`#CHAPTER switch <index>` 建议实现**

```text
触发文件： "#CHAPTER switch 2"（第二行可放 mode，缺省 chapter；<index> = 子题序号，从 0 起）
→ 触发文件第三行（可选）> "chapter"
→ AgentBridge.switchSubJs(mode, index) → 非 NO_FLOW:/FAILED: 才写 g_jsPayload → 主线程派发
→ 日志：CHAPTER：mode=… index=… js=… 字节；NO_FLOW:/FAILED: 只 WARN 不派发
```

用途与限制：只对**复合题型**（章节测验页里出现阅读理解 swiper 子题）真的切换可见子题；
普通章节测验题型（单/多选/判断/填空）页面无 swiper，派发它是无害 no-op —— 那类页面的"子题
切换"本来就是作答 JS 的 `currentQuestionIndex` 参数（`ctContainers[questionIndex]`），C 壳编排时
**逐子题调用 `buildAnswerJs(chapter, type, {currentQuestionIndex: i})` 即可**，不必先 switch。
`#CHAPTER save` 不需要接：保存已内嵌在作答 JS 里（`saveJs` 恒为 `NO_FLOW:`）。

### 章节测验子题切换/保存（第二切片，2026-10-30，桌面已验证）

| 项 | 值 |
|---|---|
| 资产 | `assets/flow/chapter_switch.js`（341 字符、源行 12022-12026、`kind=switch_sub`、`modes=["chapter"]`、`params=["index"]`、`x-fragment`） |
| 抽取 | `gen_flow_js.py` 的 `FLOW_FRAGMENTS`：锚点 `case "reading_comprehension": {` + 起止标记，逐字切片 5 条语句，`i` → `__INDEX__`（3 处，`param_occurrences=3` 钉死） |
| 防漂移 | `gen_flow_js.py --check` 每次做 provenance：`__INDEX__` → `i` 还原后**逐字节**等于源码切片；`test_flow_jvm.py` / `test_chapter_flow_jvm.py` 各有一份独立复核 |
| AnswerFlow | `switchSubQuestion("chapter", i)` / 中文 `章节测验` / 别名 `chapter_test` → 填好 `__INDEX__` 的片段；其它 4 模式 → `NO_FLOW:<mode>`；`save("chapter")` → `NO_FLOW:chapter` |
| 内嵌记录 | `manifest.json` 顶层 `x-embedded`（`save.chapter`：宿主 `12013_…js`、源行 12090-12092、`readComprehensionSetAnswer`；`switch_sub.also_embedded_in`：12365/12708 的 `style.display` 版本，未抽）；`chapter_switch.js` 资产条目上也挂一份 `x-embedded`（说明同一段逻辑内嵌在阅读理解作答资产、完形/听力实现不同、对普通章节测验是无害 no-op） |
| 闸门 | `python agent/tools/test_chapter_flow_jvm.py`（见下） |

`test_chapter_flow_jvm.py` 做三件事：
1. **语料验证**（真实页面只读引用、不入库）：真 jsoup/org.json 跑 `QuestionParser.parseHtml` ——
   `ok=true`、`mode=章节测验`、`containerCount` = 8（选择多选）/10（填空）；再把每个
   `div.Py-mian1.singleQuesId` 单独喂 parser，断言逐子题题型序列/选项数/`blank_count`
   （选择多选：`single,single,multi×4,true_false×2`；填空：`multi×3,single,fill×2,true_false×4`，
   填空 `blank_count=1+1`）；并断言语料里没有 swiper/readListNav（⇒ 片段对普通题型无害 no-op）；
2. **资产/契约**：`chapter_switch.js` 的 kind/modes/params/字符数/源行、独立 provenance 复核、
   `x-embedded` 与作答资产/manifest 对齐、README 锚点；
3. **JVM 行为**：真 org.json + kotlin-stdlib 跑 `AnswerFlow` 断言 chapter 填参（`eq(2)`/`eq(3)`/
   缺省 0）、其它模式 `NO_FLOW`、`save` 仍 `NO_FLOW`，填好的 JS 全部 `node --check`。
   语料目录默认 `D:\360Downloads\exam\html\无裁剪`（`--corpus-dir` / `CX_CHAPTER_CORPUS` 可覆盖）；
   语料缺失时 WARN 跳过第 1 段（语料不入库，CI 上没有），第 2/3 段仍必须 PASS。

## #AI2：回答归一化（`plan`）与全链路（2026-10-29，桌面已验证）

`#AI2` 把已打通的两段能力接成一条链（C 壳 `main.cpp` 里的一次性触发，不占 `g_busy`）：

```text
cache/cx-page.html
  └─ AgentBridge.parseHtml ──► 读题信封 {"ok":true,"mode":"考试","question":{...}}
       └─ AgentBridge.ask(cache/cx-config.json, question) ──► "HTTP=200\n<AI content>"
            └─ AnswerScripts.plan(envelope, aiText) ──► {"mode":"exam","type":"single_choice","params":{...}}
                 └─ 落盘 cache/cx-answer.json
                      └─ AgentBridge.buildAnswerJs(plan.mode, plan.type, plan.params) ──► 填好参数的作答 JS
                           └─ g_jsPayload → 主线程 WebView.evaluateJavascript（复用 #ANSWERJS 通道）
```

> 图片题（vision）：链路里第 3 步应换成 `AgentBridge.askWithImages(cfgPath, question, aiCfg.vision)`
> —— Java 侧已就绪（见「图片题（vision）」），**C 壳还没接**（`main.cpp` 属 Lead 范围）。

Java 侧入口（给 C 壳的 JNI；`AgentBridge.planAnswer` 传空提示转调 Kotlin）：

```java
String plan = AgentBridge.planAnswer(questionJson, aiText);  // {"mode","type","params"} 或 {"error":"..."}
```

Kotlin 侧 `plan()` 的签名是 4 参（`mode`/`type` 只是兜底提示，`planAnswer` 传空串）：

```kotlin
AnswerScripts.plan("", "", envelope, "HTTP=200\n{\"type\":\"single_choice\",\"answer\":[\"A\"]}")
// -> {"mode":"exam","type":"single_choice","params":{"selectedIndex":1,"currentQuestionIndex":"0"}}
```

归一化规则（`aiText` = `AgentBridge.ask` 的返回；`questionJson` = `QuestionParser` 的 ok 信封）：

| 输入/字段 | 规则 |
|---|---|
| `aiText` | 先认 `FAILED:`（→ error）；去掉 `HTTP=<code>\n` 前缀（非 200 → error）；剥 ` ```json ` / ` ``` ` 围栏；正文直接是 JSON、或夹在说明文字里都能抠（手写括号配对，不用 `java.util.regex`）；都解析不出 → 纯文本答案（简答/填空用） |
| `mode` | 信封 `mode`（中文 `考试`/`作业`/`章节测验`/`随堂练习`/`公网课程`）→ `exam`/`homework`/`chapter`/`quiz`/`public` |
| `type` | AI content 的 `type` 优先 → `question.question_type`（兼容 `question.type`）→ 调用方提示；没有匹配资产 → error |
| `single_choice` / `true_false` | `selectedIndex` = answer[0] 的 1-based 序号（数字 / `"A"` 字母 / AI 纯文本单字母都认；判断 1=对 2=错） |
| `multi_choice` | `indicesJson` = 1-based、排序去重的 JSON 数组字符串（answer 数组 / `"A,C"` 都认） |
| `fill_blank` / `short_answer` / 名词解释等 | `answersJson` = JSON 字符串数组；AI 回纯文本时是单元素 |
| 其它题型（阅读理解/完形/连线/排序/听力/分录） | `answersJson` + 对应资产专用参数名（`rcAnswersJson`/`clozeAnswersJson`/`matchAnswersJson`/`sortAnswersJson`/`subAnswersJson`）各补一份 |
| 所有成功结果 | 带 `currentQuestionIndex:"0"`；返回 JSON **固定 `mode` 键在前**（C 壳的极简解析按"先出现者"取 mode/type，别依赖 JSONObject 键顺序） |

失败一律 `{"error":"<原因>"}`（跨 JNI 不抛，`planAnswer` 再兜一层 `FAILED:`）：AI 原文为空 /
`FAILED:` / HTTP 非 200 / 没有可用答案 / 未知题型（无匹配资产）/ 信封损坏，都会走这里。

C 壳 `#AI2` 的日志与失败路径（`logcat -s cx-agent`）：

| 步骤 | 成功日志 | 失败（LOGW，然后 return，不 crash、不派发半成品） |
|---|---|---|
| 1/6 | `AI2 [1/6] 读页面：N 字节` | `AI2 [1/6] 失败：读不到 cache/cx-page.html（先 #DUMPHTML）` |
| 2/6 | `AI2 [2/6] parseHtml：N 字节 <前 200 字>` | `AI2 [2/6] 失败：agent-core 未装载 / 找不到 parseHtml / 调用异常 / ok:false` |
| 3/6 | `AI2 [3/6] AI 返回：N 字节 head=<前 200 字>` | **网络层**（DNS/超时/连不上）→ `AI2 失败 @ AI 网络不可用（[3/6]）：…`；其它 → `AI2 失败 @ AI 请求（[3/6]）：…`（不输出完整 AI 原文） |
| 4/6 | `AI2 [4/6] AI 原文落盘：cache/cx-ai.txt（N 字节）` | 写盘失败只 `LOGW …（继续后续步骤）`（落盘是排查证据，不拦截作答） |
| 5/6 | `AI2 [5/6] plan：N 字节 <plan>` + `作答参数落盘：cache/cx-answer.json` | `AI2 失败 @ 作答参数（[5/6]）：{"error":...}`（不落盘） |
| 6/6 | `AI2 [6/6] 生成作答 JS 并派发` + `ANSWERJS 生成：len=...` + `ANSWERJS 汇总：ok=true hits=1/5` | `ANSWERJS：没生成有效 JS（NO_ASSET/FAILED）`；`ANSWERJS 派发：没找到 WebView，回执聚合取消` |

`#AI2 [3/6]` 的网络错误分类（`ai_failure_is_network()`，字符串命中即算）：`UnknownHostException` /
`SocketTimeoutException` / `ConnectException` / `Unable to resolve host`。
**AI 原文（含失败文本）现在成功/失败都落盘** `cache/cx-ai.txt`（失败时就是可回读的重跑依据）。
`#AI2 [3/6]`/`#CORETEST` 现在优先调 `AgentBridge.askWithImages(configPath, questionJson, vision)`
（配置 `vision=1` 时图片题把题干图一起发给视觉模型，日志 `AI2 [3/6] vision=%d（图片题会带图）`）；
老 dex 没有该方法时自动回退 `ask` 纯文本（`agent-core 已装载…（askWithImages=有/无）` + 回退 WARN 只打一次）。

### 多 WebView 回执聚合（`#ANSWERJS`/`#AI2` 派发后）

一次作答 JS 派发会被**页面上所有 WebView** 执行：只有题目那个真正作答
（如 `作业单选题已选key=D`），其余回 `作业未找到选项 key=D` 之类。派发时开始聚合，
`cxNativeResult` 每收到一条回执就归类，**收满本轮 WebView 个数**后落盘
`cache/cx-answer-result.json`（`0600`），logcat 只打**一行**汇总：

```text
ANSWERJS 派发：5 个 WebView，等回执
ANSWERJS 汇总：ok=true hits=1/5
```

```json
{"ok":true,
 "hits":[{"tag":5,"result":"作业单选题已选key=D"}],
 "ignored":[{"tag":1,"result":"作业未找到选项 key=D"},{"tag":2,"result":"作业未找到选项 key=D"}]}
```

- `tag` = WebView 序号（`evaluateJavascript` 回调的 tag，从 1 起）；`ok` = 至少 1 条命中；
  全失败 → `{"ok":false,"hits":[],"ignored":[...]}`。单条 `result` 最多留 300 字节（按 UTF-8 边界截断）。
- 成功判据（`answer_receipt_ok()`，**失败优先**）：
  1. 明确失败：空串 / `null` / `(null)` / 以 `无` 开头 / 含 `未找到`、`未匹配`、`未命中`、
     `失败`、`异常`、`no_`、`no-`、`JSERR` → 不算命中；
  2. 明确成功：含 `已选`（含"已选中"）、`已填`（含"已填写"、`已填2空`）、`AI作答`、
     `selected`（一代 `selectFirstOption` 的英文回执）→ 命中；
  3. 兜底：既没成功词也不像失败（旧版自定义回执）→ 按"非失败即命中"算，宁多记不漏。
- 线程：回执回调都在主线程；收条数用 `__sync_add_and_fetch` 原子累加（`volatile` 兜底）。
  "本轮到底是哪次派发"用 runnable 序号对齐（`dispatchMainThread` 成功 post 的序号 ==
  `nativeRun` 执行序号），避免别的派发/自动下一题的回执混进来；WebView 个数在 `nativeRun` 扫完后记录。
- 已知边界：`evaluateJavascript` 没回调的 WebView（极罕见）会让本轮聚合等不齐 → 下一次作答派发
  `ans_agg_begin()` 会重置状态；聚合只在 `#ANSWERJS`/`#AI2` 的作答派发期间生效，其它 JS（读题/翻题）不受影响。

`#AI2` 的 C 壳**不内嵌任何 JS**（历史坑：`\n` 单反斜杠，见 `ai_pipeline.h` / `tools/check_js_syntax.py`），
只把字符串传给 JNI；中间产物 `cache/cx-ai.txt`（AI 原文）、`cache/cx-answer.json`（plan）、
`cache/cx-answer-result.json`（多 WebView 回执汇总）就是排查用的落盘证据。
✅ `#AI2` 全链路 **2026-10-28 14:53 真机跑通 6 步**（作业页：5 个 WebView 里只有题目那个回
`作业单选题已选key=D`，独立只读回读确认选项 D 已选中）；第二次重跑遇设备 DNS 失败（属于上面的
"AI 网络不可用"分类）。⚠️ 本轮新增的**回执聚合与网络错误分类还没有真机复验**（不 adb，等下一轮设备验证）。

## 真机触发协议（stage 3a 已真机验证）

C 壳（`agent/zygisk/src/main.cpp`）在超星进程里提供以下一次性触发，都写
`/data/data/com.chaoxing.mobile/cache/cx-trigger` 点火（root 写、`chown u0_a353`、`chmod 600`）：

| 触发内容 | 作用 | 结果位置 |
|---|---|---|
| `#DUMPHTML` | 主线程对每个 WebView 求 `document.documentElement.outerHTML`，挑"含题目容器且最长"的一份落盘 | `cache/cx-page.html`，logcat `HTML dump：N 字节` |
| `#PARSEHTML` | 读 `cache/cx-page.html` → `AgentBridge.parseHtml` → 落盘 JSON | `cache/cx-parse.json`，logcat `PARSE 结果` |
| `#ANSWERJS` | 读 `cache/cx-answer.json`（`{"mode","type","params"}`）→ `AnswerScripts.build` 填 `__X__` → 派发 WebView | logcat `ANSWERJS 生成：len=...`、`ANSWERJS 汇总：ok=… hits=…/…`；`cache/cx-answer-result.json` |
| `#AI2` | 全链路（见上节）：`cache/cx-page.html` → 读题 → AI → 作答参数 → 作答 JS 派发（读缓存页；调试用） | logcat `AI2 [n/6] ...`、`cache/cx-ai.txt`、`cache/cx-answer.json`、`cache/cx-answer-result.json` |
| `#AI2R` | **先刷新当前页再作答**：先做 `#DUMPHTML` 同款刷新（`g_dumpWanted=1` + 派发 outerHTML JS），等新页面落盘后自动跑 `#AI2` 全链路；15s 等不到新页面就放弃 | logcat `AI2R [1/3] 刷新页面：…` → `AI2R [2/3] 页面已刷新…` → 内部 `AI2 [n/6] …`；超时 `AI2R 页面未刷新成功，放弃` |
| `#NEXTJS`（+可选第二行 mode） | 作答后翻下一题：mode（触发文件第二行 > `cache/cx-answer.json`）→ `AgentBridge.nextJs` → 派发 WebView；回执计入 `#ANSWERJS` 聚合 | logcat `NEXTJS：mode=… js=… 字节`；`NO_FLOW:`/`FAILED:` 只 WARN 不派发 |
| `#CORETEST`（+第二行题目 JSON） | 走 `AgentBridge.ask` 发一次真实 AI 请求 | `cache/cx-core.log` |

> **音量键双击默认发 `#AI2R`**（`cxvolkeyd` 的 VolUp 双击默认命令）：翻到新题后双击 = 先抓当前页再作答，
> 不会读到上一题缓存（`#AI2` 保留原语义：读缓存页，调试用）。

> 图片题：`AgentBridge.askWithImages(cfgPath, questionJson, withImages)` 已提供（返回约定同 `ask`），
> 但 **C 壳还没接线**（`main.cpp` 属 Lead 范围）：接法是 `#AI2` 的第 3 步改调它、第三参传
> `aiCfg.vision`，或在 `#CORETEST` 里带一个 `#IMGTEST` 触发器。在那之前设备上测不了图片题。

⚠️ **`json_unwrap` 必须处理 `\uXXXX`**：`evaluateJavascript` 返回的 JSON 会把 `<` `>` `&` `'` `=`
转成 `\u003C` 之类；只当字面量解会得到 `u003Chtml...`，parser 一个容器都找不到（2026-10-28 真机踩到并已修）。

实测（75a0ad，2026-10-28）：

- 合成随堂练习页（782 B）：`{"ok":true,"mode":"随堂练习","containerCount":1,"question":{...,"type":"single_choice","stem":"1+1=?"}}`
- 合成作业页（714 B）：`{"ok":true,"mode":"作业",...,"options":[{"text":"上海","key":"A"},...]}`（按 orichoice 排序生效）
- **真实考试页端到端闭环**（用户正在考试时只读验证）：`#DUMPHTML` 抓到 **92987 B**、
  落盘 HTML 头部是正常 `<html xmlns=…`（`\uXXXX` 修复生效）→ `#PARSEHTML` 在超星进程内
  （dex 423420B）解出：
  ```json
  {"ok":true,"mode":"考试","containerCount":1,"question":{"question_type":"multi_choice",
   "type_cn":"多选题","index":1,"stem":"选234",
   "options":[{"text":"2","key":"A"},{"text":"3","key":"B"},{"text":"4","key":"C"},{"text":"1","key":"D"}],
   "is_exam_mode":true}}
  ```
  同一份 HTML 在桌面 JVM 闸门跑出**一致结果**（设备 JSON 与 `test_parser_jvm.py` 交叉验证）。
- 读题 parser 全链路**还没接"作答 JS"**：`cache/cx-parse.json` 是 agent-core 的输出，下一步才是作答。

## 状态与 TODO

- ✅ stage 1：多格式请求体（Chat/Responses/Anthropic）+ 图像 part 构造 + 12 题型 prompt +
  自定义请求体模板（`CustomBodyTemplate`）+ `parseResponse` 全格式解析；app_process 跑通 4 题型。
- ✅ stage 2：`agent-core` dex 经 `#CORETEST` 在**超星进程**内 IMDCL 装载并跑通（真机 2 题型）。
- ✅ stage 3a：读题 parser（`QuestionParser`，jsoup 1.17.2 一起进 dex）—— 5 种页面模式、
  12 题型、子题（听力/共用选项/完形/阅读理解）都保留；图片/音频只到 URL 层。
- ✅ stage 3b 第一块（2026-10-29）：Kotlin 编译链接入 `build_core.py`（kotlinc 直编，stdlib 进 dex、
  **不引 Gradle / kotlin-reflect**）+ 作答 JS 编排层 `AnswerScripts`（12 个资产、参数填充、
  资产映射表、`NO_ASSET` 兜底语义）+ 桌面闸门 `test_answer_scripts_jvm.py`（含 `node --check`）。
- ✅ stage 3b 补丁（2026-10-29）：`gen_answer_js.py` 的抽取器改为**跳过拼接块里的 Java 注释**
  （之前遇到 `// iframe穿透查找章节测验容器` 就提前结束），补上 `single_choice` 资产
  `11559_chapter_exam_public_quiz__single_judge.js`（源行 11559、5670 字符）；
  `AnswerScripts` RULES 与桌面闸门同步更新。
- ✅ stage 3b 接线（2026-10-29）：`AnswerScripts.plan()`（回答归一化）+ `AgentBridge.planAnswer`
  + C 壳 `#ANSWERJS` / `#AI2`（读题 → AI → 作答参数 → 作答 JS 派发，一次性触发不占 `g_busy`）；
  桌面闸门 `test_answer_scripts_jvm.py`：**209 项 JVM 断言 + 44 项 C 侧判据/接线断言**
  （含 34 个填充后 JS 的 `node --check`）。
- ✅ #AI2 真机跑通（2026-10-28 14:53，作业页）：6 步全过，5 个 WebView 里只有题目那个回
  `作业单选题已选key=D`（独立只读回读确认选项 D 已选中）；第二次重跑遇设备 DNS 失败。
- ✅ #AI2 后续改进（2026-10-29，纯 C 壳）：**多 WebView 回执聚合**（多条回执归类 →
  `cache/cx-answer-result.json` + `ANSWERJS 汇总：ok=true hits=1/5` 单行日志）+
  **AI 网络错误分类**（`AI2 失败 @ AI 网络不可用` vs `AI 请求`）+ AI 原文失败也落盘
  `cache/cx-ai.txt`。C 侧判据用 Python 镜像锁在 `test_answer_scripts_jvm.py` 里（44 项）；
  `main.cpp` 用宿主 NDK clang++ `-fsyntax-only` 验编译（exit 0）。
  ⚠️ 这两条改进**还没真机复验**（本轮不 adb，等下一轮设备验证）。
- ✅ **图片题（vision）Java 侧（2026-10-30，桌面已验证）**：新增 `ImageFetcher`（下载 → data URI，
  魔数校验/大小上限/Cookie 注入/LRU 缓存）+ `AgentCore.ask(cfg, q, withImages)`（收集
  `stem_images`/`options[].images` → 下载 → 三格式 image part → 剥无用 URL，全失败降级纯文本）
  + `AgentBridge.askWithImages`（Cookie 接 `CookieManager`）+ 桌面闸门 `test_vision_jvm.py`。
  当前构建产物：dex **2876796 字节**、`agent-core.jar` **928291 字节**（+10452 / +4054）。
  ⚠️ **C 壳还没接 `askWithImages`、真机也没验**（见上文「图片题」与「真机触发协议」）。
- ✅ **作答后流程第一切片（2026-10-30，桌面已验证）**：`gen_flow_js.py` 从一代抽出唯一的
  独立流程 JS（`autoClickNextQuestion`，源行 7321-7328、357 字符）+ 漏抽审计；`assets/flow/`
  入库 → `gen_flow_assets.py` 构建期生成 `AnswerFlowAssets.kt`；Kotlin `AnswerFlow`
  （`next`/`save`/`switchSubQuestion`/`buildForAsset`/`fillJs`）→ `AgentBridge.nextJs`/
  `saveJs`/`switchSubJs`；`build_core.py` 接线；桌面闸门 `test_flow_jvm.py`
  （第一切片时 **85 项真资产 + 82 项 fixture JVM 断言 + 62 项 Python 断言 + 26 个 `node --check`**；
  第二切片后扩到 101/117/98 + 16+17 个 node，见下一条）。
  语义：`next` 5 模式返回同一段 auto-next JS；`save`/`switchSubQuestion` 因一代**没有独立
  JS 块**返回 `NO_FLOW:<mode>`（第一切片不编造、不手写片段）。
  ⚠️ C 壳已接 `#NEXTJS`（读 `cache/cx-answer.json` 或触发文件第二行 mode，回执走聚合），真机没验（本轮不 adb）。
- ✅ **章节测验作答后业务流（第二切片，2026-10-30，桌面已验证）**：`gen_flow_js.py` 新增**片段抽取**
  （逐字切片一代 Java 字符串拼接 + **仅** JS 循环变量参数化 + provenance 逆还原逐字节校验）：
  从阅读理解作答 JS 的循环里（源行 12022-12026）抽出 `chapter_switch.js`（341 字符、
  `i`→`__INDEX__`、`kind=switch_sub`、`modes=["chapter"]`、`params=["index"]`）；
  manifest 加 `x-fragment`/`x-provenance` 与顶层 `x-embedded`（save 内嵌在作答资产 12013 的
  `readComprehensionSetAnswer(qid)` + 完形/听力 `style.display` 版本记录，均逐条校验）。
  `AnswerFlow.switchSubQuestion` 只对 `chapter`（含中文/别名）返回该片段、其它模式继续
  `NO_FLOW:<mode>`；`save` 维持 `NO_FLOW`（保存已由作答 JS 完成）。
  新增桌面闸门 `test_chapter_flow_jvm.py`（**36 项资产/契约 + 72 项语料 + 24 项 JVM + 4 个
  `node --check`**）：两份真实章节测验语料（`D:\360Downloads\exam\html\无裁剪`，只读引用不入库）
  经真 jsoup/org.json 解出 `ok=true`/`mode=章节测验`/子题数 8（选择多选）/10（填空），并把每个
  `div.Py-mian1.singleQuesId` 单独喂 parser 断言逐子题题型序列（单/多/判断/填空）、选项数、
  `blank_count`（填空 1+1）。`test_flow_jvm.py` 同步更新（片段资产允许 + chapter-only per-mode
  断言 + manifest `x-` 元数据键剔除 + fixture 排序；其余既有断言语义不变）。
  构建产物：dex **2897096 字节**、`agent-core.jar` **936255 字节**（当前工作树，**含 ui-core
  并行改动**；本切片单独贡献 ≈ **+500 字节 dex**：AnswerFlowAssets.class 2844→3344，
  AnswerFlow.kt 只有 KDoc 变化不进 dex）。
  ⚠️ C 壳 `#CHAPTER switch <index>` 待接（`main.cpp` 属 Lead 范围，建议实现见上文「与 C 壳的边界」）；
  真机没验（本轮不 adb）。
- ⏳ stage 3b（继续抄）：`AiSearchLoop`/`SearchEngine`（真联网搜索，
  需把 okhttp 换掉）、`OcsAnswerer`/`QuestionBankManager`（题库）、`QuestionCache`（Keystore 缓存）、
  `AnswerContextStore` 真实实现（上下文）、`native-answer-pipeline.cpp` 答案归一化。
- ⏳ vision 收尾：C 壳 `#AI2`/`#CORETEST` 改调 `askWithImages(cfgPath, q, aiCfg.vision)`；
  真机验「一道真图片题 → `图片：下载 N/4 张` → AI 答案确实看图」+ CookieManager 注入是否拿到登录态。
  （`img_max` 暂固定 4；要做成配置项需改 `AgentConfig`，不在本轮改动范围。）
- ⏳ 配置加密（抄 `ConfigVault` 思路）+ 激活/指纹通道（自建，不走一代的 RemotePreferences）。
- ⏳ flow 后续：`#NEXTJS` 可真机验"答完自动下一题"；`#CHAPTER switch <index>` 待接
  （建议实现见上文「与 C 壳的边界」，`main.cpp` 属 Lead 范围）；`save` 仍**没有独立块**
  （内嵌在作答 JS，`x-embedded.save.chapter` 记录宿主/源行）—— 若要从作答资产抽 save，
  需先允许"参数化 wrapper"（Lead 决定）。
- ⚠️ 与一代的 prompt 是**同一份文本**（构建期生成），别再手写第二套契约。
- ⚠️ 别在这里引入 `libxposed` / okhttp；Kotlin 侧只允许 **stdlib + org.json**（见「Kotlin 编译链」
  那张 jar 表：kotlin-reflect 绝不进 dex）。
