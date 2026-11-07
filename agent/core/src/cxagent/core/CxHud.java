package cxagent.core;

import android.graphics.drawable.GradientDrawable;
import android.os.Handler;
import android.os.Looper;
import android.util.Log;
import android.util.TypedValue;
import android.view.Gravity;
import android.view.View;
import android.view.ViewGroup;
import android.widget.FrameLayout;
import android.widget.TextView;

import java.util.concurrent.CountDownLatch;
import java.util.concurrent.TimeUnit;

/**
 * 应用内悬浮窗（HUD）第一切片：把一小块状态文字挂到超星**当前窗口的 decor view** 上。
 *
 * <p>为什么不用 {@code SYSTEM_ALERT_WINDOW}：那是"系统级悬浮窗"，要用户手动授予
 * "显示在其他应用上层"权限，还得起一个 Service；我们要的东西在注入进程里现成就有——
 * {@code WindowManagerGlobal.mViews} 给的根 View 就是当前窗口的 DecorView，
 * 直接 {@code addView} 上去即可，**零权限、零 hook、零新进程**。
 *
 * <p>调用链（全部发生在注入进程内）：
 * <pre>
 *   C 壳 nativeRunImpl（主线程，main.cpp）
 *     → mViews 里挑"含 WebView 的根 ViewGroup"
 *     → AgentBridge.hudShow(root, text)      （JNI 入口，异常边界）
 *     → CxHud.attach(root, text)             ← 本类
 * </pre>
 *
 * <p>设计约束（都是踩过的坑，改之前先读）：
 * <ul>
 *   <li><b>幂等</b>：attach 可以反复调（重复 {@code #HUD show} 只更新文字），
 *       换了窗口/DecorView 才重新挂；</li>
 *   <li><b>失败只 WARN 不崩</b>：本类跑在**宿主进程**里，任何 Throwable 都不能冒出去
 *       （HUD 挂不上绝不能影响读题/作答主链路），统一 {@code catch (Throwable)}；</li>
 *   <li><b>静态初始化只放字面量</b>：{@code <clinit>} 里不 new Handler / 不解析资源
 *       （AGENTS.md 铁律：静态初始化抛异常会让整个类连方法一起不可用）；</li>
 *   <li><b>主线程 Handler</b>：View 操作只在主线程做；本类自己判断线程，
 *       非主线程调用会 post 过去并等结果（最多 1s，不阻塞主线程）。</li>
 * </ul>
 *
 * <p>生命周期：挂上去的 View 跟着宿主窗口走。Activity 重建/换页后旧的 DecorView 连同
 * 我们的 View 一起被移除，此时再发一次 {@code #HUD show} 就会重新挂到新窗口上
 * （C 壳每次都会重新从 mViews 取根）。点击 HUD 自己 = 隐藏（再次 show 可恢复）。
 *
 * <p>本类**不**读配置、不联网、不写文件；它只是 C 壳的一个"显示终端"。
 */
public final class CxHud {

    private static final String TAG = "cx-agent-hud";

    /** 默认文案（{@code #HUD show} 不带文本时用）。 */
    private static final String DEFAULT_TEXT = "cx-agent";

    /** 文案上限：HUD 是状态条不是日志窗，超长截断（防 C 侧传进来一整段 AI 文本）。 */
    private static final int MAX_TEXT_CHARS = 300;

    /** 非主线程调用时等主线程做完的上限（正常路径都在主线程，走不到这里）。 */
    private static final long MAIN_WAIT_MS = 1000L;

    /** 半透明黑底（0xB3 = 70% 不透明）。 */
    private static final int BG_COLOR = 0xB3000000;
    /** 细描边，浅白（让 HUD 在白色页面上也能看出边界）。 */
    private static final int STROKE_COLOR = 0x66FFFFFF;
    private static final int TEXT_COLOR = 0xFFFFFFFF;

    /** 静态字段只放"空/字面量"，Handler 懒建（见类注释的铁律）。 */
    private static final Object LOCK = new Object();
    private static Handler sMainHandler;
    private static volatile TextView sView;
    private static volatile ViewGroup sParent;
    private static volatile boolean sVisible;

    private CxHud() {
    }

    // ── 公开 API（C 壳经 AgentBridge 转发进来） ──────────────────────────

