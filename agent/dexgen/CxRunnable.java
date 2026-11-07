/** 阶段1-2：native↔Java 双向跳板。IMDCL 装载，native 方法全部 RegisterNatives 绑定。 */
public class CxRunnable implements Runnable {
    public static native void nativeRun();
    @Override public void run() { nativeRun(); }

    /** evaluateJavascript 的结果通道（release WebView 不转发 console，不可用） */
    public static class Cb implements android.webkit.ValueCallback<String> {
        public int tag = 0;
        public Cb(int t) { tag = t; }
        @Override public void onReceiveValue(String v) { nativeResult(tag, v); }
        public native void nativeResult(int tag, String v);
    }

    /** HTTP POST 通道（旧 #AI 链路的 AI/OCS 请求用；后台线程，结果回 native）
     *
     *  <p>超时按<b>一代同用途通道</b>由 native 侧传入（见 main.cpp 的 CX_FETCH_* 常量）：
     *  AI 30s/180s（一代 ModuleMain.java:9779/:9780）、OCS 5s/8s（OcsAnswerer.java:35/:36）、
     *  #FETCH 15s/90s（一代无对应，沿用原值）。connectMs/readMs ≤ 0 时用默认 15s/90s。
     *  超时结果交给 native 的回调是 (tag, -1, "ERR:...")，上层按失败处理 —— 与一代"超时算失败、
     *  不重试"一致（重试由上层策略决定，本跳板不重试）。 */
    public static class Fetcher {
        public static native void nativeResponse(int tag, int code, String body);
        public static void post(final int tag, final String url,
                                final String json, final String bearer,
                                final int connectMs, final int readMs) {
            final int ct = connectMs > 0 ? connectMs : 15000;
            final int rt = readMs > 0 ? readMs : 90000;
            Thread t = new Thread(new Runnable() {
                @Override public void run() {
                    try {
                        java.net.HttpURLConnection c = (java.net.HttpURLConnection)
                                new java.net.URL(url).openConnection();
                        try {
                            c.setRequestMethod("POST");
                            c.setConnectTimeout(ct);
                            c.setReadTimeout(rt);
                            c.setDoOutput(true);
                            c.setRequestProperty("Content-Type", "application/json");
                            if (bearer != null && bearer.length() > 0)
                                c.setRequestProperty("Authorization", "Bearer " + bearer);
                            byte[] b = json.getBytes("UTF-8");
                            c.getOutputStream().write(b);
                            int code = c.getResponseCode();
                            java.io.ByteArrayOutputStream bo = new java.io.ByteArrayOutputStream();
                            java.io.InputStream in = code >= 400 ? c.getErrorStream() : c.getInputStream();
                            if (in != null) {
                                byte[] buf = new byte[8192];
                                int n;
                                while ((n = in.read(buf)) > 0) bo.write(buf, 0, n);
                            }
                            nativeResponse(tag, code, new String(bo.toByteArray(), "UTF-8"));
                        } finally {
                            c.disconnect();
                        }
                    } catch (Exception e) {
                        nativeResponse(tag, -1, "ERR:" + e);
                    }
                }
            }, "cx-fetch");
            t.setDaemon(true);
            t.start();
        }
    }
}
