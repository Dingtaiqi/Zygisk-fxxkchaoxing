# cx-agent（Zygisk 模块）工程说明

> 本目录 = **KernelSU / Zygisk 模块 `cxagent`**（注入超星进程、native 反 Hook 设计）。
> 与 `app/`（LSPosed 模块）是**两个完全独立的模块**：运行期互不加载、互不读对方配置。
>
> 全貌/路线/坑大全在 **`docs/交接-zygisk-agent.md`**（§1/§2/§4/§9 尤其重要）。
> 本文件只负责两个**本轮新增切片**的落地说明：**音量键触发** 与 **应用内悬浮窗（HUD）**，
> 外加构建/部署/验证速查。业务层（`core/`）另有 `agent/core/README.md`。

---

## 0. 目录速查（★ = 本轮新增/改动）

```
agent/
  build.sh               # 构建+部署（zygisk 壳 / agent.so / ★ cxvolkeyd 三段编译 + push）
  service.sh             # ★ KernelSU late_start 常驻脚本：拉起音量键 daemon
  module.prop            # 模块卡片元信息
  zygisk/src/main.cpp    # ★ Zygisk 壳：注入、mViews、触发轮询、WebView 桥、#HUD 触发（选根兜底/自动重挂）
  zygisk/src/*.h         # ai_pipeline / cx_config / cx_dex(_core) / zygisk api
  src/cxvolkey.c         # ★ 音量键触发 daemon（root，独立可执行 `cxvolkeyd`）
  agent/src/observer.cpp # ⚠️ 死代码（main.cpp 里 dlopen 前就 return 了）。注意 build.sh
                         #    会 `cd "$(dirname "$0")"`（= agent/），所以 build.sh 里的
                         #    `agent/src/observer.cpp` 实际解析到仓库的 agent/agent/src/…；
                         #    本轮新文件用 `src/cxvolkey.c` 写，对应仓库 agent/src/cxvolkey.c。
  core/                  # ★ agent 自有 dex 业务层（javac/kotlinc + d8，见 core/README.md）
    src/cxagent/core/AgentBridge.java   # ★ 追加 hudShow/hudHide/hudToggle（C 壳 JNI 入口）
    src/cxagent/core/CxHud.java         # ★ 应用内悬浮窗（attach/update/detach/toggle）
    out/                                # 构建产物（gitignore）
  webroot/index.html     # KSU WebUI（写触发文件走的也是同一条 cache/cx-trigger 通道）
  webroot/README.md      # ★ KSU WebUI 对照表：18 配置键↔源码字段 / 触发器 / 音量键 conf / 日志路径 / 已知边界
  tools/                 # build_core.py / gen_* / test_*_jvm.py（桌面闸门）
```

**触发协议总表**（写 `/data/data/com.chaoxing.mobile/cache/cx-trigger`，root）：

| 首行 | 含义 |
|---|---|
| `#AI` | 全自动答题（旧流水，`guard_auto` 时先注入压制 JS） |
| `#AI2` | 全链路一次性：读题→AI→作答参数→作答 JS |
| `#AI2R` | 先刷新当前页（`#DUMPHTML` 同款）再跑 `#AI2` 全链路（**音量键双击默认**，见 §1.3） |
| `#NEXTJS` | 翻下一题（`AnswerFlow.next`，模式取 `cx-answer.json` 或第二行） |
| `#HUD show/update [text]` / `#HUD hide` / `#HUD toggle` / `#HUD <text>` | **★ 应用内悬浮窗**（见 §2） |
| `#GUARD` / `#DUMPHTML` / `#PARSEHTML` / `#ANSWERJS` / `#CORETEST` / `#FETCH url` / 任意 JS | 见交接文档 §2 |

> ★ 本轮给 poller 加了一条硬保护：**触发文件 mtime 超过 10s 就丢弃**（`CX_TRIGGER_STALE_MS`）。
> 原因：音量键是"人现在按的"，若文件留到下次启动进程才被读到，就变成"一打开就自己答题"的误触。

---

## 1. 音量键触发答题（root daemon；零 hook）

### 1.1 为什么不是"companion 读 / 为什么不用 hook"

- **一代（app/）的音量键是 LSPosed hook**（`ModuleMain` 里 hook InputDispatcher 一类）。
  Zygisk 线要求**零 hook**，这条路不能用。
- **Zygisk companion 不能常驻**：`main.cpp` 里的 `companion_handler`（`REGISTER_ZYGISK_COMPANION`）
  只在注入进程 `preAppSpecialize` 调 `api->connectCompanion()` 时被拉起一次、返回
  `targets.txt` 就结束——它是"请求/应答"，没有常驻线程，也没有可随时推消息的通道。
  收发按一代 native socket 作业超时同值（4s，`SO_RCVTIMEO`/`SO_SNDTIMEO`）：对端不读/不写时
  WARN 收工，注入侧按"读配置失败=默认开（观察模式）"降级，不会挂死启动线程。
