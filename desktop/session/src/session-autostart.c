/* 职责：XDG Autostart 纯逻辑层的实现（见 session-autostart.h）。
 *       本文件**不碰文件系统、不 fork、不读环境** —— 所有输入都是参数，
 *       因此可以在 cmocka 里逐条验证（tests/test-autostart.c）。
 * 契约：https://specifications.freedesktop.org/autostart-spec/
 * 状态：26.5.0 新增（startup_apps 阶段从空壳改为真实现）
 */
#define _POSIX_C_SOURCE 200809L

#include "session-autostart.h"

#include <stdio.h>
#include <string.h>

/* ------------------------------------------------------------------ */
/* 小工具                                                              */
/* ------------------------------------------------------------------ */

static bool is_space(char c)
{
    return c == ' ' || c == '\t';
}

/* 把 [src, src+len) 的值按 Desktop Entry 的字符串转义解码后写入 dst。
 * 支持 \\ \s \n \t \r；未知转义原样保留反斜杠（宽容，不失败）。 */
static void copy_unescaped(char *dst, size_t cap, const char *src, size_t len)
{
    size_t n = 0;
    for (size_t i = 0; i < len; i++) {
        char c = src[i];
        if (c == '\\' && i + 1 < len) {
            char nx = src[i + 1];
            switch (nx) {
            case 's': c = ' '; break;
            case 'n': c = '\n'; break;
            case 't': c = '\t'; break;
            case 'r': c = '\r'; break;
            case '\\': c = '\\'; break;
            default: c = nx; break;
            }
            i++;
        }
        if (n + 1 < cap)
            dst[n++] = c;
    }
    dst[n] = '\0';
}

/* 在 [begin, end) 里去掉首尾空白，返回子区间。 */
static void trim_span(const char *begin, const char *end,
                      const char **out_begin, size_t *out_len)
{
    while (begin < end && is_space(*begin))
        begin++;
    while (end > begin && (is_space(end[-1]) || end[-1] == '\r'))
        end--;
    *out_begin = begin;
    *out_len = (size_t)(end - begin);
}

void ming_autostart_entry_init(ming_autostart_entry *e)
{
    if (e == NULL)
        return;
    memset(e, 0, sizeof(*e));
    e->enabled = true;   /* X-GNOME-Autostart-enabled 缺省为 true */
}

bool ming_autostart_parse(const char *text, ming_autostart_entry *out)
{
    if (text == NULL || out == NULL)
        return false;

    ming_autostart_entry_init(out);
    bool in_group = false;
    bool seen_group = false;

    const char *p = text;
    while (*p != '\0') {
        const char *eol = strchr(p, '\n');
        const char *end = (eol != NULL) ? eol : p + strlen(p);

        const char *b = p;
        size_t len = 0;
        trim_span(p, end, &b, &len);
        p = (eol != NULL) ? eol + 1 : end;

        if (len == 0 || b[0] == '#')
            continue;

        if (b[0] == '[') {
            /* 组头：只关心 [Desktop Entry]。 */
            in_group = (len == strlen("[Desktop Entry]")
                        && strncmp(b, "[Desktop Entry]", len) == 0);
            if (in_group)
                seen_group = true;
            continue;
        }
        if (!in_group)
            continue;

        const char *eq = memchr(b, '=', len);
        if (eq == NULL)
            continue;
        const char *kb = NULL, *vb = NULL;
        size_t klen = 0, vlen = 0;
        trim_span(b, eq, &kb, &klen);
        trim_span(eq + 1, b + len, &vb, &vlen);
        if (klen == 0)
            continue;

#define KEY_IS(s) (klen == strlen(s) && strncmp(kb, (s), klen) == 0)
        if (KEY_IS("Type")) {
            copy_unescaped(out->type, sizeof(out->type), vb, vlen);
        } else if (KEY_IS("Exec")) {
            copy_unescaped(out->exec, sizeof(out->exec), vb, vlen);
            out->has_exec = true;
        } else if (KEY_IS("TryExec")) {
            copy_unescaped(out->try_exec, sizeof(out->try_exec), vb, vlen);
        } else if (KEY_IS("Hidden")) {
            out->hidden = (vlen == 4 && strncmp(vb, "true", 4) == 0);
        } else if (KEY_IS("OnlyShowIn")) {
            copy_unescaped(out->only_show_in, sizeof(out->only_show_in), vb, vlen);
        } else if (KEY_IS("NotShowIn")) {
            copy_unescaped(out->not_show_in, sizeof(out->not_show_in), vb, vlen);
        } else if (KEY_IS("X-GNOME-Autostart-enabled")) {
            /* 兼容 GNOME 习惯：只有显式 false 才关闭。 */
            out->enabled = !(vlen == 5 && strncmp(vb, "false", 5) == 0);
        } else if (KEY_IS("X-GNOME-Autostart-Delay")) {
            int v = 0;
            bool digits = vlen > 0;
            for (size_t i = 0; i < vlen; i++) {
                if (vb[i] < '0' || vb[i] > '9') {
                    digits = false;
                    break;
                }
                if (v < 100000)
                    v = v * 10 + (vb[i] - '0');
            }
            out->delay_s = digits ? v : 0;
        }
#undef KEY_IS
    }

    return seen_group;
}

bool ming_autostart_list_contains(const char *list, const char *name)
{
    if (list == NULL || name == NULL || list[0] == '\0' || name[0] == '\0')
        return false;
    size_t nlen = strlen(name);
    const char *p = list;
    while (*p != '\0') {
        const char *semi = strchr(p, ';');
        const char *end = (semi != NULL) ? semi : p + strlen(p);
        const char *b = p;
        size_t len = 0;
        trim_span(p, end, &b, &len);
        if (len == nlen && strncmp(b, name, nlen) == 0)
            return true;
        if (semi == NULL)
            break;
        p = semi + 1;
    }
    return false;
}

