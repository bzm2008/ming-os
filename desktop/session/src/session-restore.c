/* 职责：会话恢复（`session.json`）纯逻辑层的实现（见 session-restore.h）。
 *       本文件**不得**引入 X / D-Bus / fork / 时钟读取 —— 它要能在 macOS 与
 *       真 Linux 上用 cmocka 直接穷举。唯一的例外是最后一节的文件层
 *       （`ming_restore_write_file` 等），它只做 open/write/rename，不依赖
 *       任何桌面环境，也不参与决策。
 * 状态：de-ming-2650 B20 修复（会话恢复从未实现）
 */
#define _GNU_SOURCE
#define _POSIX_C_SOURCE 200809L

#include "session-restore.h"

#include <errno.h>
#include <fcntl.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <sys/types.h>
#include <unistd.h>

/* ------------------------------------------------------------------ */
/* 默认值与 saved_reason 字符串表                                       */
/* ------------------------------------------------------------------ */

void ming_restore_state_init(ming_session_state *st)
{
    if (st == NULL)
        return;
    memset(st, 0, sizeof(*st));
    st->schema_version = MING_RESTORE_SCHEMA_VERSION;
    st->saved_at = 0;
    /* reason 故意写成 LOGOUT 但 reason_valid=false：任何"读不到/读坏了"的
     * 路径都必须与"上次真的是正常 logout"区分开，否则崩溃判定会把
     * 一次畸形文件读成一次干净退出。 */
    st->reason = SAVE_REASON_LOGOUT;
    st->reason_valid = false;
    st->loaded = false;
    st->workspaces.count = 1;   /* 契约默认：至少一个工作区 */
    st->workspaces.current = 0;
}

bool ming_save_reason_parse(const char *s, ming_save_reason *out)
{
    if (s == NULL || out == NULL)
        return false;
    /* 与 ming_save_reason_str()（session-launch.c）严格互逆。 */
    for (int r = (int)SAVE_REASON_LOGOUT; r <= (int)SAVE_REASON_CRASH; r++) {
        const char *name = ming_save_reason_str((ming_save_reason)r);
        if (name != NULL && strcmp(name, s) == 0) {
            *out = (ming_save_reason)r;
            return true;
        }
    }
    return false;
}

const char *ming_restore_cause_name(ming_restore_cause c)
{
    switch (c) {
    case MING_RESTORE_CAUSE_NONE:         return "none";
    case MING_RESTORE_CAUSE_CLEAN:        return "clean";
    case MING_RESTORE_CAUSE_CRASH_REASON: return "crash-reason";
    case MING_RESTORE_CAUSE_CRASH_UNKNOWN:return "crash-unknown-reason";
    case MING_RESTORE_CAUSE_CRASH_NO_MARK:return "crash-no-clean-mark";
    case MING_RESTORE_CAUSE_CRASH_STALE:  return "crash-stale-snapshot";
    }
    return "?";
}

const char *ming_restore_trigger_name(ming_restore_trigger t)
{
    switch (t) {
    case MING_RESTORE_TRIGGER_LOGOUT:   return "logout";
    case MING_RESTORE_TRIGGER_SHUTDOWN: return "shutdown";
    case MING_RESTORE_TRIGGER_REBOOT:   return "reboot";
    case MING_RESTORE_TRIGGER_SUSPEND:  return "suspend";
    case MING_RESTORE_TRIGGER_SIGTERM:  return "sigterm";
    case MING_RESTORE_TRIGGER_SNAPSHOT: return "snapshot";
    }
    return "?";
}

ming_restore_write_when ming_restore_write_when_for(ming_restore_trigger t)
{
    switch (t) {
    case MING_RESTORE_TRIGGER_LOGOUT:
    case MING_RESTORE_TRIGGER_SHUTDOWN:
    case MING_RESTORE_TRIGGER_REBOOT:
    case MING_RESTORE_TRIGGER_SUSPEND:
    case MING_RESTORE_TRIGGER_SIGTERM:
        /* 契约 §4.3：这四处都是"之后进程就没了"的路径 → 必须先写。 */
        return MING_RESTORE_WRITE_BEFORE_STOP;
    case MING_RESTORE_TRIGGER_SNAPSHOT:
        /* 运行期快照：会话还活着，随时可写。 */
        return MING_RESTORE_WRITE_AT_RUNTIME;
    }
    return MING_RESTORE_WRITE_BEFORE_STOP; /* 未知触发器：按最保守的处理 */
}

ming_save_reason ming_restore_reason_for(ming_restore_trigger t)
{
    switch (t) {
    case MING_RESTORE_TRIGGER_LOGOUT:
    case MING_RESTORE_TRIGGER_SIGTERM:
        /* SIGTERM 是"会话被外部要求退出"，对用户可见的结果与注销一致。 */
        return SAVE_REASON_LOGOUT;
    case MING_RESTORE_TRIGGER_SHUTDOWN: return SAVE_REASON_SHUTDOWN;
    case MING_RESTORE_TRIGGER_REBOOT:   return SAVE_REASON_REBOOT;
    case MING_RESTORE_TRIGGER_SUSPEND:  return SAVE_REASON_SUSPEND;
    case MING_RESTORE_TRIGGER_SNAPSHOT:
        /* 快照语义：这份文件是"会话还活着时写的"。若它一路留到下次登录，
         * 说明**上次会话没有走到终止路径**（崩溃 / SIGKILL / 断电）——
         * 正是"文件陈旧 → 判 crash"的判据。所以快照写 "crash"。
         * 正常退出会把它覆盖成 logout/shutdown/reboot/suspend。 */
        return SAVE_REASON_CRASH;
    }
    return SAVE_REASON_CRASH;
}