- **注入进程内也拿不到按键**：不 hook 就没有按键事件；而 `/dev/input/event*` 只有 root 能读。
- ⇒ 正确形状：**root 侧一个独立小 daemon 读 `/dev/input`，命中手势就写既有的 `cache/cx-trigger`**，
  注入进程侧一行都不用改（复用 500ms poller）。这也是本仓"文件轮询"这条既有通道的自然延伸。

### 1.2 链路

```
音量键（内核输入层）
  └─ /dev/input/eventN ──► cxvolkeyd（root，独立可执行）
        手势状态机（双击/长按/组合 + 防抖 + 前台检查）
        └─ 原子写 /data/data/com.chaoxing.mobile/cache/cx-trigger（tmp + rename）
              └─ 注入进程 triggerPoller（500ms，main.cpp）
                    └─ 主线程 → #AI2R / #AI2 / #AI / #NEXTJS / #HUD …
```

- 编译产物：`agent/out/arm64-v8a/cxvolkeyd`（`build.sh` 用 **C 模式** NDK clang 编译，只链 `liblog`）
- 设备路径：`/data/adb/modules/cxagent/bin/cxvolkeyd`
- 开机拉起：模块 `service.sh`（KernelSU `late_start`，root）`nohup` 后台 + daemon 自写 pid 文件

### 1.2b 独立时效对时工具 `bin/cxtimegate`（2026-10-30 加）

- **为什么**：时间闸的对时原来只在注入进程里跑（做题入口 / `#TIMEGATE`），学习通没在跑时
  WebUI 只能读旧状态文件；文件在 `cache/` 里还可能被系统清理 ⇒ 页面长期显示「需要联网验证」。
- **做法**：`src/timegate_main.cpp` 直接 include 注入进程同源的 `time_gate.h`（12 源并发对时 +
  fail-closed 判据），编译成 root 可执行 `bin/cxtimegate`；WebUI「刷新状态」直接 `ksu.exec` 它
  （约 4 秒），不依赖学习通进程。状态写到**模块目录** `cx-timegate.txt`（root 0644），
  WebUI 优先读它，读不到再回退学习通 cache 里的旧状态文件。
- **构建**：`build.sh` 用 NDK clang++（`-std=c++17 -nostdlib++`，只链 `liblog`）编译到
  `agent/out/arm64-v8a/cxtimegate`；`pack_module.py` 以 755 打进 `bin/cxtimegate`。
- **兼容**：旧版模块没有这个工具时，WebUI 自动回退到原来的「投递 `#TIMEGATE`」路径。

### 1.3 手势表（默认值，全部可配置）

| 手势 | 默认动作 | 说明 |
|---|---|---|
| **VolUp 双击**（松开后 400ms 内再按下） | `#AI2R` | 主操作：刷新页面再作答（老 so 没有 `#AI2R` 分支时可用 conf 覆盖成 `#AI2`） |
| **VolUp 长按**（按住 ≥800ms） | `#AI` | 旧全自动流水（含 guard） |
| **VolDown 双击** | `#NEXTJS` | 翻下一题 |
| **VolUp + VolDown 组合**（两键按下间隔 ≤250ms） | `#HUD toggle` | 悬浮窗显隐（§2） |
| 单击 / 普通按住不放（<800ms） | **不触发** | 音量键本来就该调音量，占用单击会让人以为按键坏了 |

### 1.4 配置文件

`/data/adb/modules/cxagent/cxvolkey.conf`（**不存在 = 全默认**，属正常；改完 `kill -HUP $(cat …/cxvolkey.pid)` 或重启 daemon 生效）：

```ini
# 0 = 关掉整个 daemon（service.sh 仍会拉起，daemon 自己退出）
enabled=1
# 双击窗口（两次短按的间隔上限）/ 短按判据
debounce_ms=400
# 长按阈值（按住多久算长按）
long_ms=800
# 每次真正写触发后的静默期（连按不会灌爆命令）
cooldown_ms=600
# 组合键：两个键按下的最大间隔
combo_window_ms=250
# 1 = 目标进程在后台时跳过（防误触；用 oom_score_adj 判定）
require_foreground=1
# oom_score_adj 上限：> 此值视为后台（0=前台，900≈缓存后台）
max_oom_adj=200
# 手势 → 触发文件内容（就是上面协议表里的命令）
double_cmd=#AI2R        # 刷新页面再作答；老 so 没有 #AI2R 分支时改成 #AI2
long_cmd=#AI
down_double_cmd=#NEXTJS
combo_cmd=#HUD toggle
target=com.chaoxing.mobile
trigger=/data/data/com.chaoxing.mobile/cache/cx-trigger
```

未知键/非法值会在 `cxvolkey.log` 里 WARN（不静默）。

