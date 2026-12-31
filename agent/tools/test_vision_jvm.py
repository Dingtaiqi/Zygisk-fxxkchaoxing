#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""图片题（vision）链路的桌面 JVM 闸门（不依赖 Android / 设备 / 超星 / 外网）。

测什么
------
A) `ImageFetcher`（纯 Java，HttpURLConnection）—— 用**真实本地 HTTP server** 验证：
   - 下载成功 -> `data:image/png;base64,...`，且 base64 与 Python 侧逐字节一致
     （覆盖 3 种余数：待编码字节数 %3 = 1/2/0）；
   - jpeg/png/gif/webp 魔数识别；content-type 不是图片但魔数对 -> 以魔数为准；
   - 404 / HTML 错误页 / 超过大小上限（Content-Length 声明 与 实际流式读取 两条路径）-> null；
   - data URI 直通；null / 空 / 非 http(s) -> null；302 重定向跟随；
   - Cookie 依赖注入（server 要 Cookie：没注入 -> null，注入 -> 成功）；
   - UA / Referer（server 校验，缺失就 403）；
   - LRU 缓存：同一 URL 第二次不再发请求（server 计数证明）；
   - 8 线程并发取同一张图都成功（线程安全）。

B) `AgentCore.ask(cfg, question, withImages)` —— 三种 API 格式的 image part 组装：
   - 老的 2 参 `ask` / `withImages=false`：纯文本，题面里图片 URL **原样保留**（行为兼容）；
   - `withImages=true`：`stem_images` + `options[].images`（JSON 数组字符串形态）下载成 data URI，
     Chat / Responses / Anthropic 三种请求体形状各自正确；题面里的图片字段被剥掉；
   - 最多 4 张（5 张图题只发前 4 张）；
   - `parseHtml` 的 ok 信封形态也认；
   - 自定义请求体模板 `{{images}}` 占位符也能注入；
   - 图片全部下载失败 -> 纯文本降级、HTTP 仍 200、有日志。

C) 日志契约：`图片：下载 N/M 张（共 X 字节）`（成功）与“全部下载失败”WARN（降级）。

怎么做到“不发真 AI 请求”
------------------------
把 `api_url` 指向本脚本起的本地 server（三种格式各一个路径），server 收下 POST 请求体、
回一个**假 200 JSON**；请求体断言由 Python 侧对 server 捕获到的内容做（Java 进程看不到
server 内存）。所以本闸门不碰任何真实供应商、不需要 API Key 或网络。

