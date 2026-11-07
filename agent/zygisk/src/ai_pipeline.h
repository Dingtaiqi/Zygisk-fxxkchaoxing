// AI 编排管线 v3：多题型 + 三省六部投票 + OCS 题库优先 + vision 截图。
// 由 main.cpp include；依赖其中的 LOGI/LOGW/safe_clear_exc/g_jsPayload/
// dispatchMainThread/cxHttpPost（Fetcher）与 cx_config.h。
//
// 流程（全部由 #AI 触发）：
//   主线程：[vision? 截图存 g_shot] + 读题 JS（{q,t} 题干+题型）
//   → cxNativeResult：记状态 → [ocs_url? 先查题库 tag=2001 : 直接 aiAskAll]
//   → cxNativeResponse：
//       tag 2001 = OCS：解析 answer 字段 → 命中 act()；未命中 aiAskAll()
//       tag 1001+i = AI 第 i 档：记票 → 收齐 → 计票 → act(胜者)
//   → act()：按题型生成作答 JS → dispatchMainThread()
// 题型：single（singleoption）/ multi（mulChoice）/ judge（judgeoption）/ blank
#pragma once

#include "cx_config.h"

#define AI_TAG_BASE 1001          // 1001/1002/1003 = 三档 AI
#define OCS_TAG     2001

// ── 本轮状态（互斥锁；Fetcher 回调在多线程）──
struct AiState {
    char q_type[8];               // single/multi/judge/blank
    char q_json[1024];            // 转义态题干（可直嵌 JSON）
    char vote[3][64];             // 各档答案（字母组/对错/文本）
    int  voteWeight[3];           // 主 AI = 2
    int  voteNeed, voteGot;
};
static AiState g_st;
static pthread_mutex_t g_stMu = PTHREAD_MUTEX_INITIALIZER;
static struct CxConfig g_cfg;     // 本轮快照（读题时装载）
// 上下文模式：最近 N 题（题干截断 + 最终答案），环形
static char g_ctx[6][384];
static int g_ctxN = 0, g_ctxW = 0;

static void ctx_append(const char* q, const char* ans) {
    if (!g_cfg.ctx_limit) return;
    char line[384];
    // 题干截前 100 字节 + " → " + 答案
    size_t ql = strlen(q); if (ql > 100) ql = 100;
    snprintf(line, sizeof(line), "%.*s → %s", (int)ql, q, ans);
    snprintf(g_ctx[g_ctxW], sizeof(g_ctx[0]), "%s", line);
    g_ctxW = (g_ctxW + 1) % 6;
    if (g_ctxN < 6) g_ctxN++;
}

// prompt 注入段（嵌入 JSON content，换行必须用字面 \n 两字符——C 写 \\n）
static void ctx_block(char* out, size_t outSz) {
    out[0] = 0;
    if (!g_cfg.ctx_limit || g_ctxN == 0) return;
    char* w = out;
    w += snprintf(w, outSz - (size_t)(w - out), "\\n\\n以下是之前做过的题（仅供参考，注意题目可能变化）：");
    int start = (g_ctxW - g_cfg.ctx_limit + 6) % 6;
    for (int k = 0; k < g_cfg.ctx_limit && k < g_ctxN; k++) {
        int idx = (start + k) % 6;
        w += snprintf(w, outSz - (size_t)(w - out), "\\n%d. %s", k + 1, g_ctx[idx]);
        if ((size_t)(w - out) > outSz - 64) break;
    }
}

