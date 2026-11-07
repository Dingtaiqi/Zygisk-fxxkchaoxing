package android.util;

/** 桌面 JVM 测试替身：android.jar 的 Log 是 stub（运行期抛异常），这里给纯 JVM 测试用。 */
public final class Log {
    private Log() {
    }

    public static int i(String tag, String msg) { System.out.println("I/" + tag + ": " + msg); return 0; }
    public static int d(String tag, String msg) { System.out.println("D/" + tag + ": " + msg); return 0; }
    public static int w(String tag, String msg) { System.out.println("W/" + tag + ": " + msg); return 0; }
    public static int e(String tag, String msg) { System.out.println("E/" + tag + ": " + msg); return 0; }
    public static int e(String tag, String msg, Throwable t) { System.out.println("E/" + tag + ": " + msg + " " + t); return 0; }
}
