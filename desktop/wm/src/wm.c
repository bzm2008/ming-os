/* 职责：窗口管理核心 —— 接管 SubstructureRedirect、manage/unmanage、reparent 加框、
 *       EWMH 根属性维护、焦点、_NET_WM_PING 心跳、全屏进入/退出序列。
 * 契约：docs/design/ming-desktop-ewmh-matrix.md
 *       §0.2（原子写入/截断/时间戳/XID 生命周期/属性回退/单屏退化）
 *       §2（10 条根属性）、§3（状态机）、§5.3（frame extents 时序）
 *       §6.1（WM_PROTOCOLS）、§7（PING 七参数 + 八条硬规则）、§8.2/§8.4（全屏序列）
 * 状态：M1 垂直切片
 * 负责人：ming-wm
 */
#ifndef _POSIX_C_SOURCE
#define _POSIX_C_SOURCE 200809L
#endif

#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>

#include <xcb/xcb.h>
#include <xcb/randr.h>

#include "ming-wm.h"

/* 契约 §7.5 规则 6：系统级豁免名单（按 WM_CLASS / 二进制名匹配）。 */
static const char *const k_ping_exempt[] = {
    "ming-shell", "ming-wm", "ming-settings", "ming-lock", "fcitx5", "ibus-daemon",
};

/* 正在销毁的 frame 集合：销毁期间忽略其 DestroyNotify（避免二次 unmanage）。 */
static xcb_window_t g_destroying_frame = XCB_WINDOW_NONE;
/* 方案 B 兜底：我们自己触发的 unmap/reparent 不能被当成客户端事件。
 * 经典 WM（dwm/i3/openbox）都用这个计数器。
 *
 * DE-MING-2650 P2-5 教训：这个**全局**计数器不能用来判断"这个 unmap 是不是
 * 客户端自己发的"。reparent 会为每个被加框窗口 +1，而 X 的 UnmapNotify 是
 * 按窗口投递的，两者并不一一对应 —— 实测第一个客户端窗口的 unmap 就吃掉了
 * 别人留下的计数，被误判成 self_inflicted，抖动因此永远抓不到。
 * 因此抖动判定改用**每客户端**的 ignore_unmap_self 标志（见 ming_client_t），
 * 全局计数器只保留原有语义（抑制日志/合成器噪音），不再参与判定。 */
static unsigned g_ignore_unmap = 0u;
static unsigned g_ignore_reparent = 0u;

typedef struct ming_client {
    xcb_window_t win;        /* 客户端窗口 */
    xcb_window_t frame;      /* WM 自绘外框（reparent 后的父窗口） */
    ming_rect_t client_geom; /* 客户端几何（屏幕坐标，不含边框） */
    ming_rect_t saved_geom;  /* 全屏快照（契约 §8.2 步骤 1） */
    uint32_t saved_extents[4];
    uint32_t desktop;
    bool fullscreen;
    bool maximized_v, maximized_h;
    bool above, below, hidden;
    bool modal, sticky, shaded, skip_taskbar, skip_pager, demands_attention, focused;
    bool close_hover;
    /* 契约 §5.3 / PM 要求：reparent 之后到客户端第一次稳定 configure 之前，
     * 不要主动改客户端几何，否则 GTK 会与 WM 互相改尺寸形成震荡。 */
    bool geometry_settled;
    uint64_t reparented_at_ms;
    bool mapped;
    bool ping_supported;      /* WM_PROTOCOLS 含 _NET_WM_PING */
    bool ping_ever_replied;   /* 契约 §7.5 规则 3 */
    uint32_t ping_missed;     /* 连续无回显次数 */
    uint64_t mapped_at_ms;    /* MAP_GRACE 基准 */
    uint64_t last_ping_ms;
    uint64_t ping_sent_ms;
    bool ping_inflight;
    /* DE-MING-2650 P2-5：自适应 CSD 判定（白名单只是快速路径，不再是唯一依据）。
     * 加框后 MING_CSD_FLICKER_WINDOW_MS 内出现 ≥2 次 map/unmap 抖动 →
     * 认定客户端其实自己画装饰，撤框改走 CSD。csd_adaptive 一旦置位就**持久到
     * 窗口销毁**，且 decorate_and_map() 见到它直接走 CSD 分支 —— 这是防死循环
     * 的硬闸：自适应只会触发一次，不会"撤框→重新加框→再抖动→再撤框"。 */
    bool csd_adaptive;
    uint32_t flicker_count;      /* 加框后累计的 unmap/remap 抖动次数 */
    uint64_t frame_mapped_at_ms; /* 加框基准（抖动窗口起点） */
    /* P2-5：**每客户端**的"这次 unmap 是我自己发起的"标志。
     * reparent 前对目标窗口置位，其 UnmapNotify 到达时消费掉。
     * 用 per-client 而不是全局计数器：全局计数会被无关窗口吃掉（见上方注释）。 */
    bool ignore_unmap_self;
    /* DE-MING-2650 P1-7：窗口归属哪块屏（wm->monitors 的下标）。
     * manage 时按中心点决定；热插拔后若越界钳到 0。
     * 全屏/最大化的目标矩形一律取 monitors[monitor_index]（契约 §8.3）。 */
    int monitor_index;
    /* 最大化前的几何快照（退出最大化时恢复）。与 saved_geom（全屏快照）
     * 分开保存：全屏与最大化是两条独立的状态机，互相不覆盖对方的快照。 */
    ming_rect_t maximized_saved_geom;
    struct ming_client *next;
} ming_client_t;

typedef struct {
    xcb_connection_t *c;
    xcb_screen_t *screen;
    xcb_window_t root;
    ming_atoms_t atoms;
    ming_client_t *clients;      /* 按 manage 顺序 = _NET_CLIENT_LIST 顺序 */
    size_t client_count;
    xcb_window_t active;
    uint32_t ndesktops;
    uint32_t current_desktop;
    ming_rect_t monitor;         /* 主显示器 = monitors[0]（契约 ADR-04：workarea 仅主显示器） */
    ming_rect_t workarea;
    /* DE-MING-2650 P1-7：RandR 枚举出来的活动显示器列表。
     * monitor 字段保留为 monitors[0] 的别名，专门给 EWMH 属性用
     * （_NET_WORKAREA / _NET_DESKTOP_GEOMETRY 语义不变，ADR-04）；
     * 窗口几何一律走 monitors[cl->monitor_index]，两者用途不混。 */
    ming_rect_t monitors[MING_MAX_MONITORS];
    size_t monitor_count;        /* >= 1（最差退化为整个 screen） */
    bool randr_available;        /* RandR 扩展存在（决定要不要选 ScreenChange） */
    uint8_t randr_event_base;    /* RandR 事件编号基址 */
    uint64_t last_monitor_poll_ms;  /* 显示器轮询兜底的上次时间 */
    bool showing_desktop;
    bool replace;
    uint32_t fullscreen_refcount;
} ming_wm_t;

/* 合成器顶层窗口的屏幕矩形（SSD=frame；CSD=客户端自身）。 */
static void client_top_rect(const ming_client_t *cl, ming_rect_t *out)
{
    if (cl->frame != XCB_WINDOW_NONE) {
        *out = geometry_frame_rect(&cl->client_geom, MING_FRAME_LEFT,
                                   MING_FRAME_RIGHT, MING_FRAME_TOP,
                                   MING_FRAME_BOTTOM);
    } else {
        *out = cl->client_geom;
    }
}

static void unmanage_window_from(ming_wm_t *wm, xcb_window_t win, const char *why);
/* P1-7：manage_window 里就要定归属（加框前），实现放在显示器一节。 */
static void client_update_monitor(ming_wm_t *wm, ming_client_t *cl);

static uint64_t now_ms(void)
{
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);   /* 契约 §7.4：禁止墙钟 */
    return (uint64_t)ts.tv_sec * 1000u + (uint64_t)(ts.tv_nsec / 1000000);
}

/* ------------------------------------------------------------------ 根属性 */

/* 契约 §2.2：_NET_CLIENT_LIST 按 manage 顺序，不随激活/叠放重排。 */
static void publish_client_list(ming_wm_t *wm)
{
    xcb_window_t stack[256];
    ming_client_t *it;
    size_t n = 0u;

    for (it = wm->clients; it != NULL && n < 256u; it = it->next) {
        stack[n++] = it->win;
    }
    ewmh_set_window_list(wm->c, wm->root, wm->atoms.v[MING_ATOM_NET_CLIENT_LIST], stack, n);
    /* M1：叠放序暂与 manage 序一致；M2 接入真实 restack 追踪。 */
    ewmh_set_window_list(wm->c, wm->root, wm->atoms.v[MING_ATOM_NET_CLIENT_LIST_STACKING],
                         stack, n);
}

/* 契约 §2.8：workarea 为 CARDINAL[4*N]，每工作区一份（本项目全局工作区，ADR-04）。 */
static void publish_workarea(ming_wm_t *wm)
{
    uint32_t values[MING_DEFAULT_DESKTOPS * 4u];
    uint32_t i;

    for (i = 0u; i < wm->ndesktops && i < MING_DEFAULT_DESKTOPS; i++) {
        values[i * 4u + 0u] = (uint32_t)wm->workarea.x;
        values[i * 4u + 1u] = (uint32_t)wm->workarea.y;
        values[i * 4u + 2u] = (uint32_t)wm->workarea.w;
        values[i * 4u + 3u] = (uint32_t)wm->workarea.h;
    }
    ewmh_set_cardinal_list(wm->c, wm->root, wm->atoms.v[MING_ATOM_NET_WORKAREA],
                           values, (size_t)wm->ndesktops * 4u);
}

/* 契约 §2.5/§2.6/§2.7/§2.9 */
static void publish_desktop_props(ming_wm_t *wm)
{
    static const char *const names[MING_DEFAULT_DESKTOPS] = {
        "主", "娱乐", "工作", "其他"
    };
    uint32_t showing = wm->showing_desktop ? 1u : 0u;
    uint32_t geom[2];

    ewmh_set_cardinal(wm->c, wm->root, wm->atoms.v[MING_ATOM_NET_NUMBER_OF_DESKTOPS],
                      wm->ndesktops);
    ewmh_set_cardinal(wm->c, wm->root, wm->atoms.v[MING_ATOM_NET_CURRENT_DESKTOP],
                      wm->current_desktop);
    /* 类型必须是 UTF8_STRING（从 atoms 表取，不硬编码名字）：
     * 写成 STRING 会让面板把中文工作区名按 Latin-1 解码成乱码（P2-3）。 */
    ewmh_set_utf8_list(wm->c, wm->root, wm->atoms.v[MING_ATOM_NET_DESKTOP_NAMES],
                       wm->atoms.v[MING_ATOM_UTF8_STRING],
                       names, wm->ndesktops < MING_DEFAULT_DESKTOPS
                                  ? wm->ndesktops : MING_DEFAULT_DESKTOPS);
    ewmh_set_cardinal(wm->c, wm->root, wm->atoms.v[MING_ATOM_NET_SHOWING_DESKTOP], showing);
    geom[0] = (uint32_t)wm->monitor.w;
    geom[1] = (uint32_t)wm->monitor.h;
    ewmh_set_cardinal_list(wm->c, wm->root, wm->atoms.v[MING_ATOM_NET_DESKTOP_GEOMETRY],
                           geom, 2u);
}

/* 契约 §2.1 + §2.10：_NET_SUPPORTED 必须在 _NET_SUPPORTING_WM_CHECK 之后写。 */
static void publish_supported(ming_wm_t *wm)
{
    xcb_atom_t atoms[128];
    size_t n = ewmh_supported_atoms(&wm->atoms, atoms, sizeof(atoms) / sizeof(atoms[0]));
    if (n > sizeof(atoms) / sizeof(atoms[0])) {
        n = sizeof(atoms) / sizeof(atoms[0]);
    }
    ewmh_set_atom_list(wm->c, wm->root, wm->atoms.v[MING_ATOM_NET_SUPPORTED], atoms, n);
}

static void publish_active(ming_wm_t *wm)
{
    /* EWMH：_NET_ACTIVE_WINDOW 的 X 类型必须是 WINDOW，不是 CARDINAL。 */
    xcb_window_t active = wm->active;
    ewmh_set_window_list(wm->c, wm->root, wm->atoms.v[MING_ATOM_NET_ACTIVE_WINDOW],
                         &active, 1u);
}

/* ------------------------------------------------------------- 客户端管理 */

static ming_client_t *find_client(ming_wm_t *wm, xcb_window_t win)
{
    ming_client_t *it;
    for (it = wm->clients; it != NULL; it = it->next) {
        if (it->win == win || it->frame == win) {
            return it;
        }
    }
    return NULL;
}

static bool client_ping_exempt(ming_wm_t *wm, ming_client_t *cl)
{
    /* 契约 §7.5 规则 6：按 WM_CLASS 的 instance/class 名匹配系统级豁免名单。
     * 直接读属性，不引入 xcb-icccm 依赖（保持最小依赖集）。 */
    xcb_get_property_cookie_t ck;
    xcb_get_property_reply_t *rep;
    const char *data;
    int len;
    size_t i;

    ck = xcb_get_property(wm->c, 0, cl->win, XCB_ATOM_WM_CLASS, XCB_ATOM_STRING, 0u, 64u);
    rep = xcb_get_property_reply(wm->c, ck, NULL);
    if (rep == NULL) {
        return false;
    }
    data = (const char *)xcb_get_property_value(rep);
    len = xcb_get_property_value_length(rep);
    if (data != NULL && len > 0) {
        const char *instance = data;
        const char *klass = NULL;
        size_t ilen = strnlen(instance, (size_t)len);
        if (ilen + 1u < (size_t)len) {
            klass = instance + ilen + 1u;
        }
        for (i = 0u; i < sizeof(k_ping_exempt) / sizeof(k_ping_exempt[0]); i++) {
            if (strcmp(instance, k_ping_exempt[i]) == 0
                || (klass != NULL && strcmp(klass, k_ping_exempt[i]) == 0)) {
                free(rep);
                return true;
            }
        }
    }
    free(rep);
    return false;
}