/* ------------------------------------------------------------------ */
/* 序列化                                                              */
/* ------------------------------------------------------------------ */

/* 往 out 里追加，越界就返回 false（调用方一律返回 -1，绝不写半截 JSON）。 */
static bool put(char *out, size_t cap, size_t *off, const char *s, size_t n)
{
    if (*off + n >= cap)
        return false;
    memcpy(out + *off, s, n);
    *off += n;
    return true;
}

static bool puts_lit(char *out, size_t cap, size_t *off, const char *s)
{
    return put(out, cap, off, s, strlen(s));
}

/* JSON 字符串转义：`"`、`\`、控制字符（< 0x20）转义；UTF-8 多字节原样透传
 * （契约里的 title / 工作区名都是 UTF-8，例如 "主" / "工作"）。 */
static bool put_json_string(char *out, size_t cap, size_t *off, const char *s)
{
    if (!put(out, cap, off, "\"", 1))
        return false;
    for (const unsigned char *p = (const unsigned char *)s; *p != '\0'; p++) {
        char esc[8];
        switch (*p) {
        case '"':  if (!puts_lit(out, cap, off, "\\\"")) return false; break;
        case '\\': if (!puts_lit(out, cap, off, "\\\\")) return false; break;
        case '\n': if (!puts_lit(out, cap, off, "\\n")) return false; break;
        case '\r': if (!puts_lit(out, cap, off, "\\r")) return false; break;
        case '\t': if (!puts_lit(out, cap, off, "\\t")) return false; break;
        default:
            if (*p < 0x20) {
                snprintf(esc, sizeof(esc), "\\u%04x", (unsigned)*p);
                if (!puts_lit(out, cap, off, esc)) return false;
            } else {
                if (!put(out, cap, off, (const char *)p, 1)) return false;
            }
            break;
        }
    }
    return put(out, cap, off, "\"", 1);
}

static bool put_u32(char *out, size_t cap, size_t *off, unsigned v)
{
    char num[16];
    snprintf(num, sizeof(num), "%u", v);
    return puts_lit(out, cap, off, num);
}

static bool put_i32(char *out, size_t cap, size_t *off, int v)
{
    char num[16];
    snprintf(num, sizeof(num), "%d", v);
    return puts_lit(out, cap, off, num);
}

static bool put_i64(char *out, size_t cap, size_t *off, int64_t v)
{
    char num[32];
    snprintf(num, sizeof(num), "%lld", (long long)v);
    return puts_lit(out, cap, off, num);
}

