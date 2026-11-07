package cxagent.core;

import java.io.FileOutputStream;
import java.io.OutputStream;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Paths;

/**
 * 桌面 JVM 测试入口（只用于 {@code agent/tools/test_parser_jvm.py} 闸门，不打进 dex）。
 *
 * <p>读 HTML 文件 → {@link QuestionParser#parseHtml(String)} → 写 JSON 文件。
 */
public final class DesktopTest {
    private DesktopTest() {
    }

    public static void main(String[] args) throws Exception {
        if (args.length < 2) {
            System.err.println("usage: DesktopTest <page.html> <out.json>");
            System.exit(2);
        }
        String html = new String(Files.readAllBytes(Paths.get(args[0])), StandardCharsets.UTF_8);
        String out = QuestionParser.parseHtml(html);
        try (OutputStream os = new FileOutputStream(args[1])) {
            os.write(out.getBytes(StandardCharsets.UTF_8));
        }
    }
}
