/* 职责：ming-session 就绪探测的**依赖真实系统资源**的探针。
 *       拆出独立翻译单元是为了让 xcb 依赖可被构建系统按探测结果裁剪：
 *       有 libxcb（≥1.13）时 WM 走 _NET_SUPPORTING_WM_CHECK 真值；
 *       否则 wm 探测退化为存活 settle（并在 ming_probe_ready 里留日志路径）。
 *       settings / shell / notifications 走简化 IPC 的 unix socket ping。
 * 状态：P0 修复（de-ming-2650：就绪探测恒真 → 真实判据）
 */
#define _GNU_SOURCE
#define _POSIX_C_SOURCE 200809L

#include "session-probe-live.h"

#include <errno.h>
#include <fcntl.h>
#include <poll.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/types.h>
#include <sys/un.h>
#include <time.h>
#include <unistd.h>

#include "session-ipc.h"
#include "session-probe.h"

/* 单次 IPC 探测的 connect / 等回包超时（毫秒）。对端不答不能挂住会话。 */
#define MING_PROBE_IPC_TIMEOUT_MS 200

#ifdef MING_HAVE_XCB
#include <xcb/xcb.h>
#endif

/* ------------------------------------------------------------------ */
/* ipc ping 探针                                                        */
/* ------------------------------------------------------------------ */

bool ming_live_probe_ipc_ready(const char *runtime, const char *component_name,
                               char *diag, size_t diag_len)
{
    char path[600];
    if (ming_probe_sock_path(path, sizeof(path), runtime, component_name) == NULL) {
        snprintf(diag, diag_len, "sock-path invalid");
        return false;
    }

    /* 判据 A：socket 文件必须存在（spawn 完成前先看这个，直接短路）。 */
    struct stat st;
    if (stat(path, &st) != 0) {
        snprintf(diag, diag_len, "socket missing: %s", path);
        return false;
    }

    /* 判据 B：能 connect 且一发一收 ping/ok。
     * 全程带超时：socket 文件可能存在而对端不接/不回，探测绝不能无限阻塞。 */
    int fd = socket(AF_UNIX, SOCK_STREAM | SOCK_CLOEXEC, 0);
    if (fd < 0) {
        snprintf(diag, diag_len, "socket(): %s", strerror(errno));
        return false;
    }
    struct sockaddr_un addr;
    memset(&addr, 0, sizeof(addr));
    addr.sun_family = AF_UNIX;
    if (strlen(path) >= sizeof(addr.sun_path)) {
        snprintf(diag, diag_len, "sock path too long");
        close(fd);
        return false;
    }
    memcpy(addr.sun_path, path, strlen(path) + 1);

    /* 非阻塞 connect + poll：避免对端 backlog 满时把探测挂住。 */
    int fl = fcntl(fd, F_GETFL, 0);
    if (fl >= 0)
        (void)fcntl(fd, F_SETFL, fl | O_NONBLOCK);
    int crc = connect(fd, (struct sockaddr *)&addr, sizeof(addr));
    if (crc < 0 && errno == EINPROGRESS) {
        struct pollfd pfd = { .fd = fd, .events = POLLOUT, .revents = 0 };
        int pr = poll(&pfd, 1, MING_PROBE_IPC_TIMEOUT_MS);
        if (pr <= 0) {
            snprintf(diag, diag_len, "connect(%s): timeout after %dms", path,
                     MING_PROBE_IPC_TIMEOUT_MS);
            close(fd);
            return false;
        }
        int soerr = 0;
        socklen_t slen = sizeof(soerr);
        if (getsockopt(fd, SOL_SOCKET, SO_ERROR, &soerr, &slen) != 0 || soerr != 0) {
            snprintf(diag, diag_len, "connect(%s): %s", path,
                     soerr != 0 ? strerror(soerr) : strerror(errno));
            close(fd);
            return false;
        }
    } else if (crc < 0) {
        snprintf(diag, diag_len, "connect(%s): %s", path, strerror(errno));
        close(fd);
        return false;
    }
    if (fl >= 0)
        (void)fcntl(fd, F_SETFL, fl); /* 恢复阻塞语义给下面的帧读写 */

    char req[64];
    snprintf(req, sizeof(req), "{\"type\":\"ping\"}");
    if (ming_ipc_send_frame(fd, req) < 0) {
        snprintf(diag, diag_len, "send ping failed");
        close(fd);
        return false;
    }

    /* 等回包：对端不答就判失败，不阻塞。 */
    struct pollfd rpfd = { .fd = fd, .events = POLLIN, .revents = 0 };
    int rp = poll(&rpfd, 1, MING_PROBE_IPC_TIMEOUT_MS);
    if (rp <= 0) {
        snprintf(diag, diag_len, "no ping response from %s (%s)", path,
                 rp == 0 ? "timeout" : strerror(errno));
        close(fd);
        return false;
    }
    char *resp = ming_ipc_recv_frame(fd);
    close(fd);
    if (resp == NULL) {
        snprintf(diag, diag_len, "no ping response from %s", path);
        return false;
    }
    bool ok = ming_probe_ipc_verdict(resp, 0, 0);
    if (!ok)
        snprintf(diag, diag_len, "ping response not ok: %.64s", resp);
    else
        snprintf(diag, diag_len, "ipc ping ok via %s", path);
    free(resp);
    return ok;
}

/* ------------------------------------------------------------------ */
/* wm xcb 探针                                                          */
/* ------------------------------------------------------------------ */

