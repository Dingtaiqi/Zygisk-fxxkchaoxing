package cxagent.core;

import android.util.Log;

import java.io.ByteArrayOutputStream;
import java.io.InputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.util.Iterator;
import java.util.LinkedHashMap;
import java.util.Map;

/**
 * 题目图片下载 → data URI（{@code data:image/png;base64,...}）。
 *
 * <p><b>为什么单独抽一层</b>：这是整条图片链路里唯一"碰网络 + 碰字节"的地方，也是最容易
 * 失败的地方（超星图片要登录 Cookie / Referer，还会 403、重定向、返回 HTML 错误页）。
 * 做成纯 Java（只用 {@link HttpURLConnection} + java 标准库，不碰 WebView / okhttp）之后，
 * 桌面 JVM 闸门 {@code agent/tools/test_vision_jvm.py} 能用真实本地 HTTP server 验它，
 * 不用上设备。Android 侧只剩两件小事：{@link Log} 与 Cookie 来源（由
 * {@link AgentBridge} 注入，见 {@link CookieProvider}）。
 *
 * <p><b>与一代的关系</b>：语义照抄一代
 * {@code app/src/main/java/com/yinshibai/chaoxingx/xposed/ImageFetcher.java}
 * （Cookie 依赖注入、UA/Referer、按响应判定 MIME），差别是：
 * <ul>
 *   <li>传输层从 okhttp 换成 {@link HttpURLConnection}（agent 的 dex 不引 okhttp）；</li>
 *   <li>加"大小上限"（{@code maxBytes}，超限直接放弃，不把整张图读进内存）；</li>
 *   <li>加"魔数校验"：不是 jpeg/png/gif/webp 一律当失败（超星 403 页是 HTML，光看
 *       content-type 不可靠）；</li>
 *   <li>加 LRU 缓存（同一张图重复请求不重复下载）。</li>
 * </ul>
 *
 * <p><b>线程</b>：所有方法线程安全，可在任意后台线程调用（网络调用，调用方负责不要上主线程）。
 * 本类<b>从不抛异常</b>：失败一律返回 {@code null} 并留 WARN 日志。
 */
final class ImageFetcher {

    private static final String TAG = "cx-agent-img";

    /** 与一代一致：超星图片接口对 UA 有要求，且要带同站 Referer，否则可能 403。 */
    static final String UA = "Mozilla/5.0 (Linux; Android 12) AppleWebKit/537.36";
    static final String DEFAULT_ORIGIN = "https://mooc1-api.chaoxing.com";
    static final String REFERER = DEFAULT_ORIGIN + "/";

    /** 缓存最多条数（需求：约 20 条，避免同一题多轮请求重复下载）。 */
    private static final int CACHE_MAX_ENTRIES = 20;
    /**
     * 缓存总字节预算。
     *
     * <p>只按条数限不够：单张图最多可到 {@code maxBytes}（3 MB），20 条最坏 60 MB，
     * 会把超星进程的内存顶爆 —— 而图片链路本来只是"附件"，不该喧宾夺主。
     * 超预算时从最久未使用的开始逐出（LRU）。
     */
    private static final int CACHE_MAX_BYTES = 8 * 1024 * 1024;

    private static final Object CACHE_LOCK = new Object();
    /** accessOrder=true 的 LinkedHashMap = LRU；值 = data URI。 */
    private static final LinkedHashMap<String, String> CACHE =
            new LinkedHashMap<>(16, 0.75f, true);
    private static int sCacheBytes;

    /** 取指定 URL 的 Cookie；实现方是 Android 侧的 {@code android.webkit.CookieManager}。 */
    interface CookieProvider {
        String cookieFor(String url);
    }

    /** 可空；null = 不带 Cookie（桌面测试 / WebView 还没初始化时）。 */
    private static volatile CookieProvider sCookieProvider;

    private ImageFetcher() {
    }

    /**
     * 设置 Cookie 来源（只影响之后的下载；传 null = 清除）。
     *
     * <p>为什么不在本类里直接调 CookieManager：那样本类就离不开 Android，
     * 也就没法用桌面 JVM 真 HTTP server 验证（一代踩过同一个坑，所以也做成依赖注入）。
     */
    static void setCookieProvider(CookieProvider provider) {
        sCookieProvider = provider;
    }

