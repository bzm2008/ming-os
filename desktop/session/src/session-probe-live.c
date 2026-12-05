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
#include "session-restore.h"   /* B20：session.json 快照的数据结构 */

/* 单次 IPC 探测的 connect / 等回包超时（毫秒）。对端不答不能挂住会话。 */
#define MING_PROBE_IPC_TIMEOUT_MS 200

#ifdef MING_HAVE_XCB
#include <xcb/xcb.h>
#endif
#ifdef MING_HAVE_XCB_RANDR
#include <xcb/randr.h>   /* 显示器拓扑：RandR 输出名（契约 §4.1 displays[].name） */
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

/* 无 libxcb：无法判断"桌面上是否已有 WM" → 保守返回 false（不接管）。
 * 后果只是 B23 的 --replace 分支用不上，会话仍按原路径启动（不崩、不猜）。 */
bool ming_live_probe_wm_occupied(char *diag, size_t diag_len)
{
    snprintf(diag, diag_len, "xcb probe unavailable (built without libxcb)");
    return false;
}

/* 无 libxcb：session.json 只能记默认工作区 + 空窗口表（如实记日志）。 */
bool ming_live_collect_snapshot(ming_session_state *st, char *diag,
                                size_t diag_len)
{
    (void)st;
    snprintf(diag, diag_len, "snapshot unavailable (built without libxcb)");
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

/* ------------------------------------------------------------------ */
/* B23：桌面上是否**已经**有窗口管理器（不管是谁）                        */
/* ------------------------------------------------------------------ */

/* intern 一个原子；失败返回 XCB_ATOM_NONE（调用方按"属性不存在"处理）。 */
static xcb_atom_t intern_atom(xcb_connection_t *c, const char *name)
{
    xcb_intern_atom_reply_t *r = xcb_intern_atom_reply(
        c, xcb_intern_atom(c, 0, (uint16_t)strlen(name), name), NULL);
    if (r == NULL)
        return XCB_ATOM_NONE;
    xcb_atom_t a = r->atom;
    free(r);
    return a;
}

/* 连上 DISPLAY 并取 root 窗口。失败时 diag 说明原因。 */
static bool open_display(xcb_connection_t **c_out, xcb_window_t *root_out,
                         char *diag, size_t diag_len)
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
    xcb_screen_iterator_t it = xcb_setup_roots_iterator(xcb_get_setup(c));
    if (it.rem == 0) {
        snprintf(diag, diag_len, "no X screen");
        xcb_disconnect(c);
        return false;
    }
    *c_out = c;
    *root_out = it.data->root;
    return true;
}

/* 读一个 32 位属性数组（malloc；调用方 free）。 */
static uint32_t *get_prop32(xcb_connection_t *c, xcb_window_t w, xcb_atom_t prop,
                            unsigned *n_out)
{
    uint32_t *vals = NULL;
    unsigned n = 0;
    if (n_out != NULL)
        *n_out = 0;
    if (prop == XCB_ATOM_NONE)
        return NULL;
    xcb_get_property_reply_t *rep = xcb_get_property_reply(
        c, xcb_get_property(c, 0, w, prop, XCB_ATOM_ANY, 0, 4096), NULL);
    if (rep == NULL)
        return NULL;
    if (rep->format == 32 && rep->value_len > 0) {
        n = rep->value_len;
        vals = malloc((size_t)n * sizeof(uint32_t));
        if (vals != NULL)
            memcpy(vals, xcb_get_property_value(rep),
                   (size_t)n * sizeof(uint32_t));
        else
            n = 0;
    }
    free(rep);
    if (n_out != NULL)
        *n_out = n;
    return vals;
}