#ifndef MING_HAVE_XCB

/* 构建环境无 libxcb：wm 探针不可用。返回 false，diag 说明原因，
 * 由调用方（ming_probe_ready）决定退化为存活 settle。 */
bool ming_live_probe_wm_ready(char *diag, size_t diag_len)
{
    snprintf(diag, diag_len, "xcb probe unavailable (built without libxcb)");
    return false;
}

#else /* MING_HAVE_XCB */

static bool read_window_name(xcb_connection_t *c, xcb_window_t win,
                             xcb_atom_t net_wm_name, xcb_atom_t utf8_string,
                             char *out, size_t out_len)
{
    bool ok = false;
    xcb_get_property_cookie_t ck =
        xcb_get_property(c, 0, win, net_wm_name, utf8_string, 0, 128);
    xcb_get_property_reply_t *rep = xcb_get_property_reply(c, ck, NULL);
    if (rep != NULL) {
        if (rep->type == utf8_string && rep->format == 8 && rep->value_len > 0) {
            size_t n = rep->value_len;
            if (n >= out_len)
                n = out_len - 1;
            memcpy(out, xcb_get_property_value(rep), n);
            out[n] = '\0';
            ok = true;
        }
        free(rep);
    }
    if (!ok)
        out[0] = '\0';
    return ok;
}

bool ming_live_probe_wm_ready(char *diag, size_t diag_len)
{
    const char *disp = getenv("DISPLAY");
    if (disp == NULL || disp[0] == '\0') {
        snprintf(diag, diag_len, "DISPLAY unset");
        return false;
    }
    int scr = 0;
    xcb_connection_t *c = xcb_connect(disp, &scr);
    if (c == NULL || xcb_connection_has_error(c)) {
        snprintf(diag, diag_len, "xcb_connect(%s) failed", disp);
        if (c != NULL)
            xcb_disconnect(c);
        return false;
    }

    xcb_screen_iterator_t iter = xcb_setup_roots_iterator(xcb_get_setup(c));
    if (iter.rem == 0) {
        snprintf(diag, diag_len, "no X screen");
        xcb_disconnect(c);
        return false;
    }
    xcb_window_t root = iter.data->root;

    /* intern 需要的三个原子。 */
    xcb_atom_t a_check = XCB_ATOM_NONE, a_name = XCB_ATOM_NONE, a_utf8 = XCB_ATOM_NONE;
    struct { const char *name; xcb_atom_t *out; } atoms[] = {
        { "_NET_SUPPORTING_WM_CHECK", &a_check },
        { "_NET_WM_NAME",             &a_name  },
        { "UTF8_STRING",              &a_utf8  },
    };
    xcb_intern_atom_cookie_t ck[3];
    for (size_t i = 0; i < 3; i++)
        ck[i] = xcb_intern_atom(c, 0, (uint16_t)strlen(atoms[i].name), atoms[i].name);
    for (size_t i = 0; i < 3; i++) {
        xcb_intern_atom_reply_t *r = xcb_intern_atom_reply(c, ck[i], NULL);
        if (r != NULL) {
            *atoms[i].out = r->atom;
            free(r);
        }
    }
    if (a_check == XCB_ATOM_NONE || a_name == XCB_ATOM_NONE || a_utf8 == XCB_ATOM_NONE) {
        snprintf(diag, diag_len, "atom intern failed");
        xcb_disconnect(c);
        return false;
    }

    ming_wm_probe_result res;
    memset(&res, 0, sizeof(res));

    /* 1) root 的 _NET_SUPPORTING_WM_CHECK 必须非 0。 */
    xcb_get_property_cookie_t pck =
        xcb_get_property(c, 0, root, a_check, XCB_ATOM_WINDOW, 0, 1);
    xcb_get_property_reply_t *prep = xcb_get_property_reply(c, pck, NULL);
    if (prep != NULL) {
        if (prep->type == XCB_ATOM_WINDOW && prep->format == 32 &&
            prep->value_len >= 1) {
            const uint32_t *v = xcb_get_property_value(prep);
            if (v != NULL && v[0] != 0) {
                res.present = true;
                res.check_window = v[0];
            }
        }
        free(prep);
    }
    if (!res.present) {
        snprintf(diag, diag_len, "_NET_SUPPORTING_WM_CHECK: not found");
        xcb_disconnect(c);
        return false;
    }

    /* 2) 指向窗口的 _NET_WM_NAME 必须是 "ming-wm"（EWMH 防伪造校验）。 */
    char namebuf[64];
    if (read_window_name(c, res.check_window, a_name, a_utf8,
                         namebuf, sizeof(namebuf))) {
        res.name_matches = true;
        snprintf(res.wm_name, sizeof(res.wm_name), "%s", namebuf);
    }
    bool ok = ming_probe_wm_verdict(&res);
    if (ok)
        snprintf(diag, diag_len, "wm check=0x%08x name=%s", res.check_window,
                 res.wm_name);
    else if (!res.name_matches)
        snprintf(diag, diag_len, "wm check=0x%08x _NET_WM_NAME missing",
                 res.check_window);
    else
        snprintf(diag, diag_len, "wm check=0x%08x name=%s (want %s)",
                 res.check_window, res.wm_name, MING_PROBE_WM_NAME);
    xcb_disconnect(c);
    return ok;
}

#endif /* MING_HAVE_XCB */