/* 契约 §6.1：只有声明了 _NET_WM_PING 才 ping（未声明永不 ping）。 */
static bool client_declares_ping(ming_wm_t *wm, xcb_window_t win)
{
    xcb_get_property_cookie_t ck;
    xcb_get_property_reply_t *rep;
    xcb_atom_t *list;
    uint32_t n, i;
    bool found = false;

    ck = xcb_get_property(wm->c, 0, win, wm->atoms.v[MING_ATOM_WM_PROTOCOLS],
                          XCB_ATOM_ATOM, 0u, 32u);
    rep = xcb_get_property_reply(wm->c, ck, NULL);
    if (rep == NULL) {
        return false;
    }
    list = (xcb_atom_t *)xcb_get_property_value(rep);
    n = (uint32_t)xcb_get_property_value_length(rep) / 4u;
    for (i = 0u; i < n; i++) {
        if (list[i] == wm->atoms.v[MING_ATOM_NET_WM_PING]) {
            found = true;
            break;
        }
    }
    free(rep);
    return found;
}

/* 契约 §6.1（ICCCM 4.2.8）：只有 WM_PROTOCOLS 里声明了 WM_DELETE_WINDOW 的
 * 客户端才接受"优雅关闭"。模式与 client_declares_ping() 完全一致：读一次属性、
 * 线性扫描、找不到就是 false。老式程序（xclock/xcalc/xeyes 等）不声明这个协议，
 * 无条件发 ClientMessage 会被**静默忽略** → 用户点关闭毫无反应 → 以为系统卡了
 * （DE-MING-2650 P2-4）。 */
static bool client_declares_delete(ming_wm_t *wm, xcb_window_t win)
{
    xcb_get_property_cookie_t ck;
    xcb_get_property_reply_t *rep;
    xcb_atom_t *list;
    uint32_t n, i;
    bool found = false;

    ck = xcb_get_property(wm->c, 0, win, wm->atoms.v[MING_ATOM_WM_PROTOCOLS],
                          XCB_ATOM_ATOM, 0u, 32u);
    rep = xcb_get_property_reply(wm->c, ck, NULL);
    if (rep == NULL) {
        return false;
    }
    list = (xcb_atom_t *)xcb_get_property_value(rep);
    n = (uint32_t)xcb_get_property_value_length(rep) / 4u;
    for (i = 0u; i < n; i++) {
        if (list[i] == wm->atoms.v[MING_ATOM_WM_DELETE_WINDOW]) {
            found = true;
            break;
        }
    }
    free(rep);
    return found;
}

/* 前向声明：decorate_and_map 在定义前就要用标题栏重绘。 */
static void titlebar_redraw(ming_wm_t *wm, ming_client_t *cl);
static void titlebar_redraw_all(ming_wm_t *wm);
static bool titlebar_handle_button(ming_wm_t *wm, ming_client_t *cl,
                                   int16_t px, int16_t py);
static void titlebar_close_rect(ming_client_t *cl, ming_rect_t *out);
static bool send_wm_delete(ming_wm_t *wm, ming_client_t *cl, uint32_t timestamp);
static void publish_wm_state(ming_wm_t *wm, ming_client_t *cl);
static void publish_allowed_actions(ming_wm_t *wm, ming_client_t *cl);

/* 契约 §5.3：CSD 窗口（自己画装饰）必须 frame extents = 0 且不加框。
 * 判定依据（任一成立）：
 *   - 有 _GTK_FRAME_EXTENTS（GTK 自己声明的装饰厚度）
 *   - _MOTIF_WM_HINTS 的 decorations == 0
 * 对 CSD 窗口加 28px 顶栏会让 GTK 反复 unmap/remap 重排（实测 xfce4-terminal
 * manage→unmanage 无限循环）。 */
/* 契约 §5.3 + §4.0：CSD 判定（多信号或，任一成立即 CSD）。
 * 只靠 _GTK_FRAME_EXTENTS 会漏（实测 xfce4-terminal 不设它），因此叠加：
 *   ① 有 _GTK_FRAME_EXTENTS 属性
 *   ② _MOTIF_WM_HINTS 的 decorations == 0
 *   ③ WM_CLASS 命中已知 CSD 白名单
 * CSD 应用**不 reparent、不建 frame**：GTK 会对自己被 reparent 反复 unmap/remap，
 * 造成 manage→unmanage 无限循环（实测 xfce4-terminal 循环 4+ 次、frame id 递增）。 */
static bool class_matches_csd_whitelist(const char *instance, const char *klass)
{
    static const char *const k_csd[] = {
        "xfce4-terminal", "Xfce4-terminal", "gnome-terminal", "gnome-terminal-server",
        "nautilus", "org.gnome.nautilus", "org.gnome.Nautilus",
        "gnome-control-center", "org.gnome.Settings", "ming-settings",
        "ming-terminal", "xfce4-settings-manager", "gnome-text-editor",
        "org.gnome.TextEditor", "org.gnome.Console", "kgx",
    };
    size_t i;

    for (i = 0u; i < sizeof(k_csd) / sizeof(k_csd[0]); i++) {
        if ((instance != NULL && strcmp(instance, k_csd[i]) == 0)
            || (klass != NULL && strcmp(klass, k_csd[i]) == 0)) {
            return true;
        }
    }
    return false;
}

static bool client_is_csd(ming_wm_t *wm, xcb_window_t win)
{
    xcb_get_property_cookie_t ck;
    xcb_get_property_reply_t *rep;

    /* ① _GTK_FRAME_EXTENTS */
    ck = xcb_get_property(wm->c, 0, win, wm->atoms.v[MING_ATOM_GTK_FRAME_EXTENTS],
                          XCB_ATOM_CARDINAL, 0u, 4u);
    rep = xcb_get_property_reply(wm->c, ck, NULL);
    if (rep != NULL) {
        int len = xcb_get_property_value_length(rep);
        free(rep);
        if (len >= 16) {
            return true;
        }
    }

    /* ② _MOTIF_WM_HINTS decorations == 0 */
    ck = xcb_get_property(wm->c, 0, win, wm->atoms.v[MING_ATOM_MOTIF_WM_HINTS],
                          XCB_ATOM_ANY, 0u, 5u);
    rep = xcb_get_property_reply(wm->c, ck, NULL);
    if (rep != NULL) {
        uint32_t *v = (uint32_t *)xcb_get_property_value(rep);
        int n = xcb_get_property_value_length(rep) / 4;
        bool csd = (n >= 3 && v != NULL && (v[0] & 2u) != 0u && v[2] == 0u);
        free(rep);
        if (csd) {
            return true;
        }
    }

    /* ③ WM_CLASS 白名单 */
    ck = xcb_get_property(wm->c, 0, win, XCB_ATOM_WM_CLASS, XCB_ATOM_STRING, 0u, 64u);
    rep = xcb_get_property_reply(wm->c, ck, NULL);
    if (rep != NULL) {
        const char *data = (const char *)xcb_get_property_value(rep);
        int len = xcb_get_property_value_length(rep);
        bool csd = false;
        if (data != NULL && len > 0) {
            const char *instance = data;
            const char *klass = NULL;
            size_t ilen = strnlen(instance, (size_t)len);
            if (ilen + 1u < (size_t)len) {
                klass = instance + ilen + 1u;
            }
            csd = class_matches_csd_whitelist(instance, klass);
        }
        free(rep);
        if (csd) {
            return true;
        }
    }
    return false;
}

/* 契约 §5.3 顺序硬约束：写 _NET_FRAME_EXTENTS → Reparent → Map → 首个 ConfigureNotify。 */
static void decorate_and_map(ming_wm_t *wm, ming_client_t *cl, bool map_now)
{
    uint32_t extents[4];
    uint32_t mask = XCB_CW_BACK_PIXEL | XCB_CW_EVENT_MASK;
    uint32_t values[2];
    ming_rect_t frame_geom;

    /* csd_adaptive 是**已判定**的结论（P2-5 自适应兜底），优先级高于任何信号：
     * 它一旦置位就持久到窗口销毁，这里直接走 CSD 分支 → 绝不再加框，
     * 从根上杜绝"撤框 → 重新加框 → 又抖动 → 再撤框"的死循环。 */
    if (cl->csd_adaptive || client_is_csd(wm, cl->win)) {
        /* CSD：extents 全 0，不 reparent、不加框，客户端自己画装饰。 */
        uint32_t zero[4] = { 0u, 0u, 0u, 0u };
        ewmh_set_cardinal_list(wm->c, cl->win,
                               wm->atoms.v[MING_ATOM_NET_FRAME_EXTENTS], zero, 4u);
        cl->saved_extents[0] = 0u;
        cl->saved_extents[1] = 0u;
        cl->saved_extents[2] = 0u;
        cl->saved_extents[3] = 0u;
        cl->frame = XCB_WINDOW_NONE;
        if (map_now) {
            xcb_map_window(wm->c, cl->win);
            cl->mapped = true;
            cl->mapped_at_ms = now_ms();
        }
        printf("[ming-wm] manage 0x%08x CSD (no frame%s)\n", cl->win,
               cl->csd_adaptive ? ", adaptive" : "");
        fflush(stdout);
        return;
    }
    extents[0] = MING_FRAME_LEFT;
    extents[1] = MING_FRAME_RIGHT;
    extents[2] = MING_FRAME_TOP;
    extents[3] = MING_FRAME_BOTTOM;
    cl->saved_extents[0] = extents[0];
    cl->saved_extents[1] = extents[1];
    cl->saved_extents[2] = extents[2];
    cl->saved_extents[3] = extents[3];

    /* 1) frame extents 先写（客户端首个 ConfigureNotify 就可能读它） */
    ewmh_set_cardinal_list(wm->c, cl->win, wm->atoms.v[MING_ATOM_NET_FRAME_EXTENTS],
                           extents, 4u);

    /* 2) 建外框并 reparent */
    frame_geom = geometry_frame_rect(&cl->client_geom, extents[0], extents[1],
                                     extents[2], extents[3]);
    values[0] = wm->screen->white_pixel;
    /* 标题栏必须可点击（bug03 按右上角内缩 18px、顶栏垂直居中点击关闭控件）。 */
    values[1] = XCB_EVENT_MASK_SUBSTRUCTURE_REDIRECT | XCB_EVENT_MASK_SUBSTRUCTURE_NOTIFY
                | XCB_EVENT_MASK_EXPOSURE | XCB_EVENT_MASK_BUTTON_PRESS
                | XCB_EVENT_MASK_ENTER_WINDOW | XCB_EVENT_MASK_LEAVE_WINDOW;
    cl->frame = xcb_generate_id(wm->c);
    xcb_create_window(wm->c, XCB_COPY_FROM_PARENT, cl->frame, wm->root,
                      (int16_t)frame_geom.x, (int16_t)frame_geom.y,
                      (uint16_t)frame_geom.w, (uint16_t)frame_geom.h,
                      0, XCB_WINDOW_CLASS_INPUT_OUTPUT, XCB_COPY_FROM_PARENT,
                      mask, values);
    cl->geometry_settled = false;
    cl->reparented_at_ms = now_ms();
    /* P2-5：抖动观察窗口从这里开始计时（加框时刻）。 */
    cl->frame_mapped_at_ms = cl->reparented_at_ms;
    cl->flicker_count = 0u;
    g_ignore_unmap++;        /* 契约：reparent 会引发客户端的 Unmap/Reparent 通知 */
    g_ignore_reparent++;
    /* P2-5：标记"接下来这条 UnmapNotify 是 reparent 造成的，不是客户端自己发的"。
     * 只有 per-client 标志可靠（全局计数器会被无关窗口吃掉，见文件头注释）。
     * 仅当窗口本来是 mapped（map_now）时 reparent 才会产生 UnmapNotify；
     * 对已 unmap 的窗口置位会把客户端之后第一次真实 unmap 白白吞掉。 */
    cl->ignore_unmap_self = map_now;
    xcb_reparent_window(wm->c, cl->win, cl->frame,
                        (int16_t)extents[0], (int16_t)extents[2]);
    /* 3) 只在需要时 map；adoption 遇到的已最小化窗口保持 unmap */
    if (map_now) {
        xcb_map_window(wm->c, cl->frame);
        xcb_map_window(wm->c, cl->win);
        cl->mapped = true;
        cl->mapped_at_ms = now_ms();
    } else {
        cl->mapped = false;
    }
}

/* 前向声明：抖动判定要先撤框再计数（csd_switch_to_client_side 定义在后）。 */
static void csd_switch_to_client_side(ming_wm_t *wm, ming_client_t *cl);

/* DE-MING-2650 P2-5：抖动计数器。加框后 MING_CSD_FLICKER_WINDOW_MS 内累计
 * MING_CSD_FLICKER_THRESHOLD 次 unmap/remap → 认定客户端其实自绘装饰。
 *
 * 只对"我们加了框"（frame != NONE）且尚未判定 CSD 的窗口计数：
 *   - CSD 窗口本来就 map/unmap 自由，不该被误判（它们 frame == NONE）；
 *   - csd_adaptive 已置位的窗口不再计数（一次性判定，防死循环）。
 * 窗口超出观察期后计数冻结，不再触发（避免长时间运行的正常程序被误判）。 */
static void csd_note_flicker(ming_wm_t *wm, ming_client_t *cl)
{
    uint64_t now;

    if (cl == NULL || cl->csd_adaptive || cl->frame == XCB_WINDOW_NONE) {
        return;
    }
    now = now_ms();
    if (cl->frame_mapped_at_ms == 0u
        || now - cl->frame_mapped_at_ms > MING_CSD_FLICKER_WINDOW_MS) {
        return;   /* 观察期已过：正常程序的一次偶发 unmap 不算抖动 */
    }
    cl->flicker_count++;
    if (cl->flicker_count < MING_CSD_FLICKER_THRESHOLD) {
        return;
    }
    /* 判定：持久标记 + 撤框。csd_adaptive 是防死循环的硬闸 —— 之后任何
     * decorate_and_map 都直接走 CSD 分支，不会再把框加回来。 */
    cl->csd_adaptive = true;
    printf("[ming-wm] event=csd-adaptive detail=detected flicker, switching to CSD "
           "win=0x%08x frame=0x%08x flicker=%u within=%ums\n",
           cl->win, cl->frame, cl->flicker_count, MING_CSD_FLICKER_WINDOW_MS);
    fflush(stdout);
    csd_switch_to_client_side(wm, cl);
}