> **默认值升级的兼容性**（`double_cmd` 的默认从 `#AI2` 改成了 `#AI2R`）：
> 缺失的键自动用新默认；**旧 conf 里显式写死的值仍然生效**（配置优先）。
> 如果你的 `cxvolkey.conf` 是照旧版本文档抄的 `double_cmd=#AI2`，日志里会打一条
> `兼容提示：旧配置显式写了 double_cmd=#AI2（新默认 #AI2R…）` —— 想用新默认就删掉/改掉那行。
> ⚠️ **改完 conf 必须重启 daemon 或 `kill -HUP` 才生效**（daemon 只在启动/SIGHUP 时读配置）：
> `su -c 'kill -HUP $(cat /data/adb/modules/cxagent/cxvolkey.pid)'`。

### 1.5 防误触设计（改之前先读）

1. **单击不触发**；双击需要"松开→400ms 内再按下"，长按 ≥800ms —— 误触门槛高；
2. **触发后静默 600ms**（cooldown）：连按/长按抖动不会连发多条命令；
3. **目标进程必须活着**（`pidof com.chaoxing.mobile`）：进程不在就不写文件
   （否则文件留到下次启动才执行 = 误触）；
4. **前台检查**：读 `/proc/<pid>/oom_score_adj`，`> max_oom_adj` 视为后台、跳过
   —— 在别的 App 里调音量不会让超星在后台开始答题；读不到时放行并 WARN 一次；
5. **原子写**（`cx-trigger.tmp` → `rename`）：poller 不会读到半截命令；
6. **注入进程侧兜底**：触发文件 mtime >10s 视为过期、`unlink` + WARN（`main.cpp`）；
7. daemon 有 **flock 单实例锁** + `service.sh` 的 pid 检查（不会拉出两个实例）。

### 1.6 写失败怎么办（SELinux，真机唯一可能卡住的一步）

`cx-trigger` 建在 app 私有 cache 里：root 创建的文件 DAC 上 app 读得（0644），但
**SELinux 标签**可能不是 app 可读的类型。daemon 已 best-effort 做两件事：

- `chown` 成 cache 目录的 uid:gid；
- `getxattr(父目录, security.selinux)` 读父目录标签 → `setxattr` 复制到新文件
  （≈ 手工 `restorecon`；AGENTS §9 里 su 改 prefs 的配方也要求补这一步）。

两步都失败只 WARN、不崩；日志里能看到 `写触发失败：open(...) errno=...` 或标签 WARN。
排查见 §3.3。

### 1.7 构建 / 部署 / 启动

```powershell
# 从仓库根跑（产物在 agent/out/arm64-v8a/）：会顺带 build_core（生成 agent-core dex 头）
MSYS_NO_PATHCONV=1 sh agent/build.sh          # 只构建
MSYS_NO_PATHCONV=1 sh agent/build.sh push     # 构建 + adb push（会一并更新 bin/cxvolkeyd、service.sh）
```

部署后：

```powershell
# zygisk 壳改动照旧要完整重启（zygisksu 只在开机枚举模块）；音量键 daemon 也由开机脚本拉起
adb shell su -c reboot
# 重启后核对（KernelSU 里模块行有 fd= 才算真装载；uptime 证明真重启过）
adb shell "su -c 'cat /proc/uptime; ls -l /data/adb/modules/cxagent/bin/; cat /data/adb/modules/cxagent/cxvolkey.pid'"
adb shell "su -c 'pidof cxvolkeyd'"
adb logcat -s cx-volkey:* cx-agent:*
```

不想重启时手动拉起/重启 daemon：

```powershell
adb shell "su -c 'kill \$(cat /data/adb/modules/cxagent/cxvolkey.pid); nohup /data/adb/modules/cxagent/bin/cxvolkeyd >/dev/null 2>&1 &'"
# 只改了配置：不用重启进程
adb shell "su -c 'kill -HUP \$(cat /data/adb/modules/cxagent/cxvolkey.pid)'"
```

### 1.8 daemon 自带排查开关（真机首验用）

```powershell
# ① 列出"带音量键的输入设备"（核对 /dev/input/eventN 编号、设备名）
adb shell "su -c '/data/adb/modules/cxagent/bin/cxvolkeyd --list'"

# ② 手势状态机自检：不读设备、不写文件，只打印 5 个场景的期望命中
adb shell "su -c '/data/adb/modules/cxagent/bin/cxvolkeyd --selftest'"
#    期望：SELFTEST ①②③④ 各一条 [dry-run] 手势命中；⑤ 只有"短按：不触发"
#    同时文件日志：/data/adb/modules/cxagent/cxvolkey.log

# ③ 真读设备、只打日志不写触发（前台跑，Ctrl-C 结束）—— 先确认能看见按键
adb shell "su -c '/data/adb/modules/cxagent/bin/cxvolkeyd --dry-run'"
#    另开窗口按：VolUp 双击 / VolUp 长按 / VolDown 双击 / 两键组合
#    期望日志：双击候选 → 手势命中 [dry-run]；组合键候选 → 手势命中 [dry-run]
```

