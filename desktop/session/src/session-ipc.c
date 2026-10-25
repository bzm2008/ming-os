/* 职责：ming-session 简化 IPC 的实现（帧格式与 JSON 编解码，见 session-ipc.h）。
 *       ⚠ 待 M6 换成真 D-Bus（sd-bus / GDBus）。
 * 状态：M2 实现
 */
#define _DEFAULT_SOURCE
#define _GNU_SOURCE

#include "session-ipc.h"

#include <errno.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
#include <stdint.h>

/* ------------------------------------------------------------------ */
/* 请求解析：手写最小 JSON 提取（避免引依赖；输入只来自本机可信对端）      */
/* ------------------------------------------------------------------ */

static const char *json_find_string(const char *json, const char *key,
                                    char *buf, size_t buf_len)
{
    /* 匹配 "<key>" : "<value>" （宽松空白处理，够本 IPC 用）。 */
    char pat[128];
    snprintf(pat, sizeof(pat), "\"%s\"", key);
    const char *p = strstr(json, pat);
    if (p == NULL)
        return NULL;
    p += strlen(pat);
    while (*p == ' ' || *p == ':' || *p == '\t')
        p++;
    if (*p != '"')
        return NULL;
    p++;
    size_t n = 0;
    while (*p != '"' && *p != '\0') {
        char c = *p++;
        if (*p == '"' && c == '\\') {
            /* 转义：拷贝下一字节原样（协议里只有简单字符串）。 */
            if (*p != '\0')
                c = *p++;
        }
        if (n + 1 < buf_len)
            buf[n++] = c;
    }
    buf[n] = '\0';
    return buf;
}

ming_ipc_method ming_ipc_parse_request(const char *json, char *component_buf,
                                       size_t buf_len)
{
    if (json == NULL)
        return MING_METHOD_NONE;
    char type[64] = { 0 };
    if (json_find_string(json, "type", type, sizeof(type)) == NULL)
        return MING_METHOD_NONE;

    if (component_buf != NULL && buf_len > 0)
        component_buf[0] = '\0';

    if (strcmp(type, "logout") == 0)
        return MING_METHOD_LOGOUT;
    if (strcmp(type, "lock") == 0)
        return MING_METHOD_LOCK;
    if (strcmp(type, "hibernate") == 0)
        return MING_METHOD_HIBERNATE;
    if (strcmp(type, "restart") == 0)
        return MING_METHOD_RESTART;
    if (strcmp(type, "restart_component") == 0) {
        if (component_buf != NULL && buf_len > 0)
            json_find_string(json, "component", component_buf, buf_len);
        return MING_METHOD_RESTART_COMPONENT;
    }
    if (strcmp(type, "get_status") == 0)
        return MING_METHOD_GET_STATUS;
    if (strcmp(type, "ping") == 0)
        return MING_METHOD_PING;
    return MING_METHOD_NONE;
}

/* ------------------------------------------------------------------ */
/* 响应组装                                                             */
/* ------------------------------------------------------------------ */

static char *xasprintf(const char *fmt, ...)
{
    va_list ap;
    va_start(ap, fmt);
    char *out = NULL;
    if (vasprintf(&out, fmt, ap) < 0)
        out = NULL;
    va_end(ap);
    return out;
}

char *ming_ipc_format_ok(const ming_session_status *status)
{
    if (status != NULL) {
        return xasprintf(
            "{\"result\":\"ok\",\"status\":{"
            "\"phase\":\"%s\",\"components_up\":%u,\"components_total\":%u,"
            "\"locked\":%s,\"restart_count_total\":%u}}",
            status->phase, status->components_up, status->components_total,
            status->locked ? "true" : "false", status->restart_count_total);
    }
    return xasprintf("{\"result\":\"ok\"}");
}

char *ming_ipc_format_error(const char *error_name, const char *message)
{
    char *e = xasprintf("{\"result\":\"error\",\"error\":\"os.ming.Error.%s\","
                        "\"message\":\"%s\"}",
                        error_name ? error_name : "Failed",
                        message ? message : "");
    return e;
}

/* ------------------------------------------------------------------ */
/* 帧收发（32 位本机字节序长度前缀 + payload，同 greetd-ipc）             */
/* ------------------------------------------------------------------ */

int ming_ipc_send_frame(int fd, const char *payload)
{
    if (fd < 0 || payload == NULL)
        return -1;
    size_t len = strlen(payload);
    /* 契约（greetd-ipc 同款）：32 位本机字节序长度前缀。为保证与
     * mock-greetd.py（struct.unpack('<I')）跨端一致，序列化统一小端。 */
    uint32_t le = (uint32_t)len;
    unsigned char hdr[4] = {
        (unsigned char)(le & 0xff),
        (unsigned char)((le >> 8) & 0xff),
        (unsigned char)((le >> 16) & 0xff),
        (unsigned char)((le >> 24) & 0xff),
    };
    size_t off = 0;
    while (off < sizeof(hdr)) {
        ssize_t n = write(fd, hdr + off, sizeof(hdr) - off);
        if (n < 0) {
            if (errno == EINTR)
                continue;
            return -1;
        }
        off += (size_t)n;
    }
    off = 0;
    while (off < len) {
        ssize_t n = write(fd, payload + off, len - off);
        if (n < 0) {
            if (errno == EINTR)
                continue;
            return -1;
        }
        off += (size_t)n;
    }
    return 0;
}

char *ming_ipc_recv_frame(int fd)
{
    unsigned char hdr[4];
    size_t off = 0;
    while (off < sizeof(hdr)) {
        ssize_t n = read(fd, hdr + off, sizeof(hdr) - off);
        if (n < 0) {
            if (errno == EINTR)
                continue;
            return NULL;
        }
        if (n == 0)
            return NULL;
        off += (size_t)n;
    }
    uint32_t len = (uint32_t)hdr[0] | ((uint32_t)hdr[1] << 8) |
                   ((uint32_t)hdr[2] << 16) | ((uint32_t)hdr[3] << 24);
    if (len == 0 || len > 4 * 1024 * 1024)
        return NULL;

    char *buf = malloc(len + 1);
    if (buf == NULL)
        return NULL;
    off = 0;
    while (off < len) {
        ssize_t n = read(fd, buf + off, len - off);
        if (n < 0) {
            if (errno == EINTR)
                continue;
            free(buf);
            return NULL;
        }
        if (n == 0) {
            free(buf);
            return NULL;
        }
        off += (size_t)n;
    }
    buf[len] = '\0';
    return buf;
}