/* DE-MING-2650 P2-5：撤销服务端装饰，改走 CSD。调用方必须已经确认
 * cl->csd_adaptive == true（本函数只做几何/窗口树迁移）。
 * 顺序与 unmanage 的教训一致：先把客户端搬回 root 再销毁 frame，
 * 否则销毁父窗口会连带销毁客户端（触发 DestroyNotify → manage/unmanage 循环）。 */
static void csd_switch_to_client_side(ming_wm_t *wm, ming_client_t *cl)
{
    uint32_t zero[4] = { 0u, 0u, 0u, 0u };
    xcb_window_t old_frame = cl->frame;

    /* 1) extents 归零：客户端据此知道自己该画装饰了。 */
    ewmh_set_cardinal_list(wm->c, cl->win,
                           wm->atoms.v[MING_ATOM_NET_FRAME_EXTENTS], zero, 4u);
    cl->saved_extents[0] = 0u;
    cl->saved_extents[1] = 0u;
    cl->saved_extents[2] = 0u;
    cl->saved_extents[3] = 0u;

    if (old_frame != XCB_WINDOW_NONE) {
        /* 2) 客户端搬回 root（保持它在屏幕上的位置），再销毁 frame。 */
        cl->frame = XCB_WINDOW_NONE;
        g_ignore_reparent++;
        xcb_reparent_window(wm->c, cl->win, wm->root,
                            (int16_t)cl->client_geom.x, (int16_t)cl->client_geom.y);
        /* 保证 reparent 先于 destroy 到达 server，否则仍是连带销毁。 */
        xcb_flush(wm->c);
        g_destroying_frame = old_frame;
        xcb_destroy_window(wm->c, old_frame);
        /* 合成器：捕获对象从 frame 换成客户端本身。 */
        composite_track_window(wm->c, old_frame, false);
        composite_track_window(wm->c, cl->win, true);
    }
    /* 3) 客户端重新 map（撤框后它是 root 的直接子窗口，必须显式可见）。 */
    if (cl->mapped) {
        xcb_map_window(wm->c, cl->win);
    }
    composite_update_window(wm->c, cl->win, &cl->client_geom, cl->mapped, cl->fullscreen);
    xcb_flush(wm->c);
}

/* 契约 §3.12/§4.0：不该被 manage 的窗口类型。MapRequest 与 adoption 共用。 */
static bool wintype_is_unmanaged(const ming_wm_t *wm, xcb_window_t win)
{
    static const enum ming_wm_atom k_unmanaged[] = {
        MING_ATOM_NET_WM_WINDOW_TYPE_DOCK, MING_ATOM_NET_WM_WINDOW_TYPE_DESKTOP,
        MING_ATOM_NET_WM_WINDOW_TYPE_MENU, MING_ATOM_NET_WM_WINDOW_TYPE_DROPDOWN_MENU,
        MING_ATOM_NET_WM_WINDOW_TYPE_POPUP_MENU, MING_ATOM_NET_WM_WINDOW_TYPE_TOOLTIP,
        MING_ATOM_NET_WM_WINDOW_TYPE_SPLASH, MING_ATOM_NET_WM_WINDOW_TYPE_NOTIFICATION,
        MING_ATOM_NET_WM_WINDOW_TYPE_COMBO, MING_ATOM_NET_WM_WINDOW_TYPE_DND,
    };
    xcb_get_property_cookie_t ck;
    xcb_get_property_reply_t *rep;
    xcb_atom_t *list;
    uint32_t n;
    size_t k;
    bool unmanaged = false;

    ck = xcb_get_property(wm->c, 0, win, wm->atoms.v[MING_ATOM_NET_WM_WINDOW_TYPE],
                          XCB_ATOM_ATOM, 0u, 16u);
    rep = xcb_get_property_reply(wm->c, ck, NULL);
    if (rep == NULL) {
        return false;
    }
    list = (xcb_atom_t *)xcb_get_property_value(rep);
    n = (uint32_t)xcb_get_property_value_length(rep) / 4u;
    if (n > 0u) {
        for (k = 0u; k < sizeof(k_unmanaged) / sizeof(k_unmanaged[0]); k++) {
            if (list[0] == wm->atoms.v[k_unmanaged[k]]) {
                unmanaged = true;
                break;
            }
        }
    }
    free(rep);
    return unmanaged;
}

/* 统一可管理性判定：两条路径必须走这里。 */
static bool should_manage(ming_wm_t *wm, xcb_window_t win, uint8_t map_state)
{
    xcb_get_window_attributes_cookie_t ack;
    xcb_get_window_attributes_reply_t *arep;
    bool ok = true;

    (void)map_state;
    if (win == wm->root || win == XCB_WINDOW_NONE) {
        return false;
    }
    ack = xcb_get_window_attributes(wm->c, win);
    arep = xcb_get_window_attributes_reply(wm->c, ack, NULL);
    if (arep == NULL) {
        return false;
    }
    if (arep->_class == XCB_WINDOW_CLASS_INPUT_ONLY || arep->override_redirect) {
        ok = false;
    }
    free(arep);
    if (!ok) {
        return false;
    }
    return !wintype_is_unmanaged(wm, win);
}

static void manage_window(ming_wm_t *wm, xcb_window_t win, bool map_now)
{
    ming_client_t *cl;
    xcb_get_geometry_cookie_t gck;
    xcb_get_geometry_reply_t *grep;
    xcb_get_property_cookie_t dck;
    xcb_get_property_reply_t *drep;

    if (find_client(wm, win) != NULL) {
        return;
    }
    gck = xcb_get_geometry(wm->c, win);
    grep = xcb_get_geometry_reply(wm->c, gck, NULL);
    if (grep == NULL) {
        return;
    }
    cl = calloc(1u, sizeof(*cl));
    if (cl == NULL) {
        free(grep);
        return;
    }
    cl->win = win;
    /* 契约 §5.3：reparent 前坐标相对原父窗口，必须 translate 到 root 坐标 */
    {
        xcb_translate_coordinates_cookie_t tck =
            xcb_translate_coordinates(wm->c, win, wm->root, 0, 0);
        xcb_translate_coordinates_reply_t *trep =
            xcb_translate_coordinates_reply(wm->c, tck, NULL);
        cl->client_geom.x = trep != NULL ? trep->dst_x : grep->x;
        cl->client_geom.y = trep != NULL ? trep->dst_y : grep->y;
        if (trep != NULL) { free(trep); }
    }
    cl->client_geom.w = grep->width  > 1 ? grep->width  : 200;
    cl->client_geom.h = grep->height > 1 ? grep->height : 100;
    cl->desktop = wm->current_desktop;
    free(grep);

    /* 契约 §5.4：map 前未设 _NET_WM_DESKTOP → 归属当前工作区并写入属性。 */
    dck = xcb_get_property(wm->c, 0, win, wm->atoms.v[MING_ATOM_NET_WM_DESKTOP],
                           XCB_ATOM_CARDINAL, 0u, 1u);
    drep = xcb_get_property_reply(wm->c, dck, NULL);
    if (drep != NULL) {
        if (xcb_get_property_value_length(drep) == 4) {
            cl->desktop = *(uint32_t *)xcb_get_property_value(drep);
        }
        free(drep);
    }
    ewmh_set_cardinal(wm->c, win, wm->atoms.v[MING_ATOM_NET_WM_DESKTOP], cl->desktop);

    cl->ping_supported = client_declares_ping(wm, win);

    /* P1-7 契约 §9：按窗口**中心点**落在哪块屏决定归属（跨屏时以中心为准）；
     * 中心点都不在则取重叠面积最大的那块。必须在 decorate_and_map 之前算，
     * 因为加框后的几何要基于正确的屏。 */
    client_update_monitor(wm, cl);

    /* 追加到链表尾部 = manage 顺序 = _NET_CLIENT_LIST 顺序（契约 §2.2） */
    if (wm->clients == NULL) {
        wm->clients = cl;
    } else {
        ming_client_t *it = wm->clients;
        while (it->next != NULL) {
            it = it->next;
        }
        it->next = cl;
    }
    wm->client_count++;

    decorate_and_map(wm, cl, map_now);
    if (map_now) { titlebar_redraw(wm, cl); }
    /* 合成器：捕获 root 上的直接子窗口（SSD=frame / CSD=客户端）。 */
    {
        bool tracked = (cl->frame != XCB_WINDOW_NONE);
        xcb_window_t top = tracked ? cl->frame : cl->win;
        ming_rect_t tr;
        client_top_rect(cl, &tr);
        composite_track_window(wm->c, top, true);
        composite_update_window(wm->c, top, &tr, cl->mapped, cl->fullscreen);
    }
    publish_client_list(wm);
    if (wm->active == XCB_WINDOW_NONE) {
        wm->active = win;
        publish_active(wm);
        /* 首个窗口成为焦点 → 所有标题栏按焦点色重画（DE-MING-2650 P1-4）。 */
        titlebar_redraw_all(wm);
    }
    printf("[ming-wm] manage 0x%08x frame=0x%08x geom=%dx%d+%d+%d ping=%s\n",
           win, cl->frame, cl->client_geom.w, cl->client_geom.h,
           cl->client_geom.x, cl->client_geom.y,
           cl->ping_supported ? "yes" : "no");
    fflush(stdout);
}

static void unmanage_window_from(ming_wm_t *wm, xcb_window_t win, const char *why)
{
    ming_client_t **pp = &wm->clients;
    ming_client_t *cl = NULL;

    while (*pp != NULL) {
        if ((*pp)->win == win || (*pp)->frame == win) {
            cl = *pp;
            *pp = cl->next;
            break;
        }
        pp = &(*pp)->next;
    }
    if (cl == NULL) {
        return;
    }
    /* 契约 §8.5：全屏窗口被销毁 → 只走退出序列的 7–9 步（不恢复几何）。 */
    if (cl->fullscreen && wm->fullscreen_refcount > 0u) {
        wm->fullscreen_refcount--;
    }
    if (cl->frame != XCB_WINDOW_NONE) {
        /* 先置 NONE 再销毁：destroy 产生 DestroyNotify，不置 NONE 会二次 unmanage */
        xcb_window_t frame = cl->frame;
        /* X11 语义：销毁父窗口会连带销毁所有子窗口。client 此刻 reparent 在
         * frame 里，必须先搬回 root，否则 client 被连带销毁 → 触发
         * DestroyNotify → manage/unmanage 无限循环（bug DE-MING-2650）。 */
        if (cl->win != XCB_WINDOW_NONE) {
            xcb_reparent_window(wm->c, cl->win, wm->root,
                                (int16_t)cl->client_geom.x, (int16_t)cl->client_geom.y);
            g_ignore_reparent++;
        }
        cl->frame = XCB_WINDOW_NONE;
        g_destroying_frame = frame;
        /* 保证 reparent 先于 destroy 到达 server，否则仍是连带销毁 */
        xcb_flush(wm->c);
        xcb_destroy_window(wm->c, frame);
    }
    /* 合成器：释放捕获（离屏 pixmap / picture / damage）。 */
    composite_track_window(wm->c, cl->frame != XCB_WINDOW_NONE ? cl->frame : cl->win,
                           false);
    if (wm->active == cl->win) {
        wm->active = (wm->clients != NULL) ? wm->clients->win : XCB_WINDOW_NONE;
        publish_active(wm);
    }
    free(cl);
    wm->client_count--;
    /* 契约 §2.2：移除必须与 DestroyNotify 同一事件循环轮次完成。 */
    publish_client_list(wm);
    printf("[ming-wm] unmanage 0x%08x (why=%s)\n", win, why);
    fflush(stdout);
}

/* 契约 §3.0：内部状态是唯一真相，_NET_WM_STATE 单向派生。 */
static void publish_wm_state(ming_wm_t *wm, ming_client_t *cl)
{
    xcb_atom_t st[13];
    size_t n = 0u;

    if (cl->modal)             { st[n++] = wm->atoms.v[MING_ATOM_NET_WM_STATE_MODAL]; }
    if (cl->sticky)            { st[n++] = wm->atoms.v[MING_ATOM_NET_WM_STATE_STICKY]; }
    if (cl->maximized_v)       { st[n++] = wm->atoms.v[MING_ATOM_NET_WM_STATE_MAXIMIZED_VERT]; }
    if (cl->maximized_h)       { st[n++] = wm->atoms.v[MING_ATOM_NET_WM_STATE_MAXIMIZED_HORZ]; }
    if (cl->shaded)            { st[n++] = wm->atoms.v[MING_ATOM_NET_WM_STATE_SHADED]; }
    if (cl->skip_taskbar)      { st[n++] = wm->atoms.v[MING_ATOM_NET_WM_STATE_SKIP_TASKBAR]; }
    if (cl->skip_pager)        { st[n++] = wm->atoms.v[MING_ATOM_NET_WM_STATE_SKIP_PAGER]; }
    if (cl->hidden)            { st[n++] = wm->atoms.v[MING_ATOM_NET_WM_STATE_HIDDEN]; }
    if (cl->fullscreen)        { st[n++] = wm->atoms.v[MING_ATOM_NET_WM_STATE_FULLSCREEN]; }
    if (cl->above)             { st[n++] = wm->atoms.v[MING_ATOM_NET_WM_STATE_ABOVE]; }
    if (cl->below)             { st[n++] = wm->atoms.v[MING_ATOM_NET_WM_STATE_BELOW]; }
    if (cl->demands_attention) { st[n++] = wm->atoms.v[MING_ATOM_NET_WM_STATE_DEMANDS_ATTENTION]; }
    if (cl->focused)           { st[n++] = wm->atoms.v[MING_ATOM_NET_WM_STATE_FOCUSED]; }
    ewmh_set_atom_list(wm->c, cl->win, wm->atoms.v[MING_ATOM_NET_WM_STATE], st, n);
}