bool ming_live_probe_wm_occupied(char *diag, size_t diag_len)
{
    xcb_connection_t *c = NULL;
    xcb_window_t root = 0;
    if (!open_display(&c, &root, diag, diag_len))
        return false;

    bool busy = false;
    /* 判据 1：_NET_SUPPORTING_WM_CHECK 非 0（EWMH 的"有 WM"标志）。 */
    unsigned n = 0;
    uint32_t *v = get_prop32(c, root, intern_atom(c, "_NET_SUPPORTING_WM_CHECK"), &n);
    if (v != NULL && n >= 1 && v[0] != 0)
        busy = true;
    free(v);

    /* 判据 2：WM_S0 选择有 owner（ICCCM 的"有 WM"标志；两者任一成立即可 ——
     * 刚崩溃的孤儿 WM 可能已释放 _NET_SUPPORTING_WM_CHECK 但还没释放选择）。 */
    if (!busy) {
        xcb_atom_t a_s0 = intern_atom(c, "WM_S0");
        if (a_s0 != XCB_ATOM_NONE) {
            xcb_get_selection_owner_reply_t *r = xcb_get_selection_owner_reply(
                c, xcb_get_selection_owner(c, a_s0), NULL);
            if (r != NULL) {
                if (r->owner != XCB_WINDOW_NONE)
                    busy = true;
                free(r);
            }
        }
    }
    snprintf(diag, diag_len, "existing wm: %s", busy ? "yes" : "no");
    xcb_disconnect(c);
    return busy;
}

/* ------------------------------------------------------------------ */
/* B20：session.json 的 X11 快照采集                                     */
/* ------------------------------------------------------------------ */

/* 显示器拓扑（契约 §4.1：RandR 输出名 + 几何 + 是否主屏）。
 * 有 libxcb-randr 时按输出逐个采；没有（或 RandR 查询失败）时退化为
 * 单个 "x11" 条目（screen 几何、primary=true），并在 diag 里如实说明 ——
 * 绝不假装自己拿到了 eDP-1 / HDMI-1 这种真名字。 */
static void collect_displays(xcb_connection_t *c, xcb_window_t root,
                             ming_session_state *st, char *diag, size_t diag_len)
{
    st->n_displays = 0;
#ifdef MING_HAVE_XCB_RANDR
    {
        xcb_randr_query_version_reply_t *ver = xcb_randr_query_version_reply(
            c, xcb_randr_query_version(c, 1, 2), NULL);
        bool ok = (ver != NULL && ver->major_version >= 1);
        free(ver);
        if (ok) {
            xcb_randr_get_screen_resources_current_reply_t *res =
                xcb_randr_get_screen_resources_current_reply(
                    c, xcb_randr_get_screen_resources_current(c, root), NULL);
            if (res != NULL) {
                int nout = xcb_randr_get_screen_resources_current_outputs_length(res);
                xcb_randr_output_t *outputs =
                    xcb_randr_get_screen_resources_current_outputs(res);
                xcb_randr_get_output_primary_reply_t *prim =
                    xcb_randr_get_output_primary_reply(
                        c, xcb_randr_get_output_primary(c, root), NULL);
                xcb_randr_output_t primary_out =
                    (prim != NULL) ? prim->output : XCB_NONE;
                free(prim);
                for (int i = 0; i < nout &&
                                st->n_displays < MING_RESTORE_MAX_DISPLAYS; i++) {
                    xcb_randr_get_output_info_reply_t *oi =
                        xcb_randr_get_output_info_reply(
                            c, xcb_randr_get_output_info(c, outputs[i],
                                                         res->config_timestamp),
                            NULL);
                    if (oi == NULL)
                        continue;
                    if (oi->crtc != XCB_NONE) {
                        xcb_randr_get_crtc_info_reply_t *ci =
                            xcb_randr_get_crtc_info_reply(
                                c, xcb_randr_get_crtc_info(c, oi->crtc,
                                                           res->config_timestamp),
                                NULL);
                        if (ci != NULL && ci->width > 0 && ci->height > 0) {
                            ming_restore_display *d =
                                &st->displays[st->n_displays];
                            memset(d, 0, sizeof(*d));
                            size_t nlen = (size_t)oi->name_len;
                            if (nlen >= sizeof(d->name))
                                nlen = sizeof(d->name) - 1;
                            memcpy(d->name, xcb_randr_get_output_info_name(oi),
                                   nlen);
                            d->name[nlen] = '\0';
                            d->x = ci->x;
                            d->y = ci->y;
                            d->width = ci->width;
                            d->height = ci->height;
                            d->primary = (outputs[i] == primary_out);
                            st->n_displays++;
                        }
                        free(ci);
                    }
                    free(oi);
                }
                free(res);
            }
        }
    }
    if (st->n_displays > 0) {
        snprintf(diag, diag_len, "displays: randr (%u)", st->n_displays);
        return;
    }
#endif /* MING_HAVE_XCB_RANDR */
    /* 退化：单个条目。名字故意叫 "x11"（不是假装的输出名）——
     * 契约 §4.2 的"拓扑是否变化"判定因此会如实认为"拓扑未知"。 */
    {
        xcb_screen_iterator_t it = xcb_setup_roots_iterator(xcb_get_setup(c));
        if (it.rem > 0) {
            ming_restore_display *d = &st->displays[0];
            memset(d, 0, sizeof(*d));
            snprintf(d->name, sizeof(d->name), "x11");
            d->x = 0;
            d->y = 0;
            d->width = it.data->width_in_pixels;
            d->height = it.data->height_in_pixels;
            d->primary = true;
            st->n_displays = 1;
        }
    }
    snprintf(diag, diag_len, "displays: fallback (%u)", st->n_displays);
}