    /**
     * 挂载/更新 HUD（幂等）。
     *
     * <p>已经挂在这个 root 上 → 只更新文字并置前；换了 root（Activity 重建）→ 从旧
     * 父容器摘下再挂到新 root；没挂过 → 创建 View 并 addView。
     *
     * @param root 当前窗口的根 ViewGroup（C 壳从 {@code mViews} 里挑的、含 WebView 的那个）
     * @param text 状态文字（null/空 → {@link #DEFAULT_TEXT}；超长截断）
     * @return true = 已挂上/已更新；false = 失败（已 WARN，调用方继续跑别的）
     */
    public static boolean attach(final ViewGroup root, final String text) {
        if (root == null) {
            Log.w(TAG, "attach: root=null（mViews 里没有可挂载的 ViewGroup？）");
            return false;
        }
        final String t = sanitize(text);
        return runOnMain(() -> attachMain(root, t));
    }

    /**
     * 只更新文字（不创建、不换父容器）。
     *
     * @return true = 更新成功；false = 当前没挂载（调用方应先 {@link #attach}）
     */
    public static boolean update(final String text) {
        final String t = sanitize(text);
        return runOnMain(() -> updateMain(t));
    }

    /**
     * 移除 HUD（View 从窗口摘掉并释放静态引用）。
     *
     * @return true = 本来挂着且已移除；false = 本来就没挂（幂等，不算错误）
     */
    public static boolean detach() {
        return runOnMain(CxHud::detachMain);
    }

    /**
     * 切换显隐：可见 → 隐藏（保留 View，{@code update} 可恢复）；不可见/未挂载 → 挂载。
     *
     * @param root 未挂载时需要的根 ViewGroup
     * @param text 未挂载时用的文案
     * @return true = 操作后**正在显示**
     */
    public static boolean toggle(final ViewGroup root, final String text) {
        final String t = sanitize(text);
        return runOnMain(() -> toggleMain(root, t));
    }

    /** 当前是否可见（C 壳日志/调试用；不保证与宿主窗口同帧）。 */
    public static boolean isVisible() {
        return sVisible;
    }

    // ── 主线程实现（全部 catch(Throwable)：宿主进程里不能冒异常） ────────

    private static boolean attachMain(ViewGroup root, String text) {
        try {
            TextView v = sView;
            if (v == null) {
                v = createView(root);
                if (v == null) {
                    return false;
                }
            }
            final ViewGroup oldParent = sParent;
            final ViewGroup parentNow = parentOf(v);
            // 需要（重）挂的三种情况：
            //   ① 从没挂过（sParent == null）；
            //   ② 换根：Activity 重建/切页后 mViews 里是**另一个** DecorView（sParent != root）；
            //   ③ 被宿主从当前父容器摘掉（parentNow != root，典型是窗口销毁；sParent 还指着旧根）。
            // ⚠️ 只比 sParent 不够：Activity 重建时旧 DecorView 整个被丢弃，v.getParent() 已变
            //    null，而 sParent 仍指向旧根 —— 必须用真实 getParent() 判断，否则永远不会重挂。
            if (oldParent != root || parentNow != root) {
                if (parentNow != null) {
                    try {
                        parentNow.removeView(v);
                    } catch (Throwable t) {
                        Log.w(TAG, "从当前父容器移出 HUD 失败（继续挂新容器）", t);
                    }
                }
                if (oldParent != null && oldParent != parentNow && oldParent != root) {
                    try {
                        oldParent.removeView(v);
                    } catch (Throwable t) {
                        Log.w(TAG, "从旧父容器移出 HUD 失败（继续挂新容器）", t);
                    }
                }
                try {
                    root.addView(v, buildLayoutParams(root));
                } catch (Throwable t) {
                    Log.w(TAG, "addView 失败（root=" + root.getClass().getName() + "）", t);
                    sParent = null;
                    return false;
                }
                sParent = root;
                Log.i(TAG, (oldParent == null ? "首次挂载" : "重挂")
                        + "：parent=" + root.getClass().getSimpleName()
                        + (oldParent == null ? ""
                           : "（旧=" + oldParent.getClass().getSimpleName() + "）"));
            }
            v.setText(text);
            v.setVisibility(View.VISIBLE);
            try {
                v.bringToFront();
            } catch (Throwable ignored) {
                // 某些父容器不支持置前：不影响显示，不刷日志
            }
            sVisible = true;
            Log.i(TAG, "attach ok：text=" + text.length() + "ch parent="
                    + root.getClass().getSimpleName());
            return true;
        } catch (Throwable t) {
            Log.w(TAG, "attach 失败（host 进程不崩：只 WARN）", t);
            return false;
        }
    }

