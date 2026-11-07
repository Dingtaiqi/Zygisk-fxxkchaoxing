package cxagent.core;

import java.io.ByteArrayOutputStream;
import java.io.File;
import java.io.FileInputStream;
import java.io.FileOutputStream;
import java.io.InputStream;
import java.io.OutputStream;
import java.nio.charset.StandardCharsets;

/**
 * stage 1 冒烟入口（用 app_process 在设备上跑）：
 * 验证"抄来的 AI 客户端 + 从 native-lib.cpp 抽出的 12 题型 prompt + 本模块自写 HTTP"闭环。
 *
 * <p>用法（见 agent/core/README.md）：
 * <pre>
 * adb shell app_process -Djava.class.path=/data/local/tmp/cx-agent-core/agent-core.jar \
 *     /system/bin cxagent.core.Main config.json question.json result.txt
 * </pre>
 *
 * <p>注意：这一步跑在 shell/root 进程里（不是超星进程），只证明 prompt/client/HTTP 通路；
 * 超星进程内用 IMDCL 加载是下一步（接入 zygisk 壳）。
 */
public final class Main {

    private Main() {
    }

    public static void main(String[] args) {
        if (args.length < 2) {
            System.err.println("usage: Main <config.json> <question.json> [result.txt]");
            System.exit(2);
        }

        StringBuilder out = new StringBuilder();
        int exitCode = 1;
        try {
            AgentConfig cfg = AgentConfig.load(args[0]);
            String question = readText(new File(args[1]));

            out.append("config: url=").append(cfg.apiUrl)
                    .append(" model=").append(cfg.model)
                    .append(" effort=").append(cfg.effort.isEmpty() ? "(none)" : cfg.effort)
                    .append(" template=").append(cfg.promptTpl.isEmpty() ? "no" : "yes")
                    .append('\n');
            out.append("questionBytes=")
                    .append(question.getBytes(StandardCharsets.UTF_8).length)
                    .append('\n');
            out.append("promptNoSearchChars=").append(SystemPrompt.NO_SEARCH.length()).append('\n');

            AgentCore.Reply reply = AgentCore.ask(cfg, question);
            out.append("HTTP=").append(reply.httpCode)
                    .append(" endpoint=").append(reply.endpoint)
                    .append(" requestBytes=").append(reply.requestBytes)
                    .append('\n');
            out.append("CONTENT:\n").append(reply.text).append('\n');
            exitCode = 0;
        } catch (Throwable t) {
            out.append("FAILED: ").append(t).append('\n');
            for (StackTraceElement e : t.getStackTrace()) {
                out.append("  at ").append(e).append('\n');
            }
        }

        System.out.println(out);
        if (args.length > 2) {
            try {
                writeText(new File(args[2]), out.toString());
            } catch (Throwable ignored) {
                // 结果文件写失败不影响 stdout
            }
        }
        System.exit(exitCode);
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

    private static void writeText(File f, String text) throws Exception {
        try (OutputStream os = new FileOutputStream(f)) {
            os.write(text.getBytes(StandardCharsets.UTF_8));
        }
    }
}
