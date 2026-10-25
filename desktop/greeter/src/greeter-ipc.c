/* 职责：greetd-ipc 客户端实现（帧格式与 JSON 收发，见 greeter-ipc.h）。
 * 状态：M2 实现
 */
#include "greeter-ipc.h"

#include <errno.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/un.h>
#include <unistd.h>

/* ------------------------------------------------------------------ */
/* 最小 JSON 工具（输入只来自本机 greetd，无需完整解析器）                */
/* ------------------------------------------------------------------ */

/* 从 JSON 中取 "<key>": "<value>"，写入 buf。找到返回 true。 */
static bool json_get_string(const char *json, const char *key, char *buf, size_t cap)
{
    char pat[64];
    snprintf(pat, sizeof(pat), "\"%s\"", key);
    const char *p = strstr(json, pat);
    if (p == NULL)
        return false;
    p += strlen(pat);
    while (*p == ' ' || *p == ':' || *p == '\t' || *p == '\n')
        p++;
    if (*p != '"')
        return false;
    p++;
    size_t n = 0;
    while (*p != '\0' && *p != '"') {
        char c = *p;
        if (c == '\\' && p[1] != '\0') {
            p++;
            c = *p;
            switch (c) {
            case 'n': c = '\n'; break;
            case 't': c = '\t'; break;
            default: break; /* \" \\ 等原样 */
            }
        }
        if (n + 1 < cap)
            buf[n++] = c;
        p++;
    }
    buf[n] = '\0';
    return true;
}

/* ------------------------------------------------------------------ */
/* 帧收发（32 位本机字节序长度前缀，与 greetd-ipc 一致）                  */
/* ------------------------------------------------------------------ */

static int write_all(int fd, const void *buf, size_t len)
{
    const char *p = buf;
    size_t off = 0;
    while (off < len) {
        ssize_t n = write(fd, p + off, len - off);
        if (n < 0) {
            if (errno == EINTR)
                continue;
            return -1;
        }
        off += (size_t)n;
    }
    return 0;
}

static int send_frame(int fd, const char *payload)
{
    uint32_t len = (uint32_t)strlen(payload);
    unsigned char hdr[4] = {
        (unsigned char)(len & 0xff),
        (unsigned char)((len >> 8) & 0xff),
        (unsigned char)((len >> 16) & 0xff),
        (unsigned char)((len >> 24) & 0xff),
    };
    if (write_all(fd, hdr, sizeof(hdr)) < 0)
        return -1;
    return write_all(fd, payload, len);
}