> daemon 日志双写：`logcat -s cx-volkey` + `/data/adb/modules/cxagent/cxvolkey.log`
> （>256KB 自动轮转到 `cxvolkey.log.1`，方便 `adb pull`）。

### 1.9 已知限制（第一切片，别当成 bug）

- **音量键本身仍会调音量**：我们只读不吞（吞键需要 hook/输入注入，违反零 hook 前提）。
  所以双击会 +2 音量、组合键会同时调大调小——这是设计代价；
- **默认命令 `#AI2R` 依赖 main.cpp 的触发分支**：`#AI2R` = 先刷新页面再跑 `#AI2`。
  若设备上还是**旧 so**（没有 `#AI2R` 分支），双击写进去的 `#AI2R` 会落到"任意 JS"分支
  （被当 JS 执行 = 没反应）。两种处理：先刷 so，或在 conf 里显式 `double_cmd=#AI2`；
- **daemon 常驻**（开机就在跑），即使超星没在前台也会读事件，靠 §1.5 的 pid/前台门禁过滤；
- `oom_score_adj` 是启发式（前台=0，缓存后台≈900，可见但非焦点在中间）；需要更严可把
  `max_oom_adj` 调低到 0（只认严格前台）；
- 屏幕关闭时按下（媒体音量场景）仍可能被判定——需要时可再读屏幕状态，本轮未做；
- SELinux 标签复制失败时触发会写不进去（日志可见），见 §3.3 手工补救。

---

## 2. 应用内悬浮窗 HUD（零权限）

### 2.1 为什么不需要 `SYSTEM_ALERT_WINDOW`

系统级悬浮窗要"显示在其他应用上层"权限 + 一个前台 Service。但**注入进程本来就在超星里**，
`WindowManagerGlobal.mViews` 拿到的根 View 就是当前窗口的 `DecorView`，
直接 `addView` 上去即可 —— **零权限、零 hook、零新进程**。隐藏也只是 View 级操作。

### 2.2 链路 / 实现

```
#HUD show xxx（cache/cx-trigger）→ poller 置 g_hudPending/g_hudText
  → dispatchMainThread（CxRunnable 跳板 dex）
    → 主线程 nativeRunImpl：从 mViews 挑挂载根（规则见下）
      → AgentBridge.hudShow(root,text)（JNI；异常边界，只返回 boolean）
        → CxHud.attach(root,text)（agent/core/.../CxHud.java）
          → TextView（半透明黑底 + 圆角 8dp + 白字 12sp + 点击隐藏）addView 到 DecorView
```

**选根规则**（`main.cpp` 的 `hud_pick_root`；修复真机"超星首页没有 WebView → 挂不上"）：

1. 最后一个**含 WebView 且 `isAttachedToWindow()==true`** 的根 ViewGroup（题目/考试窗口，最优）；
2. 最后一个含 WebView 的根（页面加载中、还没 attach 时走这条）；
3. 都找不到 → 退到最后一个**已 attach 的根 ViewGroup**（超星首页等原生页面没有 WebView，走这条）；
4. 再退到最后一个根 ViewGroup；**一个 ViewGroup 都没有才 WARN**
   （`#HUD：mViews 里一个可用根 ViewGroup 都没有…`）。

- **容器跟踪 / Activity 重建自动重挂**：C 侧每次 HUD 触发都重新从 `mViews` 取根，并用
  weak global ref 记住上次成功挂载的容器，日志区分四种情况：
  `HUD 首次挂载：选根=…` / `HUD 容器未变（同一根…）` /
  `HUD 容器变化（Activity 重建/换窗口）→ 从旧根摘下、重挂到新根` /
  `HUD 容器已失效（isAttachedToWindow=false）→ 重挂`。
  Java `CxHud.attach` 幂等：跨根时先 `removeView` 旧根再 `addView` 新根（不会把同一个 View
  加进两个父容器），且用**真实的 `getParent()`** 判断是否还被挂在目标根上
  （宿主重建窗口时 `sParent` 会过期，只看它永远不会重挂）。
- `CxHud` API：`attach(ViewGroup, String)`（幂等；换窗口自动搬）、`update(String)`、
  `detach()`、`toggle(ViewGroup,String)`；**线程安全**：主线程直接跑，非主线程 post 到主线程
  并等结果（最多 1s，绝不在主线程上阻塞）；
- **失败只 WARN 不崩**：CxHud 内部所有入口 `catch (Throwable)`，`AgentBridge` 再包一层
  （跨 JNI 只返回 boolean）。HUD 挂不上不影响读题/作答；
- **无需权限**；**点击 HUD = 隐藏**（再次 show/update 恢复）；
- **老 dex 兼容**：没有 `hudShow/hudHide` 的 dex 只 WARN 一次后忽略 `#HUD`，其它链路照旧；
- 生命周期：HUD 跟着宿主窗口走；**Activity 重建 / 切页后下次 HUD 触发会自动重挂**
  （见上面的容器跟踪），点击隐藏后再次 show/update 会恢复显示。

### 2.3 触发表

