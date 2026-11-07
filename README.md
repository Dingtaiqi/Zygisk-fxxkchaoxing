# cx-agent — 学习通 Zygisk 模块

> 在**学习通（超星）进程内**读题、调用 AI 作答的 Zygisk 模块（KernelSU / Magisk 可装）。
> 支持音量键触发、应用内状态条、KernelSU WebUI 配置。
>
> 本仓库只包含 **Zygisk 模块（cxagent）** 的源码。它与同作者的 **LSPosed 版 chaoxingX**
> 是**两个完全独立的模块**：运行期互不加载、互不读取对方配置，只在源码/文本资产层面复用。

![version](https://img.shields.io/badge/module-v2.0.6%20%2F%202026103011-blue)

## 功能

- **Zygisk 注入**学习通进程（KernelSU + ZygiskNext / zyGISK 实现），native 侧自行装载自有业务 dex；
- **AI 读题作答**：调用 OpenAI 兼容接口（自备 API），支持单选 / 多选 / 判断 / 多空填空；
- **音量键触发**（默认手势，可在 WebUI 改）：双击音量上 = 开始答题、长按音量上 = 兼容模式、
  双击音量下 = 下一题、音量上+下 = 显示/隐藏状态条；
- **应用内状态条（HUD）**：叠在学习通界面上，不需要悬浮窗权限；
- **KernelSU WebUI**：运行状态、时效状态、AI 配置、音量键手势、状态条文字设置；
- **考试页反检测**（`#GUARD`）：压制页面自身检测脚本，降低被察觉概率；
- **独立对时工具**：模块自带联网校时，不依赖学习通进程启动；
- **模块更新**：通过 `agent/module.prop` 的 `updateJson` 由 KernelSU/Magisk 检查更新。

> ⚠️ 当前为开发中版本：题型覆盖与页面模式仍在逐步补齐，学习通版本升级后偶有需要适配的改动。

## 环境要求

- Android **arm64**（学习通 7.x）；
- **root + KernelSU**（或 Magisk）+ **Zygisk** 实现（ZygiskNext / zyGISK 等）；
- 已安装学习通（`com.chaoxing.mobile`）；
- 一个 OpenAI 兼容的 AI 接口地址与 API Key（在 WebUI 里填）。

## 安装

1. 到本仓库 **Releases** 下载 `cxagent.zip`（KernelSU/Magisk 模块包）；
2. KernelSU → 模块 → 从本地安装 → 选择 zip；
3. **重启手机**（Zygisk 模块必须重启生效）；
4. 打开学习通，按音量键触发答题。

卸载/升级：同签名模块可直接覆盖安装，无需先卸载。

## 使用

### 音量键（默认值，可在 WebUI 修改）

| 手势 | 默认动作 |
|---|---|
| 双击音量上键 | 开始答题（先刷新当前页再走完整流程） |
| 长按音量上键 | 兼容模式答题 |
| 双击音量下键 | 下一题 |
| 同时按音量上 + 下键 | 显示 / 隐藏状态条 |

修改手势后立即生效；修改「启用音量键操作」总开关需要重启手机。

### 应用内状态条

由音量键或 WebUI 呼出，显示处理中的状态；不需要 `SYSTEM_ALERT_WINDOW` 权限。

### KernelSU WebUI

在 KernelSU 模块卡片里点「打开」进入：首页（运行状态 / 时效状态 / 状态条 / 下一题）、
设置（AI 接口、模型、思考强度、图片识别、手势参数）、关于页。

## 构建（开发者）

源码沿用上游 monorepo 的 `agent/` 目录结构，脚本路径依赖这一层；在**仓库根目录**执行：

```sh
# 1) 编译 agent-core（Java/Kotlin 业务层 → dex 头文件）
#    需要：JDK 17、Android SDK（android.jar + d8）、Kotlin 工具链
#    （KOTLIN_HOME，或 KOTLIN_COMPILER_JAR + KOTLIN_STDLIB_JAR，或本机 Gradle 缓存里有 org.jetbrains.kotlin）
python agent/tools/build_core.py --emit-header

# 2) 编译 native（Zygisk 壳 / agent.so / 音量键 daemon / 对时工具）
#    需要：Android NDK；Windows 下用 Git Bash
sh agent/build.sh

# 3) 打模块 zip（输出 agent/out/cxagent.zip 与 update.json）
python agent/tools/pack_module.py
```

> ⚠️ 步骤 1 的 `sync_core_sources.py` / `gen_core_prompt.py` 会从上游 **LSPosed 工程（`app/`）**
> 抽取业务源码与提示词。本仓库不包含 `app/`，所以**从零完整构建需要上游工程或已生成的中间文件**；
> 普通用户请直接使用 Releases 里的模块包。

构建产物（`agent/out/`、`agent/core/out/`、`agent/update.json`、生成的 `cx_dex_core.h`）不入库。

## 目录结构

```
agent/
  build.sh                # 构建 + 部署脚本（native 三段编译 + push）
  service.sh              # KernelSU late_start：拉起音量键 daemon
  module.prop             # 模块信息（version / updateJson）
  CHANGELOG.md            # 模块更新日志（发版时写入 update.json）
  zygisk/src/             # Zygisk 壳、注入与触发轮询、native 业务管线
  src/cxvolkey.c          # 音量键 daemon（root 独立进程）
  core/                   # 模块自有业务 dex（AI 客户端/读题/作答编排；见 core/README.md）
  webroot/                # KernelSU WebUI（见 webroot/README.md）
  tools/                  # 构建、资产生成与桌面 JVM/JS 闸门
  js/ dexgen/             # 注入 JS 与 dex 生成辅助
```

更细的开发说明见 `agent/README.md`、`agent/core/README.md`、`agent/webroot/README.md`。

## 更新机制

`agent/module.prop` 的 `updateJson` 指向发行仓库的 `update.json`，KernelSU/Magisk 的
「检查更新」会读取它（比较 `versionCode` 后下载 `zipUrl`）。本源码仓库不承载更新清单。

## 免责声明

本项目仅供**学习与交流**使用，请勿用于任何商业用途或违反学校/平台规定的行为；
使用产生的风险与后果由使用者自行承担。

## 第三方组件

- [jsoup](https://jsoup.org/) 1.17.2（HTML 解析，MIT License）
- Kotlin stdlib（Apache License 2.0）
- 其余依赖与许可证说明见 `agent/core/README.md`。