static char *recv_frame(int fd)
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
    char *buf = malloc((size_t)len + 1);
    if (buf == NULL)
        return NULL;
    off = 0;
    while (off < (size_t)len) {
        ssize_t n = read(fd, buf + off, (size_t)len - off);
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

/* ------------------------------------------------------------------ */
/* 响应解析                                                             */
/* ------------------------------------------------------------------ */

static void parse_response(const char *json, greetd_response *resp)
{
    memset(resp, 0, sizeof(*resp));
    if (json == NULL) {
        resp->type = GREETD_RESP_NONE;
        return;
    }
    if (strstr(json, "\"success\"") != NULL) {
        resp->type = GREETD_RESP_SUCCESS;
        return;
    }
    char tbuf[64] = { 0 };
    if (json_get_string(json, "type", tbuf, sizeof(tbuf)) &&
        strcmp(tbuf, "auth_message") == 0) {
        resp->type = GREETD_RESP_AUTH_MESSAGE;
        char abuf[32] = { 0 };
        if (json_get_string(json, "auth_message_type", abuf, sizeof(abuf))) {
            if (strcmp(abuf, "visible") == 0)
                resp->auth_type = GREETD_AUTH_VISIBLE;
            else if (strcmp(abuf, "secret") == 0)
                resp->auth_type = GREETD_AUTH_SECRET;
            else if (strcmp(abuf, "info") == 0)
                resp->auth_type = GREETD_AUTH_INFO;
            else if (strcmp(abuf, "error") == 0)
                resp->auth_type = GREETD_AUTH_ERROR;
        }
        json_get_string(json, "auth_message", resp->auth_message,
                        sizeof(resp->auth_message));
        return;
    }
    /* error */
    resp->type = GREETD_RESP_ERROR;
    char ebuf[32] = { 0 };
    if (json_get_string(json, "error_type", ebuf, sizeof(ebuf)) &&
        strcmp(ebuf, "auth_error") == 0)
        resp->error_type = GREETD_ERR_AUTH;
    else if (strcmp(ebuf, "error") == 0)
        resp->error_type = GREETD_ERR_GENERAL;
    else
        resp->error_type = GREETD_ERR_UNKNOWN;
    json_get_string(json, "description", resp->description,
                    sizeof(resp->description));
}

/* ------------------------------------------------------------------ */
/* 请求                                                                 */
/* ------------------------------------------------------------------ */

int greetd_connect(void)
{
    const char *sock = getenv("GREETD_SOCK");
    if (sock == NULL || sock[0] == '\0')
        return -1;
    int fd = socket(AF_UNIX, SOCK_STREAM, 0);
    if (fd < 0)
        return -1;
    struct sockaddr_un addr;
    memset(&addr, 0, sizeof(addr));
    addr.sun_family = AF_UNIX;
    if (strlen(sock) >= sizeof(addr.sun_path)) {
        close(fd);
        return -1;
    }
    strncpy(addr.sun_path, sock, sizeof(addr.sun_path) - 1);
    if (connect(fd, (struct sockaddr *)&addr, sizeof(addr)) < 0) {
        close(fd);
        return -1;
    }
    return fd;
}

static int request(int fd, const char *payload, greetd_response *resp)
{
    if (fd < 0 || payload == NULL || resp == NULL)
        return -1;
    if (send_frame(fd, payload) < 0)
        return -1;
    char *json = recv_frame(fd);
    if (json == NULL) {
        resp->type = GREETD_RESP_NONE;
        return -1;
    }
    parse_response(json, resp);
    free(json);
    return 0;
}

int greetd_create_session(int fd, const char *username, greetd_response *resp)
{
    char payload[128];
    snprintf(payload, sizeof(payload),
             "{\"type\": \"create_session\", \"username\": \"%s\"}",
             username ? username : "");
    return request(fd, payload, resp);
}

int greetd_post_auth_response(int fd, const char *response, greetd_response *resp)
{
    char payload[512];
    if (response != NULL && response[0] != '\0')
        snprintf(payload, sizeof(payload),
                 "{\"type\": \"post_auth_message_response\", \"response\": \"%s\"}",
                 response);
    else
        snprintf(payload, sizeof(payload),
                 "{\"type\": \"post_auth_message_response\"}");
    return request(fd, payload, resp);
}

int greetd_start_session(int fd, char *const cmd[], char *const env[],
                         greetd_response *resp)
{
    /* cmd/env 数组 → JSON 数组（元素仅含安全字符，来自 .desktop 与环境）。 */
    char payload[2048];
    size_t off = (size_t)snprintf(payload, sizeof(payload),
                                  "{\"type\": \"start_session\", \"cmd\": [");
    for (int i = 0; cmd != NULL && cmd[i] != NULL && off < sizeof(payload); i++)
        off += (size_t)snprintf(payload + off, sizeof(payload) - off,
                                "%s\"%s\"", i ? ", " : "", cmd[i]);
    off += (size_t)snprintf(payload + off, sizeof(payload) - off, "], \"env\": [");
    for (int i = 0; env != NULL && env[i] != NULL && off < sizeof(payload); i++)
        off += (size_t)snprintf(payload + off, sizeof(payload) - off,
                                "%s\"%s\"", i ? ", " : "", env[i]);
    snprintf(payload + off, sizeof(payload) - off, "]}");
    return request(fd, payload, resp);
}

int greetd_cancel_session(int fd, greetd_response *resp)
{
    return request(fd, "{\"type\": \"cancel_session\"}", resp);
}

bool greetd_resp_is_auth_error(const greetd_response *resp)
{
    return resp != NULL && resp->type == GREETD_RESP_ERROR &&
           resp->error_type == GREETD_ERR_AUTH;
}