// ── 读题 JS（题型探测 + 题干）──
static const char* AI_JS_EXTRACT_FMT =
    "(function(){var cs=document.querySelectorAll('div.singleQuesId.ans-cc-exam');"
    "if(!cs.length)return JSON.stringify({err:'no_container'});"
    "var w=document.querySelector('.questionWrap')||cs[0];var t='blank';"
    "if(w.querySelector('.multioption,.mulChoice'))t='multi';"
    "else if(w.querySelector('.singleoption'))t='single';"
    "else if(w.querySelector('.judgeoption'))t='judge';"
    "else if(w.querySelector('textarea,.blank,input[type=text]'))t='blank';"
    "var raw=cs[0].innerText;"
    // 题干清洗（a11y-真机结论 §9.2 判据）：剔装饰文字/纯题号/纯分值/题号+分值/纯题型标签
    "var q=raw.split('\\n').filter(function(l){var t=l.trim();"
    "if(!t)return true;"
    "if(t==='标记')return false;"
    "if(/^\\d+[.、]?$/.test(t))return false;"
    "if(/^（?\\d+(\\.\\d+)?分）?$/.test(t))return false;"
    "if(/^\\d+[.、]（\\d+\\.?\\d*分）$/.test(t))return false;"
    "if(/^(单选题|多选题|判断题|填空题|简答题|完形填空|阅读理解|名词解释|论述题|连线题|排序题|听力题?|材料题|共用选项题?)\\s*（共\\d+题[，,]?\\d*\\.?\\d*分）?$/.test(t))return false;"
    "return true;}).join('\\n').replace(/\\n{3,}/g,'\\n\\n').trim();"
    "return JSON.stringify({q:q.slice(0,%d),t:t});})()";

// ── 作答 JS 模板（考试模式，从现有 Xposed 模块移植）──
static const char* AI_JS_SINGLE_FMT =
    "(function(){var ws=document.querySelectorAll('.questionWrap,.singleQuesId');var w=document;for(var wi=0;wi<ws.length;wi++){if(ws[wi].offsetParent!==null){w=ws[wi];break;}}var $o=$('.singleoption',w);if(!$o.length)return 'no_options';"
    "var t=%d;var $p=$o.eq(t);$p.addClass('on').siblings().removeClass('on');"
    "var qw=$p.closest('.questionWrap');"
    "var qid=qw.find('input[name^=\"type\"][name$=\"type\"]').val();"
    "if(!qid)qid=qw.find('input[name=\"questionId\"]').val();"
    "var letter=$p.attr('name')||String.fromCharCode(65+t);"
    "if(qid){var $h=$('#answer'+qid);if($h.length>0)$h.val(letter);}"
    "try{$p[0].dispatchEvent(new TouchEvent('touchend',{bubbles:true,cancelable:true,"
    "touches:[new Touch({identifier:0,target:$p[0]})]}));}catch(e){}"
    "$p[0].click();return 'AI作答:单选第'+t+'项('+letter+') qid='+qid;})()";

static const char* AI_JS_MULTI_FMT =
    "(function(){var ws=document.querySelectorAll('.questionWrap,.singleQuesId');var w=document;for(var wi=0;wi<ws.length;wi++){if(ws[wi].offsetParent!==null){w=ws[wi];break;}}"
    "var $o=$('.mulChoice,.multioption',w);if(!$o.length)return 'no_multi';var idx=[%s];"
    "var qid=document.querySelector('input[name=\"questionId\"]').value;"
    "var $h=$('#answers'+qid);$o.removeClass('on');"
    "function tap(el){try{var r=el.getBoundingClientRect();var cx=r.left+r.width/2,cy=r.top+r.height/2;"
    "var t=new Touch({identifier:Date.now(),target:el,clientX:cx,clientY:cy,screenX:cx,screenY:cy,"
    "pageX:cx,pageY:cy,radiusX:1,radiusY:1,rotationAngle:0,force:1});"
    "var so={bubbles:true,cancelable:true,touches:[t],targetTouches:[t],changedTouches:[t]};"
    "var eo={bubbles:true,cancelable:true,touches:[],targetTouches:[],changedTouches:[t]};"
    "el.dispatchEvent(new TouchEvent('touchstart',so));el.dispatchEvent(new TouchEvent('touchend',eo));"
    "}catch(e){el.classList.add('on');}}"
    "for(var i=0;i<idx.length;i++){if(idx[i]>=0&&idx[i]<$o.length)tap($o[idx[i]]);}"
    "var names='';$o.filter('.on').each(function(){names+=($(this).attr('name')||'');});"
    "names=names.split('').sort().join('');if($h.length>0)$h[0].value=names;"
    "return 'AI作答:多选'+idx.length+'项('+names+')';})()";