/* 把窗口中心落在哪个显示器上算出来（找不到就主屏，再找不到就第一个）。 */
static const char *display_for_rect(const ming_session_state *st, int x, int y,
                                    unsigned w, unsigned h)
{
    if (st->n_displays == 0)
        return "";
    int cx = x + (int)(w / 2u);
    int cy = y + (int)(h / 2u);
    for (unsigned i = 0; i < st->n_displays; i++) {
        const ming_restore_display *d = &st->displays[i];
        if (cx >= d->x && cx < d->x + (int)d->width && cy >= d->y &&
            cy < d->y + (int)d->height)
            return d->name;
    }
    for (unsigned i = 0; i < st->n_displays; i++) {
        if (st->displays[i].primary)
            return st->displays[i].name;
    }
    return st->displays[0].name;
}

bool ming_live_collect_snapshot(ming_session_state *st, char *diag,
                                size_t diag_len)
{
    if (diag != NULL && diag_len > 0)
        diag[0] = '\0';
    if (st == NULL) {
        snprintf(diag, diag_len, "no state");
        return false;
    }
    xcb_connection_t *c = NULL;
    xcb_window_t root = 0;
    if (!open_display(&c, &root, diag, diag_len))
        return false;

    xcb_atom_t a_desktops = intern_atom(c, "_NET_NUMBER_OF_DESKTOPS");
    xcb_atom_t a_current  = intern_atom(c, "_NET_CURRENT_DESKTOP");
    xcb_atom_t a_names    = intern_atom(c, "_NET_DESKTOP_NAMES");
    xcb_atom_t a_clients  = intern_atom(c, "_NET_CLIENT_LIST");
    xcb_atom_t a_wmdesk   = intern_atom(c, "_NET_WM_DESKTOP");
    xcb_atom_t a_state    = intern_atom(c, "_NET_WM_STATE");
    xcb_atom_t a_netname  = intern_atom(c, "_NET_WM_NAME");
    xcb_atom_t a_utf8     = intern_atom(c, "UTF8_STRING");
    xcb_atom_t a_class    = intern_atom(c, "WM_CLASS");
    xcb_atom_t a_appid    = intern_atom(c, "_GTK_APPLICATION_ID");
    xcb_atom_t a_maxv     = intern_atom(c, "_NET_WM_STATE_MAXIMIZED_VERT");
    xcb_atom_t a_maxh     = intern_atom(c, "_NET_WM_STATE_MAXIMIZED_HORZ");
    xcb_atom_t a_full     = intern_atom(c, "_NET_WM_STATE_FULLSCREEN");

    /* --- workspaces（契约 §4.1：count / current / names）--- */
    unsigned n = 0;
    uint32_t *v = get_prop32(c, root, a_desktops, &n);
    if (v != NULL && n >= 1 && v[0] > 0)
        st->workspaces.count = (v[0] > MING_RESTORE_MAX_WS) ? MING_RESTORE_MAX_WS : v[0];
    free(v);
    v = get_prop32(c, root, a_current, &n);
    if (v != NULL && n >= 1)
        st->workspaces.current = v[0];
    free(v);
    if (st->workspaces.count == 0)
        st->workspaces.count = 1;
    if (st->workspaces.current >= st->workspaces.count)
        st->workspaces.current = st->workspaces.count - 1u;

    /* names 是 NUL 分隔的 UTF-8 列表。 */
    st->workspaces.n_names = 0;
    if (a_names != XCB_ATOM_NONE) {
        xcb_get_property_reply_t *rep = xcb_get_property_reply(
            c, xcb_get_property(c, 0, root, a_names, a_utf8, 0, 1024), NULL);
        if (rep != NULL) {
            if (rep->format == 8 && rep->value_len > 0) {
                const char *p = xcb_get_property_value(rep);
                unsigned len = rep->value_len;
                unsigned off = 0;
                while (off < len && st->workspaces.n_names < MING_RESTORE_MAX_WS) {
                    const char *s = p + off;
                    size_t sl = strnlen(s, len - off);
                    snprintf(st->workspaces.names[st->workspaces.n_names],
                             MING_RESTORE_NAME_MAX, "%s", s);
                    st->workspaces.n_names++;
                    off += (unsigned)sl + 1u;
                    if (sl == 0)
                        break;   /* 空名字串（尾部多余 NUL）：结束 */
                }
            }
            free(rep);
        }
    }

    /* --- displays --- */
    char ddiag[96] = "";
    collect_displays(c, root, st, ddiag, sizeof(ddiag));

    /* --- windows（_NET_CLIENT_LIST 的顺序就是叠放顺序：0 = 最底）--- */
    st->n_windows = 0;
    v = get_prop32(c, root, a_clients, &n);
    if (v != NULL) {
        for (unsigned i = 0; i < n && st->n_windows < MING_RESTORE_MAX_WINDOWS; i++) {
            xcb_window_t win = (xcb_window_t)v[i];
            ming_restore_window *w = &st->windows[st->n_windows];
            memset(w, 0, sizeof(*w));

            /* 一轮把 7 个请求全部发出，再逐个取回包：每个窗口只花 1 个 RTT。
             * 写入路径有 50ms 预算（契约 §4.3），64 个窗口 × 7 次同步往返
             * 在慢 X 连接上会撑爆它。 */
            xcb_get_property_cookie_t ck_desk =
                xcb_get_property(c, 0, win, a_wmdesk, XCB_ATOM_CARDINAL, 0, 1);
            xcb_get_property_cookie_t ck_state =
                xcb_get_property(c, 0, win, a_state, XCB_ATOM_ATOM, 0, 64);
            xcb_get_property_cookie_t ck_name =
                xcb_get_property(c, 0, win, a_netname, a_utf8, 0, 256);
            xcb_get_property_cookie_t ck_class =
                xcb_get_property(c, 0, win, a_class, XCB_ATOM_STRING, 0, 64);
            xcb_get_property_cookie_t ck_appid =
                xcb_get_property(c, 0, win, a_appid, a_utf8, 0, 128);
            xcb_get_geometry_cookie_t ck_geo = xcb_get_geometry(c, win);
            xcb_translate_coordinates_cookie_t ck_tr =
                xcb_translate_coordinates(c, win, root, 0, 0);

            xcb_get_property_reply_t *rep =
                xcb_get_property_reply(c, ck_desk, NULL);
            if (rep != NULL) {
                if (rep->format == 32 && rep->value_len >= 1) {
                    uint32_t desk = *(uint32_t *)xcb_get_property_value(rep);
                    /* 0xFFFFFFFF = 在所有工作区上（粘性窗口）→ 记 0。 */
                    if (desk != 0xFFFFFFFFu)
                        w->workspace = desk;
                }
                free(rep);
            }

            rep = xcb_get_property_reply(c, ck_state, NULL);
            if (rep != NULL) {
                if (rep->format == 32 && rep->value_len > 0) {
                    uint32_t *ats = xcb_get_property_value(rep);
                    bool mv = false, mh = false;
                    for (unsigned k = 0; k < rep->value_len; k++) {
                        if (ats[k] == a_maxv) mv = true;
                        if (ats[k] == a_maxh) mh = true;
                        if (ats[k] == a_full) w->fullscreen = true;
                    }
                    w->maximized = (mv && mh);
                }
                free(rep);
            }

            rep = xcb_get_property_reply(c, ck_name, NULL);
            if (rep != NULL) {
                if (rep->format == 8 && rep->value_len > 0) {
                    size_t len = rep->value_len;
                    if (len >= sizeof(w->title))
                        len = sizeof(w->title) - 1;
                    memcpy(w->title, xcb_get_property_value(rep), len);
                    w->title[len] = '\0';
                }
                free(rep);
            }

            /* WM_CLASS = "instance\0class\0" */
            rep = xcb_get_property_reply(c, ck_class, NULL);
            if (rep != NULL) {
                if (rep->format == 8 && rep->value_len > 1) {
                    const char *p = xcb_get_property_value(rep);
                    size_t len = rep->value_len;
                    size_t i1 = strnlen(p, len);
                    snprintf(w->wm_class_instance, sizeof(w->wm_class_instance),
                             "%s", p);
                    if (i1 + 1u < len)
                        snprintf(w->wm_class_class, sizeof(w->wm_class_class),
                                 "%s", p + i1 + 1u);
                }
                free(rep);
            }

            /* app_id：GTK 应用写 _GTK_APPLICATION_ID；没有就退回 WM_CLASS 的
             * class 名（契约 §4.1：app_id 找不到时用 wm_class 回退匹配）。 */
            bool have_appid = false;
            rep = xcb_get_property_reply(c, ck_appid, NULL);
            if (rep != NULL) {
                if (rep->format == 8 && rep->value_len > 0) {
                    size_t len = rep->value_len;
                    if (len >= sizeof(w->app_id))
                        len = sizeof(w->app_id) - 1;
                    memcpy(w->app_id, xcb_get_property_value(rep), len);
                    w->app_id[len] = '\0';
                    have_appid = true;
                }
                free(rep);
            }
            if (!have_appid && w->wm_class_class[0] != '\0') {
                /* 用 memcpy 而不是 snprintf("%s")：源与目标是同一个结构体的
                 * 两个字段，snprintf 的 restrict 语义下属于未定义行为
                 * （gcc -Wrestrict 会直接报出来）。 */
                size_t cl = strnlen(w->wm_class_class,
                                    sizeof(w->wm_class_class) - 1u);
                if (cl >= sizeof(w->app_id))
                    cl = sizeof(w->app_id) - 1u;
                memcpy(w->app_id, w->wm_class_class, cl);
                w->app_id[cl] = '\0';
            }

            xcb_get_geometry_reply_t *geo = xcb_get_geometry_reply(c, ck_geo, NULL);
            if (geo != NULL) {
                w->width = geo->width;
                w->height = geo->height;
                free(geo);
            }
            xcb_translate_coordinates_reply_t *tr =
                xcb_translate_coordinates_reply(c, ck_tr, NULL);
            if (tr != NULL) {
                w->x = tr->dst_x;
                w->y = tr->dst_y;
                free(tr);
            }

            w->stack_index = i;   /* _NET_CLIENT_LIST 自底向上 */
            snprintf(w->display, sizeof(w->display), "%s",
                     display_for_rect(st, w->x, w->y, w->width, w->height));
            st->n_windows++;
        }
        free(v);
    }

    xcb_disconnect(c);
    snprintf(diag, diag_len, "snapshot: ws=%u/%u names=%u windows=%u %s",
             st->workspaces.current, st->workspaces.count,
             st->workspaces.n_names, st->n_windows, ddiag);
    return true;
}

#endif /* MING_HAVE_XCB */