    /** 清空图片缓存（测试用；生产里可选在题目切换/内存吃紧时调）。 */
    static void clearCache() {
        synchronized (CACHE_LOCK) {
            CACHE.clear();
            sCacheBytes = 0;
        }
    }

    /** 当前缓存条数（测试用）。 */
    static int cacheSize() {
        synchronized (CACHE_LOCK) {
            return CACHE.size();
        }
    }

    /**
     * 规范化图片地址：将站内相对路径（如 {@code /ananas/latex/p/123}）和协议相对路径
     * （{@code //host/path}）补全为完整 URL；其余（{@code http(s)://}、{@code data:} 等）原样返回。
     */
    static String normalizeUrl(String rawUrl) {
        if (rawUrl == null) {
            return "";
        }
        String url = rawUrl.trim();
        if (url.isEmpty()) {
            return "";
        }
        if (url.startsWith("//")) {
            return "https:" + url;
        }
        if (url.startsWith("/")) {
            return DEFAULT_ORIGIN + url;
        }
        return url;
    }

    /**
     * 下载图片并编码为 {@code data:<mime>;base64,<...>}。
     *
     * <p>已是 {@code data:} 开头的直接原样返回（调用方可能已经拿到 data URI，避免白跑一次网络）。
     * 校验顺序：HTTP 2xx → 声明长度/实际读取大小 ≤ {@code maxBytes} → 魔数是
     * jpeg/png/gif/webp 之一（content-type 只用于 WARN 文案，最终以魔数为准 —— 错误页
     * 常常也回 {@code image/*}）。成功结果进 LRU 缓存；失败<b>不</b>缓存（下一轮可能网络恢复）。
     *
     * @param imageUrl   图片地址（http/https；支持站内相对路径与协议相对路径；data URI 直接返回）
     * @param timeoutSec 连接 + 读取超时（秒）；≤0 用 10，>60 夹到 60
     * @param maxBytes   原始图片字节上限；≤0 表示不限（一般传 3 MB，避免请求体过大）
     * @return data URI；空地址 / 非 http(s) / 非 2xx / 超限 / 非图片 / 任何异常 → null
     */
    static String fetchDataUri(String imageUrl, int timeoutSec, int maxBytes) {
        if (imageUrl == null) {
            return null;
        }
        String url = normalizeUrl(imageUrl);
        if (url.isEmpty()) {
            Log.w(TAG, "图片下载跳过：地址为空");
            return null;
        }
        // 已经是 data URI：原样返回（一代同语义；这里没必要再校验一遍 base64）
        if (url.startsWith("data:")) {
            return url;
        }
        String cached = cacheGet(url);
        if (cached != null) {
            return cached;
        }
        String dataUri = download(url, timeoutSec, maxBytes);
        if (dataUri != null) {
            cachePut(url, dataUri);
        }
        return dataUri;
    }

    // ──────────────────────────────────────────────────────────────
    // 下载 + 校验
    // ──────────────────────────────────────────────────────────────

    private static String download(String rawUrl, int timeoutSec, int maxBytes) {
        HttpURLConnection conn = null;
        try {
            URL url = new URL(rawUrl);
            String proto = url.getProtocol();
            if (!"http".equalsIgnoreCase(proto) && !"https".equalsIgnoreCase(proto)) {
                Log.w(TAG, "图片下载跳过：不是 http(s) 地址 " + brief(rawUrl));
                return null;
            }
            conn = (HttpURLConnection) url.openConnection();
            conn.setRequestMethod("GET");
            int timeout = clampTimeoutSec(timeoutSec);
            conn.setConnectTimeout(timeout * 1000);
            conn.setReadTimeout(timeout * 1000);
            conn.setInstanceFollowRedirects(true);
            conn.setUseCaches(false);
            conn.setRequestProperty("User-Agent", UA);
            conn.setRequestProperty("Referer", REFERER);
            conn.setRequestProperty("Accept", "image/*,*/*;q=0.8");
            String cookie = cookieFor(rawUrl);
            if (cookie != null && !cookie.isEmpty()) {
                conn.setRequestProperty("Cookie", cookie);
            }

            int code = conn.getResponseCode();
            if (code < 200 || code >= 300) {
                Log.w(TAG, "图片下载失败：HTTP " + code + " " + brief(rawUrl));
                return null;
            }

            // 先看 Content-Length：超限时连 body 都不用读（省流量/省内存）
            long declared = conn.getContentLengthLong();
            if (maxBytes > 0 && declared > maxBytes) {
                Log.w(TAG, "图片超过大小上限（声明 " + declared + "B > " + maxBytes + "B）："
                        + brief(rawUrl));
                return null;
            }

            byte[] bytes = readCapped(conn, maxBytes, rawUrl);
            if (bytes == null || bytes.length == 0) {
                return null;
            }

            String mime = detectMimeByMagic(bytes);
            if (mime == null) {
                Log.w(TAG, "非图片响应（" + describeContentType(conn.getContentType()) + "，"
                        + bytes.length + "B）：" + brief(rawUrl));
                return null;
            }
            return "data:" + mime + ";base64," + base64Encode(bytes);
        } catch (Throwable t) {
            // 不抛异常：图片只是"锦上添花"，失败必须降级成纯文本，不能把整个答题链带崩
            Log.w(TAG, "图片下载异常：" + brief(rawUrl) + " - " + t);
            return null;
        } finally {
            if (conn != null) {
                try {
                    conn.disconnect();
                } catch (Throwable ignored) {
                    // disconnect 失败无所谓
                }
            }
        }
    }