int ming_restore_json_serialize(const ming_session_state *st, char *out,
                                size_t out_cap)
{
    if (st == NULL || out == NULL || out_cap == 0)
        return -1;

    size_t off = 0;
    bool ok = true;

    ok = ok && puts_lit(out, out_cap, &off, "{\n  \"schema_version\": ");
    ok = ok && put_u32(out, out_cap, &off, st->schema_version);
    ok = ok && puts_lit(out, out_cap, &off, ",\n  \"saved_at\": ");
    ok = ok && put_i64(out, out_cap, &off, st->saved_at);
    ok = ok && puts_lit(out, out_cap, &off, ",\n  \"saved_reason\": ");
    ok = ok && put_json_string(out, out_cap, &off,
                               ming_save_reason_str(st->reason));
    ok = ok && puts_lit(out, out_cap, &off, ",\n  \"session_id\": ");
    ok = ok && put_json_string(out, out_cap, &off, st->session_id);

    /* workspaces */
    ok = ok && puts_lit(out, out_cap, &off, ",\n  \"workspaces\": {\n    \"count\": ");
    ok = ok && put_u32(out, out_cap, &off, st->workspaces.count);
    ok = ok && puts_lit(out, out_cap, &off, ",\n    \"current\": ");
    ok = ok && put_u32(out, out_cap, &off, st->workspaces.current);
    ok = ok && puts_lit(out, out_cap, &off, ",\n    \"names\": [");
    for (unsigned i = 0; ok && i < st->workspaces.n_names; i++) {
        if (i > 0)
            ok = ok && puts_lit(out, out_cap, &off, ", ");
        ok = ok && put_json_string(out, out_cap, &off, st->workspaces.names[i]);
    }
    ok = ok && puts_lit(out, out_cap, &off, "]\n  }");

    /* displays */
    ok = ok && puts_lit(out, out_cap, &off, ",\n  \"displays\": [");
    for (unsigned i = 0; ok && i < st->n_displays; i++) {
        const ming_restore_display *d = &st->displays[i];
        if (i > 0)
            ok = ok && puts_lit(out, out_cap, &off, ",");
        ok = ok && puts_lit(out, out_cap, &off, "\n    { \"name\": ");
        ok = ok && put_json_string(out, out_cap, &off, d->name);
        ok = ok && puts_lit(out, out_cap, &off, ", \"x\": ");
        ok = ok && put_i32(out, out_cap, &off, d->x);
        ok = ok && puts_lit(out, out_cap, &off, ", \"y\": ");
        ok = ok && put_i32(out, out_cap, &off, d->y);
        ok = ok && puts_lit(out, out_cap, &off, ", \"width\": ");
        ok = ok && put_u32(out, out_cap, &off, d->width);
        ok = ok && puts_lit(out, out_cap, &off, ", \"height\": ");
        ok = ok && put_u32(out, out_cap, &off, d->height);
        ok = ok && puts_lit(out, out_cap, &off, ", \"primary\": ");
        ok = ok && puts_lit(out, out_cap, &off, d->primary ? "true" : "false");
        ok = ok && puts_lit(out, out_cap, &off, " }");
    }
    ok = ok && puts_lit(out, out_cap, &off, "\n  ]");

    /* windows */
    ok = ok && puts_lit(out, out_cap, &off, ",\n  \"windows\": [");
    for (unsigned i = 0; ok && i < st->n_windows; i++) {
        const ming_restore_window *w = &st->windows[i];
        if (i > 0)
            ok = ok && puts_lit(out, out_cap, &off, ",");
        ok = ok && puts_lit(out, out_cap, &off, "\n    {\n      \"app_id\": ");
        ok = ok && put_json_string(out, out_cap, &off, w->app_id);
        ok = ok && puts_lit(out, out_cap, &off, ",\n      \"wm_class\": [");
        ok = ok && put_json_string(out, out_cap, &off, w->wm_class_instance);
        ok = ok && puts_lit(out, out_cap, &off, ", ");
        ok = ok && put_json_string(out, out_cap, &off, w->wm_class_class);
        ok = ok && puts_lit(out, out_cap, &off, "],\n      \"title\": ");
        ok = ok && put_json_string(out, out_cap, &off, w->title);
        ok = ok && puts_lit(out, out_cap, &off, ",\n      \"workspace\": ");
        ok = ok && put_u32(out, out_cap, &off, w->workspace);
        ok = ok && puts_lit(out, out_cap, &off, ",\n      \"x\": ");
        ok = ok && put_i32(out, out_cap, &off, w->x);
        ok = ok && puts_lit(out, out_cap, &off, ", \"y\": ");
        ok = ok && put_i32(out, out_cap, &off, w->y);
        ok = ok && puts_lit(out, out_cap, &off, ", \"width\": ");
        ok = ok && put_u32(out, out_cap, &off, w->width);
        ok = ok && puts_lit(out, out_cap, &off, ", \"height\": ");
        ok = ok && put_u32(out, out_cap, &off, w->height);
        ok = ok && puts_lit(out, out_cap, &off, ",\n      \"maximized\": ");
        ok = ok && puts_lit(out, out_cap, &off, w->maximized ? "true" : "false");
        ok = ok && puts_lit(out, out_cap, &off, ", \"fullscreen\": ");
        ok = ok && puts_lit(out, out_cap, &off, w->fullscreen ? "true" : "false");
        ok = ok && puts_lit(out, out_cap, &off, ",\n      \"display\": ");
        ok = ok && put_json_string(out, out_cap, &off, w->display);
        ok = ok && puts_lit(out, out_cap, &off, ",\n      \"stack_index\": ");
        ok = ok && put_u32(out, out_cap, &off, w->stack_index);
        ok = ok && puts_lit(out, out_cap, &off, "\n    }");
    }
    ok = ok && puts_lit(out, out_cap, &off, "\n  ]\n}\n");

    if (!ok) {
        errno = ENOSPC;
        return -1;
    }
    out[off] = '\0';
    return (int)off;
}

/* ------------------------------------------------------------------ */
/* 极简 JSON 扫描（只覆盖 session.json 需要的子集；对畸形输入只返回 NULL， */
/* 绝不越界读）                                                        */
/* ------------------------------------------------------------------ */

static const char *skip_ws(const char *p)
{
    while (*p == ' ' || *p == '\t' || *p == '\n' || *p == '\r')
        p++;
    return p;
}

/* p 指向字符串的起始引号 → 返回结束引号之后的位置；畸形返回 NULL。 */
static const char *str_end(const char *p)
{
    if (p == NULL || *p != '"')
        return NULL;
    p++;
    while (*p != '\0') {
        if (*p == '\\') {
            if (p[1] == '\0')
                return NULL;   /* 反斜杠后没有字符：被截断 */
            p += 2;
            continue;
        }
        if (*p == '"')
            return p + 1;
        p++;
    }
    return NULL;
}

/* 任意值的结束位置（用于跳过不关心的字段）。畸形返回 NULL。 */
static const char *value_end(const char *p)
{
    p = skip_ws(p);
    if (*p == '"')
        return str_end(p);
    if (*p == '{' || *p == '[') {
        int depth = 0;
        while (*p != '\0') {
            if (*p == '"') {
                const char *e = str_end(p);
                if (e == NULL)
                    return NULL;
                p = e;
                continue;
            }
            if (*p == '{' || *p == '[') {
                depth++;
            } else if (*p == '}' || *p == ']') {
                depth--;
                if (depth == 0)
                    return p + 1;
                if (depth < 0)
                    return NULL;
            }
            p++;
        }
        return NULL;
    }
    /* number / true / false / null */
    const char *start = p;
    while (*p != '\0' && *p != ',' && *p != '}' && *p != ']' && *p != ' ' &&
           *p != '\t' && *p != '\n' && *p != '\r')
        p++;
    return (p == start) ? NULL : p;
}