    /** v 真实的父容器（可能和 sParent 不一致：宿主会整窗丢弃 / 把我们的 View 摘掉）。 */
    private static ViewGroup parentOf(View v) {
        try {
            android.view.ViewParent p = v.getParent();
            return (p instanceof ViewGroup) ? (ViewGroup) p : null;
        } catch (Throwable t) {
            Log.w(TAG, "getParent 失败", t);
            return null;
        }
    }

    private static boolean updateMain(String text) {
        try {
            TextView v = sView;
            if (v == null || sParent == null) {
                Log.w(TAG, "update: HUD 未挂载，忽略（先 #HUD show）");
                return false;
            }
            if (parentOf(v) != sParent) {
                Log.w(TAG, "update: HUD 父容器已变/已被宿主摘掉（窗口重建？），忽略本次 update；"
                        + "调用方应改用 show/attach 重挂");
                return false;
            }
            v.setText(text);
            v.setVisibility(View.VISIBLE);
            sVisible = true;
            return true;
        } catch (Throwable t) {
            Log.w(TAG, "update 失败", t);
            return false;
        }
    }

    private static boolean detachMain() {
        try {
            TextView v = sView;
            ViewGroup p = sParent;
            final ViewGroup parentNow = (v != null) ? parentOf(v) : null;
            sView = null;
            sParent = null;
            sVisible = false;
            if (v == null) {
                return false;
            }
            // 优先从"真实父容器"摘（sParent 可能是旧根）；真实父容器没有才退回 sParent。
            if (parentNow != null) {
                try {
                    parentNow.removeView(v);
                } catch (Throwable t) {
                    Log.w(TAG, "removeView(真实父容器) 失败（就当已移除）", t);
                }
            } else if (p != null) {
                try {
                    p.removeView(v);
                } catch (Throwable t) {
                    Log.w(TAG, "removeView 失败（就当已移除）", t);
                }
            }
            Log.i(TAG, "detach ok");
            return true;
        } catch (Throwable t) {
            Log.w(TAG, "detach 失败", t);
            return false;
        }
    }

    private static boolean toggleMain(ViewGroup root, String text) {
        try {
            TextView v = sView;
            if (v != null && sVisible) {
                v.setVisibility(View.GONE);
                sVisible = false;
                Log.i(TAG, "toggle → 隐藏");
                return false;
            }
            if (v == null) {
                return attachMain(root, text);
            }
            if (sParent != root || parentOf(v) != root) {
                // 隐藏期间 Activity 重建/换窗口：旧根已废，先按 attach 重挂（幂等）再显示
                Log.i(TAG, "toggle → 显示前检测到容器变化/失效，重挂");
                return attachMain(root, text);
            }
            v.setText(text);
            v.setVisibility(View.VISIBLE);
            sVisible = true;
            try {
                v.bringToFront();
            } catch (Throwable ignored) {
                // 同 attachMain
            }
            Log.i(TAG, "toggle → 显示");
            return true;
        } catch (Throwable t) {
            Log.w(TAG, "toggle 失败", t);
            return false;
        }
    }

    /** 用户点击 HUD = 隐藏（保留 View，下次 show/update 恢复）。 */
    private static void hideByUser() {
        try {
            TextView v = sView;
            if (v != null) {
                v.setVisibility(View.GONE);
                sVisible = false;
                Log.i(TAG, "点击 HUD → 隐藏");
            }
        } catch (Throwable t) {
            Log.w(TAG, "点击隐藏失败", t);
        }
    }

    // ── View 创建/样式 ────────────────────────────────────────────────