| 触发文件内容 | 行为 |
|---|---|
| `#HUD show` | 挂上（无文本 → 复用上次文本，没有就 `cx-agent`） |
| `#HUD show 正在答题 3/10` | 挂上并显示指定文字（中文 UTF-8 可用） |
| `#HUD update 已答 5 题` | 同 `show`（`update` 只是语义别名，**关键词后**才是文本） |
| `#HUD 已答 5 题` | 等价 `#HUD show 已答 5 题` |
| `#HUD hide` | 摘掉（幂等） |
| `#HUD toggle` | 显示↔隐藏（音量键 VolUp+VolDown 组合默认发这个） |

> 文本：取命令关键词之后的**第二段**（同行）或**第二行**——`#HUD show 状态测试` 与
> `#HUD show\n状态测试` 都认；最多 255 字节（`CxHud` 再截到 300 字符、最多 2 行显示）。
> 想从手机端改：KSU WebUI 的自定义触发就是往同一条 `cache/cx-trigger` 写。
>
> 日志（`logcat -s cx-agent hud`）：
> `HUD 触发：show/update（N 字节文本「…」）`（poller）→
> `HUD 首次挂载：选根=…` / `HUD 容器变化…→ 重挂` / `HUD 容器未变…`（主线程选根）→
> `HUD show ok：N 字节文本（text=…）` → `cx-agent-core I hudShow ok: text=Nch` →
> `cx-agent-hud I 首次挂载/重挂：parent=DecorView` + `attach ok：…`。

### 2.4 真机验证步骤（预期日志）

```powershell
# 1) 先在**超星首页**（原生页面，通常没有 WebView）验兜底：这是上一轮真机报
#    "mViews 里找不到可挂载的 ViewGroup" 的场景
# 2) 挂 HUD（root 写触发文件，和既有 #AI2 完全同一条通道）
adb shell "su -c 'printf \"#HUD show 状态测试\" > /data/data/com.chaoxing.mobile/cache/cx-trigger'"
adb logcat -s cx-agent:* cx-agent-hud:* cx-agent-core:*

# 预期（按顺序，约 0.5~2s 内）：
#   cx-agent I  HUD 触发：show/update（12 字节文本「状态测试」）
#   cx-agent I  Handler.post=1 / nativeRun：已上主线程
#   cx-agent I  HUD 首次挂载：选根=无 WebView，退到最后根 ViewGroup（已 attach）   ← 首页走这条
#               （有 WebView 的页面则显示 "选根=含 WebView 的根（已 attach）"）
#   cx-agent I  HUD show ok：12 字节文本（text=状态测试）
#   cx-agent-core I hudShow ok: text=12ch
#   cx-agent-hud I 首次挂载：parent=DecorView
#   cx-agent-hud I attach ok：text=12ch parent=DecorView
# 屏幕上：左上角出现半透明黑底圆角小条（"状态测试"）；点它 → 消失（`点击 HUD → 隐藏`）

# 3) 换文字 / 隐藏
adb shell "su -c 'printf \"#HUD update 第二行\" > /data/data/com.chaoxing.mobile/cache/cx-trigger'"
adb shell "su -c 'printf \"#HUD hide\" > /data/data/com.chaoxing.mobile/cache/cx-trigger'"
# 预期：HUD 容器未变（同一根…）→ HUD show ok；再 HUD hide ok / detach ok

# 4) Activity 重建自动重挂：进另一个页面（Activity/窗口变了）后再发
adb shell "su -c 'printf \"#HUD show 重建测试\" > /data/data/com.chaoxing.mobile/cache/cx-trigger'"
# 预期：cx-agent I HUD 容器变化（Activity 重建/换窗口）→ 从旧根摘下、重挂到新根（选根=…）
#       cx-agent-hud I 重挂：parent=… （旧=…）
#       屏幕上 HUD 出现在新页面上（而不是留在旧页面/消失）

# 5) 音量键组合键（需要 §1 的 daemon 已部署并在跑）
#    同时按住 VolUp+VolDown 再松开 → 悬浮窗出现；再来一次 → 消失
#    预期 cx-volkey I 手势命中 → cx-agent I HUD 触发：toggle → HUD toggle：现在显示=1/0（选根=…）
```

### 2.5 已知限制

- 位置固定为「左上，距边 8dp、距顶 56dp」（避开状态栏/标题栏），暂不支持拖动；
- 一次只一个 HUD（状态条，不是日志窗）；文案上限 300 字符；
- **重挂是"下次 HUD 触发时"做的**（不做后台定时巡检）：Activity 重建后如果一直不发 HUD 指令，
  旧 View 随旧窗口一起消失（不会有内存泄漏）；想让新窗口立刻有 HUD，就再发一次 `#HUD show/update`；
- 首页等无 WebView 页面走"最后根 ViewGroup"兜底；极端情况下 `mViews` 里一个 ViewGroup 都没有
  （窗口还没建好）仍会 WARN，等页面起来再发即可；