/* 在对象里查 key，返回**值的起始位置**。obj 必须指向 '{'。 */
static const char *obj_get(const char *obj, const char *key)
{
    if (obj == NULL || key == NULL)
        return NULL;
    const char *p = skip_ws(obj);
    if (*p != '{')
        return NULL;
    p++;
    size_t klen = strlen(key);
    for (;;) {
        p = skip_ws(p);
        if (*p == '}')
            return NULL;          /* 遍历完了，没有这个键 */
        if (*p != '"')
            return NULL;          /* 畸形 */
        const char *ke = str_end(p);
        if (ke == NULL)
            return NULL;
        bool match = ((size_t)(ke - p) == klen + 2u) &&
                     (memcmp(p + 1, key, klen) == 0);
        p = skip_ws(ke);
        if (*p != ':')
            return NULL;
        p = skip_ws(p + 1);
        if (match)
            return p;
        const char *ve = value_end(p);
        if (ve == NULL)
            return NULL;
        p = skip_ws(ve);
        if (*p == ',') {
            p++;
            continue;
        }
        return NULL;              /* '}' 或畸形 */
    }
}

/* 字符串值 → 解码到 out（处理 \" \\ \/ \n \t \r \b \f \uXXXX）。 */
static bool json_unescape(const char *p, char *out, size_t cap)
{
    if (p == NULL || out == NULL || cap == 0)
        return false;
    if (*p != '"')
        return false;
    p++;
    size_t o = 0;
    while (*p != '\0' && *p != '"') {
        unsigned ch;
        if (*p == '\\') {
            p++;
            switch (*p) {
            case '"':  ch = '"';  break;
            case '\\': ch = '\\'; break;
            case '/':  ch = '/';  break;
            case 'n':  ch = '\n'; break;
            case 'r':  ch = '\r'; break;
            case 't':  ch = '\t'; break;
            case 'b':  ch = '\b'; break;
            case 'f':  ch = '\f'; break;
            case 'u': {
                /* \uXXXX：只解 BMP；代理对/非法值统一成 U+FFFD。
                 * title 只用于 UI 展示，宁可显示一个替换符也不能越界。 */
                unsigned v = 0;
                p++;
                for (int i = 0; i < 4; i++, p++) {
                    char c = *p;
                    unsigned d;
                    if (c >= '0' && c <= '9')      d = (unsigned)(c - '0');
                    else if (c >= 'a' && c <= 'f') d = (unsigned)(c - 'a' + 10);
                    else if (c >= 'A' && c <= 'F') d = (unsigned)(c - 'A' + 10);
                    else return false;
                    v = v * 16u + d;
                }
                p--;  /* 与下面统一的 p++ 抵消 */
                if (v >= 0xD800u && v <= 0xDFFFu)
                    v = 0xFFFDu;
                if (v < 0x80u) {
                    ch = v;
                } else if (v < 0x800u) {
                    if (o + 2u >= cap) return false;
                    out[o++] = (char)(0xC0u | (v >> 6));
                    out[o++] = (char)(0x80u | (v & 0x3Fu));
                    p++;
                    continue;
                } else {
                    if (o + 3u >= cap) return false;
                    out[o++] = (char)(0xE0u | (v >> 12));
                    out[o++] = (char)(0x80u | ((v >> 6) & 0x3Fu));
                    out[o++] = (char)(0x80u | (v & 0x3Fu));
                    p++;
                    continue;
                }
                break;
            }
            default:
                return false;
            }
            p++;
        } else {
            ch = (unsigned char)*p;
            p++;
        }
        if (o + 1u >= cap)
            return false;
        out[o++] = (char)ch;
    }
    if (*p != '"')
        return false;
    out[o] = '\0';
    return true;
}

static bool get_str(const char *obj, const char *key, char *out, size_t cap)
{
    if (out == NULL || cap == 0)
        return false;
    out[0] = '\0';
    const char *v = obj_get(obj, key);
    if (v == NULL || *v != '"')
        return false;
    return json_unescape(v, out, cap);
}

static bool get_u32(const char *obj, const char *key, unsigned *out)
{
    const char *v = obj_get(obj, key);
    if (v == NULL)
        return false;
    if (*v < '0' || *v > '9')
        return false;
    unsigned long long acc = 0;
    while (*v >= '0' && *v <= '9') {
        acc = acc * 10u + (unsigned)(*v - '0');
        if (acc > 0xFFFFFFFFull)
            return false;
        v++;
    }
    if (out != NULL)
        *out = (unsigned)acc;
    return true;
}