static const char* AI_JS_JUDGE_FMT =
    "(function(){var ws=document.querySelectorAll('.questionWrap,.singleQuesId');var w=document;for(var wi=0;wi<ws.length;wi++){if(ws[wi].offsetParent!==null){w=ws[wi];break;}}"
    "var os=w.querySelectorAll('.judgeoption');"
    "if(!os.length)return 'no_judge';var t=%d;var p=os[t];"
    "for(var i=0;i<os.length;i++)os[i].classList.remove('on');p.classList.add('on');"
    "var qw=p.closest('.questionWrap');"
    "var hi=qw?qw.querySelector('input[name^=\"answer\"]:not([name^=\"answers\"])'):(w.querySelector?w.querySelector('input[name^=\"answer\"]'):null);"
    "if(hi)hi.value=(t===0)?'true':'false';"
    "try{p.dispatchEvent(new TouchEvent('touchend',{bubbles:true,cancelable:true,"
    "touches:[new Touch({identifier:0,target:p})]}));}catch(e){}"
    "p.click();return 'AI作答:判断'+((t===0)?'对':'错');})()";

static const char* AI_JS_BLANK_FMT =
    "(function(){var answers=BLANKS;var filled=0;"
    // 方法1：window.editors（考试填空；元素是包装对象，真编辑器在 .ueditor —— 假成功事故：不解包直接 return true，踩过）
    "function refreshEditor(ue,txt){"
    "if(!ue||!ue.ueditor)return false;"
    "try{var ueditor=ue.ueditor;"
    "ueditor.setContent(txt||'');"
    "try{ueditor.adjustHeight();}catch(e0){}"
    "var ed=ueditor.editor||ueditor.body;"
    "if(ed){ed.innerHTML=txt||'';try{ed.focus();}catch(e1){}"
    "ed.dispatchEvent(new Event('input',{bubbles:true}));"
    "ed.dispatchEvent(new Event('change',{bubbles:true}));"
    "ed.dispatchEvent(new Event('blur',{bubbles:true}));"
    "ed.dispatchEvent(new KeyboardEvent('keyup',{bubbles:true}));}"
    "if(ueditor.fireContentChange)ueditor.fireContentChange();"
    "if(ueditor.clearPlaceHolder)ueditor.clearPlaceHolder('请输入答案');"
    "try{document.querySelectorAll('.placeholder,[placeholder*=请输入答案]').forEach(function(el){el.style.display='none';});}catch(e2){}"
    "return true;}catch(e){return false;}}"
    "if(window.editors&&window.editors.length>0){"
    "for(var i=0;i<answers.length&&i<window.editors.length;i++){"
    "if(refreshEditor(window.editors[i],answers[i]))filled++;}}"
    // 方法1.5：全局 editor（作业页）
    "if(filled<answers.length&&window.editor){"
    "if(refreshEditor({ueditor:window.editor},answers[filled]))filled++;}"
    // 方法2：通用输入框（与原版同源：9 选择器去重按序 + contenteditable）
    "if(filled<answers.length){"
    "var sels=['textarea[name^=\"answer\"]','input[name^=\"answer\"]','textarea[name^=\"blank\"]',"
    "'input[name^=\"blank\"]','textarea[name^=\"my-content\"]','input[type=text]',"
    "'.editorItem textarea','.ueditor-container textarea','div[contenteditable=true]'];"
    "var all=[];for(var s=0;s<sels.length;s++){"
    "var is=document.querySelectorAll(sels[s]);for(var j=0;j<is.length;j++)all.push(is[j]);}"
    "all=Array.from(new Set(all));"
    "for(var k=0;k<answers.length&&k<all.length;k++){var el=all[k];"
    "try{if(el.tagName==='TEXTAREA'||el.tagName==='INPUT'){"
    "el.value=answers[k]||'';el.dispatchEvent(new Event('input',{bubbles:true}));filled++;}"
    "else if(el.contentEditable==='true'){el.textContent=answers[k]||'';"
    "el.dispatchEvent(new Event('input',{bubbles:true}));filled++;}}catch(e){}}}"
    // 方法3：单空兜底
    "if(filled===0&&answers.length===1){var g=document.querySelector('textarea,input[type=text]');"
    "if(g){g.value=answers[0]||'';g.dispatchEvent(new Event('input',{bubbles:true}));filled++;}}"
    "return 'AI作答:填空'+filled+'/'+answers.length+'空('+answers.join(' | ')+')';})()";

