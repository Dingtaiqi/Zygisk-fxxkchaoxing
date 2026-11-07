package cxagent.core;

import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.nio.charset.StandardCharsets;

/**
 * 一次 AI 请求的 HTTP 层（stage 1 自写版）。
 *
 * <p>为什么不直接抄一代的 {@code AiTransport}：那版依赖 okhttp（间接还拖 Kotlin 运行时），
 * 而 Zygisk 模块的 dex 里不想引入这些。语义仍按它：
 * 按格式带鉴权头 → 发原始请求体 → 非 2xx 抛 {@link IOException} → 成功用
 * {@link UniversalAiClient#parseResponse} 解析出纯文本。
 */
final class HttpTransport {

    private HttpTransport() {
    }

    /** 一次交互结果（与一代 AiTransport.Result 同形，去掉 okhttp 字段）。 */
    static final class Result {
        final int httpCode;
        final String responseBody;
        final String text;

        Result(int httpCode, String responseBody, String text) {
            this.httpCode = httpCode;
            this.responseBody = responseBody;
            this.text = text;
        }
    }

    static Result post(UniversalAiClient.Format format, String apiUrl, String apiKey, String body)
            throws IOException {
        HttpURLConnection conn = (HttpURLConnection) new URL(apiUrl).openConnection();
        try {
            conn.setRequestMethod("POST");
            conn.setConnectTimeout(30_000);
            conn.setReadTimeout(180_000);
            conn.setDoOutput(true);
            conn.setUseCaches(false);
            conn.setRequestProperty("Content-Type", "application/json");
            conn.setRequestProperty("Accept", "application/json");
            applyAuth(conn, format, apiKey);

            byte[] payload = body.getBytes(StandardCharsets.UTF_8);
            conn.setFixedLengthStreamingMode(payload.length);
            try (OutputStream os = conn.getOutputStream()) {
                os.write(payload);
            }

            int code = conn.getResponseCode();
            InputStream in = (code >= 200 && code < 300) ? conn.getInputStream() : conn.getErrorStream();
            String resp = readAll(in);
            if (code < 200 || code >= 300) {
                throw new IOException("HTTP " + code + " " + brief(resp));
            }
            return new Result(code, resp, UniversalAiClient.parseResponse(format, resp));
        } finally {
            conn.disconnect();
        }
    }

    /**
     * 鉴权头按格式不同（同 AiTransport）：Anthropic 要 {@code x-api-key} +
     * {@code anthropic-version}，其余用 {@code Authorization: Bearer}。
     */
    private static void applyAuth(HttpURLConnection conn, UniversalAiClient.Format format, String apiKey) {
        String key = apiKey == null ? "" : apiKey;
        if (format == UniversalAiClient.Format.ANTHROPIC_MESSAGES) {
            conn.setRequestProperty("x-api-key", key);
            conn.setRequestProperty("anthropic-version", "2023-06-01");
        } else {
            conn.setRequestProperty("Authorization", "Bearer " + key);
        }
    }

    private static String readAll(InputStream in) throws IOException {
        if (in == null) {
            return "";
        }
        try (InputStream is = in) {
            ByteArrayOutputStream bos = new ByteArrayOutputStream();
            byte[] buf = new byte[8192];
            int n;
            while ((n = is.read(buf)) >= 0) {
                bos.write(buf, 0, n);
            }
            return new String(bos.toByteArray(), StandardCharsets.UTF_8);
        }
    }

    private static String brief(String s) {
        if (s == null) {
            return "";
        }
        return s.length() > 300 ? s.substring(0, 300) + "..." : s;
    }
}