static bool get_i32(const char *obj, const char *key, int *out)
{
    const char *v = obj_get(obj, key);
    if (v == NULL)
        return false;
    bool neg = false;
    if (*v == '-') {
        neg = true;
        v++;
    }
    if (*v < '0' || *v > '9')
        return false;
    long long acc = 0;
    while (*v >= '0' && *v <= '9') {
        acc = acc * 10 + (*v - '0');
        if (acc > 0x7FFFFFFFll)
            return false;
        v++;
    }
    if (out != NULL)
        *out = (int)(neg ? -acc : acc);
    return true;
}

static bool get_i64(const char *obj, const char *key, int64_t *out)
{
    const char *v = obj_get(obj, key);
    if (v == NULL)
        return false;
    bool neg = false;
    if (*v == '-') {
        neg = true;
        v++;
    }
    if (*v < '0' || *v > '9')
        return false;
    long long acc = 0;
    while (*v >= '0' && *v <= '9') {
        if (acc > (0x7FFFFFFFFFFFFFFFll - (*v - '0')) / 10)
            return false;   /* 溢出：非法值 */
        acc = acc * 10 + (*v - '0');
        v++;
    }
    if (out != NULL)
        *out = (int64_t)(neg ? -acc : acc);
    return true;
}

static bool get_bool(const char *obj, const char *key, bool *out)
{
    const char *v = obj_get(obj, key);
    if (v == NULL)
        return false;
    if (strncmp(v, "true", 4) == 0) {
        if (out != NULL) *out = true;
        return true;
    }
    if (strncmp(v, "false", 5) == 0) {
        if (out != NULL) *out = false;
        return true;
    }
    return false;
}

/* 数组第一个元素的起点；不是数组返回 NULL。 */
static const char *array_first(const char *arr)
{
    if (arr == NULL)
        return NULL;
    const char *p = skip_ws(arr);
    if (*p != '[')
        return NULL;
    return skip_ws(p + 1);
}

/* 元素起点 → 下一个元素的起点；没有下一个返回 NULL。 */
static const char *array_advance(const char *elem)
{
    const char *e = value_end(elem);
    if (e == NULL)
        return NULL;
    const char *p = skip_ws(e);
    if (*p != ',')
        return NULL;
    return skip_ws(p + 1);
}

/* 字符串数组 → out[][cap]（最多 maxn 条）。返回解析到的条数。 */
static unsigned get_str_array(const char *obj, const char *key,
                              char out[][MING_RESTORE_NAME_MAX], size_t maxn)
{
    const char *v = obj_get(obj, key);
    const char *p = array_first(v);
    unsigned n = 0;
    while (p != NULL && *p == '"' && n < maxn) {
        if (!json_unescape(p, out[n], MING_RESTORE_NAME_MAX))
            break;
        n++;
        p = array_advance(p);
    }
    return n;
}

/* ------------------------------------------------------------------ */
/* 解析                                                                */
/* ------------------------------------------------------------------ */

bool ming_restore_json_parse(const char *body, ming_session_state *out)
{
    if (body == NULL || out == NULL)
        return false;
    ming_restore_state_init(out);

    const char *root = skip_ws(body);
    if (*root != '{')
        return false;   /* 畸形（空文件/非对象）→ 调用方用默认值继续 */
    if (value_end(root) == NULL)
        return false;   /* 花括号不闭合：被截断的 JSON */

    unsigned sv = 0;
    if (get_u32(root, "schema_version", &sv))
        out->schema_version = sv;

    (void)get_i64(root, "saved_at", &out->saved_at);

    char reason[MING_RESTORE_NAME_MAX];
    if (get_str(root, "saved_reason", reason, sizeof(reason))) {
        ming_save_reason r;
        if (ming_save_reason_parse(reason, &r)) {
            out->reason = r;
            out->reason_valid = true;
        }
    }

    (void)get_str(root, "session_id", out->session_id,
                  sizeof(out->session_id));

    /* workspaces */
    const char *ws = obj_get(root, "workspaces");
    if (ws != NULL && skip_ws(ws)[0] == '{') {
        (void)get_u32(ws, "count", &out->workspaces.count);
        (void)get_u32(ws, "current", &out->workspaces.current);
        out->workspaces.n_names =
            get_str_array(ws, "names", out->workspaces.names,
                          MING_RESTORE_MAX_WS);
        /* count 与 names 条数不一致时以 count 为准（契约：names 是"用于工作区数
         * 被外部改动后仍能恢复名字"的附加信息）。count 为 0 是非法值 → 回退 1。 */
        if (out->workspaces.count == 0)
            out->workspaces.count = 1;
        if (out->workspaces.current >= out->workspaces.count)
            out->workspaces.current = out->workspaces.count - 1u;
    }

    /* displays */
    {
        const char *p = array_first(obj_get(root, "displays"));
        while (p != NULL && *p == '{' && out->n_displays < MING_RESTORE_MAX_DISPLAYS) {
            ming_restore_display *d = &out->displays[out->n_displays];
            memset(d, 0, sizeof(*d));
            (void)get_str(p, "name", d->name, sizeof(d->name));
            (void)get_i32(p, "x", &d->x);
            (void)get_i32(p, "y", &d->y);
            (void)get_u32(p, "width", &d->width);
            (void)get_u32(p, "height", &d->height);
            (void)get_bool(p, "primary", &d->primary);
            out->n_displays++;
            p = array_advance(p);
        }
    }

    /* windows */
    {
        const char *p = array_first(obj_get(root, "windows"));
        while (p != NULL && *p == '{' && out->n_windows < MING_RESTORE_MAX_WINDOWS) {
            ming_restore_window *w = &out->windows[out->n_windows];
            memset(w, 0, sizeof(*w));
            (void)get_str(p, "app_id", w->app_id, sizeof(w->app_id));
            (void)get_str(p, "title", w->title, sizeof(w->title));
            (void)get_u32(p, "workspace", &w->workspace);
            (void)get_i32(p, "x", &w->x);
            (void)get_i32(p, "y", &w->y);
            (void)get_u32(p, "width", &w->width);
            (void)get_u32(p, "height", &w->height);
            (void)get_bool(p, "maximized", &w->maximized);
            (void)get_bool(p, "fullscreen", &w->fullscreen);
            (void)get_str(p, "display", w->display, sizeof(w->display));
            (void)get_u32(p, "stack_index", &w->stack_index);
            /* wm_class 是 [instance, class] 两元素字符串数组。 */
            {
                const char *cls = array_first(obj_get(p, "wm_class"));
                if (cls != NULL && *cls == '"')
                    (void)json_unescape(cls, w->wm_class_instance,
                                        sizeof(w->wm_class_instance));
                if (cls != NULL) {
                    const char *cls2 = array_advance(cls);
                    if (cls2 != NULL && *cls2 == '"')
                        (void)json_unescape(cls2, w->wm_class_class,
                                            sizeof(w->wm_class_class));
                }
            }
            out->n_windows++;
            p = array_advance(p);
        }
    }

    /* schema_version 不匹配 → 结构可能完全不同：按"没有状态"处理，
     * 但**不崩**（契约 §4.2 规则 2）。 */
    out->loaded = (out->schema_version == MING_RESTORE_SCHEMA_VERSION);
    return true;
}