// ── 工具 ──
static void ai_extract_q(const char* rj, char* out, size_t outSz) {
    const char* p = strstr(rj, "{\"q\":");
    if (!p) return;
    p += 6;
    // 值止于**第一个未转义闭引号**（早于它则后续 ","t":... 会被误切进题干 →
    // 拼进请求后 content 提前闭合 → DeepSeek 400 invalid escape，踩过）
    const char* e = p;
    while (*e) {
        if (*e == '"') {
            int bs = 0;
            const char* b = e - 1;
            while (b >= p && *b == '\\') { bs++; b--; }
            if ((bs & 1) == 0) break;             // 前置反斜杠偶数 = 真闭引号
        }
        e++;
    }
    if (*e != '"') return;
    size_t n = (size_t)(e - p);
    if (n >= outSz) n = outSz - 1;
    memcpy(out, p, n);
    out[n] = 0;
}

static bool ai_extract_type(const char* rj, char* out, size_t outSz) {
    const char* p = strstr(rj, "\"t\":\"");
    if (!p) return false;
    p += 5;
    const char* e = strchr(p, '"');
    if (!e) return false;
    size_t n = (size_t)(e - p);
    if (n >= outSz) n = outSz - 1;
    memcpy(out, p, n);
    out[n] = 0;
    return true;
}

// JS 字符串字面量转义（blank 文本嵌 JS 用）：产出 \" \\ \n 转义态
static void js_escape(const char* in, char* out, size_t outSz) {
    size_t o = 0;
    for (; *in && o + 3 < outSz; in++) {
        if (*in == '\n') { out[o++] = '\\'; out[o++] = 'n'; }
        else {
            if (*in == '"' || *in == '\\') out[o++] = '\\';
            out[o++] = *in;
        }
    }
    out[o] = 0;
}

