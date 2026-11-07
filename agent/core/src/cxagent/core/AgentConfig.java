package cxagent.core;

import org.json.JSONObject;

import java.io.ByteArrayOutputStream;
import java.io.File;
import java.io.FileInputStream;
import java.io.InputStream;
import java.nio.charset.StandardCharsets;

/**
 * Zygisk 模块自己的配置（{@code cache/cx-config.json}，KSU WebUI 写）。
 *
 * <p>两模块独立：这份配置是 agent 自己的，**不读**一代 LSPosed 模块的
 * {@code xposed_config}/RemotePreferences。字段名沿用 agent 现有键名，避免两套叫法。
 */
final class AgentConfig {

    String apiUrl = "";
    String apiKey = "";
    String model = "deepseek-flash";
    String effort = "";
    String promptTpl = "";
    int qLen = 4000;

    static AgentConfig load(String path) throws Exception {
        String text = readText(new File(path));
        JSONObject o = new JSONObject(text);
        AgentConfig c = new AgentConfig();
        c.apiUrl = o.optString("api_url", "").trim();
        c.apiKey = o.optString("api_key", "").trim();
        c.model = o.optString("model", "deepseek-flash").trim();
        c.effort = o.optString("effort", "").trim();
        c.promptTpl = o.optString("prompt_tpl", "").trim();
        c.qLen = o.optInt("q_len", 4000);
        return c;
    }

    /** 有没有到"能发一次请求"的程度（api_key 允许为空：本地/免鉴权网关）。 */
    boolean isUsable() {
        return !apiUrl.isEmpty() && !model.isEmpty();
    }

    private static String readText(File f) throws Exception {
        try (InputStream in = new FileInputStream(f)) {
            ByteArrayOutputStream bos = new ByteArrayOutputStream();
            byte[] buf = new byte[8192];
            int n;
            while ((n = in.read(buf)) >= 0) {
                bos.write(buf, 0, n);
            }
            return new String(bos.toByteArray(), StandardCharsets.UTF_8);
        }
    }
}