    /**
     * 流式读取响应体，超过 {@code maxBytes} 立即放弃（防"声明很小、实际很大"的假 Content-Length）。
     *
     * @return 字节；超限/读失败返回 null（日志已打）
     */
    private static byte[] readCapped(HttpURLConnection conn, int maxBytes, String rawUrl) {
        InputStream in = null;
        try {
            in = conn.getInputStream();
            ByteArrayOutputStream bos = new ByteArrayOutputStream(8192);
            byte[] buf = new byte[8192];
            long total = 0;
            int n;
            while ((n = in.read(buf)) >= 0) {
                total += n;
                if (maxBytes > 0 && total > maxBytes) {
                    Log.w(TAG, "图片超过大小上限（实际 > " + maxBytes + "B）：" + brief(rawUrl));
                    return null;
                }
                bos.write(buf, 0, n);
            }
            return bos.toByteArray();
        } catch (Throwable t) {
            Log.w(TAG, "图片读取失败：" + brief(rawUrl) + " - " + t);
            return null;
        } finally {
            if (in != null) {
                try {
                    in.close();
                } catch (Throwable ignored) {
                    // 关流失败无所谓
                }
            }
        }
    }

    private static String cookieFor(String url) {
        CookieProvider provider = sCookieProvider;
        if (provider == null) {
            return null;
        }
        try {
            return provider.cookieFor(url);
        } catch (Throwable t) {
            // CookieManager 在 WebView 未初始化等情况下可能抛；不带 Cookie 继续（最多 403）
            return null;
        }
    }

    private static int clampTimeoutSec(int timeoutSec) {
        if (timeoutSec <= 0) {
            return 10;
        }
        return Math.min(timeoutSec, 60);
    }

    // ──────────────────────────────────────────────────────────────
    // 格式判定 / base64
    // ──────────────────────────────────────────────────────────────

    /**
     * 按文件魔数判定 MIME（权威判据）。
     *
     * @return {@code image/jpeg|image/png|image/gif|image/webp}；不认识的格式返回 null
     */
    static String detectMimeByMagic(byte[] b) {
        if (b == null || b.length < 3) {
            return null;
        }
        // JPEG: FF D8 FF
        if ((b[0] & 0xFF) == 0xFF && (b[1] & 0xFF) == 0xD8 && (b[2] & 0xFF) == 0xFF) {
            return "image/jpeg";
        }
        // PNG: 89 50 4E 47 0D 0A 1A 0A
        if (b.length >= 8
                && (b[0] & 0xFF) == 0x89 && b[1] == 'P' && b[2] == 'N' && b[3] == 'G'
                && (b[4] & 0xFF) == 0x0D && (b[5] & 0xFF) == 0x0A
                && (b[6] & 0xFF) == 0x1A && (b[7] & 0xFF) == 0x0A) {
            return "image/png";
        }
        // GIF: "GIF87a" / "GIF89a"
        if (b.length >= 6
                && b[0] == 'G' && b[1] == 'I' && b[2] == 'F' && b[3] == '8'
                && (b[4] == '7' || b[4] == '9') && b[5] == 'a') {
            return "image/gif";
        }
        // WebP: "RIFF" <4 字节长度> "WEBP"
        if (b.length >= 12
                && b[0] == 'R' && b[1] == 'I' && b[2] == 'F' && b[3] == 'F'
                && b[8] == 'W' && b[9] == 'E' && b[10] == 'B' && b[11] == 'P') {
            return "image/webp";
        }
        return null;
    }