/* 契约 §5.7：ALLOWED_ACTIONS 同样由状态派生（全屏移除 RESIZE/MAXIMIZE）。 */
static void publish_allowed_actions(ming_wm_t *wm, ming_client_t *cl)
{
    xcb_atom_t a[9];
    size_t n = 0u;

    a[n++] = wm->atoms.v[MING_ATOM_NET_WM_ACTION_CLOSE];
    a[n++] = wm->atoms.v[MING_ATOM_NET_WM_ACTION_MINIMIZE];
    a[n++] = wm->atoms.v[MING_ATOM_NET_WM_ACTION_CHANGE_DESKTOP];
    if (cl->fullscreen) {
        a[n++] = wm->atoms.v[MING_ATOM_NET_WM_ACTION_FULLSCREEN];
    } else {
        a[n++] = wm->atoms.v[MING_ATOM_NET_WM_ACTION_MOVE];
        a[n++] = wm->atoms.v[MING_ATOM_NET_WM_ACTION_RESIZE];
        a[n++] = wm->atoms.v[MING_ATOM_NET_WM_ACTION_MAXIMIZE_HORZ];
        a[n++] = wm->atoms.v[MING_ATOM_NET_WM_ACTION_MAXIMIZE_VERT];
        a[n++] = wm->atoms.v[MING_ATOM_NET_WM_ACTION_FULLSCREEN];
    }
    ewmh_set_atom_list(wm->c, cl->win, wm->atoms.v[MING_ATOM_NET_WM_ALLOWED_ACTIONS], a, n);
}

/* 标题栏：关闭控件热区（frame 内坐标，避开 client 绝对坐标的 28px 偏移陷阱）。 */
#define MING_TB_CLOSE_SIZE   20
#define MING_TB_CLOSE_MARGIN  8

static void titlebar_close_rect(ming_client_t *cl, ming_rect_t *out)
{
    out->w = MING_TB_CLOSE_SIZE;
    out->h = MING_TB_CLOSE_SIZE;
    out->x = MING_FRAME_LEFT + cl->client_geom.w + MING_FRAME_RIGHT
             - MING_TB_CLOSE_MARGIN - MING_TB_CLOSE_SIZE;
    out->y = (MING_FRAME_TOP - MING_TB_CLOSE_SIZE) / 2;
}

/* 契约 §6.1 + ICCCM 4.2.8（DE-MING-2650 P2-4）：关闭请求必须按客户端能力分派。
 *
 *   A) WM_PROTOCOLS 含 WM_DELETE_WINDOW → 发 ClientMessage，客户端自己保存退出。
 *   B) 未声明 → **不发** ClientMessage（发了也是被静默忽略，用户看到"点了没反应"），
 *      改用 xcb_kill_client() 兜底：ICCCM 允许的"最后手段"，会直接断开该客户端的
 *      X 连接，客户端**没有机会保存**。日志里显式标注 killed=1 便于事后排查
 *      "为什么这个程序是被强杀的"。
 *
 * 调用后 cl 可能已被 kill 触发的 DestroyNotify 回收，本函数不再解引用 cl。
 * 返回 true = 走了优雅路径（发了 ClientMessage）；false = 走了 kill_client 兜底。 */
static bool send_wm_delete(ming_wm_t *wm, ming_client_t *cl, uint32_t timestamp)
{
    xcb_client_message_event_t del;
    xcb_window_t win;

    if (cl == NULL) {
        return false;
    }
    win = cl->win;

    if (!client_declares_delete(wm, win)) {
        /* ICCCM 4.2.8 最后手段：老式程序不认 WM_DELETE_WINDOW，只能杀连接。
         * 注意这会让客户端丢失未保存数据 —— 因此日志必须留痕（killed=1）。 */
        printf("[ming-wm] event=close-unsupported detail=client has no WM_DELETE_WINDOW "
               "win=0x%08x action=kill_client killed=1 note=no-save-chance\n", win);
        fflush(stdout);
        xcb_kill_client(wm->c, win);
        xcb_flush(wm->c);
        return false;
    }

    memset(&del, 0, sizeof(del));
    del.response_type = XCB_CLIENT_MESSAGE;
    del.format = 32u;
    del.window = win;
    del.type = wm->atoms.v[MING_ATOM_WM_PROTOCOLS];
    del.data.data32[0] = wm->atoms.v[MING_ATOM_WM_DELETE_WINDOW];
    del.data.data32[1] = timestamp != 0u ? timestamp : XCB_CURRENT_TIME;
    xcb_send_event(wm->c, 0, win, 0u, (const char *)&del);
    xcb_flush(wm->c);
    return true;
}

/* 标题栏文字渲染器（DE-MING-2650 P1-4）。进程级单例：一个 glyphset + 字体
 * face 集合，所有窗口共用；NULL = 文字渲染不可用（标题栏只画背景与按钮）。 */
static ming_text_renderer_t *g_title_text = NULL;

static void titlebar_redraw(ming_wm_t *wm, ming_client_t *cl)
{
    xcb_gcontext_t gc;
    ming_rect_t r;
    uint32_t v;
    xcb_rectangle_t bar, btn;

    if (cl->frame == XCB_WINDOW_NONE) {
        return;
    }
    titlebar_close_rect(cl, &r);
    gc = xcb_generate_id(wm->c);
    v = 0x2e3440u;
    xcb_create_gc(wm->c, gc, cl->frame, XCB_GC_FOREGROUND, &v);

    bar.x = 0; bar.y = 0;
    bar.width = (uint16_t)(MING_FRAME_LEFT + cl->client_geom.w + MING_FRAME_RIGHT);
    bar.height = MING_FRAME_TOP;
    xcb_poly_fill_rectangle(wm->c, cl->frame, gc, 1, &bar);

    v = cl->close_hover ? 0xbf616au : 0x88c0d0u;
    xcb_change_gc(wm->c, gc, XCB_GC_FOREGROUND, &v);
    btn.x = (int16_t)r.x; btn.y = (int16_t)r.y;
    btn.width = (uint16_t)r.w; btn.height = (uint16_t)r.h;
    xcb_poly_fill_rectangle(wm->c, cl->frame, gc, 1, &btn);

    xcb_free_gc(wm->c, gc);

    /* 标题文字：背景与关闭按钮画完再画，否则会被后面的 fill 覆盖。
     * 宽度预算 = 标题栏宽 - 左内边距 - 关闭按钮 - 间隙；超长由
     * ming_text_draw 内部截断加省略号，绝不溢出到按钮上。 */
    if (g_title_text != NULL) {
        char title[MING_TB_TITLE_MAX];
        int32_t avail = (int32_t)bar.width - MING_TB_TEXT_PAD
                        - MING_TB_CLOSE_MARGIN - MING_TB_CLOSE_SIZE - MING_TB_TEXT_GAP;

        if (avail > 0
            && ming_window_title(wm->c, cl->win,
                                 wm->atoms.v[MING_ATOM_NET_WM_NAME],
                                 wm->atoms.v[MING_ATOM_UTF8_STRING],
                                 title, sizeof(title))) {
            uint32_t colour = (wm->active == cl->win || cl->focused)
                              ? MING_TB_TEXT_FOCUSED : MING_TB_TEXT_UNFOCUSED;
            (void)ming_text_draw(g_title_text, cl->frame,
                                 (int16_t)MING_TB_TEXT_PAD,
                                 ming_text_baseline(g_title_text, MING_FRAME_TOP),
                                 (uint32_t)avail, title, colour);
        }
    }
    xcb_flush(wm->c);
}

static bool titlebar_handle_button(ming_wm_t *wm, ming_client_t *cl,
                                   int16_t px, int16_t py)
{
    ming_rect_t r;
    titlebar_close_rect(cl, &r);
    if (px >= r.x && px < r.x + r.w && py >= r.y && py < r.y + r.h) {
        /* 分派结果已在 send_wm_delete 内记录（graceful / kill_client）。 */
        bool graceful = send_wm_delete(wm, cl, XCB_CURRENT_TIME);
        printf("[ming-wm] titlebar close clicked 0x%08x path=%s\n", cl->win,
               graceful ? "wm-delete-window" : "kill-client");
        fflush(stdout);
        return true;
    }
    return false;
}

/* 焦点变化后重画**所有**标题栏：焦点/非焦点用不同文字颜色，
 * 只重画新的焦点窗口会留下旧窗口的"看起来还是焦点"的假象。 */
static void titlebar_redraw_all(ming_wm_t *wm)
{
    ming_client_t *it;

    for (it = wm->clients; it != NULL; it = it->next) {
        if (it->frame != XCB_WINDOW_NONE && it->mapped) {
            titlebar_redraw(wm, it);
        }
    }
}

/* ------------------------------------------------------ 显示器 §9（P1-7） */

/* 前向声明：热插拔后要重算全屏窗口几何（定义在全屏序列之后）。 */
static void fullscreen_enter(ming_wm_t *wm, ming_client_t *cl);
static void fullscreen_leave(ming_wm_t *wm, ming_client_t *cl);
static void apply_maximized(ming_wm_t *wm, ming_client_t *cl);
static void titlebar_redraw(ming_wm_t *wm, ming_client_t *cl);

/* 取窗口所在显示器的矩形。monitor_index 越界时（热插拔把屏拿掉了）钳到 0，
 * 并且顺手把 cl 的字段改回合法值 —— 否则每次几何计算都要重新钳一遍。 */
static const ming_rect_t *client_monitor(ming_wm_t *wm, ming_client_t *cl)
{
    if (wm->monitor_count == 0u) {
        return &wm->monitor;      /* 理论上不会发生（枚举至少 1 个） */
    }
    if (cl->monitor_index < 0 || (size_t)cl->monitor_index >= wm->monitor_count) {
        cl->monitor_index = 0;
    }
    return &wm->monitors[cl->monitor_index];
}

/* 按窗口当前几何重算归属（manage 时 + 窗口移动后调用）。 */
static void client_update_monitor(ming_wm_t *wm, ming_client_t *cl)
{
    cl->monitor_index = ming_monitor_for_rect(&cl->client_geom, wm->monitors,
                                              wm->monitor_count);
}

/* 重新枚举显示器。返回 true 表示"显示器布局变了"（数量或任一矩形不同）。
 *
 * 契约 §9 热插拔三件事：
 *   1) 窗口 monitor_index 越界 → 钳到 0（由 client_monitor 兜底）；
 *   2) 已有全屏窗口不能突然跨屏 → 按新布局重算它的几何；
 *   3) _NET_WORKAREA/_NET_DESKTOP_GEOMETRY 语义不变（ADR-04，只描述主显示器），
 *      但主显示器本身变了就要重发属性。
 */
static bool monitors_refresh(ming_wm_t *wm)
{
    ming_rect_t fresh[MING_MAX_MONITORS];
    size_t n;
    size_t i;
    bool changed = false;

    memset(fresh, 0, sizeof(fresh));
    n = ming_monitors_query(wm->c, wm->root, wm->screen, true, fresh, MING_MAX_MONITORS);
    if (n == 0u) {
        /* 枚举彻底失败：保留旧列表（比清空安全 —— 清空会让全屏窗口变 0x0）。 */
        return false;
    }

    if (n != wm->monitor_count) {
        changed = true;
    } else {
        for (i = 0u; i < n; i++) {
            if (fresh[i].x != wm->monitors[i].x || fresh[i].y != wm->monitors[i].y
                || fresh[i].w != wm->monitors[i].w || fresh[i].h != wm->monitors[i].h) {
                changed = true;
                break;
            }
        }
    }
    memcpy(wm->monitors, fresh, n * sizeof(fresh[0]));
    wm->monitor_count = n;
    wm->monitor = wm->monitors[0];   /* EWMH 属性仍只看主显示器（ADR-04） */
    wm->workarea = geometry_workarea(&wm->monitor, NULL, 0u);
    return changed;
}

/* 显示器布局变化后的几何重算（契约 §9 热插拔）。
 *
 * 关键：**已经全屏的窗口按新布局重新铺**，而不是让它保持旧矩形。
 * 旧矩形在 --delmonitor 之后可能指向一块已经不存在的屏（窗口悬空、跨屏），
 * 这正是任务书里"不要让已有的全屏窗口突然跨屏"要防的。 */
static void monitors_apply_layout_change(ming_wm_t *wm)
{
    ming_client_t *it;

    for (it = wm->clients; it != NULL; it = it->next) {
        int before = it->monitor_index;
        const ming_rect_t *mon;

        client_update_monitor(wm, it);   /* 按新布局重算归属 */
        mon = client_monitor(wm, it);

        if (it->fullscreen) {
            /* 全屏窗口：直接按新屏铺满。不重进 fullscreen_enter ——
             * 那会覆盖 saved_geom 快照（窗口退出全屏后就回不到原位置了）。 */
            ming_rect_t target = geometry_fullscreen_rect(mon);
            uint32_t vals[4];

            vals[0] = (uint32_t)target.x;
            vals[1] = (uint32_t)target.y;
            vals[2] = (uint32_t)target.w;
            vals[3] = (uint32_t)target.h;
            if (it->frame != XCB_WINDOW_NONE) {
                xcb_configure_window(wm->c, it->frame,
                                     XCB_CONFIG_WINDOW_X | XCB_CONFIG_WINDOW_Y
                                     | XCB_CONFIG_WINDOW_WIDTH | XCB_CONFIG_WINDOW_HEIGHT,
                                     vals);
            }
            xcb_configure_window(wm->c, it->win,
                                 XCB_CONFIG_WINDOW_X | XCB_CONFIG_WINDOW_Y
                                 | XCB_CONFIG_WINDOW_WIDTH | XCB_CONFIG_WINDOW_HEIGHT, vals);
            it->client_geom = target;
            if (it->frame != XCB_WINDOW_NONE) {
                composite_update_window(wm->c, it->frame, &target, it->mapped, true);
            }
            printf("[ming-wm] monitors: refit fullscreen 0x%08x -> %dx%d+%d+%d\n",
                   it->win, target.w, target.h, target.x, target.y);
        } else if (it->maximized_v || it->maximized_h) {
            /* 最大化窗口：按新屏重算（apply_maximized 内部取 client_monitor）。 */
            apply_maximized(wm, it);
            printf("[ming-wm] monitors: refit maximized 0x%08x -> %dx%d+%d+%d\n",
                   it->win, it->client_geom.w, it->client_geom.h,
                   it->client_geom.x, it->client_geom.y);
        } else if (before != it->monitor_index) {
            /* 普通窗口：归属变了但几何不动（不擅自搬用户的窗口）。
             * 只要保证它不会完全落在已消失的那块屏外即可。 */
            ming_rect_t clamped = geometry_clamp_to_screen(&it->client_geom, mon);
            if (clamped.x != it->client_geom.x || clamped.y != it->client_geom.y
                || clamped.w != it->client_geom.w || clamped.h != it->client_geom.h) {
                ming_rect_t fg;
                uint32_t ff[4];
                uint32_t cw[2];

                it->client_geom = clamped;
                fg = geometry_frame_rect(&it->client_geom, MING_FRAME_LEFT,
                                         MING_FRAME_RIGHT, MING_FRAME_TOP,
                                         MING_FRAME_BOTTOM);
                ff[0] = (uint32_t)fg.x; ff[1] = (uint32_t)fg.y;
                ff[2] = (uint32_t)fg.w; ff[3] = (uint32_t)fg.h;
                if (it->frame != XCB_WINDOW_NONE) {
                    xcb_configure_window(wm->c, it->frame,
                                         XCB_CONFIG_WINDOW_X | XCB_CONFIG_WINDOW_Y
                                         | XCB_CONFIG_WINDOW_WIDTH | XCB_CONFIG_WINDOW_HEIGHT,
                                         ff);
                }
                cw[0] = (uint32_t)it->client_geom.w;
                cw[1] = (uint32_t)it->client_geom.h;
                xcb_configure_window(wm->c, it->win,
                                     XCB_CONFIG_WINDOW_WIDTH | XCB_CONFIG_WINDOW_HEIGHT, cw);
                printf("[ming-wm] monitors: clamp 0x%08x -> %dx%d+%d+%d\n",
                       it->win, it->client_geom.w, it->client_geom.h,
                       it->client_geom.x, it->client_geom.y);
            }
        }
    }
    /* ADR-04：workarea/desktop-geometry 仍只描述主显示器，但主显示器变了要重发。 */
    publish_workarea(wm);
    publish_desktop_props(wm);
    titlebar_redraw_all(wm);
    xcb_flush(wm->c);
}