- HUD 文本由调用方（触发协议/音量键/将来的状态机）决定，本轮**不**自动显示答题进度。

---

## 3. 构建 / 闸门 / 排查

### 3.1 构建

```powershell
python agent/tools/build_core.py --no-sync     # 只重编 agent-core dex（CxHud/AgentBridge 改动后至少跑这个）
MSYS_NO_PATHCONV=1 sh agent/build.sh           # 全量：dex（--emit-header）→ zygisk 壳 → cxvolkeyd
```

`build.sh` 里本轮只**追加**了 cxvolkeyd 的编译/push 与 service.sh 安装；zygisk 壳编译参数未动。

### 3.2 桌面闸门（不依赖设备）

```powershell
$env:PYTHONIOENCODING='utf-8'   # 控制台 GBK，Python 打印中文/emoji 会 UnicodeEncodeError
python agent/tools/sync_core_sources.py --check     # 期望 RESULT: PASS
python agent/tools/gen_answer_js.py --check         # 期望 RESULT: PASS
python agent/tools/gen_flow_js.py --check           # 期望 RESULT: PASS
python agent/tools/gen_answer_assets.py --check     # 期望 RESULT: PASS
python agent/tools/gen_flow_assets.py --check       # 期望 RESULT: PASS
python agent/tools/test_parser_jvm.py               # 期望 RESULT: PASS
python agent/tools/test_answer_scripts_jvm.py       # 期望 RESULT: PASS
python agent/tools/test_flow_jvm.py                 # 期望 RESULT: PASS
python agent/tools/test_vision_jvm.py               # 期望 RESULT: PASS
```

C/native 侧（DESKTOP NDK 语法检查，不产设备产物）：

```powershell
# ① zygisk 壳（期望 exit 0；只有 ai_pipeline.h 的既有 -Wformat-extra-args warning）
& "$env:NDK\toolchains\llvm\prebuilt\windows-x86_64\bin\aarch64-linux-android24-clang++.cmd" `
  -std=c++17 -fsyntax-only -Iagent/zygisk/src agent/zygisk/src/main.cpp

# ② 音量键 daemon（期望 exit 0；本机 NDK 28.2.13676358 实测 -Wall -Wextra 无警告）
& "$env:NDK\toolchains\llvm\prebuilt\windows-x86_64\bin\aarch64-linux-android24-clang.cmd" `
  -std=c11 -Wall -Wextra -fsyntax-only agent/src/cxvolkey.c
```

### 3.3 真机排查表

| 症状 | 先看什么 |
|---|---|
| 按音量键毫无反应 | `pidof cxvolkeyd` 有没有值；`logcat -s cx-volkey`；`cxvolkeyd --list` 是否列出设备 |
| 有"手势命中"但超星没答 | `ls -lZ /data/data/com.chaoxing.mobile/cache/cx-trigger*`；`logcat -s cx-agent` 看有没有"触发文件命中"；看 `写触发失败：open(...) errno=` |
| 触发文件在但 poller 不消费 | 文件 mtime 是否 >10s（会被当过期丢弃，日志有 WARN）；超星进程是否就是注入的那个（`pidof`） |
| 触发写了但立刻被丢弃 | 目标进程在后台（日志"目标在后台 … oom_score_adj=…"）；把 `max_oom_adj` 调低/关 `require_foreground` 复验 |
| daemon 反复重启/两个实例 | `cat /data/adb/modules/cxagent/cxvolkey.pid`；`logcat -s cx-volkey` 里 flock 相关行 |
| HUD 不出现 | `logcat -s cx-agent hud` 按顺序看：有没有 `HUD 首次挂载：选根=…`（有=选根成功，问题在 Java 侧，再看 `cx-agent-hud`）；`mViews 里一个可用根 ViewGroup 都没有`=窗口还没 DecorView；`老 dex`WARN=没重编 dex（要看到 `agent-core 已装载 … hud=有`）；`HUD show 失败`=CxHud 内部异常（logcat 有堆栈，但不会崩） |
| HUD 留在旧页面 / 点没反应 | 看是否有 `HUD 容器变化…→ 重挂` 与 `cx-agent-hud 重挂：parent=…（旧=…）`；若没有说明 `mViews` 还没换（等新页面起来再发一次 `#HUD show`）；HUD 出现但立刻没了 = 点到了它（点击=隐藏） |
| 触发文件写不进（SELinux） | `ls -lZ /data/data/com.chaoxing.mobile/cache/`；手工补救：`su -c 'restorecon -R /data/data/com.chaoxing.mobile/cache'`，再按一次键 |

---

## 4. 本轮改动清单 / 下一刀

**新增**

- `agent/src/cxvolkey.c`（cxvolkeyd：手势状态机 + 目标检查 + 原子写 + SELinux 标签复制 + selftest/list/dry-run）
- `agent/service.sh`（KernelSU late_start 拉起 daemon）
- `agent/core/src/cxagent/core/CxHud.java`（应用内 HUD：attach/update/detach/toggle）
- 本文件