/* ------------------------------------------------------------------ */
/* 体积上限（契约 §4.3：256 KB，按 stack_index 从低到高丢弃）             */
/* ------------------------------------------------------------------ */

/* 丢掉 stack_index 最小的那个窗口（0 = 最底 = 最先丢）。 */
static void drop_bottom_window(ming_session_state *st)
{
    if (st->n_windows == 0)
        return;
    unsigned worst = 0;
    for (unsigned i = 1; i < st->n_windows; i++) {
        if (st->windows[i].stack_index < st->windows[worst].stack_index)
            worst = i;
    }
    if (worst + 1u < st->n_windows)
        memmove(&st->windows[worst], &st->windows[worst + 1],
                (size_t)(st->n_windows - worst - 1u) * sizeof(st->windows[0]));
    st->n_windows--;
}

unsigned ming_restore_trim_to_size(ming_session_state *st, size_t max_bytes)
{
    if (st == NULL)
        return 0;
    if (max_bytes == 0)
        max_bytes = MING_RESTORE_FILE_MAX;

    /* 试探缓冲区比上限多 1 字节：serialize 返回 -1（ENOSPC）或返回的字节数
     * > max_bytes 都等价于"超限"。 */
    char *scratch = malloc(max_bytes + 1u);
    if (scratch == NULL)
        return st->n_windows;   /* 内存不足：不裁剪（调用方写失败会如实报错） */

    while (st->n_windows > 0) {
        int n = ming_restore_json_serialize(st, scratch, max_bytes + 1u);
        if (n >= 0 && (size_t)n <= max_bytes)
            break;
        drop_bottom_window(st);
    }
    free(scratch);
    return st->n_windows;
}

/* ------------------------------------------------------------------ */
/* 崩溃判定 + 恢复动作                                                  */
/* ------------------------------------------------------------------ */

bool ming_restore_age_is_stale(int64_t saved_at, int64_t now_s,
                               int64_t max_age_s)
{
    if (max_age_s <= 0)
        max_age_s = MING_RESTORE_STALE_SECS;
    /* saved_at <= 0：没有有效时间戳（0 = 未写/解析缺失）→ 不可信任 → 陈旧。 */
    if (saved_at <= 0)
        return true;
    if (saved_at > now_s)
        return true;   /* 未来时间戳：时钟回拨/NTP 跳变 → 不信任几何 */
    return (now_s - saved_at) > max_age_s;
}

