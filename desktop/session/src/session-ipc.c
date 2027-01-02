/* 职责：ming-session 简化 IPC 的实现（帧格式与 JSON 编解码，见 session-ipc.h）。
 *       ⚠ 待 M6 换成真 D-Bus（sd-bus / GDBus）。
 * 状态：M2 实现
 */
#define _DEFAULT_SOURCE
#define _GNU_SOURCE

#include "session-ipc.h"

#include <errno.h>
#include <poll.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
#include <stdint.h>
#include <sys/socket.h>   /* send(2) + MSG_NOSIGNAL：写 socket 时不发 SIGPIPE */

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
    if (strcmp(type, "suspend") == 0)
        return MING_METHOD_SUSPEND;
    if (strcmp(type, "shutdown") == 0)
        return MING_METHOD_SHUTDOWN;
    /* 契约 §2.3 的方法名是 "reboot"；"restart" 是历史 IPC 名，作为同一
     * 方法的别名保留（两个字符串都解析到 MING_METHOD_REBOOT）。 */
    if (strcmp(type, "reboot") == 0 || strcmp(type, "restart") == 0)
        return MING_METHOD_REBOOT;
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
            "\"confirmed_power_v1\":true,\"phase\":\"%s\",\"components_up\":%u,\"components_total\":%u,"
            "\"locked\":%s,\"restart_count_total\":%u}}",
            status->phase, status->components_up, status->components_total,
            status->locked ? "true" : "false", status->restart_count_total);
    }
    return xasprintf("{\"result\":\"ok\"}");
}

/* 把字符串写进 JSON 字面量：转义 " 与 \ 以及控制字符。
 * P1-1 之后错误响应也在**安全路径**上（NotAuthorized 就是一条错误响应），
 * 所以 message 里出现引号时不能再把 JSON 打坏 —— 以前是裸 "%s"。 */
static char *json_escape_dup(const char *s)
{
    if (s == NULL)
        return strdup("");
    size_t n = 0;
    for (const char *p = s; *p != '\0'; p++) {
        if (*p == '"' || *p == '\\')
            n += 2;
        else if ((unsigned char)*p < 0x20)
            n += 6; /* \u00XX */
        else
            n += 1;
    }
    char *out = malloc(n + 1);
    if (out == NULL)
        return NULL;
    char *q = out;
    for (const char *p = s; *p != '\0'; p++) {
        if (*p == '"' || *p == '\\') {
            *q++ = '\\';
            *q++ = *p;
        } else if ((unsigned char)*p < 0x20) {
            static const char hex[] = "0123456789abcdef";
            *q++ = '\\';
            *q++ = 'u';
            *q++ = '0';
            *q++ = '0';
            *q++ = hex[((unsigned char)*p >> 4) & 0xf];
            *q++ = hex[(unsigned char)*p & 0xf];
        } else {
            *q++ = *p;
        }
    }
    *q = '\0';
    return out;
}

char *ming_ipc_format_error(const char *error_name, const char *message)
{
    char *msg = json_escape_dup(message ? message : "");
    if (msg == NULL)
        return NULL;
    char *e = xasprintf("{\"result\":\"error\",\"error\":\"os.ming.Error.%s\","
                        "\"message\":\"%s\"}",
                        error_name ? error_name : "Failed", msg);
    free(msg);
    return e;
}

/* ------------------------------------------------------------------ */
/* 帧收发（32 位本机字节序长度前缀 + payload，同 greetd-ipc）             */
/* ------------------------------------------------------------------ */

/* SIGPIPE 防线第 2 层：写失败时**保住 errno**。
 * 原来的循环里 EINTR 分支之后直接 return -1，但中途任何一次成功的 write
 * 都会把 errno 留在旧值上；调用方要按 errno 区分 EPIPE/ECONNRESET 就不能
 * 靠猜。这里统一在返回前把"真正出错那一次"的 errno 存下来。 */
static int write_all_no_sigpipe(int fd, const void *buf, size_t len, int *err_out)
{
    const char *p = (const char *)buf;
    size_t off = 0;
    while (off < len) {
        /* MSG_NOSIGNAL：即便进程级 SIGPIPE 忽略被谁改回去，单次 send 也不会
         * 触发 SIGPIPE。write() 没有这个标志，所以这里用 send(2)。
         * ENOTSOCK 兜底：本函数历史上用 write()，调用方给的不一定是 socket
         * （管道/其它 fd）。此时退回 write()；SIGPIPE 已在进程级忽略，安全。 */
        ssize_t n = send(fd, p + off, len - off, MSG_NOSIGNAL);
        if (n < 0 && errno == ENOTSOCK)
            n = write(fd, p + off, len - off);
        if (n < 0) {
            if (errno == EINTR)
                continue;
            if (err_out != NULL)
                *err_out = errno;
            return -1;
        }
        if (n == 0) {
            /* 写了 0 字节：对端已关（或 fd 不可写）。原实现会在这里无限
             * 循环，把整个会话挂在 IPC 路径上 —— 比崩溃更糟。当作对端已走。 */
            if (err_out != NULL)
                *err_out = EPIPE;
            return -1;
        }
        off += (size_t)n;
    }
    return 0;
}

