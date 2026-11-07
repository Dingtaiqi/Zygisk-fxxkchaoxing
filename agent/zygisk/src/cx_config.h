// cx-agent 配置（WebUI ⇄ cache/cx-config.json ⇄ agent 热读取）
// 每次 #AI 触发时重读——改配置即时生效，不用重启。
// 字段（全部可选，缺省用内置默认）：
//   api_url     完整 chat 接口 URL（默认 DeepSeek v1/chat/completions）
//   api_key     Bearer key
//   model       模型名（默认 deepseek-flash）
//   effort      思考强度：off/min/low/medium/high/max（透传 reasoning_effort；off 时加 "thinking":{"type":"disabled"}）
//   q_len       读题文本截断长度（默认 900）
//   answer_mode conservative=只选不提交 / aggressive=选完自动下一题（下一题未实现，先只选）
//   prompt_tpl  自定义请求体模板（JSON 片段，含 {Q} 占位符替换题干）
#pragma once

#include <stdio.h>
#include <string.h>
#include <stdlib.h>

#define CX_CFG_PATH "/data/data/com.chaoxing.mobile/cache/cx-config.json"

struct CxConfig {
    char api_url[512];
    char api_key[256];
    char model[128];
    char effort[16];
    int  q_len;
    char answer_mode[24];
    char prompt_tpl[1024];
    // 三省六部（多 AI 投票）：第 2/3 档（url 非空即参投；主 AI 固定 2 票）
    char ai2_url[512]; char ai2_key[256]; char ai2_model[128];
    char ai3_url[512]; char ai3_key[256]; char ai3_model[128];
    // OCS 题库（{Q} 占位，GET；响应找 "answer"/"data" 字段，命中先于 AI）
    char ocs_url[512];
    // 图片：1 = 截 WebView 并入请求（vision 模型需支持 image_url）
    int  vision;
    // 上下文模式：>0 = prompt 带最近 N 题（题干+答案，环形缓冲）
    int  ctx_limit;
    // 联网搜索：非空 = 原样拼进请求体的 JSON 片段（如 "enable_search":true）
    char search_json[256];
    // 考试反检测：1 = 每次 #AI 前自动注入压制 JS（#GUARD 手动触发始终可用）
    int  guard_auto;
};

// 极简 JSON 字符串字段提取（值不支持嵌套对象，够本配置用）
static bool cxj_str(const char* json, const char* key, char* out, size_t outSz) {
    char pat[64];
    snprintf(pat, sizeof(pat), "\"%s\":", key);
    const char* p = strstr(json, pat);
    if (!p) return false;
    p += strlen(pat);
    while (*p == ' ' || *p == '\t') p++;
    if (*p != '"') return false;
    p++;
    size_t o = 0;
    while (*p && *p != '"' && o + 1 < outSz) {
        if (*p == '\\' && p[1]) {           // \" \\ \/ \n 等取转义后字符
            p++;
            if (*p == 'n') out[o++] = '\n';
            else if (*p == 't') out[o++] = '\t';
            else out[o++] = *p;
        } else out[o++] = *p;
        p++;
    }
    out[o] = 0;
    return o > 0;
}

static int cxj_int(const char* json, const char* key, int dflt) {
    char pat[64];
    snprintf(pat, sizeof(pat), "\"%s\":", key);
    const char* p = strstr(json, pat);
    if (!p) return dflt;
    return atoi(p + strlen(pat));
}

static void cx_config_load(struct CxConfig* c) {
    // 内置默认（与用户 a11y_config.xml 首版一致）
    snprintf(c->api_url, sizeof(c->api_url), "%s", "https://api.deepseek.com/v1/chat/completions");
    c->api_key[0] = 0;
    snprintf(c->model, sizeof(c->model), "%s", "deepseek-flash");
    c->effort[0] = 0;
    c->q_len = 900;
    snprintf(c->answer_mode, sizeof(c->answer_mode), "%s", "conservative");
    c->prompt_tpl[0] = 0;
    c->ai2_url[0] = 0; c->ai2_key[0] = 0; c->ai2_model[0] = 0;
    c->ai3_url[0] = 0; c->ai3_key[0] = 0; c->ai3_model[0] = 0;
    c->ocs_url[0] = 0;
    c->vision = 0;
    c->ctx_limit = 0;
    c->search_json[0] = 0;
    c->guard_auto = 0;

    FILE* f = fopen(CX_CFG_PATH, "rb");
    if (!f) return;
    static char buf[8192];
    size_t n = fread(buf, 1, sizeof(buf) - 1, f);
    fclose(f);
    buf[n] = 0;
    cxj_str(buf, "api_url", c->api_url, sizeof(c->api_url));
    cxj_str(buf, "api_key", c->api_key, sizeof(c->api_key));
    cxj_str(buf, "model", c->model, sizeof(c->model));
    cxj_str(buf, "effort", c->effort, sizeof(c->effort));
    cxj_str(buf, "answer_mode", c->answer_mode, sizeof(c->answer_mode));
    cxj_str(buf, "prompt_tpl", c->prompt_tpl, sizeof(c->prompt_tpl));
    cxj_str(buf, "ai2_url", c->ai2_url, sizeof(c->ai2_url));
    cxj_str(buf, "ai2_key", c->ai2_key, sizeof(c->ai2_key));
    cxj_str(buf, "ai2_model", c->ai2_model, sizeof(c->ai2_model));
    cxj_str(buf, "ai3_url", c->ai3_url, sizeof(c->ai3_url));
    cxj_str(buf, "ai3_key", c->ai3_key, sizeof(c->ai3_key));
    cxj_str(buf, "ai3_model", c->ai3_model, sizeof(c->ai3_model));
    cxj_str(buf, "ocs_url", c->ocs_url, sizeof(c->ocs_url));
    c->vision = cxj_int(buf, "vision", 0) ? 1 : 0;
    c->ctx_limit = cxj_int(buf, "ctx_limit", 0);
    if (c->ctx_limit < 0 || c->ctx_limit > 6) c->ctx_limit = 0;
    cxj_str(buf, "search_json", c->search_json, sizeof(c->search_json));
    c->guard_auto = cxj_int(buf, "guard_auto", 0) ? 1 : 0;
    int ql = cxj_int(buf, "q_len", 0);
    if (ql > 50 && ql < 8000) c->q_len = ql;
}