// ── 发 AI（一档）──
static void ai_ask_one(JNIEnv* env, int slot, int tag, const char* url, const char* key,
                       const char* model) {
    const char* instr =
        strcmp(g_st.q_type, "multi") == 0
            ? "以下是一道多选题（题干与选项混排）。只回答正确选项的字母组合（如 AC），不要其他内容。"
        : strcmp(g_st.q_type, "judge") == 0
            ? "以下是一道判断题。只回答「对」或「错」一个字，不要其他内容。"
        : strcmp(g_st.q_type, "blank") == 0
            ? "以下是一道填空题，可能有多个空。按顺序回答每个空的答案；多个空之间用###分隔，不要解释、不要编号。"
            : "以下是一道单选题（题干与选项混排）。只回答正确选项的字母（A/B/C/D），不要其他内容。";

    size_t cap = g_shot[0] ? 900000 : 8192;
    char* req = (char*)malloc(cap);
    if (!req) return;
    int n = 0;
    if (g_cfg.prompt_tpl[0] && !g_shot[0]) {
        // 自定义模板（{Q} 占位；vision 与自定义模板不兼容）
        char* w = req; const char* r = g_cfg.prompt_tpl; size_t left = cap - 1;
        while (*r && left) {
            if (r[0] == '{' && r[1] == 'Q' && r[2] == '}') {
                size_t ql = strlen(g_st.q_json); if (ql > left) ql = left;
                memcpy(w, g_st.q_json, ql); w += ql; left -= ql; r += 3;
            } else { *w++ = *r++; left--; }
        }
        *w = 0; n = (int)(w - req);
    } else if (g_shot[0]) {
        // vision：content 数组 [文本, image_url]
        n = snprintf(req, cap,
            "{\"model\":\"%s\",\"messages\":[{\"role\":\"user\",\"content\":["
            "{\"type\":\"text\",\"text\":\"%s\\n%s\"},"
            "{\"type\":\"image_url\",\"image_url\":{\"url\":\"data:image/jpeg;base64,%s\"}}]}],"
            "\"temperature\":0}",
            model, instr, g_st.q_json, g_shot);
    } else {
        char eff[96] = "";
        if (g_cfg.effort[0] && strcmp(g_cfg.effort, "off") != 0)
            snprintf(eff, sizeof(eff), ",\"reasoning_effort\":\"%s\"", g_cfg.effort);
        else if (strcmp(g_cfg.effort, "off") == 0)
            snprintf(eff, sizeof(eff), ",\"thinking\":{\"type\":\"disabled\"}");
        char ctxb[2100];
        ctx_block(ctxb, sizeof(ctxb));           // 上下文模式注入段（字面 \n）
        // 历史在前 + 【当前题】标记：防 AI 被上下文带偏（实测答"2"=被历史 1+1=2 污染）
        n = snprintf(req, cap,
            "{\"model\":\"%s\",\"messages\":[{\"role\":\"user\",\"content\":\"%s%s\\n【当前题】%s\"}],"
            "\"temperature\":0%s%s%s}",
            model, ctxb, instr, g_st.q_json, eff,
            g_cfg.search_json[0] ? "," : "", g_cfg.search_json);
    }
    if (n > 0) {
        LOGI("AI#%d 请求 %d 字节（model=%s %s）", slot, n, model, g_shot[0] ? "+图" : "");
        // 超时按一代 AI 通道：connect 30s / read 180s（ModuleMain.java:9779/:9780；
        // 定义在 main.cpp 的 CX_FETCH_AI_* —— 这个头文件在 main.cpp 后段 include）
        cxHttpPost(env, tag, url, req, key[0] ? key : nullptr,
                   CX_FETCH_AI_CONNECT_MS, CX_FETCH_AI_READ_MS);
    }
    free(req);
}

static void ai_ask_all(JNIEnv* env) {
    int need = 1;
    if (g_cfg.ai2_url[0]) need++;
    if (g_cfg.ai3_url[0]) need++;
    pthread_mutex_lock(&g_stMu);
    g_st.voteNeed = need; g_st.voteGot = 0;
    memset(g_st.vote, 0, sizeof(g_st.vote));
    g_st.voteWeight[0] = 2; g_st.voteWeight[1] = 1; g_st.voteWeight[2] = 1;
    pthread_mutex_unlock(&g_stMu);
    LOGI("三省六部：%d 档 AI 参投", need);
    ai_ask_one(env, 0, AI_TAG_BASE, g_cfg.api_url, g_cfg.api_key, g_cfg.model);
    if (g_cfg.ai2_url[0]) ai_ask_one(env, 1, AI_TAG_BASE + 1, g_cfg.ai2_url, g_cfg.ai2_key, g_cfg.ai2_model);
    if (g_cfg.ai3_url[0]) ai_ask_one(env, 2, AI_TAG_BASE + 2, g_cfg.ai3_url, g_cfg.ai3_key, g_cfg.ai3_model);
}