ming_autostart_action ming_autostart_decide(const ming_autostart_entry *e,
                                            const ming_autostart_ctx *ctx,
                                            const char **reason_out)
{
    if (reason_out != NULL)
        *reason_out = NULL;
    if (e == NULL) {
        if (reason_out != NULL)
            *reason_out = "invalid-entry";
        return MING_AUTOSTART_ACTION_SKIP;
    }

    /* 1. Type：只处理 Application（缺省按 Application 处理）。 */
    if (e->type[0] != '\0' && strcmp(e->type, "Application") != 0) {
        if (reason_out != NULL)
            *reason_out = "Type";
        return MING_AUTOSTART_ACTION_SKIP;
    }
    /* 2. Hidden=true：条目被明确禁用（用户删掉的 autostart 常留 Hidden 残留）。 */
    if (e->hidden) {
        if (reason_out != NULL)
            *reason_out = "Hidden=true";
        return MING_AUTOSTART_ACTION_SKIP;
    }
    /* 3. X-GNOME-Autostart-enabled=false：GNOME 习惯的关闭开关。 */
    if (!e->enabled) {
        if (reason_out != NULL)
            *reason_out = "X-GNOME-Autostart-enabled=false";
        return MING_AUTOSTART_ACTION_SKIP;
    }

    const char *desktop = (ctx != NULL && ctx->desktop != NULL
                           && ctx->desktop[0] != '\0')
                          ? ctx->desktop
                          : MING_AUTOSTART_DESKTOP;

    /* 4. OnlyShowIn：不列本会话 → 跳过。 */
    if (e->only_show_in[0] != '\0'
        && !ming_autostart_list_contains(e->only_show_in, desktop)) {
        if (reason_out != NULL)
            *reason_out = "OnlyShowIn";
        return MING_AUTOSTART_ACTION_SKIP;
    }
    /* 5. NotShowIn：列了本会话 → 跳过。 */
    if (ming_autostart_list_contains(e->not_show_in, desktop)) {
        if (reason_out != NULL)
            *reason_out = "NotShowIn";
        return MING_AUTOSTART_ACTION_SKIP;
    }
    /* 6. Exec 是必填键。 */
    if (!e->has_exec || e->exec[0] == '\0') {
        if (reason_out != NULL)
            *reason_out = "no-Exec";
        return MING_AUTOSTART_ACTION_SKIP;
    }
    /* 7. TryExec：给了就必须存在且可执行。钩子为 NULL 时按"存在"处理
     *    （纯逻辑层不做 access(2)；真实判定在 session-autostart-run.c）。 */
    if (e->try_exec[0] != '\0' && ctx != NULL && ctx->tryexec != NULL
        && !ctx->tryexec(e->try_exec, ctx->user)) {
        if (reason_out != NULL)
            *reason_out = "TryExec";
        return MING_AUTOSTART_ACTION_SKIP;
    }

    return MING_AUTOSTART_ACTION_SPAWN;
}

int ming_autostart_build_argv(const char *exec_raw, char *buf, size_t buf_len,
                              char *argv[], size_t argv_cap,
                              char *diag, size_t diag_len)
{
    if (diag != NULL && diag_len > 0)
        diag[0] = '\0';
    if (exec_raw == NULL || buf == NULL || argv == NULL || buf_len == 0
        || argv_cap == 0)
        return -1;

    size_t pos = 0;
    size_t argc = 0;
    size_t tok_start = 0;
    bool tok_started = false;
    bool in_quote = false;
    char dropped[24];
    size_t ndrop = 0;

    for (size_t i = 0; exec_raw[i] != '\0'; i++) {
        char c = exec_raw[i];

        if (c == '%') {
            char nx = exec_raw[i + 1];
            if (nx == '\0')
                break;               /* 尾部孤立 %：丢弃 */
            i++;
            if (nx == '%') {
                c = '%';             /* %% → 字面 % */
            } else {
                /* %f %F %u %U 与其它未知 %x 一律丢弃（没有待传的文件/URL）。 */
                if (strchr("fFuU", nx) == NULL && ndrop + 1 < sizeof(dropped))
                    dropped[ndrop++] = nx;
                continue;
            }
        }

        if (c == '"') {
            in_quote = !in_quote;
            tok_started = true;      /* "" 也算一个（空）参数 */
            continue;
        }
        if (c == '\\' && exec_raw[i + 1] != '\0') {
            c = exec_raw[++i];       /* 反斜杠转义：下一个字符原样 */
        } else if (is_space(c) && !in_quote) {
            if (tok_started) {
                if (pos + 1 > buf_len || argc + 2 > argv_cap)
                    return -1;
                buf[pos++] = '\0';
                argv[argc++] = &buf[tok_start];
                tok_start = pos;
                tok_started = false;
            }
            continue;
        }

        if (pos + 1 > buf_len)
            return -1;
        buf[pos++] = c;
        tok_started = true;
    }

    if (tok_started) {
        if (pos + 1 > buf_len || argc + 2 > argv_cap)
            return -1;
        buf[pos++] = '\0';
        argv[argc++] = &buf[tok_start];
    }
    if (argc == 0)
        return -1;
    argv[argc] = NULL;

    if (ndrop > 0 && diag != NULL && diag_len > 0) {
        dropped[ndrop] = '\0';
        snprintf(diag, diag_len, "field-codes-dropped=%s", dropped);
    }
    return (int)argc;
}