/* ---------------------------------------------------------- 全屏序列 §8.2 */

/* 契约 §8.2：12 步进入序列，顺序不可交换。 */
static void fullscreen_enter(ming_wm_t *wm, ming_client_t *cl)
{
    uint32_t extents_zero[4] = { 0u, 0u, 0u, 0u };
    ming_rect_t target;
    uint32_t vals[4];
    xcb_atom_t state;

    if (cl->fullscreen) {
        return;   /* §8.5：重复进入幂等，不覆盖快照 */
    }
    /* 1) 记录快照 */
    cl->saved_geom = cl->client_geom;
    cl->fullscreen = true;
    cl->hidden = false;

    /* 2) 目标矩形 = **窗口所在显示器**的完整矩形（不扣 strut/dock）。
     * 契约 §8.3：只覆盖窗口所在的那一块屏，其它屏的窗口和 dock 不受影响。
     * 归属在 manage 时按中心点定过，这里重新算一次 —— 窗口可能在进入全屏
     * 之前被移动到了另一块屏（"移动到另一块屏后再全屏必须按新的那块屏"）。 */
    client_update_monitor(wm, cl);
    target = geometry_fullscreen_rect(client_monitor(wm, cl));

    /* 3) 保留 MAXIMIZED 原子（不生效）——本 M1 不改动其值 */

    /* 4) 先写 frame extents = 0（在 resize 之前） */
    ewmh_set_cardinal_list(wm->c, cl->win, wm->atoms.v[MING_ATOM_NET_FRAME_EXTENTS],
                           extents_zero, 4u);

    /* 5) 再改几何 */
    vals[0] = (uint32_t)target.x;
    vals[1] = (uint32_t)target.y;
    vals[2] = (uint32_t)target.w;
    vals[3] = (uint32_t)target.h;
    if (cl->frame != XCB_WINDOW_NONE) {
        xcb_configure_window(wm->c, cl->frame,
                             XCB_CONFIG_WINDOW_X | XCB_CONFIG_WINDOW_Y
                             | XCB_CONFIG_WINDOW_WIDTH | XCB_CONFIG_WINDOW_HEIGHT, vals);
        /* client 在 frame 内的位置也要归零：extents 已写 0，client 若还停在
         * 旧的 (left, top) 偏移上，屏幕绝对坐标就会差 (1, 28)（实测 bug01），
         * xwininfo 读出 1280x800+1+28 而不是 +0+0。
         *
         * P1-7 修正：client 此刻 reparent 在 frame 里，它的 x/y 是**相对 frame**
         * 的。以前直接写屏幕绝对坐标是对的，只因为目标恒为 +0+0 —— 单屏下
         * 两者恰好相等。多屏后右屏目标是 +1280+0，再写绝对坐标就会让 client
         * 在 frame 内偏移 1280px（窗口内容跑到屏外）。正确值是 frame 内的 (0,0)：
         * frame 已经在 target 位置，client 填满它。 */
        {
            uint32_t inner[2] = { 0u, 0u };
            uint32_t size[2] = { (uint32_t)target.w, (uint32_t)target.h };
            xcb_configure_window(wm->c, cl->win,
                                 XCB_CONFIG_WINDOW_X | XCB_CONFIG_WINDOW_Y, inner);
            xcb_configure_window(wm->c, cl->win,
                                 XCB_CONFIG_WINDOW_WIDTH | XCB_CONFIG_WINDOW_HEIGHT, size);
        }
    } else {
        /* CSD：没有 frame，client 直接挂在 root 上 → 用屏幕绝对坐标。 */
        xcb_configure_window(wm->c, cl->win,
                             XCB_CONFIG_WINDOW_X | XCB_CONFIG_WINDOW_Y
                             | XCB_CONFIG_WINDOW_WIDTH | XCB_CONFIG_WINDOW_HEIGHT, vals);
    }
    cl->client_geom = target;

    /* 6) 最后写状态原子（整体替换） */
    state = wm->atoms.v[MING_ATOM_NET_WM_STATE_FULLSCREEN];
    ewmh_set_atom_list(wm->c, cl->win, wm->atoms.v[MING_ATOM_NET_WM_STATE], &state, 1u);

    /* 7) _NET_WORKAREA 不变（契约明确要求） */
    /* 8) dock/顶栏引用计数 +1（M1：计数维护，SHELL 通知在 M2 接 D-Bus） */
    wm->fullscreen_refcount++;

    /* 10) 写 _NET_WM_ALLOWED_ACTIONS（移除 RESIZE/MAXIMIZE_*，保留 FS/CLOSE/MINIMIZE） */
    {
        xcb_atom_t actions[4];
        actions[0] = wm->atoms.v[MING_ATOM_NET_WM_ACTION_FULLSCREEN];
        actions[1] = wm->atoms.v[MING_ATOM_NET_WM_ACTION_CLOSE];
        actions[2] = wm->atoms.v[MING_ATOM_NET_WM_ACTION_MINIMIZE];
        actions[3] = wm->atoms.v[MING_ATOM_NET_WM_ACTION_CHANGE_DESKTOP];
        ewmh_set_atom_list(wm->c, cl->win, wm->atoms.v[MING_ATOM_NET_WM_ALLOWED_ACTIONS],
                           actions, 4u);
    }
    /* 12) 焦点 + FULLSCREEN_GRACE（grace 由 mapped_at_ms 之后的 ping 判定跳过） */
    wm->active = cl->win;
    publish_active(wm);
    titlebar_redraw_all(wm);   /* 焦点颜色跟着变（全屏窗口无标题栏，其余要重画） */
    /* 契约 §8.2 步骤 9：全屏窗口跳过装饰 → 合成器切直接 blit 路径。
     * 全屏时 frame 与 client 同矩形（extents=0）。 */
    composite_update_window(wm->c, cl->frame, &target, cl->mapped, true);
    composite_notify_fullscreen(true);
    printf("[ming-wm] fullscreen enter 0x%08x -> %dx%d+%d+%d refcount=%u\n",
           cl->win, target.w, target.h, target.x, target.y, wm->fullscreen_refcount);
    fflush(stdout);
}

/* 契约 §8.4：9 步退出序列，顺序不可交换。 */
static void fullscreen_leave(ming_wm_t *wm, ming_client_t *cl)
{
    uint32_t vals[4];

    if (!cl->fullscreen) {
        return;
    }
    /* 1) 先从状态里移除 FULLSCREEN */
    ewmh_set_atom_list(wm->c, cl->win, wm->atoms.v[MING_ATOM_NET_WM_STATE], NULL, 0u);
    cl->fullscreen = false;

    /* 2) 恢复 frame extents（必须在 resize 之前） */
    ewmh_set_cardinal_list(wm->c, cl->win, wm->atoms.v[MING_ATOM_NET_FRAME_EXTENTS],
                           cl->saved_extents, 4u);

    /* 3) 恢复几何 */
    vals[0] = (uint32_t)cl->saved_geom.x;
    vals[1] = (uint32_t)cl->saved_geom.y;
    vals[2] = (uint32_t)cl->saved_geom.w;
    vals[3] = (uint32_t)cl->saved_geom.h;
    if (cl->frame != XCB_WINDOW_NONE) {
        xcb_configure_window(wm->c, cl->frame,
                             XCB_CONFIG_WINDOW_X | XCB_CONFIG_WINDOW_Y
                             | XCB_CONFIG_WINDOW_WIDTH | XCB_CONFIG_WINDOW_HEIGHT, vals);
        /* client 仍在 frame 里 → 位置是**相对 frame**的。frame 已按 saved_geom
         * 摆好，client 回到 frame 内的装饰偏移 (left, top)，尺寸取 saved_geom。
         * （以前这里写屏幕绝对坐标，单屏 +0+0 时恰好蒙对，多屏就错位。） */
        {
            uint32_t inner[2] = { (uint32_t)MING_FRAME_LEFT, (uint32_t)MING_FRAME_TOP };
            uint32_t size[2] = { (uint32_t)cl->saved_geom.w, (uint32_t)cl->saved_geom.h };
            xcb_configure_window(wm->c, cl->win,
                                 XCB_CONFIG_WINDOW_X | XCB_CONFIG_WINDOW_Y, inner);
            xcb_configure_window(wm->c, cl->win,
                                 XCB_CONFIG_WINDOW_WIDTH | XCB_CONFIG_WINDOW_HEIGHT, size);
        }
    } else {
        /* CSD：client 挂在 root 上 → 屏幕绝对坐标。 */
        xcb_configure_window(wm->c, cl->win,
                             XCB_CONFIG_WINDOW_X | XCB_CONFIG_WINDOW_Y
                             | XCB_CONFIG_WINDOW_WIDTH | XCB_CONFIG_WINDOW_HEIGHT, vals);
    }
    cl->client_geom = cl->saved_geom;
    /* 退出全屏后归属可能变了（窗口回到别的屏上）→ 重算。 */
    client_update_monitor(wm, cl);

    /* 5) 恢复 allowed actions（M1：恢复为完整集合） */
    {
        xcb_atom_t actions[5];
        actions[0] = wm->atoms.v[MING_ATOM_NET_WM_ACTION_MOVE];
        actions[1] = wm->atoms.v[MING_ATOM_NET_WM_ACTION_RESIZE];
        actions[2] = wm->atoms.v[MING_ATOM_NET_WM_ACTION_MINIMIZE];
        actions[3] = wm->atoms.v[MING_ATOM_NET_WM_ACTION_FULLSCREEN];
        actions[4] = wm->atoms.v[MING_ATOM_NET_WM_ACTION_CLOSE];
        ewmh_set_atom_list(wm->c, cl->win, wm->atoms.v[MING_ATOM_NET_WM_ALLOWED_ACTIONS],
                           actions, 5u);
    }
    /* 7) dock 引用计数减 1，归零恢复 */
    if (wm->fullscreen_refcount > 0u) {
        wm->fullscreen_refcount--;
    }
    /* 契约 §8.4 步骤 8：恢复合成器装饰（回到 alpha 合成路径）。 */
    if (cl->frame != XCB_WINDOW_NONE) {
        ming_rect_t tr;
        client_top_rect(cl, &tr);
        composite_update_window(wm->c, cl->frame, &tr, cl->mapped, false);
    }
    composite_notify_fullscreen(false);
    printf("[ming-wm] fullscreen leave 0x%08x -> %dx%d+%d+%d refcount=%u\n",
           cl->win, cl->saved_geom.w, cl->saved_geom.h,
           cl->saved_geom.x, cl->saved_geom.y, wm->fullscreen_refcount);
    fflush(stdout);
}

/* ------------------------------------------------------- 最大化（P1-7） */

/* 契约 §8.3 的同一条规则也适用于最大化：铺满**窗口所在的那块屏**，
 * 而不是整个 X screen（否则双屏用户的窗口会横跨两块屏）。
 *
 * 与全屏的区别：最大化保留装饰（标题栏还在），并且扣掉 workarea 的 strut
 * 是不做的 —— ADR-04 明确 workarea 只描述主显示器，用它去算副屏的最大化
 * 矩形会把副屏裁错。这里统一用显示器完整矩形减去装饰厚度。 */