// OCS 查询（{Q} 占位换 URL 编码题干）
static void ocs_query(JNIEnv* env) {
    if (!g_cfg.ocs_url[0]) { ai_ask_all(env); return; }
    char url[1024];
    snprintf(url, sizeof(url), "%s", g_cfg.ocs_url);
    char* ph = strstr(url, "{Q}");
    if (ph) {
        char enc[768]; size_t o = 0;
        for (const char* s = g_st.q_json; *s && o + 4 < sizeof(enc); s++) {
            unsigned char c = (unsigned char)*s;
            if ((c >= '0' && c <= '9') || (c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z')
                || c == '-' || c == '_' || c == '.' || c == '~') {
                enc[o++] = (char)c;
            } else {
                o += (size_t)snprintf(enc + o, 4, "%%%02X", c);
            }
        }
        enc[o] = 0;
        *ph = 0;
        char full[1700];
        snprintf(full, sizeof(full), "%s%s%s", url, enc, ph + 3);
        snprintf(url, sizeof(url), "%s", full);
    }
    LOGI("OCS 题库查询：%s", url);
    // 超时按一代 OCS 通道：connect 5s / read 8s（OcsAnswerer.java:35/:36；定义在 main.cpp 的 CX_FETCH_OCS_*）
    cxHttpPost(env, OCS_TAG, url, "{}", nullptr,
               CX_FETCH_OCS_CONNECT_MS, CX_FETCH_OCS_READ_MS);
}

// ── 执行作答（answer：字母/字母组/对/错/文本）──
static void ai_act(JNIEnv* env, const char* answer) {
    LOGI("最终答案：%s（题型 %s）", answer, g_st.q_type);
    pthread_mutex_lock(&g_stMu);
    ctx_append(g_st.q_json, answer);
    pthread_mutex_unlock(&g_stMu);
    if (strcmp(g_st.q_type, "single") == 0) {
        char letter = answer[0];
        if (letter >= 'a' && letter <= 'd') letter = (char)(letter - 32);
        if (letter < 'A' || letter > 'D') { LOGW("单选答案无效：%s", answer); return; }
        snprintf(g_jsPayload, sizeof(g_jsPayload), AI_JS_SINGLE_FMT, letter - 'A');
    } else if (strcmp(g_st.q_type, "multi") == 0) {
        char idxs[64] = ""; size_t o = 0;
        for (const char* p = answer; *p && o + 4 < sizeof(idxs); p++) {
            char c = *p;
            if (c >= 'a' && c <= 'f') c = (char)(c - 32);
            if (c >= 'A' && c <= 'F') o += (size_t)snprintf(idxs + o, 5, "%d,", c - 'A');
        }
        if (o) idxs[o - 1] = 0;                    // 去尾逗号
        snprintf(g_jsPayload, sizeof(g_jsPayload), AI_JS_MULTI_FMT, idxs);
    } else if (strcmp(g_st.q_type, "judge") == 0) {
        int t = (strstr(answer, "对") || strstr(answer, "正确")
                 || strncmp(answer, "true", 4) == 0 || strncmp(answer, "True", 4) == 0
                 || strcmp(answer, "T") == 0) ? 0 : 1;
        snprintf(g_jsPayload, sizeof(g_jsPayload), AI_JS_JUDGE_FMT, t);
    } else {
        // blank：按 ### 切分成多空 → JS 数组字面量（每项单引号+js_escape）→ 替换 BLANKS
        char arr[1024]; size_t o = 0;
        o += (size_t)snprintf(arr + o, sizeof(arr) - o, "[");
        char part[256];
        const char* p = answer;
        int n = 0;
        while (p && o + 8 < sizeof(arr)) {
            const char* sep = strstr(p, "###");
            size_t len = sep ? (size_t)(sep - p) : strlen(p);
            if (len >= sizeof(part)) len = sizeof(part) - 1;
            memcpy(part, p, len); part[len] = 0;
            char esc[512]; js_escape(part, esc, sizeof(esc));
            o += (size_t)snprintf(arr + o, sizeof(arr) - o, "%s'%s'", n ? "," : "", esc);
            n++;
            if (!sep) break;
            p = sep + 3;
        }
        o += (size_t)snprintf(arr + o, sizeof(arr) - o, "]");
        const char* tpl = AI_JS_BLANK_FMT;
        const char* mark = strstr(tpl, "BLANKS");
        size_t head = (size_t)(mark - tpl);
        snprintf(g_jsPayload, sizeof(g_jsPayload), "%.*s%s%s", (int)head, tpl, arr, mark + 6);   // BLANKS=6字符，+5 会残留 S（语法错→null，踩过）
    }
    // 统一包壳：异常回传 JSERR（定位"作答 JS 回执 null"的真因）
    static char wrapped[18000];
    snprintf(wrapped, sizeof(wrapped), "(function(){try{var __r=%%s;return 'OK:'+__r;}catch(e){return 'JSERR:'+e;}})()", g_jsPayload);
    // 注意：%%s 上面的写法会把 g_jsPayload 当格式串——改为手动拼接
    size_t wl = 0;
    const char* pre = "(function(){try{var __r=(";
    const char* post = ");return 'OK:'+__r;}catch(e){return 'JSERR:'+e;}})()";
    wl = strlen(pre);
    memcpy(wrapped, pre, wl);
    size_t pl = strlen(g_jsPayload);
    if (wl + pl + strlen(post) >= sizeof(wrapped)) pl = sizeof(wrapped) - wl - strlen(post) - 1;
    memcpy(wrapped + wl, g_jsPayload, pl); wl += pl;
    memcpy(wrapped + wl, post, strlen(post) + 1);
    snprintf(g_jsPayload, sizeof(g_jsPayload), "%s", wrapped);
    dispatchMainThread(env);
}

// AI 响应 content 提取（","content":" 精确匹配，避开 reasoning_content）
static bool ai_content(const char* body, char* out, size_t outSz) {
    const char* c = strstr(body, "\",\"content\":\"");
    if (!c) return false;
    c += 13;
    size_t o = 0;
    while (*c && *c != '"' && o + 1 < outSz) {
        if (*c == '\\' && c[1]) {
            c++;
            if (*c == 'n') out[o++] = '\n';
            else out[o++] = *c;
        } else out[o++] = *c;
        c++;
    }
    out[o] = 0;
    char* w = out;
    for (char* r = out; *r; r++)
        if (*r != ' ' && *r != '\n' && *r != '\t' && *r != '\r') *w++ = *r;
    *w = 0;
    return o > 0;
}

// ── 编排入口（main.cpp 回调）──
static void ai_on_question(JNIEnv* env, const char* unwrapped) {
    if (strncmp(unwrapped, "{\"q\":", 5) != 0) return;
    cx_config_load(&g_cfg);                       // 本轮配置快照
    pthread_mutex_lock(&g_stMu);
    ai_extract_type(unwrapped, g_st.q_type, sizeof(g_st.q_type));
    ai_extract_q(unwrapped, g_st.q_json, sizeof(g_st.q_json));
    pthread_mutex_unlock(&g_stMu);
    LOGI("读题完成：题型=%s 题干%.40s", g_st.q_type, g_st.q_json);
    if (g_cfg.ocs_url[0]) ocs_query(env);
    else ai_ask_all(env);
}

static void ai_on_http(JNIEnv* env, int tag, const char* body) {
    if (tag == OCS_TAG) {
        char ans[256] = "";
        const char* p = strstr(body, "\"answer\"");
        if (p) { p = strstr(p, ":\""); if (p) { p += 2; size_t o = 0;
            while (*p && *p != '"' && o + 1 < sizeof(ans)) ans[o++] = *p++; } }
        if (!ans[0]) {
            const char* d = strstr(body, "\"data\"");
            if (d) { d = strstr(d, ":\""); if (d) { d += 2; size_t o = 0;
                while (*d && *d != '"' && o + 1 < sizeof(ans)) ans[o++] = *d++; } }
        }
        if (ans[0]) {
            LOGI("题库命中：%s", ans);
            ai_act(env, ans);
        } else {
            LOGI("题库未命中，转 AI");
            ai_ask_all(env);
        }
        return;
    }
    if (tag >= AI_TAG_BASE && tag < AI_TAG_BASE + 3) {
        int slot = tag - AI_TAG_BASE;
        char content[512] = "";
        ai_content(body, content, sizeof(content));
        pthread_mutex_lock(&g_stMu);
        snprintf(g_st.vote[slot], sizeof(g_st.vote[slot]), "%s", content);
        int got = ++g_st.voteGot;
        int need = g_st.voteNeed;
        pthread_mutex_unlock(&g_stMu);
        LOGI("AI#%d 回答：%s（%d/%d）", slot, content, got, need);
        if (got < need) return;
        if (need == 1) { ai_act(env, g_st.vote[0]); return; }
        // 投票：字母组排序归一后计票（multi 天然支持；judge 对/错字符串投票同样成立）
        char cand[3][64]; int w[3] = {0, 0, 0};
        for (int i = 0; i < need; i++) {
            strncpy(cand[i], g_st.vote[i], 63); cand[i][63] = 0;
            size_t L = strlen(cand[i]);
            for (size_t a = 0; a + 1 < L; a++)
                for (size_t b = a + 1; b < L; b++)
                    if (cand[i][b] < cand[i][a]) { char t = cand[i][a]; cand[i][a] = cand[i][b]; cand[i][b] = t; }
        }
        for (int i = 0; i < need; i++) {
            if (!cand[i][0]) continue;
            for (int j = 0; j < need; j++)
                if (strcmp(cand[i], cand[j]) == 0) w[i] += g_st.voteWeight[i];
        }
        int best = 0;
        for (int i = 1; i < need; i++) if (w[i] > w[best]) best = i;
        LOGI("计票结果 → 用#%d（%s）", best, cand[best]);
        ai_act(env, cand[best]);
    }
}

// ── 自动下一题（aggressive 模式；从模块 7321 行移植的四级 fallback）──
static const char* AI_JS_NEXT =
    "(function(){var n=document.getElementById('nextQuestion');"
    "if(n&&n.style.display!=='none'&&n.offsetParent!==null){n.click();return 'next:btn';}"
    "var t=document.getElementById('topreview2');"
    "if(t&&t.style.display!=='none'&&t.offsetParent!==null){t.click();return 'next:topreview';}"
    "var li=document.querySelector('[onclick*=\"getTheNextQuestion\"]');"
    "if(li){try{getTheNextQuestion(li,1)}catch(e){li.click()}return 'next:fn';}"
    "return 'next:none';})()";

// 作答回执判定：main.cpp 收到 "AI作答:" 前缀回执且 aggressive 时启动循环
static bool ai_should_auto_next(const char* unwrapped) {
    if (strncmp(unwrapped, "OK:AI作答:", 5) != 0) return false;   // 必须成功回执
    if (strcmp(g_cfg.answer_mode, "aggressive") != 0) return false;
    // 安全阀：作答失败（no_options/no_judge/... 或 填空0/）绝不翻题——
    // 「没填上就跳题」事故：语法错回执曾是 null 不触发；但任何失败态都必须停
    if (strstr(unwrapped, "no_options") || strstr(unwrapped, "no_judge")
        || strstr(unwrapped, "no_multi") || strstr(unwrapped, "no_blank")
        || strstr(unwrapped, "填空0/") || strstr(unwrapped, "JSERR")) {
        LOGW("作答未成功，停止自动翻题：%.60s", unwrapped);
        return false;
    }
    return true;
}

// ── 考试反检测 #GUARD：原版 ExamDetectorHook s(11) SUPPRESS_MONITOR_JS 原文 ──
// （11 个 window 监控回调 → noop：切屏占用/快照拒绝/重认证/截图弹窗/
//   切屏挂起日志/新旧协议快照日志×4/粘贴）——增强：回执命中数
static const char* AI_JS_GUARD =
    "(function(){var n=0;"
    "['clientScreenOccupancyEventAction','clientSnapshotReject','screenOccupancyReAuthCallBack',"
    "'screenShotPopTip','switchScreenSuspendedWindowLog','clientSnapShotLog','snapshotMonitorLog',"
    "'newProtocolClientSnapShotLog','newProtocolSnapshotMonitorLog','paste'].forEach(function(w){"
    "try{if(window[w]){window[w]=function(){};n++;}}catch(e){}});"
    "return 'GUARD:suppressed '+n+'/10';})()";