**改动（都只做追加/最小侵入）**

- `agent/build.sh`：追加 cxvolkeyd 编译 + push + service.sh 安装（zygisk 壳编译参数未动）
- `agent/zygisk/src/main.cpp`：`#HUD` 触发协议；`nativeRunImpl` 里 HUD 主线程注入（mViews 选根）；
  `ensureCoreClass` 查 hud 方法（老 dex 回退 WARN）；`dispatchMainThread` 返回 bool；
  **触发文件 >10s 过期丢弃**（`CX_TRIGGER_STALE_MS`）
- `agent/core/src/cxagent/core/AgentBridge.java`：追加 `hudShow/hudHide/hudToggle`（既有方法未动）

**修复轮（2026-10-29，真机首验后）**

- `agent/zygisk/src/main.cpp`（HUD 段）：
  - **选根加兜底**：原来只挑"含 WebView 的根"，超星首页（原生页面）没有 WebView ⇒
    真机打 `mViews 里找不到可挂载的 ViewGroup`。现在按 ①含 WebView+已 attach →
    ②含 WebView → ③最后根 ViewGroup+已 attach → ④最后根 ViewGroup 依次退，都没有才 WARN；
    选根原因写进日志（`HUD 首次挂载：选根=…`）；
  - **容器跟踪/Activity 重建自动重挂**：新增 weak global ref 记住上次挂载的容器，日志区分
    `HUD 容器未变` / `HUD 容器变化（Activity 重建/换窗口）→ …重挂` /
    `HUD 容器已失效（isAttachedToWindow=false）→ 重挂`；
  - **`#HUD update <text>` 解析修正**（旧实现会把关键词 `update` 当成文本一起显示）；
    文本支持"关键词后第二段"与"第二行"（`#HUD show\n状态测试`）。
- `agent/core/src/cxagent/core/CxHud.java`：
  - `attach` 用**真实 `getParent()`** 判断是否要重挂（宿主整窗丢弃后 `sParent` 会过期，
    只看 sParent 永远不会重挂）；跨根先 `removeView` 旧根再 `addView` 新根（不会重复 add）；
  - `toggle` 显示前检测容器变化/失效 → 走重挂；`detach` 优先从真实父容器摘。
- `agent/src/cxvolkey.c`：
  - 默认 `double_cmd` 从 `#AI2` 改为 **`#AI2R`**（刷新页面再作答）；
  - 旧 `cxvolkey.conf` 兼容：缺失键用新默认，显式写的旧值保留（日志打
    `兼容提示：旧配置显式写了 double_cmd=#AI2…`）；`cx_cfg_log` 增加"改配置需重启/SIGHUP"提示。
- `agent/service.sh`：本轮**无需改动**（pidof 防重入 / 清残留触发 / nohup 逻辑不变）。

**本机产物基线**（NDK `28.2.13676358` + Hikari，`-O2`，与 build.sh 同参数；⚠️ 与 ai2-chain 同时落地的
`#AI2R` 改动一起编的，不是本切片单独的值）：

| 产物 | 大小 | md5（strip 后） |
|---|---|---|
| `agent/out/arm64-v8a/libcxagentzygisk.so` | 2 971 816 B（未 strip 2 985 208 B） | `BA0E5891EE0FB294C9589E2A6A7A5519` |
| `agent/out/arm64-v8a/cxvolkeyd` | 25 856 B | `4BC26DE24FA7611C7C16F2F87F97FDC2` |
| `agent/core/out/dex/classes.dex`（`agent-core.jar` 936 851 B） | 2 898 092 B | — |

> 部署后按交接文档 §2 的规矩核对：设备上 so 的 **md5/大小**、`modules_info` 里有 `fd=`、
> `/proc/uptime` 证明真重启过（曾发生 push 说"已布置"但设备还是旧 so）。

**下一刀（未做，按价值排序）**

1. HUD 变成**真状态条**：poller/流水把阶段（读题/请求/作答/翻页）写进 HUD（C 侧
   `hudShow` 已有，只差状态机接线）；
2. HUD 后台定时巡检重挂（现在只在"下次 HUD 触发"时重挂，Activity 重建后不触发就一直不在）；
3. HUD 可拖动/可点击按钮（点一下 = 触发 `#AI2`）——需要 Java→C 的反向通道（或写触发文件自喂）；
4. 音量键手势参数化更多（如 VolDown 长按 = 取消/暂停、三连击 = 停止自动流水）；
5. 屏幕关闭时忽略（读屏幕状态，避免媒体场景误触）。

---

## 6. 发行与模块更新（KernelSU/Magisk updateJson）

本模块就是标准 KernelSU/Magisk 模块，管理器支持两种更新方式：用户手动选 zip 安装，或
`module.prop` 里写 `updateJson=<https URL>` 让管理器"检查更新"（比较 `versionCode` 后下载 `zipUrl`）。

### 6.1 打包模块 zip