    private static final byte[] B64_CHARS =
            "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/"
                    .getBytes(java.nio.charset.StandardCharsets.US_ASCII);

    /**
     * 标准 base64 编码（带 '=' 填充）。
     *
     * <p>为什么不用 {@code java.util.Base64}：那是 API 26 才有的类，本模块 d8 目标是
     * min-api 24；也不引 {@code android.util.Base64} —— 那会让本类离不开 Android、
     * 桌面闸门又得造替身。自己编 30 行最省事，也顺便与 Python 侧 base64 逐字节对照。
     */
    static String base64Encode(byte[] data) {
        if (data == null || data.length == 0) {
            return "";
        }
        StringBuilder sb = new StringBuilder((data.length + 2) / 3 * 4);
        int i = 0;
        while (i + 3 <= data.length) {
            int n = ((data[i] & 0xFF) << 16) | ((data[i + 1] & 0xFF) << 8) | (data[i + 2] & 0xFF);
            sb.append((char) B64_CHARS[(n >> 18) & 0x3F]);
            sb.append((char) B64_CHARS[(n >> 12) & 0x3F]);
            sb.append((char) B64_CHARS[(n >> 6) & 0x3F]);
            sb.append((char) B64_CHARS[n & 0x3F]);
            i += 3;
        }
        int rem = data.length - i;
        if (rem == 1) {
            int n = (data[i] & 0xFF) << 16;
            sb.append((char) B64_CHARS[(n >> 18) & 0x3F]);
            sb.append((char) B64_CHARS[(n >> 12) & 0x3F]);
            sb.append("==");
        } else if (rem == 2) {
            int n = ((data[i] & 0xFF) << 16) | ((data[i + 1] & 0xFF) << 8);
            sb.append((char) B64_CHARS[(n >> 18) & 0x3F]);
            sb.append((char) B64_CHARS[(n >> 12) & 0x3F]);
            sb.append((char) B64_CHARS[(n >> 6) & 0x3F]);
            sb.append('=');
        }
        return sb.toString();
    }

    private static String describeContentType(String contentType) {
        if (contentType == null || contentType.isEmpty()) {
            return "无 content-type";
        }
        int semi = contentType.indexOf(';');
        String ct = semi > 0 ? contentType.substring(0, semi) : contentType;
        return "content-type=" + ct.trim();
    }

    // ──────────────────────────────────────────────────────────────
    // LRU 缓存
    // ──────────────────────────────────────────────────────────────

    private static String cacheGet(String url) {
        synchronized (CACHE_LOCK) {
            return CACHE.get(url);
        }
    }

    private static void cachePut(String url, String dataUri) {
        synchronized (CACHE_LOCK) {
            String old = CACHE.remove(url);
            if (old != null) {
                sCacheBytes -= old.length();
            }
            CACHE.put(url, dataUri);
            sCacheBytes += dataUri.length();
            // LRU 逐出：条数或总字节超预算就从"最久未使用"的一端删
            Iterator<Map.Entry<String, String>> it = CACHE.entrySet().iterator();
            while ((CACHE.size() > CACHE_MAX_ENTRIES || sCacheBytes > CACHE_MAX_BYTES)
                    && it.hasNext()) {
                Map.Entry<String, String> eldest = it.next();
                it.remove();
                sCacheBytes -= eldest.getValue().length();
            }
            if (sCacheBytes < 0) {
                // 理论上不会发生；出现说明账算错了，重置比继续错下去安全
                sCacheBytes = 0;
            }
        }
    }

    /** 日志里截断 URL（超星图片 URL 常带长 token；日志只要够定位域名/路径）。 */
    private static String brief(String url) {
        if (url == null) {
            return "";
        }
        String s = url.trim();
        return s.length() > 160 ? s.substring(0, 160) + "..." : s;
    }
}