ming_restore_verdict ming_restore_plan(const ming_session_state *st,
                                       const ming_restore_facts *facts,
                                       bool restore_apps)
{
    ming_restore_verdict v;
    memset(&v, 0, sizeof(v));
    v.cause = MING_RESTORE_CAUSE_NONE;
    v.why = "no-state";

    if (st == NULL || !st->loaded || facts == NULL || !facts->loaded) {
        /* 首次登录 / 文件缺失 / 文件损坏：什么都不恢复，也**不**判 crash
         * （契约 §4.2 规则 2：不重置用户数据；D11：读不到就用默认值）。 */
        return v;
    }

    /* 1) saved_reason 非法（畸形/被截断/将来新增了未知值）→ 上次没走正常路径。 */
    if (!st->reason_valid) {
        v.cause = MING_RESTORE_CAUSE_CRASH_UNKNOWN;
        v.why = "saved_reason not one of logout/shutdown/reboot/suspend/crash";
    } else if (st->reason == SAVE_REASON_CRASH) {
        /* 2) 明写的崩溃（也包含"运行期快照留到了下次登录"这种形态）。 */
        v.cause = MING_RESTORE_CAUSE_CRASH_REASON;
        v.why = "saved_reason=crash";
    } else if (!facts->clean_exit_mark &&
               ming_restore_age_is_stale(st->saved_at, facts->now_s, 0)) {
        /* 3) 正常值 + 文件陈旧 + 没有正常收尾标记 → 快照残留（会话没走到终止路径）。 */
        v.cause = MING_RESTORE_CAUSE_CRASH_STALE;
        v.why = "stale snapshot without clean-exit mark";
    } else if (!facts->clean_exit_mark) {
        /* 4) 有正常值但没有收尾标记：会话终止路径没走完（例如写完 session.json
         *    后立刻被 SIGKILL，或写 marker 之前就死了）。 */
        v.cause = MING_RESTORE_CAUSE_CRASH_NO_MARK;
        v.why = "no clean-exit mark";
    } else {
        v.cause = MING_RESTORE_CAUSE_CLEAN;
        v.why = "clean termination";
    }

    v.restore = true;      /* 契约 §4.2：crash 也要恢复，只是额外提示一次 */
    v.is_crash = (v.cause != MING_RESTORE_CAUSE_CLEAN);
    v.announce_crash = v.is_crash;
    v.restore_geometry = !ming_restore_age_is_stale(st->saved_at, facts->now_s, 0);
    v.restore_windows = restore_apps;
    v.window_candidates = restore_apps ? st->n_windows : 0u;
    return v;
}

bool ming_restore_app_id_usable(const char *app_id)
{
    if (app_id == NULL || app_id[0] == '\0')
        return false;
    size_t n = strlen(app_id);
    if (n >= MING_RESTORE_APP_ID_MAX)
        return false;
    for (const char *p = app_id; *p != '\0'; p++) {
        /* '/' 会让 app_id 变成路径（"../../etc/passwd"）→ 必须拒绝；
         * 空白/控制字符会让 .desktop 查找与日志都不可靠。 */
        if (*p == '/' || *p == '\\' || *p == ' ' || (unsigned char)*p < 0x20)
            return false;
    }
    return true;
}

int ming_restore_desktop_name(const char *app_id, char *out, size_t cap)
{
    if (!ming_restore_app_id_usable(app_id) || out == NULL || cap == 0)
        return -1;
    int n = snprintf(out, cap, "%s.desktop", app_id);
    if (n < 0 || (size_t)n >= cap)
        return -1;
    return n;
}

ming_restore_window_action ming_restore_window_action_for(
    const ming_restore_window *w, const ming_restore_verdict *v)
{
    if (v != NULL && !v->restore_windows)
        return MING_RESTORE_WINDOW_SKIP_DISABLED;
    if (w == NULL || !ming_restore_app_id_usable(w->app_id))
        return MING_RESTORE_WINDOW_SKIP_NO_APP_ID;
    return MING_RESTORE_WINDOW_RELAUNCH;
}

bool ming_restore_should_notify_partial(unsigned failures)
{
    /* 契约 §4.2：「超过 3 个失败 → 通知"部分应用未能恢复"」。
     * 严格"超过"：3 个不通知，4 个才通知。 */
    return failures > MING_RESTORE_MAX_SPAWN_FAILURES;
}

/* ------------------------------------------------------------------ */
/* 正常收尾标记（崩溃检测的实现细节）                                    */
/* ------------------------------------------------------------------ */

bool ming_restore_marker_parse(const char *content, bool *clean_out)
{
    if (content == NULL)
        return false;
    const char *p = skip_ws(content);
    bool clean = (strncmp(p, "clean", 5) == 0);
    bool running = (strncmp(p, "running", 7) == 0);
    if (!clean && !running)
        return false;    /* 畸形：既不是 running 也不是 clean */
    if (clean_out != NULL)
        *clean_out = clean;
    return true;
}

bool ming_restore_marker_is_clean(const char *path, bool *present_out)
{
    if (present_out != NULL)
        *present_out = false;
    if (path == NULL)
        return false;
    char buf[128];
    int n = ming_restore_read_file(path, buf, sizeof(buf));
    if (n <= 0)
        return false;
    if (present_out != NULL)
        *present_out = true;
    bool clean = false;
    if (!ming_restore_marker_parse(buf, &clean))
        return false;
    return clean;
}

int ming_restore_marker_write(const char *path, bool clean, const char *detail,
                              int64_t now_s)
{
    if (path == NULL) {
        errno = EINVAL;
        return -1;
    }
    char body[192];
    int n = snprintf(body, sizeof(body), "%s %s %lld\n",
                     clean ? "clean" : "running",
                     (detail != NULL && detail[0] != '\0') ? detail : "-",
                     (long long)now_s);
    if (n < 0 || (size_t)n >= sizeof(body)) {
        errno = ENOSPC;
        return -1;
    }
    /* marker 同样原子写：读到半截内容会判成"畸形" → 误判 crash（多提示一次，
     * 不致命但没必要）。 */
    return ming_restore_write_file(path, body, (size_t)n);
}

/* ------------------------------------------------------------------ */
/* 文件层（本文件唯一的真实 IO）                                         */
/* ------------------------------------------------------------------ */