```sh
MSYS_NO_PATHCONV=1 sh agent/build.sh          # 产物在 agent/out/arm64-v8a/
python agent/tools/pack_module.py             # → agent/out/cxagent-<version>.zip
```

zip 内容（标准模块结构）：`module.prop`、`service.sh`、`bin/cxvolkeyd`、`zygisk/arm64-v8a.so`、
`webroot/index.html`、`META-INF/com/google/android/{update-binary,updater-script}`。

### 6.2 生成更新清单 update.json

**GitHub Releases 模式（当前发行方式，与 LSPosed 模块共用同一个 releases 页面）**：

```sh
python agent/tools/pack_module.py --github-repo Xposed-Modules-Repo/com.yinshibai.chaoxingx
```

生成 `agent/out/cxagent.zip`（固定文件名，便于 `releases/latest/download/` 稳定链接）、
`agent/out/update.json` 与 `agent/update.json`；`module.prop` 里写入：

```
updateJson=https://github.com/Xposed-Modules-Repo/com.yinshibai.chaoxingx/releases/latest/download/update.json
```

每次发版在同一个 GitHub Release 里上传 3 个资产（`releases/latest/download/<name>` 永远指向最新 release）：

| 资产 | 用途 |
|---|---|
| `cxagent.zip` | Zygisk 模块包（KernelSU/Magisk 检查更新时下载它） |
| `update.json` | 更新清单（version/versionCode/zipUrl/size/sha256/changelog） |
| `<lsposed>.apk` | LSPosed 模块包（保持你们原有发布方式，LSPosed 管理器从同一页面检查更新） |

⚠️ **`changelog` 要放更新说明文本，不是发行页 URL**（2026-10-29 用户反馈"为什么更新日志是发行页"）：
打包器默认读 `agent/CHANGELOG.md` 里 **`## <module.prop 的 version>`** 开头的那一段作为 `changelog`；
发版前把这一版的改动写到文件最上面（可多行、可中文），更新弹窗就会直接显示这些字。
只有找不到对应段落时才会回退成发行页 URL（并打印 ⚠️ 提醒）。

**通用静态目录模式**（备选）：

```sh
python agent/tools/pack_module.py --update-json https://你的静态目录/cxagent
```

生成 `agent/out/update.json` 与 `agent/update.json`，字段：
`version` / `versionCode` / `zipUrl` / `size` / `sha256` / `changelog`；
同时把 `updateJson=https://你的静态目录/cxagent/update.json` 写进**zip 内** `module.prop`。

### 6.3 发布步骤

**CI（推荐，一次构建两个模块）**：`.github/workflows/build-amice.yml` 已扩展——

1. Actions → Build with Amice → Run workflow（`module_repo` 只在生成更新清单时用，默认正式地址）；
2. 同一次运行会构建 Amice 混淆的 LSPosed APK **和** Zygisk 模块包，并把固定命名的三样资产挂到
   **本仓库的滚动 Release**（`amice-latest`，prerelease，每次覆盖）：
   `app-release.apk`（LSPosed）/ `cxagent.zip`（Zygisk 模块）/ `update.json`（更新清单）；档位与 commit 写在 Release 说明里；
3. 发布正式版时人工下载这三样，**带上更新日志**在
   https://github.com/Xposed-Modules-Repo/com.yinshibai.chaoxingx/releases 新建 release 上传（不会自动对外发布）。

**手动发布（备选）**：

1. `sh agent/build.sh` 构建 → `python agent/tools/pack_module.py --github-repo Xposed-Modules-Repo/com.yinshibai.chaoxingx` 打包；
2. 打开 https://github.com/Xposed-Modules-Repo/com.yinshibai.chaoxingx/releases 新建 release，
   上传 `agent/out/cxagent.zip`、`agent/out/update.json` 和 LSPosed 模块的 apk（同一 release）；
3. 仓库 `agent/module.prop` 已带 `updateJson=…/releases/latest/download/update.json`，
   所以 `sh agent/build.sh push` 部署到设备的模块也带更新检查；
4. 用户打开 KernelSU → 模块 → 检查更新 即可看到新版本；LSPosed 用户在同一个页面检查即可。

⚠️ `updateJson` 必须是 https；版本比较用 `versionCode`，每次发版必须递增（当前 `v2.0.3` / `2026102913`）；
⚠️ **只改 `update.json` 不改 `module.prop` 的 versionCode = 管理器永远不提示更新**（2026-10-29 实际踩到：
仓库里 update.json 一直说 `v1.0.0/10000`，用户设备装的也是 `10000`，KernelSU 比较后认为"已是最新"）。
发版前先把 `agent/module.prop` 的 `version`/`versionCode` 改到比线上大（建议与 `app/build.gradle.kts`
的 versionName/versionCode 同步），再打包/跑 CI；发布时 `update.json` 和 zip 必须一起替换。
⚠️ 更新包是用户级模块，安装前无需卸载（同签名模块原地升级）。