static void apply_maximized(ming_wm_t *wm, ming_client_t *cl)
{
    const ming_rect_t *mon = client_monitor(wm, cl);
    ming_rect_t want;
    ming_rect_t fg;
    uint32_t ff[4];
    uint32_t cw[2];

    if (!cl->maximized_v && !cl->maximized_h) {
        return;
    }
    /* 单轴最大化：另一个轴保持当前尺寸/位置。 */
    want = cl->client_geom;
    if (cl->maximized_h) {
        want.w = mon->w;
    }
    if (cl->maximized_v) {
        want.h = mon->h;
    }
    /* 扣掉装饰：frame 比 client 大 (left+right, top+bottom)。
     * 要让 **frame** 恰好等于显示器矩形（而不是 client 等于），
     * client 就得同时内缩尺寸**和原点**：
     *   frame.x = client.x - left = mon.x  →  client.x = mon.x + left
     *   frame.w = client.w + left + right = mon.w  →  client.w = mon.w - left - right
     * 只扣尺寸不内缩原点会让 frame 跑到 mon.x-1 / mon.y-28（实测 +1279-28）。 */
    if (cl->frame != XCB_WINDOW_NONE) {
        if (cl->maximized_h) {
            want.x = mon->x + (int32_t)MING_FRAME_LEFT;
            want.w -= (int32_t)(MING_FRAME_LEFT + MING_FRAME_RIGHT);
        }
        if (cl->maximized_v) {
            want.y = mon->y + (int32_t)MING_FRAME_TOP;
            want.h -= (int32_t)(MING_FRAME_TOP + MING_FRAME_BOTTOM);
        }
    } else {
        /* CSD：没有 frame，client 自己就是顶层 → 直接用显示器矩形。 */
        if (cl->maximized_h) { want.x = mon->x; }
        if (cl->maximized_v) { want.y = mon->y; }
    }
    if (want.w < 1) { want.w = 1; }
    if (want.h < 1) { want.h = 1; }

    cl->client_geom = want;
    fg = geometry_frame_rect(&cl->client_geom, MING_FRAME_LEFT, MING_FRAME_RIGHT,
                             MING_FRAME_TOP, MING_FRAME_BOTTOM);
    ff[0] = (uint32_t)fg.x; ff[1] = (uint32_t)fg.y;
    ff[2] = (uint32_t)fg.w; ff[3] = (uint32_t)fg.h;
    if (cl->frame != XCB_WINDOW_NONE) {
        xcb_configure_window(wm->c, cl->frame,
                             XCB_CONFIG_WINDOW_X | XCB_CONFIG_WINDOW_Y
                             | XCB_CONFIG_WINDOW_WIDTH | XCB_CONFIG_WINDOW_HEIGHT, ff);
    }
    cw[0] = (uint32_t)cl->client_geom.w;
    cw[1] = (uint32_t)cl->client_geom.h;
    xcb_configure_window(wm->c, cl->win,
                         XCB_CONFIG_WINDOW_WIDTH | XCB_CONFIG_WINDOW_HEIGHT, cw);
    if (cl->frame != XCB_WINDOW_NONE) {
        ming_rect_t tr;
        client_top_rect(cl, &tr);
        composite_update_window(wm->c, cl->frame, &tr, cl->mapped, cl->fullscreen);
        titlebar_redraw(wm, cl);
    }
    printf("[ming-wm] maximize 0x%08x mon=%d -> %dx%d+%d+%d (h=%d v=%d)\n",
           cl->win, cl->monitor_index, cl->client_geom.w, cl->client_geom.h,
           cl->client_geom.x, cl->client_geom.y,
           cl->maximized_h ? 1 : 0, cl->maximized_v ? 1 : 0);
    fflush(stdout);
}

/* 退出最大化：恢复快照（契约 §3：状态与几何必须一起回滚）。 */
static void unmaximize(ming_wm_t *wm, ming_client_t *cl)
{
    ming_rect_t fg;
    uint32_t ff[4];
    uint32_t cw[2];

    cl->client_geom = cl->maximized_saved_geom;
    fg = geometry_frame_rect(&cl->client_geom, MING_FRAME_LEFT, MING_FRAME_RIGHT,
                             MING_FRAME_TOP, MING_FRAME_BOTTOM);
    ff[0] = (uint32_t)fg.x; ff[1] = (uint32_t)fg.y;
    ff[2] = (uint32_t)fg.w; ff[3] = (uint32_t)fg.h;
    if (cl->frame != XCB_WINDOW_NONE) {
        xcb_configure_window(wm->c, cl->frame,
                             XCB_CONFIG_WINDOW_X | XCB_CONFIG_WINDOW_Y
                             | XCB_CONFIG_WINDOW_WIDTH | XCB_CONFIG_WINDOW_HEIGHT, ff);
    }
    cw[0] = (uint32_t)cl->client_geom.w;
    cw[1] = (uint32_t)cl->client_geom.h;
    xcb_configure_window(wm->c, cl->win,
                         XCB_CONFIG_WINDOW_WIDTH | XCB_CONFIG_WINDOW_HEIGHT, cw);
    if (cl->frame != XCB_WINDOW_NONE) {
        ming_rect_t tr;
        client_top_rect(cl, &tr);
        composite_update_window(wm->c, cl->frame, &tr, cl->mapped, cl->fullscreen);
        titlebar_redraw(wm, cl);
    }
    client_update_monitor(wm, cl);
    printf("[ming-wm] unmaximize 0x%08x -> %dx%d+%d+%d\n", cl->win,
           cl->client_geom.w, cl->client_geom.h, cl->client_geom.x, cl->client_geom.y);
    fflush(stdout);
}

/* -------------------------------------------------------- PING 心跳 §7 */

/* 契约 §7.3：发送条件必须全部满足；§7.4 均匀错峰；§7.5 八条硬规则。 */
static void wm_ping_sweep(ming_wm_t *wm)
{
    ming_client_t *it;
    uint64_t now = now_ms();
    uint32_t inflight = 0u;
    bool grab = input_grab_active();

    for (it = wm->clients; it != NULL; it = it->next) {
        if (it->ping_inflight) { inflight++; }
    }
    for (it = wm->clients; it != NULL; it = it->next) {
        ming_ping_t p;
        ming_ping_state_t st;

        memset(&p, 0, sizeof(p));
        p.declares_ping = it->ping_supported;
        p.exempt = client_ping_exempt(wm, it);
        p.ever_replied = it->ping_ever_replied;
        p.missed = it->ping_missed;
        p.mapped_at_ms = it->mapped_at_ms;
        p.last_ping_ms = it->last_ping_ms;
        p.sent_ms = it->ping_sent_ms;
        p.fullscreen = it->fullscreen;
        p.state = it->ping_inflight ? MING_PING_INFLIGHT : MING_PING_IDLE;

        st = ping_tick(&p, now, grab);
        if (p.missed != it->ping_missed || st != p.state) {
            it->ping_inflight = (p.state == MING_PING_INFLIGHT);
            it->ping_ever_replied = p.ever_replied;
            it->ping_missed = p.missed;
            if (p.state == MING_PING_UNSUPPORTED) {
                it->ping_supported = false;
                printf("[ming-wm] ping_unsupported 0x%08x (never replied, %u cycles)\n",
                       it->win, it->ping_missed);
                fflush(stdout);
            } else if (p.state == MING_PING_HUNG) {
                /* 契约 §7.5 规则 4：永不自动 kill */
                printf("[ming-wm] ping hung 0x%08x (user decides; never auto-kill)\n", it->win);
                fflush(stdout);
            }
        }
        if (ping_should_send(&p, now, it->win, grab, inflight)) {
            xcb_client_message_event_t ev;
            memset(&ev, 0, sizeof(ev));
            ev.response_type = XCB_CLIENT_MESSAGE;
            ev.format = 32u;
            ev.window = it->win;
            ev.type = wm->atoms.v[MING_ATOM_WM_PROTOCOLS];
            ev.data.data32[0] = (uint32_t)now;
            ev.data.data32[1] = wm->atoms.v[MING_ATOM_NET_WM_PING];
            ev.data.data32[2] = it->win;
            xcb_send_event(wm->c, 0, it->win, 0u, (const char *)&ev);
            it->ping_inflight = true;
            it->ping_sent_ms = now;
            it->last_ping_ms = now;
            inflight++;
        }
    }
}

/* ------------------------------------------------------------ 事件处理 */

static void handle_map_request(ming_wm_t *wm, xcb_map_request_event_t *ev)
{
    ming_client_t *cl = find_client(wm, ev->window);

    /* 防重入：已管理的窗口**不再 manage**（否则 frame id 递增、无限循环，
     * 实测 xfce4-terminal 循环 4+ 次）。但也不能直接把请求丢掉 ——
     * 客户端自己 unmap 后再 map（GTK 重排、以及 P2-5 要抓的抖动）如果被
     * 静默丢弃，窗口就永久不可见（旧行为的实际后果）。
     * 正确做法：已管理 → 只重新 map 它自己的窗口树，不重建 frame。 */
    if (cl != NULL) {
        if (cl->frame != XCB_WINDOW_NONE) {
            xcb_map_window(wm->c, cl->frame);
        }
        xcb_map_window(wm->c, cl->win);
        xcb_flush(wm->c);
        if (!cl->mapped) {
            cl->mapped = true;
            composite_update_window(wm->c,
                                    cl->frame != XCB_WINDOW_NONE ? cl->frame : cl->win,
                                    &cl->client_geom, true, cl->fullscreen);
        }
        /* 抖动计数只在 unmap 侧做（一次 unmap 就是一轮抖动），这里不计数：
         * 否则"unmap + remap"会被算成 2，一轮就触发，正常程序的一次隐藏
         * 再显示就会被误判成 CSD。 */
        return;
    }
    manage_window(wm, ev->window, true);
}

static void handle_configure_request(ming_wm_t *wm, xcb_configure_request_event_t *ev)
{
    ming_client_t *cl = find_client(wm, ev->window);
    uint32_t vals[7];
    uint16_t mask = 0u;
    unsigned n = 0u;

    if (cl == NULL) {
        /* 未管理窗口（override-redirect）：原样满足请求 */
        if (ev->value_mask & XCB_CONFIG_WINDOW_X)      { vals[n++] = ev->x; mask |= XCB_CONFIG_WINDOW_X; }
        if (ev->value_mask & XCB_CONFIG_WINDOW_Y)      { vals[n++] = ev->y; mask |= XCB_CONFIG_WINDOW_Y; }
        if (ev->value_mask & XCB_CONFIG_WINDOW_WIDTH)  { vals[n++] = ev->width; mask |= XCB_CONFIG_WINDOW_WIDTH; }
        if (ev->value_mask & XCB_CONFIG_WINDOW_HEIGHT) { vals[n++] = ev->height; mask |= XCB_CONFIG_WINDOW_HEIGHT; }
        xcb_configure_window(wm->c, ev->window, mask, vals);
        return;
    }
    /* 契约 §8.3：全屏期间忽略 restack/几何请求（全屏独占显示器） */
    if (cl->fullscreen) {
        return;
    }
    /* 契约：reparent 后客户端会发一次 ConfigureRequest 报告它的真实尺寸。
     * 这一次我们接受并标记 settled，但**不**主动反向 configure 它，
     * 否则形成 655x606 ↔ 975x846 的几何震荡（实测 xfce4-terminal）。 */
    if (!cl->geometry_settled) {
        if (ev->value_mask & XCB_CONFIG_WINDOW_WIDTH) {
            cl->client_geom.w = (int32_t)ev->width;
        }
        if (ev->value_mask & XCB_CONFIG_WINDOW_HEIGHT) {
            cl->client_geom.h = (int32_t)ev->height;
        }
        cl->geometry_settled = true;
        /* 只同步 frame 尺寸，不动客户端 */
        if (cl->frame != XCB_WINDOW_NONE) {
            ming_rect_t fg = geometry_frame_rect(&cl->client_geom, MING_FRAME_LEFT,
                                                 MING_FRAME_RIGHT, MING_FRAME_TOP,
                                                 MING_FRAME_BOTTOM);
            uint32_t ff[2] = { (uint32_t)fg.w, (uint32_t)fg.h };
            xcb_configure_window(wm->c, cl->frame,
                                 XCB_CONFIG_WINDOW_WIDTH | XCB_CONFIG_WINDOW_HEIGHT, ff);
            titlebar_redraw(wm, cl);
        }
        if (cl->frame != XCB_WINDOW_NONE) {
            ming_rect_t tr;
            client_top_rect(cl, &tr);
            composite_update_window(wm->c, cl->frame, &tr, cl->mapped, cl->fullscreen);
        }
        return;
    }
    /* 受管窗口：只改尺寸（位置由 WM 决定），并重算外框 */
    {
        ming_rect_t want = cl->client_geom;
        if (ev->value_mask & XCB_CONFIG_WINDOW_WIDTH)  { want.w = (int32_t)ev->width; }
        if (ev->value_mask & XCB_CONFIG_WINDOW_HEIGHT) { want.h = (int32_t)ev->height; }
        /* 契约 §6.2：应用 min/max/base/resize_inc 约束，避免与客户端的
         * resize increment 打架（xfce4-terminal 是 8x24 / base 15x30）。 */
        {
            {
                xcb_get_property_cookie_t hck = xcb_get_property(
                    wm->c, 0, ev->window, XCB_ATOM_WM_NORMAL_HINTS,
                    XCB_ATOM_WM_SIZE_HINTS, 0u, 18u);
                xcb_get_property_reply_t *hrep = xcb_get_property_reply(wm->c, hck, NULL);
                if (hrep != NULL) {
                    int hn = xcb_get_property_value_length(hrep) / 4;
                    uint32_t *hv = (uint32_t *)xcb_get_property_value(hrep);
                    if (hn >= 18 && hv != NULL) {
                        int32_t mw = (hv[5] > 0 && (hv[0] & 16u)) ? (int32_t)hv[5] : 0;
                        int32_t mh = (hv[6] > 0 && (hv[0] & 16u)) ? (int32_t)hv[6] : 0;
                        int32_t xw = (hv[7] > 0 && (hv[0] & 32u)) ? (int32_t)hv[7] : 0;
                        int32_t xh = (hv[8] > 0 && (hv[0] & 32u)) ? (int32_t)hv[8] : 0;
                        int32_t bw = (hv[9] > 0 && (hv[0] & 64u)) ? (int32_t)hv[9] : 0;
                        int32_t bh = (hv[10] > 0 && (hv[0] & 64u)) ? (int32_t)hv[10] : 0;
                        int32_t iw = (hv[11] > 0 && (hv[0] & 128u)) ? (int32_t)hv[11] : 0;
                        int32_t ih = (hv[12] > 0 && (hv[0] & 128u)) ? (int32_t)hv[12] : 0;
                        geometry_apply_size_hints(&want.w, &want.h, mw, mh, xw, xh,
                                                  bw, bh, iw, ih, 0, 0, 0, 0);
                    }
                    free(hrep);
                }
            }
        }
        /* P1-7：按窗口**所在显示器**约束，而不是主显示器。用 wm->monitor（主屏）
         * 会把右屏的窗口强行拽回左屏 —— 双屏下等于禁用第二块屏。
         * 先按新几何重算归属（窗口可能被 resize/移动到了另一块屏）。 */
        {
            ming_rect_t probe = want;
            cl->monitor_index = ming_monitor_for_rect(&probe, wm->monitors,
                                                      wm->monitor_count);
        }
        want = geometry_clamp_to_screen(&want, client_monitor(wm, cl));
        cl->client_geom = want;
        {
            uint32_t fv[4] = { (uint32_t)cl->client_geom.x, (uint32_t)cl->client_geom.y,
                               (uint32_t)cl->client_geom.w, (uint32_t)cl->client_geom.h };
            ming_rect_t fg = geometry_frame_rect(&cl->client_geom,
                                                 MING_FRAME_LEFT, MING_FRAME_RIGHT,
                                                 MING_FRAME_TOP, MING_FRAME_BOTTOM);
            uint32_t ff[4] = { (uint32_t)fg.x, (uint32_t)fg.y,
                               (uint32_t)fg.w, (uint32_t)fg.h };
            if (cl->frame != XCB_WINDOW_NONE) {
                xcb_configure_window(wm->c, cl->frame,
                                     XCB_CONFIG_WINDOW_X | XCB_CONFIG_WINDOW_Y
                                     | XCB_CONFIG_WINDOW_WIDTH | XCB_CONFIG_WINDOW_HEIGHT, ff);
            }
            xcb_configure_window(wm->c, cl->win,
                                 XCB_CONFIG_WINDOW_WIDTH | XCB_CONFIG_WINDOW_HEIGHT, fv + 2);
            if (cl->frame != XCB_WINDOW_NONE) {
                ming_rect_t tr;
                client_top_rect(cl, &tr);
                composite_update_window(wm->c, cl->frame, &tr,
                                        cl->mapped, cl->fullscreen);
            }
        }
    }
}