int ming_ipc_send_frame(int fd, const char *payload)
{
    if (fd < 0 || payload == NULL) {
        errno = EINVAL;
        return -1;
    }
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
    int err = 0;
    /* 头或负载任一失败：把失败那一次的 errno 原样交给调用方，好让它区分
     * EPIPE / ECONNRESET（对端已走，只关这一个连接）与其它真错误。 */
    if (write_all_no_sigpipe(fd, hdr, sizeof(hdr), &err) < 0 ||
        write_all_no_sigpipe(fd, payload, len, &err) < 0) {
        errno = err;
        return -1;
    }
    return 0;
}

/* 读满 len 字节，每轮先 poll() 等可读，超时即放弃。
 * 以前这里是裸 read()：一个连上却不发帧的同 uid 客户端就能让
 * ming_ipc_recv_frame 永久阻塞 → 主循环里的 supervise_once() 再也不执行
 * → 所有组件崩溃都不再重启（整个会话停摆）。现在**任何路径都不会无限阻塞**：
 *   poll 超时        → MING_IPC_RECV_TIMEOUT
 *   poll/read 出错   → MING_IPC_RECV_ERROR
 *   对端关闭（n==0） → MING_IPC_RECV_PEER_CLOSED
 * 返回 0 = 读满；-1 = 失败（*st_out 写原因）。 */
static int read_all_timeout(int fd, void *buf, size_t len, int timeout_ms,
                            ming_ipc_recv_status *st_out)
{
    char *p = (char *)buf;
    size_t off = 0;
    while (off < len) {
        struct pollfd pfd = { .fd = fd, .events = POLLIN, .revents = 0 };
        int pr = poll(&pfd, 1, timeout_ms);
        if (pr == 0) {
            *st_out = MING_IPC_RECV_TIMEOUT;
            return -1;
        }
        if (pr < 0) {
            if (errno == EINTR)
                continue; /* 信号打断：重新等，不消耗超时预算之外的东西 */
            *st_out = MING_IPC_RECV_ERROR;
            return -1;
        }
        /* POLLIN 也可能伴随 POLLHUP：先 read，由 n==0 走"对端已关"。 */
        ssize_t n = read(fd, p + off, len - off);
        if (n < 0) {
            if (errno == EINTR)
                continue;
            if (errno == EAGAIN || errno == EWOULDBLOCK)
                continue; /* 竞态：poll 说可读但 read 空了，重等 */
            *st_out = MING_IPC_RECV_ERROR;
            return -1;
        }
        if (n == 0) {
            *st_out = MING_IPC_RECV_PEER_CLOSED;
            return -1;
        }
        off += (size_t)n;
    }
    return 0;
}

char *ming_ipc_recv_frame_ex(int fd, int timeout_ms,
                             ming_ipc_recv_status *status_out)
{
    ming_ipc_recv_status st = MING_IPC_RECV_ERROR;
    char *out = NULL;
    if (status_out != NULL)
        *status_out = MING_IPC_RECV_ERROR;
    if (fd < 0) {
        errno = EINVAL;
        return NULL;
    }
    if (timeout_ms <= 0)
        timeout_ms = MING_SESSION_IPC_READ_TIMEOUT_MS;

    unsigned char hdr[4];
    if (read_all_timeout(fd, hdr, sizeof(hdr), timeout_ms, &st) < 0)
        goto fail;

    uint32_t len = (uint32_t)hdr[0] | ((uint32_t)hdr[1] << 8) |
                   ((uint32_t)hdr[2] << 16) | ((uint32_t)hdr[3] << 24);
    if (len == 0 || len > 4 * 1024 * 1024) {
        st = MING_IPC_RECV_BAD_FRAME;
        goto fail;
    }

    out = malloc(len + 1);
    if (out == NULL) {
        st = MING_IPC_RECV_NOMEM;
        goto fail;
    }
    if (read_all_timeout(fd, out, len, timeout_ms, &st) < 0) {
        free(out);
        out = NULL;
        goto fail;
    }
    out[len] = '\0';
    if (status_out != NULL)
        *status_out = MING_IPC_RECV_OK;
    return out;

fail:
    if (status_out != NULL)
        *status_out = st;
    return NULL;
}

char *ming_ipc_recv_frame(int fd)
{
    return ming_ipc_recv_frame_ex(fd, MING_SESSION_IPC_READ_TIMEOUT_MS, NULL);
}