    private static TextView createView(ViewGroup root) {
        try {
            float d = root.getResources().getDisplayMetrics().density;
            TextView v = new TextView(root.getContext());
            GradientDrawable bg = new GradientDrawable();
            bg.setColor(BG_COLOR);
            bg.setCornerRadius(8f * d);
            bg.setStroke(Math.max(1, Math.round(d)), STROKE_COLOR);
            v.setBackground(bg);
            v.setTextColor(TEXT_COLOR);
            v.setTextSize(TypedValue.COMPLEX_UNIT_SP, 12f);
            int padH = Math.round(10f * d);
            int padV = Math.round(6f * d);
            v.setPadding(padH, padV, padH, padV);
            v.setMaxLines(2);
            v.setEllipsize(android.text.TextUtils.TruncateAt.END);
            v.setClickable(true);
            v.setOnClickListener(x -> hideByUser());
            v.setTag(TAG);
            sView = v;
            sVisible = false;
            Log.i(TAG, "HUD view 已创建（TextView + 半透明圆角；点击隐藏）");
            return v;
        } catch (Throwable t) {
            Log.w(TAG, "创建 HUD view 失败（Context/主题异常？）", t);
            sView = null;
            return null;
        }
    }

    private static ViewGroup.LayoutParams buildLayoutParams(ViewGroup root) {
        int wrap = ViewGroup.LayoutParams.WRAP_CONTENT;
        if (root instanceof FrameLayout) {
            FrameLayout.LayoutParams lp =
                    new FrameLayout.LayoutParams(wrap, wrap, Gravity.TOP | Gravity.START);
            float d = root.getResources().getDisplayMetrics().density;
            int side = Math.round(8f * d);
            // 顶部留 ~56dp：避开状态栏与页面标题栏（DecorView 坐标系从窗口顶开始）
            lp.setMargins(side, Math.round(56f * d), side, 0);
            return lp;
        }
        // 非 FrameLayout 的根（少见）：交给父容器自己生成默认 LayoutParams
        return new ViewGroup.LayoutParams(wrap, wrap);
    }

    // ── 主线程调度 ────────────────────────────────────────────────────

    /** 一个"在主线程上做、返回布尔"的小任务。 */
    private interface Op {
        boolean run();
    }

    /**
     * 在主线程执行；本来就在主线程则**同步**执行（返回真实结果）。
     *
     * <p>非主线程时 post 到主线程并最多等 {@link #MAIN_WAIT_MS}：这里等的不是主线程
     * （我们在调用线程上阻塞），所以不会死锁；超时按失败处理，只 WARN。
     */
    private static boolean runOnMain(Op op) {
        Looper main = Looper.getMainLooper();
        if (main != null && Looper.myLooper() == main) {
            return op.run();
        }
        Handler h = mainHandler();
        if (h == null) {
            Log.w(TAG, "没有主线程 Handler，放弃 HUD 操作");
            return false;
        }
        final boolean[] out = new boolean[1];
        final CountDownLatch latch = new CountDownLatch(1);
        boolean posted = h.post(() -> {
            try {
                out[0] = op.run();
            } catch (Throwable t) {
                Log.w(TAG, "主线程 HUD 任务异常", t);
            } finally {
                latch.countDown();
            }
        });
        if (!posted) {
            Log.w(TAG, "Handler.post 失败（主线程已退出？）");
            return false;
        }
        try {
            if (!latch.await(MAIN_WAIT_MS, TimeUnit.MILLISECONDS)) {
                Log.w(TAG, "等主线程执行 HUD 任务超时 " + MAIN_WAIT_MS + "ms");
                return false;
            }
        } catch (InterruptedException ie) {
            Thread.currentThread().interrupt();
            Log.w(TAG, "等待主线程 HUD 任务被中断");
            return false;
        }
        return out[0];
    }

    private static Handler mainHandler() {
        synchronized (LOCK) {
            if (sMainHandler == null) {
                try {
                    sMainHandler = new Handler(Looper.getMainLooper());
                } catch (Throwable t) {
                    Log.w(TAG, "创建主线程 Handler 失败", t);
                }
            }
            return sMainHandler;
        }
    }

    private static String sanitize(String text) {
        if (text == null) {
            return DEFAULT_TEXT;
        }
        String s = text.replace('\r', ' ').replace('\n', ' ').trim();
        if (s.isEmpty()) {
            return DEFAULT_TEXT;
        }
        if (s.length() > MAX_TEXT_CHARS) {
            s = s.substring(0, MAX_TEXT_CHARS) + "…";
        }
        return s;
    }
}