/* 契约 §3.0：_NET_WM_STATE 请求（add/remove/toggle，支持双原子事务）。 */
static void handle_wm_state_request(ming_wm_t *wm, xcb_client_message_event_t *ev)
{
    ming_client_t *cl = find_client(wm, ev->window);
    uint32_t action = ev->data.data32[0];
    xcb_atom_t req[2];
    bool *tgt[2] = { NULL, NULL };
    bool want[2] = { false, false };
    int i;

    if (cl == NULL) { return; }
    req[0] = ev->data.data32[1];
    req[1] = ev->data.data32[2];

    for (i = 0; i < 2; i++) {
        if (req[i] == XCB_ATOM_NONE) { continue; }
        if (req[i] == wm->atoms.v[MING_ATOM_NET_WM_STATE_MODAL]) { tgt[i] = &cl->modal; }
        else if (req[i] == wm->atoms.v[MING_ATOM_NET_WM_STATE_STICKY]) { tgt[i] = &cl->sticky; }
        else if (req[i] == wm->atoms.v[MING_ATOM_NET_WM_STATE_MAXIMIZED_VERT]) { tgt[i] = &cl->maximized_v; }
        else if (req[i] == wm->atoms.v[MING_ATOM_NET_WM_STATE_MAXIMIZED_HORZ]) { tgt[i] = &cl->maximized_h; }
        else if (req[i] == wm->atoms.v[MING_ATOM_NET_WM_STATE_SHADED]) { tgt[i] = &cl->shaded; }
        else if (req[i] == wm->atoms.v[MING_ATOM_NET_WM_STATE_SKIP_TASKBAR]) { tgt[i] = &cl->skip_taskbar; }
        else if (req[i] == wm->atoms.v[MING_ATOM_NET_WM_STATE_SKIP_PAGER]) { tgt[i] = &cl->skip_pager; }
        else if (req[i] == wm->atoms.v[MING_ATOM_NET_WM_STATE_HIDDEN]) { tgt[i] = &cl->hidden; }
        else if (req[i] == wm->atoms.v[MING_ATOM_NET_WM_STATE_ABOVE]) { tgt[i] = &cl->above; }
        else if (req[i] == wm->atoms.v[MING_ATOM_NET_WM_STATE_BELOW]) { tgt[i] = &cl->below; }
        else if (req[i] == wm->atoms.v[MING_ATOM_NET_WM_STATE_DEMANDS_ATTENTION]) { tgt[i] = &cl->demands_attention; }
        else if (req[i] == wm->atoms.v[MING_ATOM_NET_WM_STATE_FOCUSED]) { tgt[i] = &cl->focused; }
        else if (req[i] == wm->atoms.v[MING_ATOM_NET_WM_STATE_FULLSCREEN]) {
            bool wf = (action == 1u) ? true : (action == 0u ? false : !cl->fullscreen);
            if (wf && !cl->fullscreen) { fullscreen_enter(wm, cl); }
            else if (!wf && cl->fullscreen) { fullscreen_leave(wm, cl); }
            continue;
        } else { continue; }
        want[i] = (action == 1u) ? true : (action == 0u ? false : !*tgt[i]);
    }
    for (i = 0; i < 2; i++) {
        if (tgt[i] != NULL) { *tgt[i] = want[i]; }
    }
    /* P1-7：最大化必须真的改几何（以前只翻状态位，窗口尺寸不变 —— 双屏下
     * 这条路径等于什么都没做）。先拍快照再应用；退出时回滚。
     * 全屏优先：全屏期间忽略最大化请求（契约 §8.5 状态互斥）。 */
    {
        bool was_max = (cl->maximized_v || cl->maximized_h);
        bool now_max = (cl->maximized_v || cl->maximized_h);

        if (!cl->fullscreen) {
            if (now_max && !was_max) {
                cl->maximized_saved_geom = cl->client_geom;
                client_update_monitor(wm, cl);
                apply_maximized(wm, cl);
            } else if (now_max && was_max) {
                client_update_monitor(wm, cl);
                apply_maximized(wm, cl);
            } else if (!now_max && was_max) {
                unmaximize(wm, cl);
            }
        }
    }
    /* 契约 §3.2：STICKY ↔ _NET_WM_DESKTOP == 0xFFFFFFFF 同步 */
    if (cl->sticky) {
        ewmh_set_cardinal(wm->c, cl->win, wm->atoms.v[MING_ATOM_NET_WM_DESKTOP], 0xFFFFFFFFu);
        cl->desktop = 0xFFFFFFFFu;
    } else if (cl->desktop == 0xFFFFFFFFu) {
        ewmh_set_cardinal(wm->c, cl->win, wm->atoms.v[MING_ATOM_NET_WM_DESKTOP], wm->current_desktop);
        cl->desktop = wm->current_desktop;
    }
    publish_wm_state(wm, cl);
    publish_allowed_actions(wm, cl);
    titlebar_redraw(wm, cl);
    xcb_flush(wm->c);
}

/* 契约 §7.2 步骤 3：客户端回显 ping → 清除计时器。 */
static void handle_ping_reply(ming_wm_t *wm, xcb_client_message_event_t *ev)
{
    ming_client_t *cl;

    if (ev->data.data32[1] != wm->atoms.v[MING_ATOM_NET_WM_PING]) {
        return;
    }
    cl = find_client(wm, ev->window);
    if (cl == NULL) {
        return;
    }
    cl->ping_inflight = false;
    cl->ping_ever_replied = true;
    cl->ping_missed = 0u;
}

static void handle_client_message(ming_wm_t *wm, xcb_client_message_event_t *ev)
{
    if (ev->type == wm->atoms.v[MING_ATOM_NET_WM_STATE]) {
        handle_wm_state_request(wm, ev);
    } else if (ev->type == wm->atoms.v[MING_ATOM_NET_WM_PING]) {
        handle_ping_reply(wm, ev);
    } else if (ev->type == wm->atoms.v[MING_ATOM_NET_ACTIVE_WINDOW]) {
        ming_client_t *cl = find_client(wm, ev->window);
        if (cl != NULL) {
            bool changed = (wm->active != cl->win);
            wm->active = cl->win;
            xcb_set_input_focus(wm->c, XCB_INPUT_FOCUS_POINTER_ROOT, cl->win,
                                XCB_CURRENT_TIME);
            publish_active(wm);
            if (changed) { titlebar_redraw_all(wm); }
        }
    } else if (ev->type == wm->atoms.v[MING_ATOM_NET_MOVERESIZE_WINDOW]) {
        ming_client_t *cl = find_client(wm, ev->window);
        if (cl != NULL && !cl->fullscreen && !cl->maximized_v && !cl->maximized_h) {
            uint32_t fl = ev->data.data32[0];
            ming_rect_t want = cl->client_geom;
            if (fl & (1u << 8))  { want.x = (int32_t)ev->data.data32[1]; }
            if (fl & (1u << 9))  { want.y = (int32_t)ev->data.data32[2]; }
            if (fl & (1u << 10)) { want.w = (int32_t)ev->data.data32[3]; }
            if (fl & (1u << 11)) { want.h = (int32_t)ev->data.data32[4]; }
            cl->client_geom = want;
            if (cl->frame != XCB_WINDOW_NONE) {
                ming_rect_t fg = geometry_frame_rect(&want, MING_FRAME_LEFT, MING_FRAME_RIGHT,
                                                     MING_FRAME_TOP, MING_FRAME_BOTTOM);
                uint32_t ff[4] = { (uint32_t)fg.x, (uint32_t)fg.y,
                                   (uint32_t)fg.w, (uint32_t)fg.h };
                xcb_configure_window(wm->c, cl->frame,
                                     XCB_CONFIG_WINDOW_X | XCB_CONFIG_WINDOW_Y
                                     | XCB_CONFIG_WINDOW_WIDTH | XCB_CONFIG_WINDOW_HEIGHT, ff);
                xcb_configure_window(wm->c, cl->win,
                                     XCB_CONFIG_WINDOW_WIDTH | XCB_CONFIG_WINDOW_HEIGHT, ff + 2);
                titlebar_redraw(wm, cl);
                composite_update_window(wm->c, cl->frame, &fg,
                                        cl->mapped, cl->fullscreen);
            }
        }
    } else if (ev->type == wm->atoms.v[MING_ATOM_NET_CLOSE_WINDOW]) {
        ming_client_t *cl = find_client(wm, ev->window);
        if (cl != NULL) {
            /* 日志按实际路径措辞：未声明 WM_DELETE_WINDOW 的客户端走 kill_client，
             * 此时再写 "-> WM_DELETE_WINDOW" 会误导事后排查（P2-4）。 */
            bool graceful = send_wm_delete(wm, cl, ev->data.data32[0]);
            printf("[ming-wm] _NET_CLOSE_WINDOW -> %s 0x%08x\n",
                   graceful ? "WM_DELETE_WINDOW" : "kill_client", cl->win);
            fflush(stdout);
        }
    } else if (ev->type == wm->atoms.v[MING_ATOM_NET_REQUEST_FRAME_EXTENTS]) {
        /* 契约 §5.12：必须响应未映射窗口，同步写 */
        uint32_t extents[4] = { MING_FRAME_LEFT, MING_FRAME_RIGHT,
                                MING_FRAME_TOP, MING_FRAME_BOTTOM };
        ewmh_set_cardinal_list(wm->c, ev->window,
                               wm->atoms.v[MING_ATOM_NET_FRAME_EXTENTS], extents, 4u);
        xcb_flush(wm->c);
    }
}