用法：`python agent/tools/test_vision_jvm.py`，输出 `RESULT: PASS/FAIL`，FAIL 时退出码非 0。
"""
import base64
import json
import pathlib
import shutil
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROOT = pathlib.Path(__file__).resolve().parents[2]  # agent/tools -> agent -> 仓库根
CORE = ROOT / "agent/core"
SRC = CORE / "src/cxagent/core"
TEST = CORE / "test"
LIBS = CORE / "libs"
TOOLS = ROOT / "agent/tools"
JSON_JAR = LIBS / "json-20240303.jar"
GEN_PROMPT_PY = TOOLS / "gen_core_prompt.py"
OUT = CORE / "out/jvm-vision"

# 与 ImageFetcher 里保持一致（server 侧校验“我们真带了这两个头”）
UA = "Mozilla/5.0 (Linux; Android 12) AppleWebKit/537.36"
REFERER = "https://mooc1-api.chaoxing.com/"

# ── 测试图片（魔数合法即可；PNG 用真实 1x1 图，顺便覆盖 base64 三种余数）──────────
PNG_1X1 = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGA"
    "hKmMIQAAAABJRU5ErkJggg==")
PNG_REM1 = PNG_1X1                 # len % 3 == 1
PNG_REM2 = PNG_1X1 + b"\x00"       # len % 3 == 2
PNG_REM0 = PNG_1X1 + b"\x00\x00"   # len % 3 == 0
JPEG_BYTES = b"\xff\xd8\xff\xe0JFIF" + b"\x00" * 24
GIF_BYTES = b"GIF89a" + b"\x00" * 24
WEBP_BYTES = b"RIFF" + (24).to_bytes(4, "little") + b"WEBPVP8 " + b"\x00" * 12
HTML_BYTES = b"<html><body>403 Forbidden</body></html>"
BIG_BYTES = PNG_1X1 + b"\x00" * 4096

CHAT_JSON = json.dumps({
    "id": "fake-chat",
    "choices": [{"index": 0, "message": {"role": "assistant",
                                         "content": '{"type":"single_choice","answer":[2]}'},
                 "finish_reason": "stop"}],
}).encode("utf-8")
RESPONSES_JSON = json.dumps({
    "id": "fake-resp",
    "output_text": '{"type":"single_choice","answer":[2]}',
}).encode("utf-8")
ANTHROPIC_JSON = json.dumps({
    "id": "fake-ant",
    "type": "message",
    "role": "assistant",
    "content": [{"type": "text", "text": '{"type":"single_choice","answer":[2]}'}],
}).encode("utf-8")

# GET 图片路由：path -> (content-type, bytes)
GET_IMAGES = {
    "/img/png-rem1.png": ("image/png", PNG_REM1),
    "/img/png-rem2.png": ("image/png", PNG_REM2),
    "/img/png-rem0.png": ("image/png", PNG_REM0),
    "/img/photo.jpg": ("image/jpeg", JPEG_BYTES),
    "/img/anim.gif": ("image/gif", GIF_BYTES),
    "/img/pic.webp": ("image/webp", WEBP_BYTES),
    "/img/noext": ("image/png", PNG_REM1),             # URL 没扩展名，靠魔数判
    "/img/mime-mismatch.png": ("text/plain", PNG_REM1),  # 头说 text/plain，魔数是 png
    "/img/html.png": ("text/html", HTML_BYTES),         # 超星 403 页的典型形态
    "/img/big.png": ("image/png", BIG_BYTES),
    "/img/need-cookie.png": ("image/png", PNG_REM1),
    "/img/need-headers.png": ("image/png", PNG_REM1),
    "/img/cache.png": ("image/png", PNG_REM1),
    "/img/conc.png": ("image/png", PNG_REM1),
    "/img/redirect": None,  # 302 -> /img/png-rem1.png
}
for _i in range(1, 6):
    GET_IMAGES["/img/cap%d.png" % _i] = ("image/png", PNG_REM1)

CAPTURES = []            # 每个 POST：{"path":..., "headers": {小写键}, "body": 文本}
STATS = {}               # path -> 请求次数
STATS_LOCK = threading.Lock()


def expected_data_uri(data: bytes, mime: str) -> str:
    return "data:" + mime + ";base64," + base64.b64encode(data).decode("ascii")


def magic_mime(data: bytes):
    """镜像 ImageFetcher.detectMimeByMagic：期望值按“真实内容”算，不按 server 回的头算。"""
    if data[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return "image/gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return None


class TestServer(ThreadingHTTPServer):
    """支持并发：listen backlog 默认只有 5，8 线程同时连会有连接被拒（线程安全用例会假失败）。"""
    daemon_threads = True
    request_queue_size = 64


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.0"  # 简单：每个响应自带长度或用连接关闭界定

    def log_message(self, fmt, *args):  # 静音（否则每个请求刷一行）
        pass

    # ── 工具 ──
    def _count(self, path):
        with STATS_LOCK:
            STATS[path] = STATS.get(path, 0) + 1

    def _send(self, code, ctype, body):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if body:
            self.wfile.write(body)

    # ── GET：图片 ──
    def do_GET(self):
        path = self.path.split("?", 1)[0]
        self._count(path)

        if path == "/img/404":
            self._send(404, "text/html", b"not found")
            return
        if path == "/img/redirect":
            host = self.headers.get("Host") or "127.0.0.1"
            self.send_response(302)
            self.send_header("Location", "http://" + host + "/img/png-rem1.png")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if path == "/img/big-no-length.png":
            # 故意不给 Content-Length（HTTP/1.0 用连接关闭界定长度）：
            # 逼 Java 侧走“实际读取时逐块累加”的上限判据，而不是只看声明长度。
            self.send_response(200)
            self.send_header("Content-Type", "image/png")
            self.end_headers()
            self.wfile.write(BIG_BYTES)
            return
        if path == "/img/need-cookie.png":
            if "cx=1" not in (self.headers.get("Cookie") or ""):
                self._send(403, "text/html", b"cookie required")
                return
            self._send(200, "image/png", PNG_REM1)
            return
        if path == "/img/need-headers.png":
            ua = self.headers.get("User-Agent") or ""
            ref = self.headers.get("Referer") or ""
            if UA not in ua or ref != REFERER:
                self._send(403, "text/html", b"ua/referer required")
                return
            self._send(200, "image/png", PNG_REM1)
            return

        item = GET_IMAGES.get(path)
        if item is None:
            self._send(404, "text/html", b"unknown")
            return
        ctype, body = item
        self._send(200, ctype, body)

    # ── POST：假的 AI 端点 ──
    def do_POST(self):
        path = self.path.split("?", 1)[0]
        self._count(path)
        n = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(n) if n > 0 else b""
        CAPTURES.append({
            "path": path,
            "headers": {k.lower(): v for k, v in self.headers.items()},
            "body": raw.decode("utf-8", "replace"),
        })
        if path.endswith("/responses"):
            self._send(200, "application/json", RESPONSES_JSON)
        elif path.endswith("/messages"):
            self._send(200, "application/json", ANTHROPIC_JSON)
        else:
            self._send(200, "application/json", CHAT_JSON)


# ══════════════════════════════════════════════════════════════════
# 桌面 JVM 测试入口（生成到 out/jvm-vision/gen-test，不入库、不进 dex）
# ══════════════════════════════════════════════════════════════════
TESTCASE_JAVA = r'''package cxagent.core;

import org.json.JSONArray;
import org.json.JSONObject;

import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Paths;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.atomic.AtomicInteger;

/**
 * 图片题（vision）链路的桌面 JVM 测试入口。
 *
 * <p>由 agent/tools/test_vision_jvm.py 生成并运行；不入库、不进 dex。
 * 前半段用真实本地 HTTP server 验 ImageFetcher；后半段验 AgentCore 组装出的请求体
 * （api_url 指向同一个本地 server，server 收下请求体回假 200；请求体断言在 Python 侧做）。
 */
public final class VisionTestCase {

    private static int checks = 0;
    private static int failures = 0;
    private static String base = "";
    private static JSONObject expect;

    private VisionTestCase() {
    }

    public static void main(String[] args) throws Exception {
        if (args.length < 2) {
            System.out.println("usage: VisionTestCase <expect.json> <log.txt>");
            System.exit(2);
        }
        expect = new JSONObject(new String(
                Files.readAllBytes(Paths.get(args[0])), StandardCharsets.UTF_8));
        base = expect.getString("base");
        // 断言/日志统一写 UTF-8 文件：Windows 控制台默认 GBK，直接走 System.out 会把
        // 中文（含“图片：下载 N/M 张…”日志）按控制台编码写出去，Python 侧没法稳定解码。
        java.io.PrintStream log = new java.io.PrintStream(
                new java.io.FileOutputStream(args[1]), true, "UTF-8");
        System.setOut(log);
        System.setErr(log);

        testImageFetcher();
        testAgentCore();

        System.out.println("CHECKS=" + checks + " FAILURES=" + failures);
        System.out.flush();
        log.close();
        System.exit(failures == 0 ? 0 : 1);
    }

    // ── 断言 ──
    private static void check(boolean ok, String msg) {
        checks++;
        if (ok) {
            System.out.println("OK   " + msg);
        } else {
            failures++;
            System.out.println("FAIL " + msg);
        }
    }

    private static String brief(String s) {
        if (s == null) {
            return "(null)";
        }
        return s.length() > 48 ? s.substring(0, 48) + "..." : s;
    }

    private static String want(String path) {
        return expect.getJSONObject("data_uris").getString(path);
    }

    private static String fetch(String path, int timeoutSec, int maxBytes) {
        return ImageFetcher.fetchDataUri(base + path, timeoutSec, maxBytes);
    }

    private static void checkDataUri(String path, String msg) {
        String want = want(path);
        String got = fetch(path, 5, 1024 * 1024);
        check(want.equals(got), msg + (want.equals(got) ? ""
                : "（期望 " + brief(want) + "，实际 " + brief(got) + "）"));
    }

    private static AgentConfig newCfg(String path) {
        AgentConfig c = new AgentConfig();
        c.apiUrl = base + path;
        c.apiKey = "test-key";
        c.model = "test-vision";
        return c;
    }

    // ── A) ImageFetcher ──
    private static void testImageFetcher() {
        // 1) 成功下载：data URI 与 Python base64 逐字节一致（覆盖 base64 三种余数）
        checkDataUri("/img/png-rem1.png", "PNG 下载成功：data URI 与 Python base64 一致（余 1）");
        checkDataUri("/img/png-rem2.png", "PNG 下载成功：base64 余 2 的填充正确");
        checkDataUri("/img/png-rem0.png", "PNG 下载成功：base64 余 0（无填充）正确");
        String png = fetch("/img/png-rem1.png", 5, 1024 * 1024);
        check(png != null && png.startsWith("data:image/png;base64,"),
                "PNG：data URI 前缀与 MIME 正确");

        // 2) 魔数识别（jpeg/png/gif/webp）
        checkDataUri("/img/photo.jpg", "JPEG：魔数识别为 image/jpeg");
        checkDataUri("/img/anim.gif", "GIF：魔数识别为 image/gif");
        checkDataUri("/img/pic.webp", "WEBP：魔数识别为 image/webp");
        checkDataUri("/img/noext", "URL 无扩展名：靠响应体魔数判定");
        checkDataUri("/img/mime-mismatch.png",
                "content-type 说 text/plain 但魔数是 PNG：以魔数为准（仍成功）");

        // 3) 失败路径：全部返回 null、不抛异常
        check(fetch("/img/html.png", 5, 1024 * 1024) == null,
                "HTML 错误页（超星 403 的典型形态）-> null");
        check(fetch("/img/404", 5, 1024 * 1024) == null, "HTTP 404 -> null");
        check(fetch("/img/big.png", 5, 1024) == null,
                "超过大小上限（Content-Length 声明 4163B > 1024B）-> null");
        check(fetch("/img/big-no-length.png", 5, 1024) == null,
                "超过大小上限（无 Content-Length，流式读取时超限）-> null");
        checkDataUri("/img/big.png", "大小上限内的大图（maxBytes=8192）仍能下载");

        // 4) 地址边界
        String dataUri = "data:image/png;base64,AAAA";
        check(dataUri.equals(ImageFetcher.fetchDataUri(dataUri, 5, 1024)),
                "已是 data URI：原样返回（不再发请求）");
        check(ImageFetcher.fetchDataUri(null, 5, 1024) == null, "url=null -> null");
        check(ImageFetcher.fetchDataUri("   ", 5, 1024) == null, "url 空白 -> null");
        check(ImageFetcher.fetchDataUri("ftp://example.invalid/a.png", 5, 1024) == null,
                "非 http(s) 地址 -> null");
        check("https://mooc1-api.chaoxing.com/ananas/latex/p/123".equals(
                ImageFetcher.normalizeUrl("/ananas/latex/p/123")),
                "站内相对路径补全默认 origin");
        check("https://p.ananas.chaoxing.com/star3/a.png".equals(
                ImageFetcher.normalizeUrl("//p.ananas.chaoxing.com/star3/a.png")),
                "协议相对路径补全 https:");
        check(dataUri.equals(ImageFetcher.normalizeUrl(dataUri)),
                "data URI 归一化保持不变");
        check("foo/bar.png".equals(ImageFetcher.normalizeUrl("foo/bar.png")),
                "非根相对路径保持不变");

        // 5) 302 重定向跟随
        checkDataUri("/img/redirect", "302 重定向跟随（最终内容正确）");

        // 6) Cookie 依赖注入（一代同语义：超星图要登录 Cookie）
        ImageFetcher.setCookieProvider(null);
        check(fetch("/img/need-cookie.png", 5, 1024 * 1024) == null,
                "需要 Cookie 的图：没注入 Cookie -> 403 -> null");
        ImageFetcher.setCookieProvider(url -> "cx=1");
        checkDataUri("/img/need-cookie.png", "注入 Cookie -> 需要 Cookie 的图下载成功");
        ImageFetcher.setCookieProvider(null);

        // 7) UA / Referer（超星图片接口要求，缺失会 403）
        checkDataUri("/img/need-headers.png", "请求带 UA + 同站 Referer（server 校验通过）");

        // 8) LRU 缓存：同一 URL 第二次不再发请求（server 计数由 Python 侧断言）
        String c1 = fetch("/img/cache.png", 5, 1024 * 1024);
        String c2 = fetch("/img/cache.png", 5, 1024 * 1024);
        check(c1 != null && c1.equals(c2), "同一 URL 第二次命中缓存且结果一致");
        int cacheSize = ImageFetcher.cacheSize();
        check(cacheSize >= 1 && cacheSize <= 20, "LRU 缓存条数在 1..20 内（实际 " + cacheSize + "）");

        // 9) 线程安全：8 线程并发取同一张图都成功
        final String concWant = want("/img/conc.png");
        final AtomicInteger okCount = new AtomicInteger();
        final CountDownLatch startGate = new CountDownLatch(1);
        final CountDownLatch done = new CountDownLatch(8);
        for (int i = 0; i < 8; i++) {
            new Thread(new Runnable() {
                public void run() {
                    try {
                        startGate.await();
                        String v = ImageFetcher.fetchDataUri(base + "/img/conc.png", 5, 1024 * 1024);
                        if (concWant.equals(v)) {
                            okCount.incrementAndGet();
                        }
                    } catch (Throwable ignored) {
                    } finally {
                        done.countDown();
                    }
                }
            }).start();
        }
        startGate.countDown();
        try {
            done.await();
        } catch (InterruptedException ignored) {
        }
        check(okCount.get() == 8, "8 线程并发取同一张图：全部成功（线程安全），实际 "
                + okCount.get() + "/8");
    }

    // ── B) AgentCore ──
    private static JSONObject sampleQuestion() throws Exception {
        JSONObject q = new JSONObject();
        q.put("question_type", "single_choice");
        q.put("type_cn", "单选题");
        q.put("stem", "看图选出正确答案");
        JSONArray stem = new JSONArray();
        stem.put(base + "/img/png-rem1.png");
        stem.put(base + "/img/photo.jpg");
        q.put("stem_images", stem);
        JSONArray opts = new JSONArray();
        JSONObject a = new JSONObject();
        a.put("key", "A");
        a.put("text", "图A");
        JSONArray aImgs = new JSONArray();
        aImgs.put(base + "/img/anim.gif");
        // QuestionParser 的真实形态：options[].images 是“JSON 数组的字符串”
        a.put("images", aImgs.toString());
        opts.put(a);
        JSONObject b = new JSONObject();
        b.put("key", "B");
        b.put("text", "图B");
        opts.put(b);
        q.put("options", opts);
        return q;
    }

    private static void testAgentCore() throws Exception {
        String qs = sampleQuestion().toString();

        // 1) 三种格式：请求体形状由 Python 侧断言（server 捕获）
        AgentCore.Reply chat = AgentCore.ask(newCfg("/v1/chat/completions"), qs, true);
        check(chat.httpCode == 200, "Chat：HTTP 200（本地 server 假响应）");
        check(chat.text.contains("\"single_choice\""), "Chat：响应文本解析正确");
        check(chat.endpoint.equals(base + "/v1/chat/completions"),
                "Chat：完整端点原样使用（不重复拼路径）");
        check(chat.requestBytes > 300, "Chat：请求体字节数正常（" + chat.requestBytes + "B）");

        AgentCore.Reply resp = AgentCore.ask(newCfg("/v1/responses"), qs, true);
        check(resp.httpCode == 200, "Responses：HTTP 200");
        check(resp.text.contains("\"single_choice\""), "Responses：响应文本解析正确");

        AgentCore.Reply anth = AgentCore.ask(newCfg("/v1/messages"), qs, true);
        check(anth.httpCode == 200, "Anthropic：HTTP 200");
        check(anth.text.contains("\"single_choice\""), "Anthropic：响应文本解析正确");

        // 2) 老的 2 参 ask / withImages=false：纯文本，图片 URL 原样留在题面（行为兼容）
        AgentCore.Reply old = AgentCore.ask(newCfg("/t/chat/completions"), qs);
        check(old.httpCode == 200, "老入口 ask(cfg,q)（2 参）：HTTP 200");
        AgentCore.Reply off = AgentCore.ask(newCfg("/n/chat/completions"), qs, false);
        check(off.httpCode == 200, "withImages=false：HTTP 200");

        // 3) 最多 4 张：5 张图题只发前 4 张
        JSONObject five = new JSONObject();
        five.put("question_type", "single_choice");
        five.put("stem", "五张图");
        JSONArray fiveImgs = new JSONArray();
        for (int i = 1; i <= 5; i++) {
            fiveImgs.put(base + "/img/cap" + i + ".png");
        }
        five.put("stem_images", fiveImgs);
        AgentCore.Reply capped = AgentCore.ask(newCfg("/m/chat/completions"), five.toString(), true);
        check(capped.httpCode == 200, "5 张图题：HTTP 200（按张数上限截断）");

        // 4) parseHtml 的 ok 信封形态也认
        JSONObject env = new JSONObject();
        env.put("ok", true);
        env.put("mode", "考试");
        env.put("containerCount", 1);
        env.put("question", sampleQuestion());
        AgentCore.Reply envReply = AgentCore.ask(newCfg("/e/chat/completions"), env.toString(), true);
        check(envReply.httpCode == 200, "parseHtml ok 信封：HTTP 200");

        // 5) 自定义请求体模板的 {{images}} 占位符也能注入
        AgentConfig tpl = newCfg("/p/chat/completions");
        tpl.promptTpl = "{\"model\":\"{{model}}\",\"messages\":[{\"role\":\"user\","
                + "\"content\":[{{images}},{\"type\":\"text\",\"text\":\"{{question}}\"}]}]}";
        AgentCore.Reply tplReply = AgentCore.ask(tpl, qs, true);
        check(tplReply.httpCode == 200, "自定义请求体模板 + {{images}}：HTTP 200");

        // 6) 图片全部下载失败：降级纯文本、仍 HTTP 200（不报错）
        JSONObject bad = new JSONObject();
        bad.put("question_type", "single_choice");
        bad.put("stem", "坏图题");
        JSONArray badImgs = new JSONArray();
        badImgs.put(base + "/img/404");
        bad.put("stem_images", badImgs);
        AgentCore.Reply degraded = AgentCore.ask(newCfg("/d/chat/completions"), bad.toString(), true);
        check(degraded.httpCode == 200, "图片全部下载失败：降级纯文本，HTTP 仍 200");

        // 7) 无图题 + withImages=true：直接纯文本，一次网络都不为图片发
        JSONObject plain = new JSONObject();
        plain.put("question_type", "single_choice");
        plain.put("stem", "1+1=?");
        AgentCore.Reply plainReply = AgentCore.ask(newCfg("/q/chat/completions"), plain.toString(), true);
        check(plainReply.httpCode == 200, "无图题 + withImages=true：HTTP 200（纯文本）");
    }
}
'''


# ══════════════════════════════════════════════════════════════════
# Python 侧：捕获的请求体断言
# ══════════════════════════════════════════════════════════════════

class Checker:
    def __init__(self):
        self.ok = 0
        self.bad = 0

    def check(self, cond, msg):
        if cond:
            self.ok += 1
            print("OK   " + msg)
        else:
            self.bad += 1
            print("FAIL " + msg)


def captures_by_path():
    out = {}
    for cap in CAPTURES:
        out[cap["path"]] = cap
    return out


def body_json(caps, path):
    cap = caps.get(path)
    if cap is None:
        return None
    try:
        return json.loads(cap["body"])
    except Exception:
        return None


def image_urls_of_chat(body):
    """Chat Completions：messages[1].content 里 type=image_url 的 URL 列表"""
    try:
        parts = body["messages"][1]["content"]
        return [p["image_url"]["url"] for p in parts if p.get("type") == "image_url"]
    except Exception:
        return []


def text_part_of_chat(body):
    """Chat：user 消息里的题目文本。带图时在 content part 数组里，纯文本时 content 是字符串。"""
    try:
        content = body["messages"][1]["content"]
        if isinstance(content, str):
            return content
        for p in content:
            if p.get("type") == "text":
                return p.get("text")
    except Exception:
        pass
    return None


def image_urls_of_responses(body):
    try:
        parts = body["input"][0]["content"]
        return [p["image_url"] for p in parts if p.get("type") == "input_image"]
    except Exception:
        return []


def text_part_of_responses(body):
    try:
        for p in body["input"][0]["content"]:
            if p.get("type") == "input_text":
                return p.get("text")
    except Exception:
        pass
    return None


def anthropic_blocks(body):
    try:
        return body["messages"][0]["content"]
    except Exception:
        return []


def check_request_bodies(c: Checker, d: dict):
    caps = captures_by_path()
    want = d["data_uris"]
    png_rem1 = want["/img/png-rem1.png"]
    jpg = want["/img/photo.jpg"]
    gif = want["/img/anim.gif"]
    want3 = [png_rem1, jpg, gif]

    # ── Chat Completions ──
    chat = body_json(caps, "/v1/chat/completions")
    c.check(chat is not None, "Chat：捕获到请求体且是合法 JSON")
    if chat:
        c.check(chat.get("model") == "test-vision", "Chat：model 正确")
        c.check(chat.get("stream") is False, "Chat：stream=false")
        msgs = chat.get("messages") or []
        c.check(len(msgs) == 2 and msgs[0].get("role") == "system",
                "Chat：system 消息在（12 题型 prompt）")
        c.check(bool(msgs) and isinstance(msgs[0].get("content"), str)
                and len(msgs[0]["content"]) > 500, "Chat：system prompt 非空（超 500 字符）")
        c.check(len(msgs) == 2 and msgs[1].get("role") == "user", "Chat：user 消息在")
        parts = (msgs[1].get("content") if len(msgs) == 2 else None) or []
        c.check(isinstance(parts, list), "Chat：带图时 user.content 是 content part 数组")
        urls = image_urls_of_chat(chat)
        c.check(len(urls) == 3, "Chat：恰好 3 个 image part（2 题干 + 1 选项）")
        c.check(urls == want3, "Chat：image part 是 data URI 且顺序=题干图1/题干图2/选项A图")
        c.check(all(u.startswith("data:image/") for u in urls), "Chat：image part URL 都是 data URI")
        text = text_part_of_chat(chat)
        c.check(text is not None, "Chat：文本 part 在")
        q = json.loads(text) if text else {}
        c.check("stem_images" not in q, "Chat：题面文本已剥离 stem_images（不把 URL 当文本发）")
        opts = q.get("options") or []
        c.check(all("images" not in o for o in opts), "Chat：选项文本已剥离 images 字段")
        c.check(q.get("stem") == "看图选出正确答案", "Chat：题干文字保留")
        c.check((caps["/v1/chat/completions"]["headers"].get("authorization") or "")
                == "Bearer test-key", "Chat：Authorization: Bearer 鉴权头正确")

    # ── Responses API ──
    resp = body_json(caps, "/v1/responses")
    c.check(resp is not None, "Responses：捕获到请求体且是合法 JSON")
    if resp:
        c.check(resp.get("model") == "test-vision", "Responses：model 正确")
        c.check(isinstance(resp.get("instructions"), str), "Responses：system 在 instructions")
        rurls = image_urls_of_responses(resp)
        c.check(len(rurls) == 3, "Responses：恰好 3 个 input_image part")
        c.check(rurls == want3, "Responses：image part 顺序/内容正确")
        c.check(all(isinstance(u, str) and u.startswith("data:image/") for u in rurls),
                "Responses：input_image.image_url 是**字符串** data URI（不是嵌套对象）")
        rtext = text_part_of_responses(resp)
        c.check(rtext is not None and "stem_images" not in json.loads(rtext),
                "Responses：文本 part 已剥离图片字段")

    # ── Anthropic Messages ──
    anth = body_json(caps, "/v1/messages")
    c.check(anth is not None, "Anthropic：捕获到请求体且是合法 JSON")
    if anth:
        c.check(anth.get("model") == "test-vision", "Anthropic：model 正确")
        c.check(isinstance(anth.get("system"), str), "Anthropic：system 是顶层字段")
        blocks = anthropic_blocks(anth)
        c.check(len(blocks) == 4, "Anthropic：3 个 image block + 1 个 text block")
        imgs = [b for b in blocks if b.get("type") == "image"]
        c.check(len(imgs) == 3, "Anthropic：恰好 3 个 image block")
        c.check([b["source"].get("media_type") for b in imgs]
                == ["image/png", "image/jpeg", "image/gif"],
                "Anthropic：media_type 按真实图片格式给出")
        c.check(all(b["source"].get("type") == "base64" for b in imgs),
                "Anthropic：source.type=base64（Anthropic 不接受 data URI 直接塞）")
        c.check([("data:image/" + b["source"]["media_type"].split("/")[1] + ";base64,"
                 + b["source"]["data"]) for b in imgs] == want3,
                "Anthropic：拆开的 media_type+data 拼回去 == 原 data URI")
        texts = [b for b in blocks if b.get("type") == "text"]
        c.check(len(texts) == 1 and "stem_images" not in json.loads(texts[0].get("text") or ""),
                "Anthropic：文本 block 已剥离图片字段")
        c.check((caps["/v1/messages"]["headers"].get("x-api-key") or "") == "test-key",
                "Anthropic：x-api-key 鉴权头正确")

    # ── 老行为：2 参 ask / withImages=false 仍带 URL 的纯文本 ──
    for path, name in (("/t/chat/completions", "老入口 ask(cfg,q)（2 参）"),
                       ("/n/chat/completions", "withImages=false")):
        b = body_json(caps, path)
        c.check(b is not None, name + "：捕获到请求体")
        if not b:
            continue
        msgs = b.get("messages") or []
        content = msgs[1].get("content") if len(msgs) == 2 else None
        c.check(isinstance(content, str), name + "：纯文本路径 user.content 是字符串（旧行为）")
        c.check("image_url" not in json.dumps(b), name + "：请求体里没有 image part")
        q = json.loads(content) if isinstance(content, str) else {}
        c.check(isinstance(q.get("stem_images"), list) and len(q["stem_images"]) == 2,
                name + "：题面里的图片 URL 原样保留（未擅自剥离）")

    # ── 最多 4 张 ──
    capped = body_json(caps, "/m/chat/completions")
    c.check(capped is not None, "张数上限：捕获到请求体")
    if capped:
        urls = image_urls_of_chat(capped)
        c.check(len(urls) == 4, "张数上限：5 张图题只发 4 张（实际 " + str(len(urls)) + "）")
        want_cap = [d["data_uris"]["/img/cap%d.png" % i] for i in range(1, 5)]
        c.check(urls == want_cap, "张数上限：发的是前 4 张（cap1..cap4，顺序正确）")

    # ── parseHtml ok 信封 ──
    env = body_json(caps, "/e/chat/completions")
    c.check(env is not None, "信封形态：捕获到请求体")
    if env:
        c.check(len(image_urls_of_chat(env)) == 3, "信封形态：仍然收集到 3 张图")
        text = text_part_of_chat(env)
        obj = json.loads(text) if text else {}
        c.check(obj.get("ok") is True and isinstance(obj.get("question"), dict),
                "信封形态：文本 part 仍是 ok 信封（mode/question 保留给模型）")
        c.check("stem_images" not in (obj.get("question") or {}),
                "信封形态：信封里的 question 已剥离 stem_images")

    # ── 自定义请求体模板 {{images}} ──
    tpl = body_json(caps, "/p/chat/completions")
    c.check(tpl is not None, "自定义模板：捕获到请求体且是合法 JSON")
    if tpl:
        c.check(tpl.get("model") == "test-vision", "自定义模板：{{model}} 已替换")
        parts = (tpl.get("messages") or [{}])[0].get("content") or []
        c.check(len([p for p in parts if p.get("type") == "image_url"]) == 3,
                "自定义模板：{{images}} 注入 3 个 image_url part（无数组套数组）")
        c.check([p for p in parts if p.get("type") == "text"], "自定义模板：{{question}} 文本 part 在")

    # ── 全部下载失败：纯文本降级 ──
    deg = body_json(caps, "/d/chat/completions")
    c.check(deg is not None, "降级路径：捕获到请求体")
    if deg:
        c.check(not image_urls_of_chat(deg), "降级路径：请求体里没有 image part")
        text = text_part_of_chat(deg)
        c.check(text is not None and "stem_images" not in json.loads(text),
                "降级路径：无用图片 URL 已剥离（模型/用户都不会误以为图给了）")

    # ── 无图题：请求体不带 image part，题面保持原样 ──
    plain = body_json(caps, "/q/chat/completions")
    c.check(plain is not None, "无图题：捕获到请求体")
    if plain:
        c.check(not image_urls_of_chat(plain), "无图题：没有 image part")
        text = text_part_of_chat(plain)
        c.check(text is not None and json.loads(text).get("stem") == "1+1=?",
                "无图题：题面原样发送")


def check_server_state(c: Checker, d: dict):
    # 缓存：同一 URL 取了两次，server 只该被打了 1 次
    c.check(STATS.get("/img/cache.png") == 1,
            "LRU 缓存：同一 URL 第二次不再发请求（server 命中 1 次，实际 "
            + str(STATS.get("/img/cache.png")) + "）")
    # Cookie：先不带（403）再带（200）= 2 次
    c.check(STATS.get("/img/need-cookie.png") == 2,
            "Cookie 注入：server 收到 2 次（先 403 后 200，实际 "
            + str(STATS.get("/img/need-cookie.png")) + "）")
    # 无 Content-Length 的大图：只该读一次就放弃
    c.check(STATS.get("/img/big-no-length.png") == 1,
            "流式上限：无 Content-Length 的大图只拉 1 次就放弃")
    # 大小上限：声明超限那次 + 上限内那次 = 2 次（都发了请求，只是读的行为不同）
    c.check(STATS.get("/img/big.png") == 2,
            "大小上限：big.png 被请求 2 次（超限拒收 + 上限内成功，实际 "
            + str(STATS.get("/img/big.png")) + "）")


def main() -> int:
    if not JSON_JAR.is_file():
        print("RESULT: FAIL —— 缺 " + str(JSON_JAR.relative_to(ROOT)))
        return 1
    if not GEN_PROMPT_PY.is_file():
        print("RESULT: FAIL —— 缺 " + str(GEN_PROMPT_PY.relative_to(ROOT)))
        return 1
    for p in (SRC / "ImageFetcher.java", SRC / "AgentCore.java"):
        if not p.is_file():
            print("RESULT: FAIL —— 缺 " + str(p.relative_to(ROOT)))
            return 1

    if OUT.exists():
        shutil.rmtree(OUT)
    classes = OUT / "classes"
    gen = OUT / "gen"
    gen_test = OUT / "gen-test/cxagent/core"
    classes.mkdir(parents=True, exist_ok=True)
    gen.mkdir(parents=True, exist_ok=True)
    gen_test.mkdir(parents=True, exist_ok=True)

    # 1) 生成 SystemPrompt.java（12 题型 prompt，单一事实来源仍是 native-lib.cpp）
    sys_prompt = gen / "cxagent/core/SystemPrompt.java"
    r = subprocess.run([sys.executable, str(GEN_PROMPT_PY), "--out", str(sys_prompt)],
                       capture_output=True, text=True, encoding="utf-8", errors="replace")
    if r.returncode != 0:
        print("生成 SystemPrompt.java 失败：\n" + (r.stdout or "") + (r.stderr or ""))
        print("RESULT: FAIL")
        return 1

    # 2) 写桌面测试入口（生成物放 out/，不入库）
    (gen_test / "VisionTestCase.java").write_text(TESTCASE_JAVA, encoding="utf-8")

    # 3) 起本地 HTTP server（随机端口；线程里跑，脚本结束时进程退出即停）
    server = TestServer(("127.0.0.1", 0), Handler)
    port = server.server_address[1]
    base_url = "http://127.0.0.1:%d" % port
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()

    # 4) 期望值（Java 侧拿不到 server 内存，所以把期望 data URI 提前算好写文件；
    #    base URL 也要写进去，Java 用它拼图片 URL）
    #    ⚠️ MIME 必须按“魔数”算，不能按 server 回的头算：/img/mime-mismatch.png
    #       故意让 content-type=text/plain，而 ImageFetcher 的判据是魔数优先。
    data_uris = {}
    for path, item in GET_IMAGES.items():
        if item is None:
            continue  # /img/redirect 单独处理
        ctype, body = item
        mime = magic_mime(body)
        if mime is not None:
            data_uris[path] = expected_data_uri(body, mime)
    data_uris["/img/redirect"] = data_uris["/img/png-rem1.png"]
    data_uris["/img/big.png"] = expected_data_uri(BIG_BYTES, "image/png")
    expect = {"base": base_url, "data_uris": data_uris,
              "ua": UA, "referer": REFERER}
    expect_path = OUT / "expect.json"
    expect_path.write_text(json.dumps(expect, ensure_ascii=False, indent=1), encoding="utf-8")

    # 5) 编译（真 org.json + 与生产同一份源码；android.util.Log 用仓库里的 JVM 替身）
    srcs = [
        SRC / "ImageFetcher.java",
        SRC / "AgentCore.java",
        SRC / "HttpTransport.java",
        SRC / "AgentConfig.java",
        SRC / "UniversalAiClient.java",
        SRC / "CustomBodyTemplate.java",
        SRC / "AnswerContextStore.java",
        TEST / "android/util/Log.java",
        sys_prompt,
        gen_test / "VisionTestCase.java",
    ]
    sep = ";" if sys.platform.startswith("win") else ":"
    cp = str(JSON_JAR)
    r = subprocess.run(["javac", "-encoding", "UTF-8", "-nowarn", "-cp", cp,
                        "-d", str(classes)] + [str(p) for p in srcs],
                       capture_output=True, text=True, encoding="utf-8", errors="replace")
    if r.returncode != 0:
        print("javac 失败：\n" + (r.stdout or "") + (r.stderr or ""))
        print("RESULT: FAIL")
        return 1

    # 6) 跑 JVM 测试（断言/日志由 Java 侧统一写 UTF-8 文件 jvm.log，避开 Windows 控制台 GBK）
    log_path = OUT / "jvm.log"
    run_cp = str(classes) + sep + cp
    r = subprocess.run(["java", "-cp", run_cp, "cxagent.core.VisionTestCase",
                        str(expect_path), str(log_path)],
                       capture_output=True)
    raw_out = (r.stdout or b"") + (r.stderr or b"")
    if log_path.is_file():
        java_out = log_path.read_text(encoding="utf-8", errors="replace")
        # 文件之外的输出（JVM 启动失败等）拼在后面，便于排错
        if raw_out:
            java_out += "\n[JVM STDERR/STDOUT]\n" + raw_out.decode("utf-8", "replace")
    else:
        java_out = raw_out.decode("utf-8", "replace")

    print("== A) ImageFetcher + AgentCore（JVM 内断言）==")
    for line in java_out.splitlines():
        # 只转出断言与结果行；Log 替身的输出（I/… W/…）混在里面，全转太吵
        if line.startswith(("OK   ", "FAIL ", "CHECKS=", "FAILURES=")):
            print(line)

    jvm_ok = "CHECKS=" in java_out and "FAILURES=0" in java_out
    java_failed = [ln for ln in java_out.splitlines() if ln.startswith("FAIL ")]
    if not jvm_ok or java_failed:
        print("JVM 测试失败（exit " + str(r.returncode) + "）：")
        print(java_out[-4000:])

    # 7) Python 侧断言：server 捕获的请求体 + 计数 + 日志契约
    print("")
    print("== B) 捕获到的 AI 请求体（server 侧断言）==")
    c = Checker()
    try:
        check_request_bodies(c, expect)
        print("")
        print("== C) server 计数 / 日志契约 ==")
        check_server_state(c, expect)
        c.check("图片：下载 3/3 张（共 " in java_out,
                "日志：成功路径打 `图片：下载 N/M 张（共 X 字节）`")
        c.check("图片：下载 0/1 张（共 0 字节）" in java_out,
                "日志：降级路径也打 `图片：下载 0/1 张`（留证据，不静默）")
        c.check("张全部下载失败/不是图片" in java_out,
                "日志：降级时 WARN 说明“本题按纯文本发送”")
        c.check("非图片响应" in java_out,
                "日志：HTML 错误页被判非图片（WARN 留证据）")
    except Exception as e:
        c.bad += 1
        print("FAIL Python 断言异常: " + repr(e))

    server.shutdown()
    server.server_close()

    total = c.ok + c.bad
    jvm_fail = len(java_failed)
    print("")
    print("JVM 断言: %s（CHECKS 行存在=%s，失败行=%d）"
          % ("PASS" if jvm_ok and jvm_fail == 0 else "FAIL", "CHECKS=" in java_out, jvm_fail))
    print("Python 断言: %d 项（ok=%d bad=%d）" % (total, c.ok, c.bad))
    ok = jvm_ok and jvm_fail == 0 and c.bad == 0
    print("RESULT: " + ("PASS" if ok else "FAIL"))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