static int write_full(int fd, const char *buf, size_t len)
{
    size_t off = 0;
    while (off < len) {
        ssize_t n = write(fd, buf + off, len - off);
        if (n < 0) {
            if (errno == EINTR)
                continue;
            return -1;
        }
        if (n == 0)
            return -1;
        off += (size_t)n;
    }
    return 0;
}

static void fsync_dir_of(const char *path)
{
    char dir[700];
    size_t n = strlen(path);
    if (n == 0 || n >= sizeof(dir))
        return;
    memcpy(dir, path, n + 1);
    char *slash = strrchr(dir, '/');
    if (slash == NULL)
        return;
    if (slash == dir)
        slash[1] = '\0';
    else
        *slash = '\0';
    int dfd = open(dir, O_RDONLY | O_DIRECTORY | O_CLOEXEC);
    if (dfd < 0)
        return;
    (void)fsync(dfd);
    close(dfd);
}

int ming_restore_write_file(const char *path, const char *body, size_t len)
{
    if (path == NULL || body == NULL) {
        errno = EINVAL;
        return -1;
    }
    char tmp[800];
    int tn = snprintf(tmp, sizeof(tmp), "%s.tmp", path);
    if (tn < 0 || (size_t)tn >= sizeof(tmp)) {
        errno = ENAMETOOLONG;
        return -1;
    }
    int fd = open(tmp, O_WRONLY | O_CREAT | O_TRUNC | O_CLOEXEC | O_NOFOLLOW, 0600);
    if (fd < 0)
        return -1;
    /* 显式收紧并验证权限：契约 §4 要求 session.json 是 0600 —— 里面有窗口
     * 标题（可能含用户隐私：文件名、URL）。 */
    if (fchmod(fd, 0600) != 0)
        goto fail;
    if (write_full(fd, body, len) != 0)
        goto fail;
    if (fsync(fd) != 0)
        goto fail;
    if (close(fd) != 0) {
        fd = -1;
        goto fail;
    }
    fd = -1;
    /* 关键的一步：rename 是原子替换。少了它，读方会看到半截 JSON
     * （变异测试 m3 专门钉住这一行）。 */
    if (rename(tmp, path) != 0)
        goto fail;
    fsync_dir_of(path);
    return 0;

fail:
    {
        int saved = errno;
        if (fd >= 0)
            close(fd);
        (void)unlink(tmp);
        errno = saved;
        return -1;
    }
}

int ming_restore_read_file(const char *path, char *buf, size_t cap)
{
    if (path == NULL || buf == NULL || cap < 2) {
        errno = EINVAL;
        return -1;
    }
    int fd = open(path, O_RDONLY | O_CLOEXEC | O_NOFOLLOW);
    if (fd < 0) {
        if (errno == ENOENT)
            return 0;   /* 文件不存在：不是错误（首次登录） */
        return -1;
    }
    struct stat st;
    if (fstat(fd, &st) != 0) {
        int saved = errno;
        close(fd);
        errno = saved;
        return -1;
    }
    /* 契约 §4.3 的上限 256 KB：比它大的文件一定不是我们写的（或已被破坏），
     * 按"读不到"处理比读一半再解析更安全。 */
    if (st.st_size < 0 || (uint64_t)st.st_size > (uint64_t)MING_RESTORE_FILE_MAX) {
        close(fd);
        errno = EFBIG;
        return -1;
    }
    size_t off = 0;
    for (;;) {
        if (off + 1u >= cap)
            break;   /* 缓冲区满：调用方给了太小的 cap，按截断处理 */
        ssize_t n = read(fd, buf + off, cap - 1u - off);
        if (n < 0) {
            if (errno == EINTR)
                continue;
            int saved = errno;
            close(fd);
            errno = saved;
            return -1;
        }
        if (n == 0)
            break;
        off += (size_t)n;
    }
    close(fd);
    buf[off] = '\0';
    return (int)off;
}

int ming_restore_save(const char *path, ming_session_state *st, size_t *bytes_out)
{
    if (path == NULL || st == NULL) {
        errno = EINVAL;
        return -1;
    }
    /* 先裁剪到契约上限，再序列化 —— 顺序不能反：serialize 需要一个已知够大的
     * 缓冲区，而"裁剪"本身就要序列化来量体积（见 ming_restore_trim_to_size）。 */
    (void)ming_restore_trim_to_size(st, MING_RESTORE_FILE_MAX);

    char *body = malloc(MING_RESTORE_FILE_MAX + 1u);
    if (body == NULL) {
        errno = ENOMEM;
        return -1;
    }
    int n = ming_restore_json_serialize(st, body, MING_RESTORE_FILE_MAX + 1u);
    if (n < 0) {
        free(body);
        return -1;
    }
    int rc = ming_restore_write_file(path, body, (size_t)n);
    if (rc == 0 && bytes_out != NULL)
        *bytes_out = (size_t)n;
    free(body);
    return rc;
}

int ming_restore_remove_file(const char *path)
{
    if (path == NULL) {
        errno = EINVAL;
        return -1;
    }
    if (unlink(path) == 0)
        return 0;
    if (errno == ENOENT)
        return 0;
    return -1;
}