int wm_run(xcb_connection_t *c, const ming_atoms_t *atoms, bool replace)
{
    ming_wm_t wm;
    xcb_screen_iterator_t iter;
    xcb_void_cookie_t ck;
    xcb_generic_error_t *err = NULL;
    uint32_t mask;
    uint32_t vals[2];
    uint32_t supported_check_data[1];

    if (c == NULL || atoms == NULL) {
        return MING_WM_EXIT_X_ERROR;
    }
    memset(&wm, 0, sizeof(wm));
    wm.c = c;
    wm.atoms = *atoms;
    wm.replace = replace;
    wm.ndesktops = MING_DEFAULT_DESKTOPS;
    wm.current_desktop = 0u;
    wm.active = XCB_WINDOW_NONE;
    wm.fullscreen_refcount = 0u;

    iter = xcb_setup_roots_iterator(xcb_get_setup(c));
    if (iter.rem == 0) {
        return MING_WM_EXIT_NO_DISPLAY;
    }
    wm.screen = iter.data;
    wm.root = wm.screen->root;
    /* P1-7 契约 §9：先枚举显示器，再算 workarea。
     * 单屏时 monitors[0] == 整个 screen，行为与 P1-7 之前完全一致（退化保证）。 */
    {
        const xcb_query_extension_reply_t *rrext = xcb_get_extension_data(c, &xcb_randr_id);
        wm.randr_available = (rrext != NULL && rrext->present);
        wm.randr_event_base = wm.randr_available ? rrext->first_event : 0u;
        if (wm.randr_available) {
            /* 订阅热插拔：ScreenChangeNotify 是 RandR 的 1 号事件。 */
            xcb_randr_select_input(c, wm.root, XCB_RANDR_NOTIFY_MASK_SCREEN_CHANGE);
        }
        wm.monitor_count = ming_monitors_query(c, wm.root, wm.screen, true,
                                               wm.monitors, MING_MAX_MONITORS);
        if (wm.monitor_count == 0u) {
            /* 枚举函数保证 >= 1，这里是双保险：绝不留下 0 个显示器。 */
            wm.monitors[0].x = 0;
            wm.monitors[0].y = 0;
            wm.monitors[0].w = (int32_t)wm.screen->width_in_pixels;
            wm.monitors[0].h = (int32_t)wm.screen->height_in_pixels;
            wm.monitor_count = 1u;
        }
        ming_monitor_log(wm.monitors, wm.monitor_count);
    }
    wm.monitor = wm.monitors[0];   /* ADR-04：EWMH 属性只描述主显示器 */
    wm.workarea = geometry_workarea(&wm.monitor, NULL, 0u);

    /* 契约 §1：接管 SubstructureRedirect（已有 WM 时返回 BadAccess） */
    mask = XCB_CW_EVENT_MASK;
    vals[0] = XCB_EVENT_MASK_SUBSTRUCTURE_REDIRECT
              | XCB_EVENT_MASK_SUBSTRUCTURE_NOTIFY
              | XCB_EVENT_MASK_STRUCTURE_NOTIFY
              | XCB_EVENT_MASK_PROPERTY_CHANGE;
    ck = xcb_change_window_attributes_checked(c, wm.root, mask, vals);
    err = xcb_request_check(c, ck);
    if (err != NULL) {
        free(err);
        fprintf(stderr, "[ming-wm] 无法接管 SubstructureRedirect（已有窗口管理器在运行）\n");
        return MING_WM_EXIT_ALREADY_WM;
    }

    /* 契约 §2.10：先建 _NET_SUPPORTING_WM_CHECK，再写 _NET_SUPPORTED */
    {
        xcb_window_t check = xcb_generate_id(c);
        uint32_t v = 1u;
        const char *const wm_name = MING_WM_NAME;
        xcb_create_window(c, XCB_COPY_FROM_PARENT, check, wm.root, -1, -1, 1, 1, 0,
                          XCB_WINDOW_CLASS_INPUT_ONLY, XCB_COPY_FROM_PARENT, 0u, &v);
        /* EWMH：_NET_SUPPORTING_WM_CHECK 的 X 类型必须是 WINDOW，不是 CARDINAL。
         * 写成 CARDINAL 会让 harness / wmctrl -m / 第三方面板读不到 WM 身份。 */
        ewmh_set_window_list(c, wm.root, wm.atoms.v[MING_ATOM_NET_SUPPORTING_WM_CHECK], &check, 1u);
        ewmh_set_window_list(c, check,  wm.atoms.v[MING_ATOM_NET_SUPPORTING_WM_CHECK], &check, 1u);
        ewmh_set_cardinal(c, check, wm.atoms.v[MING_ATOM_NET_WM_PID], (uint32_t)getpid());
        /* EWMH：check 窗口的 _NET_WM_NAME 即 WM 名。桌面回归 harness
         * （tests/desktop/harness.py）用它识别 ming-wm，必须发布。 */
        xcb_change_property(c, XCB_PROP_MODE_REPLACE, check,
                            wm.atoms.v[MING_ATOM_NET_WM_NAME],
                            wm.atoms.v[MING_ATOM_UTF8_STRING], 8u,
                            (uint32_t)strlen(wm_name), wm_name);
        supported_check_data[0] = check;
        (void)supported_check_data;
        publish_supported(&wm);
    }
    publish_desktop_props(&wm);
    publish_workarea(&wm);
    /* 契约 §1：--replace 启动时必须接管已有窗口（否则崩溃重启后用户窗口失去标题栏）。 */
    {
        xcb_query_tree_cookie_t tck = xcb_query_tree(c, wm.root);
        xcb_query_tree_reply_t *trep = xcb_query_tree_reply(c, tck, NULL);
        unsigned adopted = 0u;

        if (trep != NULL) {
            int nchild = xcb_query_tree_children_length(trep);
            xcb_window_t *children = xcb_query_tree_children(trep);
            for (int i = 0; i < nchild; i++) {
                xcb_get_window_attributes_cookie_t ack =
                    xcb_get_window_attributes(c, children[i]);
                xcb_get_window_attributes_reply_t *arep =
                    xcb_get_window_attributes_reply(c, ack, NULL);
                uint8_t map_state = XCB_MAP_STATE_UNMAPPED;
                if (arep != NULL) {
                    map_state = arep->map_state;
                    free(arep);
                }
                if (!should_manage(&wm, children[i], map_state)) { continue; }
                manage_window(&wm, children[i], map_state == XCB_MAP_STATE_VIEWABLE);
                adopted++;
            }
            free(trep);
        }
        printf("[ming-wm] adopted=%u existing windows\n", adopted);
        fflush(stdout);
    }
    publish_client_list(&wm);
    publish_active(&wm);
    xcb_flush(c);

    printf("[ming-wm] 已接管 root=0x%08x screen=%ux%u workarea=%dx%d+%d+%d\n",
           wm.root, wm.screen->width_in_pixels, wm.screen->height_in_pixels,
           wm.workarea.w, wm.workarea.h, wm.workarea.x, wm.workarea.y);
    printf("[ming-wm] renderer=%s\n", composite_renderer_name());
    fflush(stdout);

    /* 标题栏文字渲染器（DE-MING-2650 P1-4）：FreeType + fontconfig 取中文字体，
     * 字形上传到 XRender glyphset。失败只是"标题栏无文字"，不影响其它功能。 */
    g_title_text = ming_text_init(c, wm.screen->root_depth);
    if (g_title_text != NULL) {
        titlebar_redraw_all(&wm);   /* 接管已有窗口后补画标题 */
    }
    xcb_flush(c);

    /* 主事件循环。
     * 空闲等待策略（CPU 预算）：无合成任务时 20ms 轮询（ping 精度足够）；
     * 有待合成 damage 时 2ms 轮询 + composite_poll 的 60fps 节流保证
     * 帧率上限，damage 清零后回到 20ms。 */
    for (;;) {
        xcb_generic_event_t *ev = xcb_poll_for_event(c);
        if (ev == NULL) {
            if (xcb_connection_has_error(c) != 0) {
                break;
            }
            wm_ping_sweep(&wm);
            /* 契约 §9 热插拔兜底：RandR 不保证为 --setmonitor 发事件，
             * 所以按 MING_MONITOR_POLL_MS 主动对账一次。只在布局真变了时
             * 才重算几何，正常情况是一次 get_monitors + 一次比较。 */
            if (wm.randr_available) {
                uint64_t now = now_ms();
                if (now - wm.last_monitor_poll_ms >= MING_MONITOR_POLL_MS) {
                    wm.last_monitor_poll_ms = now;
                    if (monitors_refresh(&wm)) {
                        printf("[ming-wm] monitor layout changed (poll): %zu monitor(s)\n",
                               wm.monitor_count);
                        fflush(stdout);
                        ming_monitor_log(wm.monitors, wm.monitor_count);
                        monitors_apply_layout_change(&wm);
                    }
                }
            }
            xcb_flush(c);
            composite_poll();
            {
                struct timespec ts = { 0, 20 * 1000 * 1000 };  /* 20 ms */
                nanosleep(&ts, NULL);
            }
            continue;
        }
        switch (ev->response_type & ~0x80u) {
        case XCB_MAP_REQUEST:
            handle_map_request(&wm, (xcb_map_request_event_t *)ev);
            break;
        case XCB_CONFIGURE_REQUEST:
            handle_configure_request(&wm, (xcb_configure_request_event_t *)ev);
            break;
        case XCB_CLIENT_MESSAGE:
            handle_client_message(&wm, (xcb_client_message_event_t *)ev);
            break;
        case XCB_PROPERTY_NOTIFY: {
            /* 应用改标题（_NET_WM_NAME / WM_NAME）→ 立刻重画标题栏。
             * 这是"设置标题后标题栏文字出现"的唯一触发点（DE-MING-2650
             * P1-4）：窗口在 manage 时可能还没有标题，之后才写属性。 */
            xcb_property_notify_event_t *pn = (xcb_property_notify_event_t *)ev;
            ming_client_t *cl = find_client(&wm, pn->window);
            if (cl != NULL && pn->window == cl->win
                && (pn->atom == wm.atoms.v[MING_ATOM_NET_WM_NAME]
                    || pn->atom == XCB_ATOM_WM_NAME)) {
                titlebar_redraw(&wm, cl);
            }
            break;
        }
        case XCB_BUTTON_PRESS: {
            xcb_button_press_event_t *bp = (xcb_button_press_event_t *)ev;
            ming_client_t *cl = find_client(&wm, bp->event);
            if (cl != NULL && bp->event == cl->frame) {
                (void)titlebar_handle_button(&wm, cl, bp->event_x, bp->event_y);
            }
            break;
        }
        case XCB_EXPOSE: {
            xcb_expose_event_t *ex = (xcb_expose_event_t *)ev;
            ming_client_t *cl = find_client(&wm, ex->window);
            if (cl != NULL && ex->window == cl->frame) { titlebar_redraw(&wm, cl); }
            break;
        }
        case XCB_ENTER_NOTIFY: {
            xcb_enter_notify_event_t *en = (xcb_enter_notify_event_t *)ev;
            ming_client_t *cl = find_client(&wm, en->event);
            if (cl != NULL && en->event == cl->frame) {
                ming_rect_t r;
                titlebar_close_rect(cl, &r);
                if (en->event_x >= r.x && en->event_x < r.x + r.w
                    && en->event_y >= r.y && en->event_y < r.y + r.h) {
                    cl->close_hover = true;
                    titlebar_redraw(&wm, cl);
                }
            }
            break;
        }
        case XCB_LEAVE_NOTIFY: {
            xcb_leave_notify_event_t *lv = (xcb_leave_notify_event_t *)ev;
            ming_client_t *cl = find_client(&wm, lv->event);
            if (cl != NULL && lv->event == cl->frame && cl->close_hover) {
                cl->close_hover = false;
                titlebar_redraw(&wm, cl);
            }
            break;
        }
        case XCB_DESTROY_NOTIFY: {
            /* 只有被 manage 的客户端或它的 frame 被销毁才 unmanage。
             * GTK CSD 应用会销毁自己的子窗口/临时窗口，误处理会造成
             * manage→unmanage 抖动（实测 xfce4-terminal 循环 4 次）。 */
            xcb_destroy_notify_event_t *dn_ev = (xcb_destroy_notify_event_t *)ev;
            xcb_window_t dw = dn_ev->window;
            ming_client_t *cl;
            if (dn_ev->event == wm.root) {
                /* 合成器：root 直接子窗口（含 override-redirect）从栈序
                 * 消失（DE-MING-2650；对 managed 窗口是幂等置位）。 */
                composite_note_root_change();
            }
            if (dw == g_destroying_frame) {
                g_destroying_frame = XCB_WINDOW_NONE;
                break;
            }
            cl = find_client(&wm, dw);
            if (cl != NULL && (dw == cl->win || dw == cl->frame)) {
                unmanage_window_from(&wm, dw, dw == cl->frame ? "frame-destroyed" : "client-destroyed");
            }
            break;
        }
        case XCB_UNMAP_NOTIFY: {
            /* 契约 §0.2 规则 4：Unmap 只改可见性，不移出 _NET_CLIENT_LIST。
             * 方案 B：我们自己触发的 unmap（reparent 引发的）要忽略。 */
            xcb_unmap_notify_event_t *un = (xcb_unmap_notify_event_t *)ev;
            if (g_ignore_unmap > 0u) {
                g_ignore_unmap--;
            }
            if (un->event == wm.root) {
                /* 合成器：OR 窗口（锁屏/菜单/tooltip/IME 候选）隐藏。 */
                composite_note_root_change();
            }
            {
                ming_client_t *cl = find_client(&wm, un->window);
                if (cl != NULL && un->window == cl->win) {
                    /* P2-5：用**每客户端**标志判断这条 unmap 是不是我们 reparent
                     * 造成的。是 → 消费标志、不计数；不是 → 客户端自己的 unmap，
                     * 这才是抖动信号。全局 g_ignore_unmap 会被无关窗口吃掉，不能用。 */
                    bool self_inflicted = cl->ignore_unmap_self;
                    cl->ignore_unmap_self = false;
                    cl->mapped = false;
                    /* 合成器：unmap 的窗口释放离屏捕获（不占内存）。 */
                    composite_update_window(wm.c, cl->frame != XCB_WINDOW_NONE ? cl->frame : cl->win,
                                            &cl->client_geom, false, cl->fullscreen);
                    if (!self_inflicted) {
                        csd_note_flicker(&wm, cl);
                    }
                }
            }
            break;
        }
        case XCB_REPARENT_NOTIFY: {
            xcb_reparent_notify_event_t *rp = (xcb_reparent_notify_event_t *)ev;
            if (g_ignore_reparent > 0u) {
                g_ignore_reparent--;
            }
            if (rp->event == wm.root) {
                /* 合成器：窗口离开/回到 root 直接子层（加框 / 搬回）。 */
                composite_note_root_change();
            }
            break;
        }
        case XCB_MAP_NOTIFY: {
            xcb_map_notify_event_t *mn = (xcb_map_notify_event_t *)ev;
            if (mn->event == wm.root) {
                /* 合成器：OR 窗口（锁屏/菜单/tooltip/IME 候选）出现。
                 * OR 窗口不走 MapRequest/manage，只有这里能看见。 */
                composite_note_root_change();
            }
            /* P2-5：客户端自己重新 map（抖动周期的后半程）→ 恢复可见性状态，
             * 否则 unmap 计数后合成器会一直认为它不可见。
             * 计数只在 unmap 一侧做：我们自己的 map 也会产生 MapNotify，
             * 在这里计数会让每个 SSD 窗口刚加框就白拿 1 分（误判 CSD）。 */
            {
                ming_client_t *cl = find_client(&wm, mn->window);
                if (cl != NULL && mn->window == cl->win && !cl->mapped) {
                    cl->mapped = true;
                    composite_update_window(wm.c,
                                            cl->frame != XCB_WINDOW_NONE ? cl->frame : cl->win,
                                            &cl->client_geom, true, cl->fullscreen);
                }
            }
            break;
        }
        case XCB_CONFIGURE_NOTIFY: {
            xcb_configure_notify_event_t *cn = (xcb_configure_notify_event_t *)ev;
            if (cn->event == wm.root) {
                /* 合成器：root 子窗口移动/缩放/转置（OR 定位）或栈序变化。 */
                composite_note_root_change();
            }
            break;
        }
        case XCB_CIRCULATE_NOTIFY: {
            xcb_circulate_notify_event_t *cn2 = (xcb_circulate_notify_event_t *)ev;
            if (cn2->event == wm.root) {
                composite_note_root_change();   /* restack（如 XRaiseWindow） */
            }
            break;
        }
        default:
            /* RandR 事件（response_type 在 first_event 之后）——
             * 契约 §9 热插拔：屏幕/显示器布局变化后重新枚举。
             * 放在 default 里是因为事件编号是运行期才知道的（first_event 不是
             * 编译期常量，不能写进 case 标签）。 */
            if (wm.randr_available
                && (ev->response_type & ~0x80u)
                   == (uint8_t)(wm.randr_event_base + XCB_RANDR_SCREEN_CHANGE_NOTIFY)) {
                bool changed = monitors_refresh(&wm);
                printf("[ming-wm] RandR ScreenChangeNotify: monitors=%zu changed=%s\n",
                       wm.monitor_count, changed ? "yes" : "no");
                fflush(stdout);
                if (changed) {
                    ming_monitor_log(wm.monitors, wm.monitor_count);
                    monitors_apply_layout_change(&wm);
                }
                break;
            }
            /* Damage 扩展事件（response_type 在 first_event 之后）走 default。 */
            composite_handle_damage_event(ev);
            break;
        }
        free(ev);
        xcb_flush(c);
    }
    composite_shutdown();       /* 连接断开：释放离屏 pixmap/picture/damage */
    ming_text_shutdown(g_title_text);   /* 标题栏 glyphset / 字体 / 纯色源 */
    g_title_text = NULL;
    return MING_WM_EXIT_OK;
}
