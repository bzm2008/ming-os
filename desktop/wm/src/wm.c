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
#include <ctype.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>
/* M7：XF86 媒体键 → osd-request 文件（open/write/rename/unlink + errno）。 */
#include <errno.h>
#include <fcntl.h>
#include <poll.h>
#include <sys/stat.h>

#include <xcb/xcb.h>
#include <xcb/randr.h>

#include "ming-wm.h"
#include "jade.h"
#include "pointer-drag.h"
#include "agent-focus.h"
/* M7：窗口循环（Alt+Tab）与工作区切换的纯逻辑。见 cycle.h 的契约引用。 */
#include "cm_selection.h"
#include "cycle.h"
#include "superkey.h"
#include "wm-settings-state.h"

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
    jade_button hover, pressed;
    bool agent_map_pending; /* only a client MapRequest arms this one-shot */
    xcb_window_t agent_previous;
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
    /* DE-MING-2650 P0：拖动状态（标题栏拖动）。
     * drag_dx/drag_dy 是"指针根坐标 − frame 根坐标"的**固定偏移**，按下时
     * 算一次；之后每步用 指针绝对位置 − 偏移 求新位置（绝不增量累加，
     * 否则 MotionNotify 被合并时窗口会永久落后于指针，见 interact.c）。 */
    bool dragging, drag_moved;
    unsigned drag_direction;
    int32_t drag_x, drag_y;
    ming_rect_t drag_origin;
    int32_t drag_hints[8];
    int32_t drag_dx;
    int32_t drag_dy;
    /* Tiling and explicit maximization have distinct restore snapshots. */
    ming_snap_zone_t snap_zone;
    /* 吸附前的 frame 几何快照。退出吸附时恢复到**这里**，而不是恢复到
     * "居中"（ming_snap_geometry(NONE) 的默认落点）—— 用户吸附前把窗口
     * 摆在哪是他自己的选择，不该被我们的默认值覆盖。 */
    ming_rect_t snap_saved_geom;
    /* 快照是否有效。为什么需要单独一位：MING_SNAP_BOTTOM（还原）与
     * "从没吸附过"都要读 snap_saved_geom，但后者读到的是未初始化的 0 矩形。
     * 不清这一位的话，还原会把窗口塞到 (0,0) 1x1。 */
    bool snap_saved_valid;
    /* WM_TAKE_FOCUS is independent of the WM_HINTS input field. */
    bool take_focus_supported;
    /* _NET_SHOWING_DESKTOP 的**每客户端标记位**（契约 §2.9）。
     *
     * 语义是"合成器**不绘制**它"，**不是** unmap —— 契约 §2.9 第 227-231 行
     * 明文禁止 unmap（应用会感知 UnmapNotify 后自行退出或暂停渲染，且 2GB
     * 机器上重新 map 一批窗口会触发大量重绘与纹理重建）。窗口保持
     * mapped/viewable，于是 T-SUP-31（仍 IsViewable）与 T-STA-25（不含
     * HIDDEN）两条断言都成立。
     *
     * 为什么用每客户端标记位而不是全局"当前是否显示桌面"：退出时要恢复
     * 的窗口集合必须精确（显示桌面期间可能销毁窗口、也可能新 map 窗口被
     * 自动隐藏）。全局布尔只能回答"要不要画窗口"，回答不了"这次藏了谁"。
     * 名单另有 ming_showing_desktop_set_t（进入时按叠放序拍快照）。 */
    bool showing_desktop_hidden;
    /* 该窗口的 _NET_WM_WINDOW_TYPE 首 atom 是否属于"不受显示桌面影响"的
     * 类型（DOCK / DESKTOP）。manage 时读一次并缓存：进入显示桌面时要为
     * 每个 client 做判定，届时再逐窗口 get_property 会产生 N 次 round-trip，
     * 在 2GB 机器上会明显卡顿。 */
    bool showing_desktop_exempt;
    bool motion_normal;
    struct ming_client *next;
} ming_client_t;

typedef struct {
    xcb_connection_t *c;
    xcb_screen_t *screen;
    xcb_window_t root;
    /* `_NET_WM_CM_S0` 选择区的 owner 窗口（合成器自己建的、长命的 InputOnly 窗口）。
     *
     * **不能是 `root`**：X 只在 owner 窗口销毁时才清掉选择所有权，而 root
     * 永不销毁 ⇒ WM 一旦崩溃（SIGSEGV / SIGKILL / X 错误）没走到退出清理，
     * 选择区就被一个永存的窗口占着，之后**再也没有工具能检测到合成器**，
     * 应用会一直关着自己的半透明/阴影/自绘动画。这比"忘了申请"更难排查。
     *
     * 用自己的窗口后：进程死 → X 自动销毁该窗口 → 所有权自动释放 →
     * 下一个合成器启动看到"无 owner"，走快路径直接拿到。
     * picom / xcompmgr 都是这个做法。
     *
     * 0（XCB_WINDOW_NONE）表示还没建或已销毁。决策逻辑见 cm_selection.c。 */
    xcb_window_t cm_owner;
    ming_atoms_t atoms;
    ming_client_t *clients;      /* 按 manage 顺序 = _NET_CLIENT_LIST 顺序 */
    size_t client_count;
    xcb_window_t active;
    uint32_t ndesktops;
    uint32_t current_desktop;
    uint32_t restored_last_active;
    char settings_path[1024];
    bool workspace_wrap;
    bool snap_windows;
    bool new_window_primary;
    uint32_t snap_threshold;
    char workspace_switch_animation[16];
    xcb_timestamp_t click_time;
    xcb_window_t press_client;
    int32_t press_x, press_y;
    bool keyboard_interaction_active;
    bool keyboard_interaction_resize;
    xcb_window_t keyboard_interaction_window;
    ming_rect_t keyboard_interaction_saved;
    ming_rect_t monitor;         /* 主显示器 = monitors[0]（契约 ADR-04：workarea 仅主显示器） */
    ming_rect_t workarea;
    /* DE-MING-2650 P0：root 子树上**所有**窗口（含未 manage 的 OR 窗口）设的
     * strut。这是 workarea 的唯一输入 —— 以前结构体里根本没有这个集合，
     * 算 workarea 时直接传 struts=NULL/count=0，于是 dock 与顶栏的 strut
     * 全被忽略。收集实现在 struts_recollect()（strut.c 的纯逻辑 + 本文件的
     * X 读取），汇总/扣减在 strut.c 的 ming_strut_workarea()。 */
    ming_strut_set_t struts;
    /* DE-MING-2650 P1-7：RandR 枚举出来的活动显示器列表。
     * monitor 字段保留为 monitors[0] 的别名，专门给 EWMH 属性用
     * （_NET_WORKAREA / _NET_DESKTOP_GEOMETRY 语义不变，ADR-04）；
     * 窗口几何一律走 monitors[cl->monitor_index]，两者用途不混。 */
    ming_rect_t monitors[MING_MAX_MONITORS];
    size_t monitor_count;        /* >= 1（最差退化为整个 screen） */
    bool randr_available;        /* RandR 扩展存在（决定要不要选 ScreenChange） */
    uint8_t randr_event_base;    /* RandR 事件编号基址 */
    uint64_t last_monitor_poll_ms;  /* 显示器轮询兜底的上次时间 */
    uint64_t next_ping_sweep_ms;
    bool showing_desktop;
    /* 进入显示桌面时按**叠放序**拍下的隐藏名单（契约 §2.9 最后一条：
     * "退出时必须恢复进入前的叠放顺序与焦点"）。退出时只按这张名单恢复，
     * 于是顺序天然与进入时一致；窗口在期间被销毁时由 unmanage 调
     * ming_showing_desktop_set_remove() 剔除，避免恢复时去碰失效 XID。 */
    ming_showing_desktop_set_t showing_desktop_wins;
    bool replace;
    /* 契约 §4.1 D1：内置最小 WM 模式。为 true 时**不建 frame、不初始化合成器、
     * 不画标题栏**，只做 map / 几何 / close（取舍说明见 minimal.c 顶部）。
     * 放在结构体里而不是逐层传参：decorate_and_map / publish_client_list /
     * handle_* 等深层函数都要问它一次，逐层传参漏一层就是"降级模式里建了 frame"。 */
    bool minimal;
    bool frame_stats;
    uint32_t fullscreen_refcount;
} ming_wm_t;

/* Read only the persisted, bounded scale written by Settings. Changing a
 * reparented client's extents mid-drag or mid-fullscreen loses its snapshot.
 * Keep geometry stable for the session, including after monitor changes. */
static jade_style jade = { .height = MING_FRAME_TOP };
static unsigned title_px = MING_TB_FONT_PX;

static bool preference_is(const char *text, const char *key, const char *value)
{
    size_t n;
    const char *v = composite_config_string_value(text, key, &n);
    return v != NULL && n == strlen(value) && memcmp(v, value, n) == 0;
}

static void titlebar_preferences(const char *text)
{
    const char *theme = getenv("GTK_THEME");
    const char *style = getenv("MING_WM_BUTTONS");
    const char *home = getenv("HOME");
    unsigned percent = 100;
    unsigned font = composite_config_uint_value(text, "appearance.font_size", 14);
    jade.dark = preference_is(text, "appearance.theme", "dark") ||
        (preference_is(text, "appearance.theme", "auto") &&
         composite_config_bool_value(text, "appearance.dark", false));
    jade.contrast = (theme && strncmp(theme, "HighContrast", 12) == 0) ||
        (composite_config_bool_value(text, "care.enabled", false) &&
         !preference_is(text, "care.contrast", "normal"));
    jade.quiet = style && strcmp(style, "quiet") == 0;
    if (home && home[0] == '/') {
        char path[1024], data[256];
        int n = snprintf(path, sizeof(path), "%s/.config/ming-os/scale-preference.json", home);
        if (n > 0 && (size_t)n < sizeof(path)) {
            int fd = open(path, O_RDONLY | O_CLOEXEC | O_NONBLOCK | O_NOFOLLOW);
            if (fd >= 0) {
                ssize_t got = read(fd, data, sizeof(data) - 1);
                close(fd);
                if (got > 0) {
                    data[got] = 0;
                    percent = composite_config_uint_value(data, "percent", 100);
                }
            }
        }
    }
    if (percent < 100 || percent > 200 || percent % 25 != 0) { percent = 100; }
    title_px = (MING_TB_FONT_PX * percent + 50) / 100;
    if (font > 14 && font <= 24 && font > title_px) { title_px = font; }
    jade.height = ming_frame_height = MING_FRAME_TOP + ((int)title_px - MING_TB_FONT_PX) * 2;
}

static void wm_settings_load(ming_wm_t *wm)
{
    const char *home = getenv("HOME");
    char path[1024];
    FILE *f;
    char *text;
    long size;
    size_t got;
    size_t len;
    const char *value;

    if (wm == NULL) { return; }
    wm->restored_last_active = 0u;
    wm->current_desktop = 0u;
    wm->ndesktops = MING_DEFAULT_DESKTOPS;
    wm->workspace_wrap = true;
    if (!ming_settings_path(wm->settings_path, sizeof(wm->settings_path),
                            getenv("XDG_CONFIG_HOME"), home)) {
        wm->settings_path[0] = '\0';
        printf("[ming-wm] settings: cannot resolve shared settings path; last_active=0\n");
        fflush(stdout);
    }
    wm->snap_windows = true;
    wm->new_window_primary = false;
    wm->snap_threshold = 16u;
    memcpy(wm->workspace_switch_animation, "slide", sizeof("slide"));
    if (wm->settings_path[0] == '\0') {
        printf("[ming-wm] settings: shared path unavailable; use contract defaults\n");
        fflush(stdout);
        return;
    }
    (void)snprintf(path, sizeof(path), "%s", wm->settings_path);
    f = fopen(path, "rb");
    if (f == NULL) {
        int read_error = errno;
        enum ming_settings_read_error kind = ming_settings_classify_read_errno(read_error);
        if (kind == MING_SETTINGS_READ_MISSING) {
            printf("[ming-wm] settings: file not found %s; use default last_active=0\n", path);
        } else if (kind == MING_SETTINGS_READ_DENIED) {
            printf("[ming-wm] settings: permission denied reading %s; use default last_active=0\n", path);
        } else {
            printf("[ming-wm] settings: cannot read %s (%s); use contract defaults\n",
                   path, strerror(read_error));
        }
        fflush(stdout);
        return;
    }
    if (fseek(f, 0, SEEK_END) != 0 || (size = ftell(f)) < 0
        || size > 1024L * 1024L || fseek(f, 0, SEEK_SET) != 0) {
        printf("[ming-wm] settings: invalid/unreadable %s; use contract defaults\n", path);
        fclose(f);
        fflush(stdout);
        return;
    }
    text = malloc((size_t)size + 1u);
    if (text == NULL) {
        printf("[ming-wm] settings: out of memory reading %s; use contract defaults\n", path);
        fclose(f);
        fflush(stdout);
        return;
    }
    got = fread(text, 1u, (size_t)size, f);
    fclose(f);
    if (got != (size_t)size) {
        printf("[ming-wm] settings: short read %s; use contract defaults\n", path);
        free(text);
        fflush(stdout);
        return;
    }
    text[got] = '\0';
    titlebar_preferences(text);

    wm->ndesktops = composite_config_uint_value(text, "workspaces.count", MING_DEFAULT_DESKTOPS);
    if (wm->ndesktops < 1u || wm->ndesktops > 9u) {
        printf("[ming-wm] settings: invalid workspaces.count=%u; using %u\n",
               wm->ndesktops, MING_DEFAULT_DESKTOPS);
        wm->ndesktops = MING_DEFAULT_DESKTOPS;
    }
    wm->workspace_wrap = composite_config_bool_value(text, "workspaces.wrap", true);
    if (strstr(text, "last_active") == NULL) {
        printf("[ming-wm] settings: workspaces.last_active missing; use 0\n");
    } else {
        bool clamped = false;
        uint32_t persisted = composite_config_uint_value(text, "workspaces.last_active", 0u);
        wm->current_desktop = ming_last_active_clamp(persisted, wm->ndesktops, &clamped);
        wm->restored_last_active = wm->current_desktop;
        if (clamped) {
            printf("[ming-wm] settings: workspaces.last_active=%u out of range; clamped to %u\n",
                   persisted, wm->current_desktop);
        }
    }
    value = composite_config_string_value(text, "workspaces.default_for_new_window", &len);
    if (value != NULL) {
        if (len == 7u && memcmp(value, "primary", 7u) == 0) {
            wm->new_window_primary = true;
        } else if (len == 7u && memcmp(value, "current", 7u) == 0) {
            wm->new_window_primary = false;
        } else {
            printf("[ming-wm] settings: invalid workspaces.default_for_new_window; use current\n");
        }
    }
    wm->snap_windows = composite_config_bool_value(text, "desktop.snap_windows", true);
    wm->snap_threshold = composite_config_uint_value(text, "desktop.snap_threshold", 16u);
    if (wm->snap_threshold > 64u) {
        printf("[ming-wm] settings: desktop.snap_threshold=%u outside 0..64; clamp to 64\n",
               wm->snap_threshold);
        wm->snap_threshold = 64u;
    }
    value = composite_config_string_value(text, "workspaces.switch_animation", &len);
    if (value != NULL && len < sizeof(wm->workspace_switch_animation)) {
        memcpy(wm->workspace_switch_animation, value, len);
        wm->workspace_switch_animation[len] = '\0';
        if (strcmp(wm->workspace_switch_animation, "slide") != 0
            && strcmp(wm->workspace_switch_animation, "fade") != 0
            && strcmp(wm->workspace_switch_animation, "none") != 0) {
            printf("[ming-wm] settings: invalid workspaces.switch_animation; use slide\n");
            memcpy(wm->workspace_switch_animation, "slide", sizeof("slide"));
        }
    }
    printf("[ming-wm] settings: workspaces.count=%u wrap=%s snap=%s threshold=%u animation=%s\n",
           wm->ndesktops, wm->workspace_wrap ? "true" : "false",
           wm->snap_windows ? "true" : "false", wm->snap_threshold,
           wm->workspace_switch_animation);
    fflush(stdout);
    free(text);
}

static void wm_settings_save_last_active(ming_wm_t *wm)
{
    int error_number = 0;

    if (wm == NULL || wm->settings_path[0] == '\0'
        || !ming_last_active_should_save(wm->current_desktop, wm->restored_last_active)) {
        return;
    }
    if (!ming_settings_write_last_active(wm->settings_path, wm->current_desktop,
                                         &error_number)) {
        printf("[ming-wm] settings: save workspaces.last_active=%u failed (%s)\n",
               wm->current_desktop, strerror(error_number));
        fflush(stdout);
        return;
    }
    printf("[ming-wm] settings: saved workspaces.last_active=%u\n", wm->current_desktop);
    fflush(stdout);
}

/* ── `_NET_WM_CM_S0` 选择区：建窗口 / 申请 / 确认 / 释放 ────────────────────
 *
 * 见 cm_selection.h 的模块说明。要点：
 *   · owner 是**合成器自己的长命窗口**，不是 root —— root 永不销毁，
 *     WM 崩溃时所有权会永久卡死，之后谁也检测不到合成器；
 *   · 申请之后**必须读回确认**（`GetSelectionOwner`），只凭"没有 X 错误"
 *     不能判定成功 —— 本项目的已知病；
 *   · 释放与申请对称，都用 `_checked` + `request_check`。
 *
 * 三个函数都**失败不致命**：拿不到只影响"外界能否检测到合成器"，
 * 合成本身不受影响。所有失败都打印原因，不静默。 */

/* 惰性创建 owner 窗口（只建一次）。返回窗口 id；失败返回 XCB_WINDOW_NONE。 */
static xcb_window_t cm_ensure_owner_window(ming_wm_t *wm)
{
    if (wm->cm_owner != XCB_WINDOW_NONE) {
        return wm->cm_owner;
    }
    xcb_window_t win = xcb_generate_id(wm->c);
    uint32_t v = 1u;
    /* InputOnly：选择区的 owner 不需要 InputOutput —— 它只当"我们还活着"的
     * 标记。1x1 + 负坐标，不占视觉空间。窗口生命周期 = WM 进程生命周期，
     * 于是进程死掉时 X 自动销毁它并清掉选择所有权。 */
    xcb_create_window(wm->c, XCB_COPY_FROM_PARENT, win, wm->root, -1, -1, 1, 1, 0,
                      XCB_WINDOW_CLASS_INPUT_ONLY, XCB_COPY_FROM_PARENT, 0u, &v);
    wm->cm_owner = win;
    return win;
}

/* 读当前 owner；出错（连接坏了）返回 XCB_WINDOW_NONE 并记日志。 */
static xcb_window_t cm_read_owner(ming_wm_t *wm)
{
    xcb_get_selection_owner_reply_t *r = xcb_get_selection_owner_reply(
        wm->c, xcb_get_selection_owner(wm->c, wm->atoms.v[MING_ATOM_NET_WM_CM_S0]),
        NULL);
    if (r == NULL) {
        printf("[ming-wm] _NET_WM_CM_S0: 读回 owner 失败（连接异常）\n");
        return XCB_WINDOW_NONE;
    }
    xcb_window_t owner = r->owner;
    free(r);
    return owner;
}

/* 申请（或抢占）选择所有权。返回 true 表示**读回确认过**已经拿到。 */
static bool cm_selection_claim(ming_wm_t *wm, bool composite_active)
{
    xcb_window_t ours = XCB_WINDOW_NONE;
    xcb_window_t current = cm_read_owner(wm);

    /* 先用"我们的窗口"问一遍决策。此刻还没建窗口时先传 0 —— 决策会返回
     * SKIP，但我们真正需要的是先判断"该不该申请"。
     * 顺序：先决定要不要申请，再建窗口（避免在不活跃时白建一个窗口）。 */
    ming_cm_action_t pre = ming_cm_decide(composite_active, current, 1u /*占位*/);
    if (pre == MING_CM_ACTION_SKIP) {
        printf("[ming-wm] _NET_WM_CM_S0: %s（composite_active=%d）—— 不申请\n",
               ming_cm_action_name(pre), (int)composite_active);
        return false;
    }

    ours = cm_ensure_owner_window(wm);
    if (ours == XCB_WINDOW_NONE) {
        printf("[ming-wm] _NET_WM_CM_S0: 建 owner 窗口失败 —— 跳过\n");
        return false;
    }

    ming_cm_action_t action = ming_cm_decide(composite_active, current, ours);
    if (action == MING_CM_ACTION_SKIP || action == MING_CM_ACTION_REUSE) {
        printf("[ming-wm] _NET_WM_CM_S0: %s（owner=0x%08x ours=0x%08x）\n",
               ming_cm_action_name(action), (unsigned)current, (unsigned)ours);
        /* REUSE 也算"已经拿到了"。 */
        return action == MING_CM_ACTION_REUSE;
    }

    /* CLAIM / TAKEOVER 都要发申请。TAKEOVER 时 current 是别人（可能是上一个
     * 崩溃合成器的残留窗口，也可能是别的合成器）—— 本项目 --replace 的语义
     * 就是顶替，这里一致。 */
    xcb_void_cookie_t ck = xcb_set_selection_owner_checked(
        wm->c, ours, wm->atoms.v[MING_ATOM_NET_WM_CM_S0], XCB_CURRENT_TIME);
    xcb_generic_error_t *serr = xcb_request_check(wm->c, ck);
    if (serr != NULL) {
        printf("[ming-wm] _NET_WM_CM_S0 %s FAILED: X error code=%u（原 owner=0x%08x）\n",
               ming_cm_action_name(action), (unsigned)serr->error_code,
               (unsigned)current);
        free(serr);
        return false;
    }

    /* ⚠ 关键：没有 X 错误 ≠ 拿到了。必须再读一次。
     * 被别的合成器占着时 set_selection_owner 可能"请求发出去但没成"。 */
    xcb_window_t after = cm_read_owner(wm);
    if (!ming_cm_claim_confirmed(after, ours)) {
        printf("[ming-wm] _NET_WM_CM_S0 %s 未生效：没有 X 错误，但 owner 读回是 "
               "0x%08x（期望 0x%08x）\n",
               ming_cm_action_name(action), (unsigned)after, (unsigned)ours);
        return false;
    }
    printf("[ming-wm] _NET_WM_CM_S0 %s ok (atom=%u owner=0x%08x 已读回确认)\n",
           ming_cm_action_name(action),
           (unsigned)wm->atoms.v[MING_ATOM_NET_WM_CM_S0], (unsigned)after);
    return true;
}

/* 释放选择所有权并销毁 owner 窗口。与申请对称，同样用 _checked。 */
static void cm_selection_release(ming_wm_t *wm)
{
    if (wm->cm_owner == XCB_WINDOW_NONE) {
        return;
    }
    xcb_void_cookie_t ck = xcb_set_selection_owner_checked(
        wm->c, XCB_WINDOW_NONE, wm->atoms.v[MING_ATOM_NET_WM_CM_S0],
        XCB_CURRENT_TIME);
    xcb_generic_error_t *err = xcb_request_check(wm->c, ck);
    if (err != NULL) {
        /* 释放失败不致命（窗口销毁时 X 也会清），但要可见。 */
        printf("[ming-wm] _NET_WM_CM_S0 release FAILED: X error code=%u\n",
               (unsigned)err->error_code);
        free(err);
    }
    xcb_destroy_window(wm->c, wm->cm_owner);
    wm->cm_owner = XCB_WINDOW_NONE;
}

/* 合成器顶层窗口的屏幕矩形（SSD=frame；CSD=客户端自身）。 */
static void client_top_rect(const ming_client_t *cl, ming_rect_t *out)
{
    if (cl->frame != XCB_WINDOW_NONE && !cl->fullscreen) {
        *out = geometry_frame_rect(&cl->client_geom, MING_FRAME_LEFT,
                                   MING_FRAME_RIGHT, ming_frame_height,
                                   MING_FRAME_BOTTOM);
    } else {
        *out = cl->client_geom;
    }
}

static void keyboard_interaction_end(ming_wm_t *wm, ming_client_t *cl, bool cancel);
static void configure_client_rect(ming_wm_t *wm, ming_client_t *cl, ming_rect_t rect);

static void finish_client_input(ming_wm_t *wm, ming_client_t *cl)
{
    if (!cl) { return; }
    if (wm->press_client == cl->win) { wm->press_client = XCB_WINDOW_NONE; }
    if (cl->dragging) {
        cl->dragging = false;
        xcb_ungrab_pointer(wm->c, XCB_CURRENT_TIME);
    }
    if (wm->keyboard_interaction_active && wm->keyboard_interaction_window == cl->win) {
        keyboard_interaction_end(wm, cl, false);
    }
}

static void unmanage_window_from(ming_wm_t *wm, xcb_window_t win, const char *why);
/* P1-7：manage_window 里就要定归属（加框前），实现放在显示器一节。 */
static void client_update_monitor(ming_wm_t *wm, ming_client_t *cl);
/* DE-MING-2650 P0：strut → workarea 的统一重算入口（定义在显示器一节）。
 * unmanage_window_from 在它之前，需要前向声明。 */
static void workarea_recollect(ming_wm_t *wm);

static uint64_t now_ms(void)
{
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);   /* 契约 §7.4：禁止墙钟 */
    return (uint64_t)ts.tv_sec * 1000u + (uint64_t)(ts.tv_nsec / 1000000);
}

/* ------------------------------------------------------------------ 根属性 */

/* 契约 §2.2：_NET_CLIENT_LIST 按 manage 顺序，不随激活/叠放重排。
 *
 * 契约 §2.3（DE-MING-2650 P0 缺陷 4）：_NET_CLIENT_LIST_STACKING 必须反映
 * **真实 X 叠放序**。原来这里直接复用 manage 序，而合成器
 * （composite.c 的 composite_refresh_draw_order）早就用 query_tree(root) 拿真
 * 叠放序绘制 —— 两套真相，第三方 pager / 截图工具按属性排的层级和屏幕上的
 * 实际层叠对不上。
 *
 * 现在两处同源：都读 query_tree(root) 的 children（底→顶），再由
 * ming_stack_order() 把 frame 映射回 client。query_tree 失败（连接抖动）时
 * 退回 manage 序而不是写空列表 —— 空 STACKING 会让面板把窗口全丢掉。 */
static void publish_client_list(ming_wm_t *wm)
{
    xcb_window_t stack[MING_WM_MAX_CLIENTS] = { XCB_WINDOW_NONE };
    xcb_window_t tree_children[MING_WM_MAX_CLIENTS];
    ming_stack_client_t snap[MING_WM_MAX_CLIENTS];
    ming_client_t *it;
    size_t n = 0u;
    size_t ntree = 0u;
    size_t nsorted;

    for (it = wm->clients; it != NULL && n < MING_WM_MAX_CLIENTS; it = it->next) {
        stack[n] = it->win;
        snap[n].win = it->win;
        snap[n].frame = it->frame;
        n++;
    }
    ewmh_set_window_list(wm->c, wm->root, wm->atoms.v[MING_ATOM_NET_CLIENT_LIST], stack, n);

    if (n == 0u) {
        ewmh_set_window_list(wm->c, wm->root,
                             wm->atoms.v[MING_ATOM_NET_CLIENT_LIST_STACKING], stack, 0u);
        return;
    }

    /* 真实叠放序：query_tree 的 children 顺序即 bottom→top。 */
    {
        xcb_query_tree_cookie_t tck = xcb_query_tree(wm->c, wm->root);
        xcb_query_tree_reply_t *trep = xcb_query_tree_reply(wm->c, tck, NULL);

        if (trep != NULL) {
            int nchild = xcb_query_tree_children_length(trep);
            xcb_window_t *children = xcb_query_tree_children(trep);
            for (int i = 0; i < nchild && ntree < MING_WM_MAX_CLIENTS; i++) {
                tree_children[ntree++] = children[i];
            }
            free(trep);
        }
    }
    if (ntree == 0u) {
        /* query_tree 失败：退回 manage 序（绝不留空 STACKING）。 */
        ewmh_set_window_list(wm->c, wm->root,
                             wm->atoms.v[MING_ATOM_NET_CLIENT_LIST_STACKING], stack, n);
        return;
    }
    nsorted = ming_stack_order(tree_children, ntree, snap, n, stack, MING_WM_MAX_CLIENTS);
    if (nsorted > MING_WM_MAX_CLIENTS) {
        nsorted = MING_WM_MAX_CLIENTS;      /* 截断（不应发生，防御） */
    }
    ewmh_set_window_list(wm->c, wm->root,
                         wm->atoms.v[MING_ATOM_NET_CLIENT_LIST_STACKING], stack, nsorted);
}

/* 契约 §2.8：workarea 为 CARDINAL[4*N]，每工作区一份（本项目全局工作区，ADR-04）。 */
static void publish_workarea(ming_wm_t *wm)
{
    uint32_t values[9u * 4u];
    uint32_t i;

    for (i = 0u; i < wm->ndesktops && i < 9u; i++) {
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
    /* 契约 `:176`：`workspaces.names` 默认 `["主","工作","娱乐","其他"]`。
     * **顺序必须逐字一致** —— 曾经是 `"主","娱乐","工作","其他"`（后两个反了），
     * 而顶栏按 `_NET_CURRENT_DESKTOP` 索引取名字，于是：
     * 切到第 2 个工作区，顶栏显示「娱乐」而契约说那里该叫「工作」。
     * 用户看不出这是 bug，只会觉得"这名字怎么怪怪的"。 */
    static const char *const defaults[MING_DEFAULT_DESKTOPS] = {
        "主", "工作", "娱乐", "其他"
    };
    static char generated[9u - MING_DEFAULT_DESKTOPS][24];
    const char *names[9];
    uint32_t i;
    uint32_t showing = wm->showing_desktop ? 1u : 0u;
    uint32_t geom[2];

    for (i = 0u; i < wm->ndesktops && i < 9u; i++) {
        if (i < MING_DEFAULT_DESKTOPS) {
            names[i] = defaults[i];
        } else {
            (void)snprintf(generated[i - MING_DEFAULT_DESKTOPS],
                           sizeof(generated[0]), "工作区 %u", i + 1u);
            names[i] = generated[i - MING_DEFAULT_DESKTOPS];
        }
    }

    ewmh_set_cardinal(wm->c, wm->root, wm->atoms.v[MING_ATOM_NET_NUMBER_OF_DESKTOPS],
                      wm->ndesktops);
    ewmh_set_cardinal(wm->c, wm->root, wm->atoms.v[MING_ATOM_NET_CURRENT_DESKTOP],
                      wm->current_desktop);
    /* 类型必须是 UTF8_STRING（从 atoms 表取，不硬编码名字）：
     * 写成 STRING 会让面板把中文工作区名按 Latin-1 解码成乱码（P2-3）。 */
    ewmh_set_utf8_list(wm->c, wm->root, wm->atoms.v[MING_ATOM_NET_DESKTOP_NAMES],
                       wm->atoms.v[MING_ATOM_UTF8_STRING],
                       names, wm->ndesktops);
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
    /* A CSD client's frame is also NONE. An empty active XID is never a client. */
    if (win == XCB_WINDOW_NONE) {
        return NULL;
    }
    for (it = wm->clients; it != NULL; it = it->next) {
        if (it->win == win || it->frame == win) {
            return it;
        }
    }
    return NULL;
}

/* ---------------------------------------------------------------------------
 * _NET_SHOWING_DESKTOP（契约 §2.9）
 *
 * 缺陷（本次修复）：`wm->showing_desktop` 只有声明与读取，**全仓没有一处写它**，
 * 也没有 `_NET_SHOWING_DESKTOP` 的 ClientMessage 分支 → 属性恒 0 →
 * shell 侧 ShowDesktop() 只能对用户报 Unavailable（dbus-api §1.4）。
 *
 * 效果实现：契约 §2.9 第 227-231 行**禁止** unmap，要求"合成器层……停止绘制，
 * 同时保持输入区域为空"。所以这里只翻转 per-client 的 showing_desktop_hidden
 * 标记位，由 composite.c 的绘制循环跳过它；窗口本身仍 mapped/viewable
 * （T-SUP-31 / T-STA-25 才可能通过）。
 *
 * 为什么跳过绘制而不是把 alpha 降到 0：root 的 pictformat 由
 * query_root_pictformat() 按 screen->root_depth 选第一种 DIRECT 格式，24 位屏
 * 上没有 alpha 通道，XRender 在无 alpha 的目标上把源 alpha 当 1.0 处理
 * （PictOpOver 约定），"alpha=0 即不可见"不成立。跳过绘制是确定的正确做法，
 * 还省掉一次全屏混合（2GB 机器上正是要省的）。
 * ------------------------------------------------------------------------- */

/* 当前工作区是否存在全屏窗口（契约 §2.9 第 234 行：有则拒绝进入）。 */
static bool any_fullscreen_client(const ming_wm_t *wm)
{
    const ming_client_t *it;

    for (it = wm->clients; it != NULL; it = it->next) {
        if (it->fullscreen && it->desktop == wm->current_desktop) {
            return true;
        }
    }
    return false;
}

/* 进入显示桌面：按**叠放序**（_NET_CLIENT_LIST_STACKING 的口径 = root 子窗口
 * 的 bottom→top 序）挑出要隐藏的窗口，置标记位并记进名单。
 *
 * 为什么用叠放序而不是 manage 序：契约 §2.9 最后一条要求"退出时必须恢复进入
 * 前的**叠放顺序**"。名单顺序 = 恢复顺序，所以快照必须按叠放序拍。
 *
 * 叠放序的取得方式与 publish_client_list() 一致：query_tree 的 children 就是
 * bottom→top；对每个 root 子窗口用 find_client() 反查（它同时认 frame 与
 * client 窗口，SSD/CSD 两种形态都能命中）。query_tree 失败时退回 manage 序
 * （绝不留空名单 —— 那会让退出恢复漏掉所有窗口）。
 */
static void showing_desktop_enter(ming_wm_t *wm)
{
    composite_end_motion();
    ming_client_t *ordered[MING_SHOWING_DESKTOP_MAX_HIDDEN];
    ming_client_t *it;
    size_t n = 0u;
    size_t i;

    ming_showing_desktop_set_reset(&wm->showing_desktop_wins);

    /* 1) 按 root 子窗口栈序收集（bottom→top）。 */
    {
        xcb_query_tree_cookie_t tck = xcb_query_tree(wm->c, wm->root);
        xcb_query_tree_reply_t *trep = xcb_query_tree_reply(wm->c, tck, NULL);

        if (trep != NULL) {
            int nchild = xcb_query_tree_children_length(trep);
            xcb_window_t *children = xcb_query_tree_children(trep);
            for (int k = 0; k < nchild && n < MING_SHOWING_DESKTOP_MAX_HIDDEN; k++) {
                ming_client_t *cl = find_client(wm, children[k]);
                if (cl != NULL) {
                    /* 同一 client 的 frame 与 win 都可能出现在 root 子窗口里
                     * （CSD 时只有 win）；去重避免同一窗口占两个槽位。 */
                    size_t j;
                    bool seen = false;
                    for (j = 0u; j < n; j++) {
                        if (ordered[j] == cl) {
                            seen = true;
                            break;
                        }
                    }
                    if (!seen) {
                        ordered[n++] = cl;
                    }
                }
            }
            free(trep);
        }
    }
    /* 2) query_tree 失败或一个都没命中 → 退回 manage 序。 */
    if (n == 0u) {
        for (it = wm->clients; it != NULL && n < MING_SHOWING_DESKTOP_MAX_HIDDEN;
             it = it->next) {
            ordered[n++] = it;
        }
    }

    /* 3) 用纯逻辑挑出该隐藏的下标（豁免判定见 showing-desktop.c）。 */
    {
        bool exempt[MING_SHOWING_DESKTOP_MAX_HIDDEN];
        bool skip_taskbar[MING_SHOWING_DESKTOP_MAX_HIDDEN];
        bool fullscreen[MING_SHOWING_DESKTOP_MAX_HIDDEN];
        bool mapped[MING_SHOWING_DESKTOP_MAX_HIDDEN];
        size_t picked[MING_SHOWING_DESKTOP_MAX_HIDDEN];
        size_t npick;

        for (i = 0u; i < n; i++) {
            exempt[i] = ordered[i]->showing_desktop_exempt;
            skip_taskbar[i] = ordered[i]->skip_taskbar;
            fullscreen[i] = ordered[i]->fullscreen;
            mapped[i] = ordered[i]->mapped;
        }
        npick = ming_showing_desktop_select_hidden(exempt, skip_taskbar, fullscreen,
                                                   mapped, n, picked,
                                                   MING_SHOWING_DESKTOP_MAX_HIDDEN);
        for (i = 0u; i < npick; i++) {
            ming_client_t *cl = ordered[picked[i]];
            finish_client_input(wm, cl);
            cl->showing_desktop_hidden = true;
            (void)ming_showing_desktop_set_add(&wm->showing_desktop_wins, cl->win);
            /* 通知合成器跳过绘制（契约 §2.9 的效果落地点）。传顶层窗口：
             * SSD 时是 frame，CSD 时是客户端窗口本身，与
             * composite_update_window 的口径一致。 */
            composite_set_showing_desktop_hidden(wm->c,
                                                 cl->frame != XCB_WINDOW_NONE
                                                     ? cl->frame : cl->win, true);
        }
        printf("[ming-wm] showing-desktop enter: %zu/%zu client(s) hidden\n",
               npick, n);
    }
    fflush(stdout);
}

/* 退出显示桌面：按名单**原序**恢复（契约 §2.9"退出时必须恢复进入前的叠放
 * 顺序与焦点"）。
 *
 * 恢复动作本身很轻：清掉标记位，合成器下一帧就会重新绘制它 —— 没有 unmap/map，
 * 所以不存在"重新 map 一批窗口触发大量重绘与纹理重建"的问题（契约 §2.9 的
 * 选择理由）。这也是本方案在 2GB 机器上优于 unmap 方案的地方。
 */
static void showing_desktop_leave(ming_wm_t *wm)
{
    xcb_window_t order[MING_SHOWING_DESKTOP_MAX_HIDDEN];
    size_t n;
    size_t i;

    n = ming_showing_desktop_restore_order(&wm->showing_desktop_wins, order,
                                           MING_SHOWING_DESKTOP_MAX_HIDDEN);
    for (i = 0u; i < n; i++) {
        ming_client_t *cl = find_client(wm, order[i]);
        if (cl != NULL) {
            cl->showing_desktop_hidden = false;
            /* 让合成器重新绘制它（离屏 pixmap/damage 一直保留着，
             * 这里只是取消"跳过"，不需要重建纹理）。 */
            composite_set_showing_desktop_hidden(wm->c,
                                                 cl->frame != XCB_WINDOW_NONE
                                                     ? cl->frame : cl->win, false);
        }
    }
    /* 兜底：名单之外的 client（理论上不该有）也一并清掉，避免"退出后仍有
     * 窗口不显示"这种最糟糕的残留状态。 */
    {
        ming_client_t *it;
        for (it = wm->clients; it != NULL; it = it->next) {
            if (it->showing_desktop_hidden) {
                it->showing_desktop_hidden = false;
                composite_set_showing_desktop_hidden(wm->c,
                                                     it->frame != XCB_WINDOW_NONE
                                                         ? it->frame : it->win, false);
            }
        }
    }
    ming_showing_desktop_set_reset(&wm->showing_desktop_wins);
    printf("[ming-wm] showing-desktop leave: %zu client(s) restored\n", n);
    fflush(stdout);
}

/* 显示桌面期间新 map 的窗口要**自动隐藏**（否则用户点一下通知就露出窗口）。
 *
 * 在 decorate_and_map() 的末尾调用。只对"真的被 map 且应当隐藏"的窗口置位，
 * 并记进名单 —— 退出时它才会被恢复。
 */
static void showing_desktop_mark_new(ming_wm_t *wm, ming_client_t *cl)
{
    if (!wm->showing_desktop || cl == NULL) {
        return;
    }
    if (!ming_showing_desktop_should_hide(cl->showing_desktop_exempt,
                                          cl->skip_taskbar,
                                          cl->fullscreen, cl->mapped)) {
        return;
    }
    cl->showing_desktop_hidden = true;
    (void)ming_showing_desktop_set_add(&wm->showing_desktop_wins, cl->win);
    composite_set_showing_desktop_hidden(wm->c,
                                         cl->frame != XCB_WINDOW_NONE
                                             ? cl->frame : cl->win, true);
    printf("[ming-wm] showing-desktop: auto-hide new window 0x%08x\n", cl->win);
    fflush(stdout);
}

/* 统一入口：解析 data.l[0] → 状态机 → 执行效果 → 重发 root 属性。
 *
 * 返回 true 表示状态真的变了（调用方/日志可据此区分"幂等重复"与"真的切换"）。
 * 属性重发复用 publish_desktop_props()（§2.9 的写者），保证
 * `_NET_SHOWING_DESKTOP` 与内部状态永远一致 —— 这正是原缺陷缺的一环。
 */
static bool showing_desktop_apply(ming_wm_t *wm, uint32_t data_l0)
{
    int request = ming_showing_desktop_parse_request(data_l0);
    bool want = wm->showing_desktop;
    bool fullscreen = any_fullscreen_client(wm);

    if (request < 0) {
        printf("[ming-wm] _NET_SHOWING_DESKTOP: ignore data.l[0]=%u (not 0/1)\n",
               data_l0);
        fflush(stdout);
        return false;
    }
    if (!ming_showing_desktop_transition(wm->showing_desktop, request,
                                         fullscreen, &want)) {
        /* 幂等重复，或因全屏被拒绝（契约 §2.9：属性保持 0，T-SUP-33）。 */
        if (request == 1 && !wm->showing_desktop && fullscreen) {
            printf("[ming-wm] _NET_SHOWING_DESKTOP: refuse enter (fullscreen "
                   "window present, contract 2.9)\n");
        } else {
            printf("[ming-wm] _NET_SHOWING_DESKTOP: idempotent (already %d)\n",
                   wm->showing_desktop ? 1 : 0);
        }
        fflush(stdout);
        return false;
    }

    wm->showing_desktop = want;
    if (want) {
        showing_desktop_enter(wm);
    } else {
        showing_desktop_leave(wm);
    }
    /* 契约 §2.9：切换后必须重发 root 属性（唯一真相源）。 */
    publish_desktop_props(wm);
    xcb_flush(wm->c);
    printf("[ming-wm] _NET_SHOWING_DESKTOP = %u\n", want ? 1u : 0u);
    fflush(stdout);
    return true;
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

/* WM_PROTOCOLS 扫描的**唯一**实现（契约 §6.1）。
 *
 * 原来 ping / delete 各抄了一份一模一样的"读属性 + 线性扫描"，P0 又要加
 * WM_TAKE_FOCUS 的第三份 —— 三份拷贝必然漂移（读的长度、free 时机、NULL
 * 处理任何一处改了另外两份不跟）。抽成一个函数，三处协议判定共用。
 * 读一次属性、找不到就是 false（客户端未声明该协议）。 */
static bool client_declares_protocol(ming_wm_t *wm, xcb_window_t win, xcb_atom_t proto)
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
        if (list[i] == proto) {
            found = true;
            break;
        }
    }
    free(rep);
    return found;
}

/* 契约 §6.1：只有声明了 _NET_WM_PING 才 ping（未声明永不 ping）。 */
static bool client_declares_ping(ming_wm_t *wm, xcb_window_t win)
{
    return client_declares_protocol(wm, win, wm->atoms.v[MING_ATOM_NET_WM_PING]);
}

/* 契约 §6.1（ICCCM 4.2.8）：只有 WM_PROTOCOLS 里声明了 WM_DELETE_WINDOW 的
 * 客户端才接受"优雅关闭"。老式程序（xclock/xcalc/xeyes 等）不声明这个协议，
 * 无条件发 ClientMessage 会被**静默忽略** → 用户点关闭毫无反应 → 以为系统卡了
 * （DE-MING-2650 P2-4）。 */
static bool client_declares_delete(ming_wm_t *wm, xcb_window_t win)
{
    return client_declares_protocol(wm, win, wm->atoms.v[MING_ATOM_WM_DELETE_WINDOW]);
}

/* ICCCM 4.1.7: Locally Active and Globally Active both use this protocol. */
static bool client_declares_take_focus(ming_wm_t *wm, xcb_window_t win)
{
    return client_declares_protocol(wm, win, wm->atoms.v[MING_ATOM_WM_TAKE_FOCUS]);
}

/* 前向声明：decorate_and_map 在定义前就要用标题栏重绘。 */
static void titlebar_redraw(ming_wm_t *wm, ming_client_t *cl);
static void titlebar_redraw_all(ming_wm_t *wm);
static bool send_wm_delete(ming_wm_t *wm, ming_client_t *cl, uint32_t timestamp);
static void publish_wm_state(ming_wm_t *wm, ming_client_t *cl);
static void publish_allowed_actions(ming_wm_t *wm, ming_client_t *cl);
/* M7：吸附。drag_begin 要调它"先还原再拖"（见该函数注释），而 drag_begin
 * 定义在 apply_snap 之前 —— 所以前置声明必须放在这里，不能放在
 * apply_maximized 那一组（那组在 drag_begin 之后，会变成
 * "static declaration follows non-static declaration" 编译错误）。 */
static void apply_snap(ming_wm_t *wm, ming_client_t *cl, ming_snap_zone_t zone);
static void wm_screen_rect(ming_wm_t *wm, ming_rect_t *out);
/* P0：交互三件事（拖动 / raise / 焦点）在 manage 流程与事件循环里都要用。 */
static const ming_rect_t *client_monitor(ming_wm_t *wm, ming_client_t *cl);
static void focus_window(ming_wm_t *wm, ming_client_t *cl);
static void focus_fallback(ming_wm_t *wm);
static void switch_workspace(ming_wm_t *wm, uint32_t target);
static void raise_window(ming_wm_t *wm, ming_client_t *cl);
static bool handle_pointer_press(ming_wm_t *wm, ming_client_t *cl, bool from_client,
                                 int32_t px, int32_t py, int32_t root_x, int32_t root_y);
static void drag_motion(ming_wm_t *wm, ming_client_t *cl, int32_t pointer_root_x,
                        int32_t pointer_root_y);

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

/* P0：在客户端窗口上装**被动按钮 grab**。
 *
 * 为什么必须有这个：客户区的 ButtonPress 我们**根本收不到**，只靠事件掩码
 * 是不行的 —— 客户端（GTK/Qt/终端）自己 select 了 ButtonPress，事件直接投给
 * 它，WM 连影子都看不见。经典 WM（dwm/i3/openbox/xfwm4）统一的做法是
 * 在客户窗口上 xcb_grab_button 装被动 grab：按下时服务器把指针**冻结**并
 * 把事件发给 WM，WM 处理完（raise / 聚焦 / 拖动）再 allow_events(REPLAY_POINTER)
 * 让服务器把这次按下重放给客户端 —— 应用照常收到点击，但层级与焦点已经由
 * WM 决定。没有 grab 的后果：既不能点选切换、也不能 raise，而"加掩码"这个
 * 直觉做法完全无效（掩码只能加给**我们自己的**窗口）。
 *
 * 参数说明：
 *   - ANY 修饰键：Alt+点击、Ctrl+点击 也要能切换窗口（用户不会先松修饰键）；
 *   - 同步冻结指针直到 WM 明确放行，这样 X11 才能重放客户端的点击；
 *   - confine_to / cursor = NONE：不限制指针、不换光标；
 *   - owner_events = false：事件发给我们，不是客户端。
 * 只 grab 左键（Button1）：右键/中键（应用菜单、粘贴）不需要 WM 介入，
 * grab 了反而要每条路径都记得放行，风险大于收益。 */
static void grab_client_buttons(ming_wm_t *wm, ming_client_t *cl)
{
    xcb_grab_button(wm->c,
                    0,                          /* owner_events = false */
                    cl->win,                    /* grab_window */
                    XCB_EVENT_MASK_BUTTON_PRESS,
                    XCB_GRAB_MODE_SYNC,         /* pointer_mode: required for ReplayPointer */
                    XCB_GRAB_MODE_ASYNC,        /* keyboard_mode */
                    XCB_WINDOW_NONE,            /* confine_to */
                    XCB_CURSOR_NONE,            /* cursor */
                    1u,                         /* button = Button1 */
                    XCB_MOD_MASK_ANY);          /* modifiers */
}

static bool client_visible_here(const ming_wm_t *wm, const ming_client_t *cl);

/* QA 白名单：仅固定事件名、XID、几何与数字标志，绝不打印字符串属性。 */
static void placement_trace(const ming_wm_t *wm, xcb_window_t win, const char *event,
                            ming_rect_t geom, uint32_t flags)
{
    if (!wm->frame_stats) { return; }
    printf("[ming-wm] placement %u %s %d %d %d %d %u\n", win, event,
           geom.x, geom.y, geom.w, geom.h, flags);
    fflush(stdout);
}

/* 同时检查 WM_CLASS 的 instance/class 和 GTK 应用 ID，避免将系统浮层、
 * 安装器或焦点辅助窗口误认作普通主窗口。 */
static bool placement_app_name(const unsigned char *data, size_t size, bool search_main,
                               bool installer_main)
{
    static const char *const reserved[] = {
        "shell", "desktop", "panel", "dock", "lock", "greeter", "installer", "calamares",
        "oobe", "helper", "popup", "notification", "launcher", "osd", "ming-search",
        "ming.search", "ming-ime", "focus-proxy", "splash", "tooltip"
    };
    char name[257];
    if (size == 0 || size >= sizeof(name) || !data[0]) { return false; }
    for (size_t i = 0; i < size; i++) {
        name[i] = data[i] ? (char)tolower(data[i]) : ' ';
    }
    name[size] = '\0';
    /* WM_CLASS 是 instance\0class\0。只有 GTK ID 精确匹配时，才接受
     * 主程序的一对同名字段。辅助窗口、同前缀应用均不继承例外。 */
    if (installer_main) {
        return strcmp(name, "ming-install ming-install ") == 0;
    }
    if (search_main && (strcmp(name, "ming-search ming-search ") == 0
                        || strcmp(name, "os.ming.search os.ming.search ") == 0)) {
        return true;
    }
    for (size_t i = 0; i < sizeof(reserved) / sizeof(reserved[0]); i++) {
        if (strstr(name, reserved[i])) { return false; }
    }
    return true;
}

/* 只在第一次 MapRequest 上调用。将属性请求一起发出，避免每项一次同步往返。
 * X11 的 (0,0) 可以是明确位置，ICCCM 的 USPosition 和 PPosition 均须保留。 */
static bool placement_allowed(ming_wm_t *wm, ming_client_t *cl, bool *maximize)
{
    enum { TYPE, GTK_ID, CLASS, HINTS, SIZE_HINTS, TRANSIENT, STATE, STRUT, PARTIAL, COUNT };
    static const char *const reasons[COUNT] = {
        "type", "gtk-id", "class", "hints", "size-hints", "transient", "state", "strut", "partial"
    };
    xcb_window_t win = cl->win;
    const xcb_atom_t *a = wm->atoms.v;
    const xcb_atom_t properties[COUNT] = {
        a[MING_ATOM_NET_WM_WINDOW_TYPE], a[MING_ATOM_GTK_APPLICATION_ID], XCB_ATOM_WM_CLASS,
        XCB_ATOM_WM_HINTS, XCB_ATOM_WM_NORMAL_HINTS, XCB_ATOM_WM_TRANSIENT_FOR,
        a[MING_ATOM_NET_WM_STATE], a[MING_ATOM_NET_WM_STRUT], a[MING_ATOM_NET_WM_STRUT_PARTIAL]
    };
    xcb_get_property_cookie_t cookies[COUNT];
    bool allowed = true;
    bool search_main = false;
    bool installer_main = false;
    *maximize = false;
    for (int i = 0; i < COUNT; i++) {
        cookies[i] = xcb_get_property(wm->c, 0, win, properties[i],
                                      XCB_GET_PROPERTY_TYPE_ANY, 0, 64);
    }
    for (int i = 0; i < COUNT; i++) {
        xcb_get_property_reply_t *r = xcb_get_property_reply(wm->c, cookies[i], NULL);
        bool prior = allowed;
        if (!r || r->bytes_after) {
            allowed = false;
        } else {
            int bytes = xcb_get_property_value_length(r);
            const uint32_t *values = xcb_get_property_value(r);
            if (i == TYPE) {
                allowed &= r->type == XCB_ATOM_ATOM && r->format == 32 && bytes == 4
                           && values[0] == a[MING_ATOM_NET_WM_WINDOW_TYPE_NORMAL];
            } else if (i == GTK_ID && r->type != XCB_NONE) {
                static const char search_id[] = "os.ming.Search";
                static const char installer_id[] = "os.ming.Installer";
                search_main = r->type == a[MING_ATOM_UTF8_STRING] && r->format == 8
                    && bytes == (int)sizeof(search_id) - 1
                    && !memcmp(values, search_id, sizeof(search_id) - 1u);
                installer_main = r->type == a[MING_ATOM_UTF8_STRING] && r->format == 8
                    && bytes == (int)sizeof(installer_id) - 1
                    && !memcmp(values, installer_id, sizeof(installer_id) - 1u);
                allowed &= search_main || installer_main || (r->format == 8
                    && placement_app_name((const unsigned char *)values, (size_t)bytes, false, false));
            } else if (i == CLASS) {
                allowed &= r->format == 8
                    && placement_app_name((const unsigned char *)values, (size_t)bytes,
                                          search_main, installer_main);
            } else if (i == SIZE_HINTS && r->type != XCB_NONE) {
                allowed &= r->format == 32 && bytes >= 4 && !(values[0] & (1u | 4u));
            } else if (i == HINTS && r->type != XCB_NONE) {
                allowed &= r->format == 32 && bytes >= 12
                           && (!(values[0] & 1u) || values[1])   /* InputHint */
                           && (!(values[0] & 2u) || values[2] == 1u);
            } else if (i == STATE && r->type == XCB_ATOM_ATOM && r->format == 32 && bytes == 8) {
                /* Firefox 在映射前声明最大化。只接受完整的一对，其他状态
                 * （如全屏、跳过任务栏或模态）仍交给原有窗口策略。 */
                xcb_atom_t h = a[MING_ATOM_NET_WM_STATE_MAXIMIZED_HORZ];
                xcb_atom_t v = a[MING_ATOM_NET_WM_STATE_MAXIMIZED_VERT];
                *maximize = (values[0] == h && values[1] == v)
                            || (values[0] == v && values[1] == h);
                allowed &= *maximize;
            } else if (bytes) {
                allowed = false;
            }
        }
        if (wm->frame_stats && prior && !allowed) {
            uint32_t flags = 0;
            if (r && r->format == 32 && xcb_get_property_value_length(r) >= 4) {
                const uint32_t *v = xcb_get_property_value(r);
                if (i == SIZE_HINTS || i == HINTS) { flags = v[0]; }
                if (i == STATE) {
                    for (int j = 0; j < xcb_get_property_value_length(r) / 4; j++) {
                        if (v[j] == a[MING_ATOM_NET_WM_STATE_FULLSCREEN]) { flags |= 1u; }
                        if (v[j] == a[MING_ATOM_NET_WM_STATE_MAXIMIZED_HORZ]) { flags |= 2u; }
                        if (v[j] == a[MING_ATOM_NET_WM_STATE_MAXIMIZED_VERT]) { flags |= 4u; }
                        if (v[j] == a[MING_ATOM_NET_WM_STATE_FOCUSED]) { flags |= 8u; }
                    }
                }
            }
            placement_trace(wm, win, reasons[i], cl->client_geom, flags);
        }
        free(r);
    }
    return allowed;
}

static void place_initial_csd(ming_wm_t *wm, ming_client_t *cl)
{
    if (cl->client_geom.x || cl->client_geom.y || cl->showing_desktop_exempt
        || cl->desktop != wm->current_desktop) {
        placement_trace(wm, cl->win, "skip", cl->client_geom,
                        (cl->showing_desktop_exempt ? 1u : 0u)
                        | (cl->desktop != wm->current_desktop ? 2u : 0u));
        return;
    }
    bool maximize;
    if (!placement_allowed(wm, cl, &maximize)) { return; }
    ming_client_t *active = find_client(wm, wm->active);
    const ming_rect_t *monitor = &wm->monitor;
    if (client_visible_here(wm, active)) {
        monitor = client_monitor(wm, active);
    } else if (wm->monitor_count > 1) {
        xcb_query_pointer_reply_t *p = xcb_query_pointer_reply(
            wm->c, xcb_query_pointer(wm->c, wm->root), NULL);
        if (p && p->same_screen) {
            ming_rect_t point = {p->root_x, p->root_y, 1, 1};
            int idx = ming_monitor_for_rect(&point, wm->monitors, wm->monitor_count);
            if (idx >= 0 && (size_t)idx < wm->monitor_count) { monitor = &wm->monitors[idx]; }
        }
        free(p);
    }
    ming_rect_t screen;
    wm_screen_rect(wm, &screen);
    ming_rect_t area = ming_strut_workarea(&wm->struts, &screen, monitor);
    placement_trace(wm, cl->win, "area", area, 0);
    if (geometry_center_initial(&cl->client_geom, &area)) {
        placement_trace(wm, cl->win, "center", cl->client_geom, 0);
        uint16_t mask = XCB_CONFIG_WINDOW_X | XCB_CONFIG_WINDOW_Y;
        if (maximize) {
            /* 先保存还原位置，再一次性配置最终几何。首次映射不显示
             * 中间窗口，F11 使用独立的 saved_geom，互不覆盖。 */
            cl->maximized_saved_geom = cl->client_geom;
            cl->maximized_h = cl->maximized_v = true;
            cl->client_geom = area;
            mask |= XCB_CONFIG_WINDOW_WIDTH | XCB_CONFIG_WINDOW_HEIGHT;
            placement_trace(wm, cl->win, "maximize", area, 6u);
        }
        uint32_t geometry[4] = {(uint32_t)cl->client_geom.x, (uint32_t)cl->client_geom.y,
                                (uint32_t)cl->client_geom.w, (uint32_t)cl->client_geom.h};
        xcb_configure_window(wm->c, cl->win, mask, geometry);
        client_update_monitor(wm, cl);
    } else {
        placement_trace(wm, cl->win, "size", cl->client_geom, 0);
    }
}

/* Position a verified prompt immediately above the currently managed
 * foreground window, not above the entire root stack. Do it before mapping
 * so a lock surface already covering that client stays on top. */
static void agent_stack_before_map(ming_wm_t *wm, ming_client_t *cl)
{
    if (!cl->agent_map_pending) { return; }
    ming_client_t *previous = find_client(wm, cl->agent_previous);
    xcb_window_t top = cl->frame ? cl->frame : cl->win;
    if (previous && previous != cl && client_visible_here(wm, previous)) {
        uint32_t order[] = {previous->frame ? previous->frame : previous->win, XCB_STACK_MODE_ABOVE};
        xcb_configure_window(wm->c, top, XCB_CONFIG_WINDOW_SIBLING | XCB_CONFIG_WINDOW_STACK_MODE, order);
    } else {
        /* The lock can own X input even when there is no managed client. */
        xcb_get_input_focus_reply_t *focus = xcb_get_input_focus_reply(
            wm->c, xcb_get_input_focus(wm->c), NULL);
        if (focus && focus->focus > XCB_INPUT_FOCUS_POINTER_ROOT && focus->focus != cl->win &&
            focus->focus != wm->root && !find_client(wm, focus->focus)) {
            uint32_t order[] = {focus->focus, XCB_STACK_MODE_BELOW};
            xcb_configure_window(wm->c, top, XCB_CONFIG_WINDOW_SIBLING | XCB_CONFIG_WINDOW_STACK_MODE, order);
        }
        free(focus);
    }
}

static void agent_prepare_map(ming_wm_t *wm, ming_client_t *cl)
{
    cl->agent_map_pending = !cl->showing_desktop_exempt &&
        ming_verified_agent_window(wm->c, &wm->atoms, cl->win);
    cl->agent_previous = wm->active;
}

/* Never replay a stale focus request after unlock, workspace navigation or
 * an intervening click. Let the normal ICCCM path deliver WM_TAKE_FOCUS. */
static void agent_mapped(ming_wm_t *wm, ming_client_t *cl)
{
    if (!cl->agent_map_pending) { return; }
    cl->agent_map_pending = false;
    /* Any reparent-caused UnmapNotify precedes this MapNotify. Do not
     * consume the first genuine dismissal as a WM-generated unmap. */
    cl->ignore_unmap_self = false;
    if (wm->keyboard_interaction_active || wm->showing_desktop ||
        !client_visible_here(wm, cl) || cl->fullscreen ||
        wm->active != cl->agent_previous ||
        !ming_verified_agent_window(wm->c, &wm->atoms, cl->win) ||
        !ming_agent_focus_safe(wm->c, wm->root, wm->active, cl->win)) {
        return;
    }
    focus_window(wm, cl);
    printf("[ming-wm] verified local authentication dialog requested focus\n");
    fflush(stdout);
}

/* 契约 §5.3 顺序硬约束：写 _NET_FRAME_EXTENTS → Reparent → Map → 首个 ConfigureNotify。 */
static void decorate_and_map(ming_wm_t *wm, ming_client_t *cl, bool map_now, bool initial)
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
        /* DE-MING-2650 缺陷 2：客户端窗口必须订阅 PROPERTY_CHANGE，否则
         * wm.c 的 XCB_PROPERTY_NOTIFY 分支永远收不到客户端事件 ——
         * 应用改标题（_NET_WM_NAME / WM_NAME）后标题栏**永不刷新**。
         * 只给 client 窗口加，不给 frame 加（frame 的掩码见 decorate_and_map
         * 的 SSD 分支：那里不需要属性变化，多订阅只是噪音）。
         *
         * 注意用 change 而不是覆盖式设置：这里只加 PROPERTY_CHANGE 这一位，
         * 不动客户端自己 select 的其它事件。 */
        {
            uint32_t pmask = XCB_EVENT_MASK_PROPERTY_CHANGE;
            xcb_change_window_attributes(wm->c, cl->win,
                                         XCB_CW_EVENT_MASK, &pmask);
        }
        /* P0：客户区点击要靠被动 grab 才到得了 WM（CSD 窗口尤其重要 ——
         * 它没有 frame，标题栏是应用自己画的，没有 grab 就既不能点选切换
         * 也不能 raise）。与 SSD 分支同一个函数，见那里的详细说明。 */
        grab_client_buttons(wm, cl);
        if (map_now) {
            if (initial) { place_initial_csd(wm, cl); }
            agent_stack_before_map(wm, cl);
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
    extents[2] = ming_frame_height;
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
    /* Track unpressed motion too. Repaint only on slot changes. */
    values[1] = XCB_EVENT_MASK_SUBSTRUCTURE_REDIRECT | XCB_EVENT_MASK_SUBSTRUCTURE_NOTIFY
                | XCB_EVENT_MASK_EXPOSURE | XCB_EVENT_MASK_BUTTON_PRESS
                | XCB_EVENT_MASK_BUTTON_RELEASE | XCB_EVENT_MASK_BUTTON_1_MOTION
                | XCB_EVENT_MASK_POINTER_MOTION | XCB_EVENT_MASK_ENTER_WINDOW | XCB_EVENT_MASK_LEAVE_WINDOW;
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
    /* DE-MING-2650 缺陷 2（P1）：客户端窗口的事件掩码必须含 PROPERTY_CHANGE，
     * 否则主循环的 XCB_PROPERTY_NOTIFY 分支永远收不到客户端事件 ——
     * titlebar_redraw 只在 manage 时被调一次，应用之后 set_title 全无反应。
     * 只给 client 窗口加：frame 窗口的属性变化对我们没有意义。 */
    {
        uint32_t pmask = XCB_EVENT_MASK_PROPERTY_CHANGE;

        xcb_change_window_attributes(wm->c, cl->win, XCB_CW_EVENT_MASK, &pmask);
    }
    /* P0：客户区点击的被动 grab（见 grab_client_buttons 的说明）。 */
    grab_client_buttons(wm, cl);
    /* 3) 只在需要时 map；adoption 遇到的已最小化窗口保持 unmap */
    if (map_now) {
        agent_stack_before_map(wm, cl);
        xcb_map_window(wm->c, cl->frame);
        xcb_map_window(wm->c, cl->win);
        cl->mapped = true;
        cl->mapped_at_ms = now_ms();
    } else {
        cl->mapped = false;
    }
    /* 契约 §2.9：显示桌面期间新 map 的窗口要**自动隐藏**（只置"不绘制"
     * 标记位，不 unmap）。否则用户点一下通知/打开一个应用，窗口就直接盖在
     * 桌面上 —— "显示桌面"状态被静默破坏。必须在 mapped 更新之后调用，
     * 否则 should_hide 会因 mapped==false 而跳过它。 */
    showing_desktop_mark_new(wm, cl);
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
        composite_track_window(wm->c, old_frame, false, false);
        composite_track_window(wm->c, cl->win, true, false);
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
static bool should_manage(ming_wm_t *wm, xcb_window_t win, uint8_t map_state, bool *iconic)
{
    xcb_get_window_attributes_cookie_t ack;
    xcb_get_window_attributes_reply_t *arep;
    bool ok = true;

    *iconic = false;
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
    if (map_state != XCB_MAP_STATE_VIEWABLE) {
        /* A withdrawn X11 helper is not an application to adopt. Preserve
         * minimized or off-workspace clients from a previous WM. */
        xcb_atom_t state = wm->atoms.v[MING_ATOM_WM_STATE];
        xcb_get_property_reply_t *reply = xcb_get_property_reply(
            wm->c, xcb_get_property(wm->c, 0, win, state, state, 0u, 2u), NULL);
        uint32_t value = 0u;

        if (reply && reply->format == 32 && xcb_get_property_value_length(reply) >= 4) {
            value = *(const uint32_t *)xcb_get_property_value(reply);
        }
        free(reply);
        if (value != 1u && value != 3u) {
            return false;
        }
        *iconic = value == 3u;
    }
    return !wintype_is_unmanaged(wm, win);
}

/* 读窗口 `_NET_WM_WINDOW_TYPE` 的**首个** atom，并判断它是否"不受显示桌面
 * 影响"（DOCK / DESKTOP，见 ming_showing_desktop_type_exempt）。
 *
 * 只看 list[0]：与 wintype_is_unmanaged() 的既有约定一致（契约 §4.0 的
 * 单张表按首个类型决定层级/装饰/焦点/任务栏四列），两处判定不能不一致，
 * 否则会出现"按 unmanaged 处理了却仍被显示桌面隐藏"这种自相矛盾的状态。
 *
 * 返回 true = 豁免（不隐藏）。读失败/未设置 → false（按 NORMAL 处理）。
 * 在 manage 时调用一次并缓存到 cl->showing_desktop_exempt：进入显示桌面时
 * 要为每个 client 判定，届时再逐窗口 get_property 会产生 N 次 round-trip。 */
static bool client_showing_desktop_exempt(ming_wm_t *wm, xcb_window_t win, bool *normal,
                                           bool *explicit_normal)
{
    xcb_get_property_cookie_t ck;
    xcb_get_property_reply_t *rep;
    xcb_atom_t *list;
    uint32_t n;
    bool exempt = false;
    *normal = false;
    *explicit_normal = false;

    ck = xcb_get_property(wm->c, 0, win, wm->atoms.v[MING_ATOM_NET_WM_WINDOW_TYPE],
                          XCB_ATOM_ATOM, 0u, 1u);
    rep = xcb_get_property_reply(wm->c, ck, NULL);
    if (rep == NULL) {
        return false;
    }
    list = (xcb_atom_t *)xcb_get_property_value(rep);
    n = (uint32_t)xcb_get_property_value_length(rep) / 4u;
    *normal = rep->type == XCB_ATOM_NONE ||
        (rep->type == XCB_ATOM_ATOM && rep->format == 32 && n && list[0] == wm->atoms.v[MING_ATOM_NET_WM_WINDOW_TYPE_NORMAL]);
    *explicit_normal = *normal && n == 1u && !rep->bytes_after;
    if (n > 0u) {
        /* 用原子名反查（ewmh_atom_name 是静态表），把 XID 变回契约里的名字，
         * 于是"哪些类型豁免"这条策略只存在于 showing-desktop.c 一处。 */
        size_t i;
        for (i = 0u; i < (size_t)MING_ATOM_COUNT; i++) {
            if (wm->atoms.v[i] == list[0]) {
                exempt = ming_showing_desktop_type_exempt(ewmh_atom_name(i));
                break;
            }
        }
    }
    free(rep);
    return exempt;
}

/* ICCCM WM_STATE tracks iconification, not workspace visibility. */
static void publish_icon_state(ming_wm_t *wm, const ming_client_t *cl)
{
    xcb_atom_t state = wm->atoms.v[MING_ATOM_WM_STATE];
    uint32_t values[2] = { cl->hidden ? 3u : 1u, XCB_WINDOW_NONE };

    xcb_change_property(wm->c, XCB_PROP_MODE_REPLACE, cl->win, state, state, 32u, 2u, values);
}

static bool client_visible_here(const ming_wm_t *wm, const ming_client_t *cl)
{
    return cl && cl->mapped && !cl->hidden && !cl->showing_desktop_hidden
           && ming_workspace_should_show(cl->desktop, wm->current_desktop, cl->sticky);
}

static void present_motion(ming_wm_t *wm, ming_client_t *cl, ming_motion_kind_t kind)
{
    if (wm->minimal || !composite_is_active() || !cl->motion_normal || cl->agent_map_pending ||
        cl->fullscreen || cl->showing_desktop_exempt || !client_visible_here(wm, cl)) {
        return;
    }
    ming_rect_t icon = {0};
    if (kind == MING_MOTION_MINIMIZE || kind == MING_MOTION_RESTORE) {
        /* Only transitions to/from the taskbar need an icon lookup. Never
         * query a withdrawn window, nor poll the X server for animation. */
        xcb_get_property_cookie_t cookie = xcb_get_property(wm->c, 0, cl->win,
            wm->atoms.v[MING_ATOM_NET_WM_ICON_GEOMETRY], XCB_ATOM_CARDINAL, 0u, 4u);
        xcb_get_property_reply_t *reply = xcb_get_property_reply(wm->c, cookie, NULL);
        if (reply && reply->format == 32 && reply->type == XCB_ATOM_CARDINAL &&
            !reply->bytes_after && xcb_get_property_value_length(reply) == 16) {
            uint32_t *values = xcb_get_property_value(reply);
            icon = (ming_rect_t){(int32_t)values[0], (int32_t)values[1],
                                 (int32_t)values[2], (int32_t)values[3]};
        }
        free(reply);
    }
    composite_transition(cl->frame ? cl->frame : cl->win, kind, client_monitor(wm, cl),
                         &icon, wm->settings_path, cl->frame != XCB_NONE);
}

static void manage_window(ming_wm_t *wm, xcb_window_t win, bool map_now, bool iconic, bool initial)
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
    cl->hidden = iconic;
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
    if (initial && wm->frame_stats) {
        ming_rect_t raw = {grep->x, grep->y, grep->width, grep->height};
        placement_trace(wm, win, "map", raw, grep->border_width);
    }
    initial = initial && grep->width > 1 && grep->height > 1 && !grep->border_width;
    cl->desktop = wm->new_window_primary ? 0u : wm->current_desktop;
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
    /* As for ping/delete, cache the protocol advertised on map. */
    cl->take_focus_supported = client_declares_take_focus(wm, win);
    /* 契约 §2.9：DOCK / DESKTOP 窗口**不受**显示桌面影响（"只留桌面与 dock"）。
     * 与 ping/take_focus 同样在 manage 时读一次并缓存。 */
    xcb_get_property_cookie_t transient = xcb_get_property(
        wm->c, 0, win, XCB_ATOM_WM_TRANSIENT_FOR, XCB_GET_PROPERTY_TYPE_ANY, 0, 1);
    bool explicit_normal;
    cl->showing_desktop_exempt = client_showing_desktop_exempt(wm, win, &cl->motion_normal,
                                                               &explicit_normal);
    xcb_get_property_reply_t *parent = xcb_get_property_reply(wm->c, transient, NULL);
    cl->motion_normal = cl->motion_normal && parent && parent->type == XCB_ATOM_NONE;
    free(parent);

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

    publish_icon_state(wm, cl);
    if (initial && map_now && !iconic) { agent_prepare_map(wm, cl); }
    decorate_and_map(wm, cl, map_now, initial);
    if (map_now) { titlebar_redraw(wm, cl); }
    /* 合成器：捕获 root 上的直接子窗口（SSD=frame / CSD=客户端）。 */
    {
        bool tracked = (cl->frame != XCB_WINDOW_NONE);
        xcb_window_t top = tracked ? cl->frame : cl->win;
        ming_rect_t tr;
        client_top_rect(cl, &tr);
        /* Only a fresh borderless normal CSD has no reparent or frame
         * extent to account for. Unknown types keep the original path. */
        bool local_csd = initial && !tracked && explicit_normal && cl->motion_normal &&
            !cl->agent_map_pending && !wm->showing_desktop && !wm->fullscreen_refcount &&
            wm->monitor_count == 1u && wm->randr_available && client_visible_here(wm, cl) &&
            !wm->monitor.x && !wm->monitor.y && wm->monitor.w == wm->screen->width_in_pixels &&
            wm->monitor.h == wm->screen->height_in_pixels;
        composite_track_window(wm->c, top, true, local_csd);
        composite_update_window(wm->c, top, &tr, cl->mapped, cl->fullscreen);
    }
    if (initial && map_now && !iconic) { present_motion(wm, cl, MING_MOTION_OPEN); }
    publish_client_list(wm);
    if (iconic) {
        publish_wm_state(wm, cl);
    }
    /* Keep an existing visible user's focus, but never let an unmapped
     * helper capture the first application launch or its shortcuts. */
    if (client_visible_here(wm, cl) && !cl->showing_desktop_exempt
        && !cl->agent_map_pending && !client_visible_here(wm, find_client(wm, wm->active))) {
        focus_window(wm, cl);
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
    /* 契约 §2.9：显示桌面期间被隐藏的窗口被销毁 → 从名单里剔除。
     * 不剔除的后果：退出显示桌面时会对一个已失效的 XID 做恢复动作
     * （X 会回 BadWindow，且名单里那条永远清不掉）。 */
    if (cl->showing_desktop_hidden) {
        (void)ming_showing_desktop_set_remove(&wm->showing_desktop_wins, cl->win);
        cl->showing_desktop_hidden = false;
    }
    /* A lost window cannot deliver the release or finish a keyboard move. */
    finish_client_input(wm, cl);
    /* Drop the named pixmap before clearing the frame XID. */
    composite_track_window(wm->c, cl->frame ? cl->frame : cl->win, false, false);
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
    /* DE-MING-2650 P0：焦点窗口消失 → 把焦点交给剩下的第一个窗口，并且**真的**
     * 设 input focus（旧代码只改 wm->active，键盘焦点还留在已销毁的窗口上，
     * 之后整个桌面打不进字）。没有剩余窗口 → 焦点退回 PointerRoot（ICCCM
     * 的默认回退语义），绝不留一个悬空的 focus 指向已销毁的 XID。
     * 注意必须在 free(cl) 之前取好 fallback 指针。 */
    if (wm->active == cl->win) {
        xcb_window_t gone = cl->win;

        focus_fallback(wm);
        printf("[ming-wm] focus fallback 0x%08x -> 0x%08x\n", gone, wm->active);
        fflush(stdout);
    }
    free(cl);
    wm->client_count--;
    /* 契约 §2.2：移除必须与 DestroyNotify 同一事件循环轮次完成。 */
    publish_client_list(wm);
    /* DE-MING-2650 P0：窗口消失可能带走一条 strut（窗口自己就是 dock 时；
     * 也可能是它 map/unmap 让 root 子树变了）→ 重算 workarea 并重发属性。
     * 这里与 DestroyNotify/UnmapNotify 的 root 分支互补：那条路径只在
     * event == root 时触发，而 unmanage 可能由客户端自己的 WithdrawWindow
     * 引起（没有 root 的 DestroyNotify）。 */
    if (!wm->minimal) {
        workarea_recollect(wm);   /* D1：minimal 不维护 workarea */
    }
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

    /* The server removes a reparented client's pixels from the frame
     * before the WM sees UnmapNotify. Preserve just that surface once.
     * This is never the signal to start a close transition. */
    if (!wm->minimal && cl->frame && cl->motion_normal && !cl->fullscreen &&
        !cl->agent_map_pending && !cl->showing_desktop_exempt && client_visible_here(wm, cl)) {
        composite_prepare_close(cl->frame, wm->settings_path);
    }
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

static int titlebar_width(const ming_client_t *cl)
{
    return MING_FRAME_LEFT + cl->client_geom.w + MING_FRAME_RIGHT;
}

static jade_button titlebar_at(const ming_client_t *cl, int x, int y)
{
    if (cl->frame == XCB_NONE || cl->fullscreen) { return JADE_NONE; }
    return jade_hit(jade, titlebar_width(cl), x, y);
}

/* Cache shared glyphs in host byte order (local X11). Only four shapes and
 * six states. No per-window pixmaps, round trip or text layout on hover. */
static void titlebar_buttons(ming_wm_t *wm, ming_client_t *cl, xcb_gcontext_t gc)
{
    static struct {
        bool valid;
        uint32_t pixels[JADE_MAX_SIZE * JADE_MAX_SIZE];
    } cache[4][6];
    int size = jade_size(jade);
    bool active = wm->active == cl->win || cl->focused;
    for (int i = JADE_CLOSE; i <= JADE_MIN; ++i) {
        jade_button b = (jade_button)i;
        bool restore = b == JADE_MAX && cl->maximized_h && cl->maximized_v;
        int x = jade_x(jade, titlebar_width(cl), b);
        int y = (jade.height - size) / 2;
        bool over = b == cl->hover, down = b == cl->pressed;
        int shape = restore ? 3 : i - 1;
        int state = (active ? 3 : 0) + (over ? (down ? 2 : 1) : 0);
        uint32_t *pixels = cache[shape][state].pixels;
        if (x < 0) { continue; }
        if (!cache[shape][state].valid) {
            jade_render(jade, b, restore, active, over, down, pixels);
            cache[shape][state].valid = true;
        }
        if (wm->screen->root_depth == 24 || wm->screen->root_depth == 32) {
            xcb_put_image(wm->c, XCB_IMAGE_FORMAT_Z_PIXMAP, cl->frame, gc,
                          size, size, x, y, 0, wm->screen->root_depth,
                          size * size * 4, (const uint8_t *)pixels);
        } else {
            /* Unusual legacy depth: use the server's black and white pixels
             * rather than assuming an RGB565 mask or row stride. */
            uint32_t ink = jade.dark ? wm->screen->white_pixel : wm->screen->black_pixel;
            uint32_t bg = jade.dark ? wm->screen->black_pixel : wm->screen->white_pixel;
            xcb_rectangle_t rect = {x, y, size, size};
            xcb_change_gc(wm->c, gc, XCB_GC_FOREGROUND, over ? &ink : &bg);
            xcb_poly_fill_rectangle(wm->c, cl->frame, gc, 1, &rect);
            xcb_change_gc(wm->c, gc, XCB_GC_FOREGROUND, over ? &bg : &ink);
            int cx = x + size / 2, cy = y + size / 2 + (over && down);
            if (b == JADE_MAX) {
                xcb_rectangle_t box = {cx - 5, cy - 5, 10, 10};
                xcb_poly_rectangle(wm->c, cl->frame, gc, 1, &box);
                if (restore) {
                    box.x -= 2; box.y += 2;
                    xcb_poly_rectangle(wm->c, cl->frame, gc, 1, &box);
                }
            } else {
                int d = b == JADE_MIN ? 0 : 5;
                xcb_segment_t marks[] = {{cx-5,cy-d,cx+5,cy+d}, {cx-5,cy+d,cx+5,cy-d}};
                xcb_poly_segment(wm->c, cl->frame, gc, 2, marks);
            }
        }
    }
}

static void titlebar_pointer(ming_wm_t *wm, ming_client_t *cl, jade_button hover,
                             jade_button pressed)
{
    if (cl->hover == hover && cl->pressed == pressed) { return; }
    cl->hover = hover;
    cl->pressed = pressed;
    if (!cl->mapped || cl->frame == XCB_NONE || cl->fullscreen) { return; }
    xcb_gcontext_t gc = xcb_generate_id(wm->c);
    xcb_create_gc(wm->c, gc, cl->frame, 0, NULL);
    titlebar_buttons(wm, cl, gc);
    xcb_free_gc(wm->c, gc);
    xcb_flush(wm->c);
}

static void titlebar_redraw(ming_wm_t *wm, ming_client_t *cl)
{
    if (cl->frame == XCB_NONE || cl->fullscreen) { return; }
    bool active = wm->active == cl->win || cl->focused;
    uint32_t bg = jade_surface(jade, active);
    if (wm->screen->root_depth < 24) {
        bg = jade.dark ? wm->screen->black_pixel : wm->screen->white_pixel;
    }
    xcb_rectangle_t bar = {0, 0, titlebar_width(cl), jade.height};
    xcb_gcontext_t gc = xcb_generate_id(wm->c);
    xcb_create_gc(wm->c, gc, cl->frame, XCB_GC_FOREGROUND, &bg);
    xcb_poly_fill_rectangle(wm->c, cl->frame, gc, 1, &bar);
    titlebar_buttons(wm, cl, gc);
    xcb_free_gc(wm->c, gc);
    if (g_title_text != NULL) {
        char title[MING_TB_TITLE_MAX];
        int avail = jade_x(jade, bar.width, JADE_MIN) - MING_TB_TEXT_PAD - MING_TB_TEXT_GAP;
        if (avail > 0 && ming_window_title(wm->c, cl->win,
                                            wm->atoms.v[MING_ATOM_NET_WM_NAME],
                                            wm->atoms.v[MING_ATOM_UTF8_STRING],
                                            title, sizeof(title))) {
            (void)ming_text_draw(g_title_text, cl->frame, MING_TB_TEXT_PAD,
                                 ming_text_baseline(g_title_text, jade.height),
                                 (uint32_t)avail, title, jade_title(jade, active));
        }
    }
    xcb_flush(wm->c);
}

static void titlebar_redraw_all(ming_wm_t *wm)
{
    ming_client_t *it;

    for (it = wm->clients; it != NULL; it = it->next) {
        if (it->frame != XCB_WINDOW_NONE && it->mapped) {
            titlebar_redraw(wm, it);
        }
    }
}

/* ------------------------------------------- 交互：拖动 / raise / 焦点（P0） */

/* DE-MING-2650 P0 —— 修"窗口不能拖动、不能点选切换、不能 raise"。
 *
 * 修复前的事实（grep 可证）：MOTION_NOTIFY 0 处、STACK_MODE 0 处、
 * BUTTON_PRESS 只有 2 处且只处理标题栏关闭按钮。后果是 SSD 标题栏只能点关闭，
 * 整个桌面实际上不可用。
 *
 * 本节的四个动作全部由 interact.c 的**纯函数**决策（可 cmocka 单测），
 * wm.c 只负责把决策落到 xcb 请求上：
 *   ming_hit_test        → 点在哪（关闭控件 / 标题栏 / 客户区）
 *   ming_press_plan      → 该 raise / 聚焦 / 拖动 / 转发
 *   ming_drag_begin/target → 拖动坐标（绝对位置，无累加漂移）
 *   ming_focus_transition → 设 input focus 还是发 WM_TAKE_FOCUS
 */

/* 把窗口提到最上层，并把真实叠放序重新发布一次。
 *
 * 为什么要顺带 publish_client_list：STACKING 现在读 query_tree 的真实顺序
 * （缺陷 4），restack 之后必须立刻刷新，否则 pager 要到下一次 manage/unmanage
 * 才看到新层级。configure 是异步的，但同一个连接上的请求按发送顺序执行，
 * 紧随其后的 query_tree 一定看到 restack 之后的状态。 */
static void raise_window(ming_wm_t *wm, ming_client_t *cl)
{
    uint32_t mode = XCB_STACK_MODE_ABOVE;
    xcb_window_t top = (cl->frame != XCB_WINDOW_NONE) ? cl->frame : cl->win;

    xcb_configure_window(wm->c, top, XCB_CONFIG_WINDOW_STACK_MODE, &mode);
    /* 合成器：root 子窗口栈序变了 → 下一帧重建绘制序列（与 XRaiseWindow
     * 走同一条 Circulate/Configure 路径，这里显式通知更及时）。 */
    composite_note_popup_change(top);
    publish_client_list(wm);
}

/* Read at handoff: dialogs/toolkits can change InputHint after mapping.
 * An unspecified hint preserves the legacy behavior for each protocol. */
static bool client_accepts_direct_focus(ming_wm_t *wm, const ming_client_t *cl)
{
    xcb_get_property_reply_t *rep = xcb_get_property_reply(wm->c,
        xcb_get_property(wm->c, 0, cl->win, XCB_ATOM_WM_HINTS, XCB_ATOM_WM_HINTS, 0, 2), NULL);
    bool accepts = false;
    if (rep && rep->type == XCB_NONE) {
        accepts = !cl->take_focus_supported;
    } else if (rep && rep->type == XCB_ATOM_WM_HINTS && rep->format == 32 &&
               xcb_get_property_value_length(rep) == 8) {
        uint32_t fields[2];
        memcpy(fields, xcb_get_property_value(rep), sizeof(fields));
        accepts = (fields[0] & 1u) ? fields[1] == 1u : !cl->take_focus_supported;
    }
    free(rep);
    return accepts;
}

/* EWMH attention and actual keyboard focus can diverge. */
static void focus_window(ming_wm_t *wm, ming_client_t *cl)
{
    ming_focus_transition_t ft;
    ming_client_t *it;
    xcb_window_t previous = wm->active;

    ming_focus_transition(wm->active, cl ? cl->win : XCB_WINDOW_NONE,
                          cl && cl->take_focus_supported, &ft);

    /* 内部状态是唯一真相（契约 §3.0）：focused 标志按 active 重算，
     * _NET_WM_STATE 从它派生。 */
    for (it = wm->clients; it != NULL; it = it->next) {
        bool was = it->focused;
        it->focused = (it->win == ft.active);
        if (was != it->focused) {
            publish_wm_state(wm, it);
        }
    }
    if (ft.changed) { finish_client_input(wm, find_client(wm, previous)); }
    wm->active = ft.active;
    publish_active(wm);

    if (cl == NULL) {
        /* EWMH 没有活动窗口时发布 NONE，但 X11 的 focus 不能是 NONE。
         * 第 2 个参数仅指定回退方式，第 3 个才是当前键盘焦点。 */
        xcb_set_input_focus(wm->c, XCB_INPUT_FOCUS_POINTER_ROOT,
                            XCB_INPUT_FOCUS_POINTER_ROOT, XCB_CURRENT_TIME);
    } else if (ft.mode == MING_FOCUS_SEND_TAKE_FOCUS) {
        xcb_client_message_event_t tf;
        memset(&tf, 0, sizeof(tf));
        tf.response_type = XCB_CLIENT_MESSAGE;
        tf.format = 32u;
        tf.window = cl->win;
        tf.type = wm->atoms.v[MING_ATOM_WM_PROTOCOLS];
        tf.data.data32[0] = wm->atoms.v[MING_ATOM_WM_TAKE_FOCUS];
        tf.data.data32[1] = wm->click_time;
        /* A Locally Active Qt client may only relay WM_TAKE_FOCUS to a
         * modal. Once it closes with RevertToNone, assist on a real click
         * before ReplayPointer, even if EWMH already names this window. */
        if (wm->click_time && !wm->keyboard_interaction_active && !wm->showing_desktop &&
            !cl->showing_desktop_exempt && !cl->dragging && client_visible_here(wm, cl) &&
            ming_click_focus_unowned(wm->c, wm->root) && client_accepts_direct_focus(wm, cl)) {
            xcb_set_input_focus(wm->c, XCB_INPUT_FOCUS_POINTER_ROOT, cl->win, wm->click_time);
        }
        xcb_send_event(wm->c, 0, cl->win, 0u, (const char *)&tf);
    } else if (client_accepts_direct_focus(wm, cl)) {
        xcb_set_input_focus(wm->c, XCB_INPUT_FOCUS_POINTER_ROOT, cl->win, wm->click_time);
    }
    if (ft.changed) {
        /* 先把焦点交给应用，随后只为新旧焦点查标题、重绘文字。 */
        xcb_flush(wm->c);
        composite_focus_frame(cl && !cl->fullscreen ? cl->frame : XCB_NONE, wm->settings_path);
        for (it = wm->clients; it != NULL; it = it->next) {
            if (it->mapped && (it->win == previous || it->win == ft.active)) {
                titlebar_redraw(wm, it);
            }
        }
    }
    xcb_flush(wm->c);
}

/* Snapshot the ICCCM size constraints once, never query them per motion. */
static void drag_size_hints(ming_wm_t *wm, ming_client_t *cl)
{
    int32_t *h = cl->drag_hints;
    memset(h, 0, sizeof(cl->drag_hints));
    xcb_get_property_reply_t *r = xcb_get_property_reply(wm->c,
        xcb_get_property(wm->c, 0, cl->win, XCB_ATOM_WM_NORMAL_HINTS,
                         XCB_ATOM_WM_SIZE_HINTS, 0, 18), NULL);
    if (r && r->format == 32 && r->type == XCB_ATOM_WM_SIZE_HINTS &&
        xcb_get_property_value_length(r) >= 18 * 4) {
        uint32_t *v = xcb_get_property_value(r);
        const unsigned offsets[] = {5, 7, 15, 9};
        const unsigned flags[] = {16, 32, 256, 64};
        for (unsigned i = 0; i < 8; ++i) {
            unsigned value = v[offsets[i / 2] + i % 2];
            if ((v[0] & flags[i / 2]) && value <= INT16_MAX) { h[i] = (int32_t)value; }
        }
    }
    free(r);
}

static bool drag_begin(ming_wm_t *wm, ming_client_t *cl, int32_t x, int32_t y,
                       unsigned direction)
{
    if (!client_visible_here(wm, cl) || cl->dragging || cl->fullscreen ||
        cl->showing_desktop_exempt || wm->keyboard_interaction_active ||
        direction > MING_POINTER_MOVE || (direction != MING_POINTER_MOVE &&
        (cl->frame || cl->maximized_h || cl->maximized_v || cl->snap_zone != MING_SNAP_NONE))) {
        return false;
    }
    ming_rect_t frame;
    client_top_rect(cl, &frame);
    if (!ming_drag_begin(&frame, x, y, &cl->drag_dx, &cl->drag_dy)) { return false; }
    xcb_window_t top = cl->frame ? cl->frame : cl->win;
    xcb_grab_pointer_cookie_t cookie = xcb_grab_pointer(wm->c, 0, top,
        XCB_EVENT_MASK_BUTTON_RELEASE | XCB_EVENT_MASK_BUTTON_1_MOTION,
        XCB_GRAB_MODE_ASYNC, XCB_GRAB_MODE_ASYNC, XCB_WINDOW_NONE, XCB_CURSOR_NONE, XCB_CURRENT_TIME);
    /* A release can precede the handoff from GTK. Check the live button
     * after the grab, so even that race cannot freeze the entire desktop. */
    xcb_query_pointer_cookie_t query = xcb_query_pointer(wm->c, wm->root);
    xcb_grab_pointer_reply_t *grab = xcb_grab_pointer_reply(wm->c, cookie, NULL);
    xcb_query_pointer_reply_t *pointer = xcb_query_pointer_reply(wm->c, query, NULL);
    bool acquired = grab && grab->status == XCB_GRAB_STATUS_SUCCESS;
    free(grab);
    if (!acquired || !pointer || !pointer->same_screen || !(pointer->mask & XCB_BUTTON_MASK_1) ||
        (!cl->frame && pointer->child != top)) {
        if (acquired) { xcb_ungrab_pointer(wm->c, XCB_CURRENT_TIME); }
        free(pointer);
        return false;
    }
    cl->drag_x = x;
    cl->drag_y = y;
    cl->drag_origin = cl->client_geom;
    cl->drag_direction = direction;
    cl->drag_moved = false;
    cl->dragging = true;
    if (direction != MING_POINTER_MOVE) { drag_size_hints(wm, cl); }
    drag_motion(wm, cl, pointer->root_x, pointer->root_y);
    free(pointer);
    return true;
}

static void drag_motion(ming_wm_t *wm, ming_client_t *cl, int32_t pointer_root_x,
                        int32_t pointer_root_y)
{
    ming_rect_t frame;
    const ming_rect_t *mon;
    uint32_t pos[2];

    if (!cl || !cl->dragging) { return; }
    int32_t dx = pointer_root_x - cl->drag_x, dy = pointer_root_y - cl->drag_y;
    if (!cl->drag_moved && !ming_drag_threshold(dx, dy)) { return; }
    if (cl->fullscreen || !client_visible_here(wm, cl) ||
        (cl->drag_moved && (cl->maximized_v || cl->maximized_h))) {
        cl->drag_moved = false;
        finish_client_input(wm, cl);
        return;
    }
    if (!cl->drag_moved) {
        composite_end_motion();
        cl->drag_moved = true;
        client_top_rect(cl, &frame);
        int32_t old_width = frame.w;
        if (cl->snap_zone != MING_SNAP_NONE) {
            apply_snap(wm, cl, MING_SNAP_NONE);
        } else if (cl->maximized_h || cl->maximized_v) {
            if (cl->maximized_saved_geom.w <= 0 || cl->maximized_saved_geom.h <= 0) {
                cl->drag_moved = false;
                finish_client_input(wm, cl);
                return;
            }
            cl->maximized_h = cl->maximized_v = false;
            configure_client_rect(wm, cl, cl->maximized_saved_geom);
            titlebar_redraw(wm, cl);
            publish_wm_state(wm, cl);
            publish_allowed_actions(wm, cl);
        }
        client_top_rect(cl, &frame);
        cl->drag_dx = ming_restore_anchor(cl->drag_dx, old_width, frame.w);
        if (cl->drag_dy >= frame.h) { cl->drag_dy = frame.h - 1; }
        if (cl->drag_direction == MING_POINTER_MOVE) {
            cl->snap_saved_geom = frame;
            cl->snap_saved_valid = true;
        }
    }
    if (cl->drag_direction != MING_POINTER_MOVE) {
        int x = ming_resize_axis(cl->drag_direction, true);
        int y = ming_resize_axis(cl->drag_direction, false);
        ming_rect_t original = cl->drag_origin, next = original;
        int32_t *h = cl->drag_hints;
        next.w += x * dx;
        next.h += y * dy;
        geometry_apply_size_hints(&next.w, &next.h, h[0], h[1], h[2], h[3],
                                  h[4], h[5], h[6], h[7], 0, 0, 0, 0);
        if (!x) { next.w = original.w; }
        if (!y) { next.h = original.h; }
        if (next.w < 1 || next.h < 1 || next.w > INT16_MAX || next.h > INT16_MAX) { return; }
        if (x < 0) { next.x += original.w - next.w; }
        if (y < 0) { next.y += original.h - next.h; }
        if (next.x < INT16_MIN || next.x > INT16_MAX || next.y < 0 || next.y > INT16_MAX) { return; }
        configure_client_rect(wm, cl, next);
        client_update_monitor(wm, cl);
        return;
    }
    client_top_rect(cl, &frame);
    /* Follow the pointer across a vertical seam too. Clamping to the old
     * monitor permanently trapped the titlebar above/below the boundary. */
    mon = client_monitor(wm, cl);
    ming_rect_t pointer = {pointer_root_x, pointer_root_y, 1, 1};
    for (size_t i = 0; i < wm->monitor_count; ++i) {
        if (ming_rect_center_in(&pointer, &wm->monitors[i])) {
            mon = &wm->monitors[i];
            break;
        }
    }
    ming_drag_target(frame.w, frame.h, cl->drag_dx, cl->drag_dy,
                     pointer_root_x, pointer_root_y, mon, &frame);

    int32_t left = cl->frame ? (int32_t)MING_FRAME_LEFT : 0;
    int32_t top = cl->frame ? (int32_t)ming_frame_height : 0;
    if (cl->client_geom.x == frame.x + left && cl->client_geom.y == frame.y + top) { return; }
    cl->client_geom.x = frame.x + left;
    cl->client_geom.y = frame.y + top;
    pos[0] = (uint32_t)frame.x;
    pos[1] = (uint32_t)frame.y;
    xcb_window_t surface = cl->frame ? cl->frame : cl->win;
    xcb_configure_window(wm->c, surface, XCB_CONFIG_WINDOW_X | XCB_CONFIG_WINDOW_Y, pos);
    composite_update_window(wm->c, surface, &frame, cl->mapped, cl->fullscreen);
    client_update_monitor(wm, cl);      /* 可能被拖到另一块屏 */
}

/* 一次左键按下的统一入口（标题栏与客户区共用）。
 *
 * from_client=true 表示事件来自**客户端窗口**（event == cl->win）：此时
 * px/py 是客户端窗口内坐标，必须走 ming_hit_test_client_event（CSD 窗口
 * 没有 frame，任何位置都算客户区）。
 * root_x/root_y 是指针根坐标（拖动偏移的基准）。
 * 返回 true 表示"客户区按下要转交给客户端"（调用方据此 allow_events）。 */
static bool handle_pointer_press(ming_wm_t *wm, ming_client_t *cl, bool from_client,
                                 int32_t px, int32_t py, int32_t root_x, int32_t root_y)
{
    jade_button button = JADE_NONE;
    ming_rect_t frame;
    ming_hit_t hit;
    ming_press_plan_t plan;
    bool can_drag;

    if (cl == NULL) {
        return false;
    }
    frame = geometry_frame_rect(&cl->client_geom, MING_FRAME_LEFT, MING_FRAME_RIGHT,
                                ming_frame_height, MING_FRAME_BOTTOM);
    if (!from_client) { button = titlebar_at(cl, px, py); }
    if (from_client) {
        hit = ming_hit_test_client_event(cl->frame != XCB_WINDOW_NONE, NULL,
                                         frame.w, frame.h, px, py);
    } else {
        hit = button == JADE_CLOSE ? MING_HIT_CLOSE : ming_hit_test(frame.w, frame.h, NULL, px, py);
    }
    /* A click must not restore. Only crossing the drag threshold may
     * leave a tiled or maximized state with a valid restore snapshot. */
    can_drag = !cl->fullscreen && (ming_drag_allowed(cl->maximized_v, cl->maximized_h, false)
               || cl->snap_zone != MING_SNAP_NONE || (cl->maximized_saved_geom.w > 0 &&
                                                      cl->maximized_saved_geom.h > 0));
    ming_press_plan(hit, can_drag, &plan);

    /* ① raise（任何命中都要）—— 含客户区，这是"点哪都能把窗口提到前面"。 */
    if (plan.raise) {
        raise_window(wm, cl);
    }
    /* ② 焦点跟随点击。 */
    if (plan.focus) {
        focus_window(wm, cl);
    }
    /* X11 holds an implicit grab through release. Leave the window alive
     * until the primary button comes up over the original symbol. */
    if (button != JADE_NONE) {
        titlebar_pointer(wm, cl, button, button);
        return false;
    }
    if (plan.begin_drag) {
        (void)drag_begin(wm, cl, root_x, root_y, MING_POINTER_MOVE);
    }
    return plan.forward;
}

/* ------------------------------------------------------ 显示器 §9（P1-7） */

/* 前向声明：热插拔后要重算全屏窗口几何（定义在全屏序列之后）。 */
static void fullscreen_enter(ming_wm_t *wm, ming_client_t *cl);
static void fullscreen_leave(ming_wm_t *wm, ming_client_t *cl);
static void apply_maximized(ming_wm_t *wm, ming_client_t *cl);
static void titlebar_redraw(ming_wm_t *wm, ming_client_t *cl);

/* ------------------------------------------------- _NET_WM_STRUT 收集（P0） */

/* DE-MING-2650 P0（本次修复的核心）：把**所有**可能设了 strut 的窗口扫一遍。
 *
 * ── 为什么不能只看 wm->clients ──
 * 设 strut 的窗口只有一类：dock / 顶栏 / 面板。它们的**主路径**是
 * override-redirect（ming-shell 的 dock.py：realize → set_override_redirect
 * → map，契约 ADR-01），而 should_manage() 对 override_redirect 一律返回
 * false（契约 §3.12/§4.0）。所以 OR 的 dock **永远不在 wm->clients 里** ——
 * 任何"从 managed client 列表里找 strut"的写法都收不到一条 strut，且表现成
 * "代码写了、日志正常、dock 依然被盖住"这种最难查的形态。
 *
 * ── 为什么也不能只看 query_tree(root) ──
 * 反过来，ming-shell 还有一条**受管退化路径**（dock.py：没有 Xlib / 不是
 * X11 会话时 → set_decorated(False) + 自己写 _NET_WM_STRUT_PARTIAL）。
 * 受管窗口被我们 reparent 进 frame，**已经不是 root 的直接子窗口**了，
 * query_tree(root) 只看得到 frame。只扫 root 会漏掉这条路径。
 *
 * ⇒ 真值来源是**并集**：root 直接子窗口 ∪ wm->clients。判定逻辑在 strut.c 的
 * ming_strut_candidate_windows()（纯逻辑，可单测）。
 *
 * ── 为什么遍历是主、PropertyNotify 只是补 ──
 * 单靠 PropertyNotify 不可靠，两个硬伤：
 *   1) 事件掩码是**每连接**的：dock 在它自己连到 server 之前就设好 strut、
 *      或者我们启动晚于它设属性，那条 PropertyNotify 我们**永远收不到**
 *      （EWMH 没有"属性已存在时补发通知"这回事）。
 *   2) 它要求我们对**每一个** OR 窗口单独 select PROPERTY_CHANGE，而 OR 窗口
 *      随时出现/消失（菜单、tooltip、锁屏），漏一个就漏一条 strut。
 * 遍历是**幂等且可重放**的：任何时刻扫一遍都能得到当前真值，不依赖事件是否
 * 送达。PropertyNotify 保留为"值变了但没 map/unmap"的补充触发器（主循环里
 * 那个分支），但**真值来源永远是遍历**。两者是"主 + 补"，不是"二选一"。
 *
 * ── 只认 mapped 的窗口 ──
 * 契约 §2.8/T-SUP-27/T-TYP-06：dock 自动隐藏（unmap）时 workarea 必须回到
 * 整屏。一个已经 unmap 的 dock 即使属性还在，也不能继续占位。
 */
static void wm_screen_rect(ming_wm_t *wm, ming_rect_t *out)
{
    out->x = 0;
    out->y = 0;
    out->w = (int32_t)wm->screen->width_in_pixels;
    out->h = (int32_t)wm->screen->height_in_pixels;
}

/* 该 XID 是不是我们自己建的 frame？是则收集时跳过。 */
static bool win_is_our_frame(ming_wm_t *wm, xcb_window_t win)
{
    ming_client_t *it;

    for (it = wm->clients; it != NULL; it = it->next) {
        if (it->frame == win) {
            return true;
        }
    }
    return false;
}

/* 从一次 get_property 回复里取 32 位数组（长度不足/类型不符 → 0 项）。 */
static size_t read_prop_u32(ming_wm_t *wm, xcb_get_property_cookie_t ck,
                            uint32_t *out, size_t cap)
{
    xcb_get_property_reply_t *rep = xcb_get_property_reply(wm->c, ck, NULL);
    size_t n = 0u;

    if (rep == NULL) {
        return 0u;
    }
    if (rep->type != XCB_ATOM_NONE && rep->format == 32u) {
        size_t avail = (size_t)xcb_get_property_value_length(rep) / 4u;
        const uint32_t *vals = (const uint32_t *)xcb_get_property_value(rep);

        if (avail > cap) {
            avail = cap;
        }
        if (avail > 0u) {
            memcpy(out, vals, avail * sizeof(uint32_t));
            n = avail;
        }
    }
    free(rep);
    return n;
}

/* 收集候选窗口的 X 侧输入，判定交给 strut.c 的纯逻辑
 * （ming_strut_candidate_windows —— 那里有"为什么必须是并集"的完整说明）。 */
static size_t struts_candidate_windows(ming_wm_t *wm, xcb_window_t *out, size_t cap)
{
    xcb_window_t tree_children[MING_WM_MAX_CLIENTS];
    xcb_window_t client_wins[MING_WM_MAX_CLIENTS];
    size_t ntree = 0u;
    size_t nclient = 0u;
    ming_client_t *it;
    xcb_query_tree_cookie_t tck;
    xcb_query_tree_reply_t *trep;

    /* 1) root 的直接子窗口（override-redirect 的 dock/顶栏在这里）。 */
    tck = xcb_query_tree(wm->c, wm->root);
    trep = xcb_query_tree_reply(wm->c, tck, NULL);
    if (trep != NULL) {
        int nchild = xcb_query_tree_children_length(trep);
        xcb_window_t *children = xcb_query_tree_children(trep);
        int i;

        for (i = 0; i < nchild && ntree < MING_WM_MAX_CLIENTS; i++) {
            tree_children[ntree++] = children[i];
        }
        free(trep);
    }
    /* 2) 已 manage 的客户端（受管 dock 的路径；它们此刻 reparent 在 frame 里，
     *    所以**不在** root 的 children 中）。 */
    for (it = wm->clients; it != NULL && nclient < MING_WM_MAX_CLIENTS; it = it->next) {
        client_wins[nclient++] = it->win;
    }
    return ming_strut_candidate_windows(tree_children, ntree,
                                        client_wins, nclient, out, cap);
}

/* 重扫 root 子树 + 客户端列表 → 重建 wm->struts。
 * 三个 X 请求全部先发后收（每个候选窗口的 attributes/partial/strut），
 * 因此一次重扫只有 3 个 round-trip，而不是 3×候选数。 */
static void struts_recollect(ming_wm_t *wm)
{
    ming_strut_set_t fresh;
    xcb_window_t wins[MING_WM_MAX_CLIENTS + 64u];
    size_t nwin;
    size_t i;
    xcb_get_window_attributes_cookie_t *acks;
    xcb_get_property_cookie_t *partial_cks;
    xcb_get_property_cookie_t *strut_cks;

    ming_strut_set_reset(&fresh);

    nwin = struts_candidate_windows(wm, wins, sizeof(wins) / sizeof(wins[0]));
    if (nwin == 0u) {
        wm->struts = fresh;    /* 真的没有候选窗口 → 真的没有 strut */
        return;
    }

    acks = calloc(nwin, sizeof(*acks));
    partial_cks = calloc(nwin, sizeof(*partial_cks));
    strut_cks = calloc(nwin, sizeof(*strut_cks));
    if (acks == NULL || partial_cks == NULL || strut_cks == NULL) {
        free(acks);
        free(partial_cks);
        free(strut_cks);
        return;                /* 内存不足：保留旧集合（同 query_tree 失败） */
    }

    for (i = 0u; i < nwin; i++) {
        xcb_window_t win = wins[i];

        acks[i] = xcb_get_window_attributes(wm->c, win);
        /* long_length 精确给到契约长度：partial 12、旧式 4。
         * 多要没有意义（客户端多写的内容 EWMH 未定义），少要会截断。 */
        partial_cks[i] = xcb_get_property(wm->c, 0, win,
                                          wm->atoms.v[MING_ATOM_NET_WM_STRUT_PARTIAL],
                                          XCB_ATOM_CARDINAL, 0u, 12u);
        strut_cks[i] = xcb_get_property(wm->c, 0, win,
                                        wm->atoms.v[MING_ATOM_NET_WM_STRUT],
                                        XCB_ATOM_CARDINAL, 0u, 4u);
    }

    for (i = 0u; i < nwin; i++) {
        xcb_window_t win = wins[i];
        xcb_get_window_attributes_reply_t *arep;
        uint32_t partial_vals[12];
        uint32_t strut_vals[4];
        size_t np;
        size_t ns;
        bool mapped = false;
        bool input_only = false;

        arep = xcb_get_window_attributes_reply(wm->c, acks[i], NULL);
        if (arep == NULL) {
            /* 窗口在我们扫的这一刻消失了：既没有 strut 可言，也不该为它
             * 再发 change_window_attributes（只会换来 BadWindow）。 */
            continue;
        }
        mapped = (arep->map_state == XCB_MAP_STATE_VIEWABLE);
        input_only = (arep->_class == XCB_WINDOW_CLASS_INPUT_ONLY);
        free(arep);

        np = read_prop_u32(wm, partial_cks[i], partial_vals, 12u);
        ns = read_prop_u32(wm, strut_cks[i], strut_vals, 4u);

        /* 未 mapped 的窗口不占位（契约 §2.8/T-SUP-27/T-TYP-06：dock 自动隐藏
         * → strut 必须清零、workarea 立即恢复）。输入窗口不可能有 dock 语义；
         * 我们自己的 frame 也不会有 strut（防御：正常路径下它已在候选之外）。 */
        if (!mapped || input_only || win_is_our_frame(wm, win)) {
            continue;
        }
        (void)ming_strut_set_update(&fresh, win, partial_vals, np, strut_vals, ns);

        /* 补订阅：**OR 窗口的 strut 值可能在 map 之后才写**（面板常见做法：
         * 先 map 再算尺寸、再设 strut）。事件掩码是 per-connection 的，我们对
         * 这个窗口 select 一次 PROPERTY_CHANGE 就能收到它之后的属性变化 ——
         * 不需要 manage 它，也不会影响它自己收到的那些事件。
         * 只对"刚刚确认活着的窗口"订阅（上面 attributes 拿到了回复）。 */
        {
            uint32_t pmask = XCB_EVENT_MASK_PROPERTY_CHANGE;

            xcb_change_window_attributes(wm->c, win, XCB_CW_EVENT_MASK, &pmask);
        }
    }

    free(acks);
    free(partial_cks);
    free(strut_cks);
    wm->struts = fresh;
}

/* 重算 workarea → 重发 _NET_WORKAREA → 重新约束已最大化的窗口。
 *
 * 为什么重算后必须**重新约束最大化窗口**：最大化的几何是"当时"按 workarea
 * 算出来的一次性结果，不会自己跟着变。用户把 dock 调大/隐藏后，已经最大化
 * 的窗口还停在旧几何上 —— 表现就是"改了 dock 大小，窗口不跟着变，dock 又被
 * 盖住"。所以 workarea 一变，把每个 maximized 窗口按新 workarea 重铺一遍。 */
static void workarea_recompute(ming_wm_t *wm)
{
    ming_rect_t screen;
    ming_rect_t before = wm->workarea;
    ming_client_t *it;

    wm_screen_rect(wm, &screen);
    wm->workarea = ming_strut_workarea(&wm->struts, &screen, &wm->monitor);

    /* 契约 §2.8：strut 变化后必须重发 _NET_WORKAREA（每个工作区一份）。
     * 无条件重发：即使矩形没变，工作区数变化/重扫后也要求属性反映当前真值，
     * 而且"变了才发"这种优化一旦判断错就是客户端永远读到旧值。 */
    publish_workarea(wm);

    if (before.x != wm->workarea.x || before.y != wm->workarea.y
        || before.w != wm->workarea.w || before.h != wm->workarea.h) {
        printf("[ming-wm] workarea -> %dx%d+%d+%d (struts=%zu)\n",
               wm->workarea.w, wm->workarea.h, wm->workarea.x, wm->workarea.y,
               ming_strut_set_size(&wm->struts));
        fflush(stdout);
    }

    for (it = wm->clients; it != NULL; it = it->next) {
        if (it->snap_zone != MING_SNAP_NONE) {
            /* Half-screen tiles expose a single maximize axis to apps.
             * A menu or strut change must not stretch them to full width. */
            apply_snap(wm, it, it->snap_zone);
        } else if (it->maximized_v || it->maximized_h) {
            apply_maximized(wm, it);
        }
    }
    xcb_flush(wm->c);
}

/* 统一入口：重扫 strut + 重算/重发/重约束。所有触发点都调它。 */
static void workarea_recollect(ming_wm_t *wm)
{
    struts_recollect(wm);
    workarea_recompute(wm);
}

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
    if (changed) { composite_invalidate_layout(); }
    memcpy(wm->monitors, fresh, n * sizeof(fresh[0]));
    wm->monitor_count = n;
    wm->monitor = wm->monitors[0];   /* EWMH 属性仍只看主显示器（ADR-04） */
    /* DE-MING-2650 P0：workarea 必须带上已收集的 strut（这里只重算内存值，
     * 属性的重发与最大化窗口的重约束在 workarea_recollect() 里统一做 ——
     * monitors_refresh 也会被启动路径调用，那时还没有窗口可重约束）。 */
    {
        ming_rect_t screen_rect;

        wm_screen_rect(wm, &screen_rect);
        wm->workarea = ming_strut_workarea(&wm->struts, &screen_rect, &wm->monitor);
    }
    return changed;
}

/* Root coordinates belong to the top-level window. A reparented client
 * uses offsets within its frame, including (0,0) on a secondary monitor
 * while fullscreen. Change position and size in the same request. */
static void configure_client_rect(ming_wm_t *wm, ming_client_t *cl, ming_rect_t rect)
{
    const uint16_t mask = XCB_CONFIG_WINDOW_X | XCB_CONFIG_WINDOW_Y
                          | XCB_CONFIG_WINDOW_WIDTH | XCB_CONFIG_WINDOW_HEIGHT;
    uint32_t client[4] = { (uint32_t)rect.x, (uint32_t)rect.y,
                           (uint32_t)rect.w, (uint32_t)rect.h };
    ming_rect_t top;

    cl->client_geom = rect;
    cl->geometry_settled = true;
    client_top_rect(cl, &top);
    if (cl->frame != XCB_WINDOW_NONE) {
        uint32_t frame[4] = { (uint32_t)top.x, (uint32_t)top.y,
                              (uint32_t)top.w, (uint32_t)top.h };
        xcb_configure_window(wm->c, cl->frame, mask, frame);
        client[0] = (uint32_t)(rect.x - top.x);
        client[1] = (uint32_t)(rect.y - top.y);
    }
    xcb_configure_window(wm->c, cl->win, mask, client);
    composite_update_window(wm->c, cl->frame ? cl->frame : cl->win,
                            &top, cl->mapped, cl->fullscreen);
}

/* 显示器布局变化后的几何重算（契约 §9 热插拔）。
 *
 * 关键：**已经全屏的窗口按新布局重新铺**，而不是让它保持旧矩形。
 * 旧矩形在 --delmonitor 之后可能指向一块已经不存在的屏（窗口悬空、跨屏），
 * 这正是任务书里"不要让已有的全屏窗口突然跨屏"要防的。 */
static void monitors_apply_layout_change(ming_wm_t *wm)
{
    composite_end_motion();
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

            configure_client_rect(wm, it, target);
            printf("[ming-wm] monitors: refit fullscreen 0x%08x -> %dx%d+%d+%d\n",
                   it->win, target.w, target.h, target.x, target.y);
        } else if (it->snap_zone != MING_SNAP_NONE) {
            /* workarea_recollect below refits tiles using the new struts. */
            continue;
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
                configure_client_rect(wm, it, clamped);
                printf("[ming-wm] monitors: clamp 0x%08x -> %dx%d+%d+%d\n",
                       it->win, it->client_geom.w, it->client_geom.h,
                       it->client_geom.x, it->client_geom.y);
            }
        }
    }
    /* ADR-04：workarea/desktop-geometry 仍只描述主显示器，但主显示器变了要重发。
     * DE-MING-2650 P0：重发之前必须**重扫 strut 并重算**（显示器换了，哪条
     * strut 落在主屏上也可能变），同时把已最大化窗口按新 workarea 重铺。 */
    workarea_recollect(wm);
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

    if (cl->fullscreen) {
        return;   /* §8.5：重复进入幂等，不覆盖快照 */
    }
    /* 1) 记录快照 */
    cl->saved_geom = cl->client_geom;
    cl->fullscreen = true;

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
    configure_client_rect(wm, cl, target);

    /* 6) 保留已有最大化和其他状态，不发布中间的单原子列表。 */
    publish_wm_state(wm, cl);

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
    composite_focus_frame(XCB_NONE, NULL);
    titlebar_redraw_all(wm);   /* 焦点颜色跟着变（全屏窗口无标题栏，其余要重画） */
    /* 契约 §8.2 步骤 9：全屏窗口跳过装饰 → 合成器切直接 blit 路径。
     * 全屏时 frame 与 client 同矩形（extents=0）。 */
    composite_notify_fullscreen(true);
    printf("[ming-wm] fullscreen enter 0x%08x -> %dx%d+%d+%d refcount=%u\n",
           cl->win, target.w, target.h, target.x, target.y, wm->fullscreen_refcount);
    fflush(stdout);
}

/* 契约 §8.4：9 步退出序列，顺序不可交换。 */
static void fullscreen_leave(ming_wm_t *wm, ming_client_t *cl)
{
    if (!cl->fullscreen) {
        return;
    }
    /* 1) 先从状态里移除 FULLSCREEN */
    cl->fullscreen = false;
    publish_wm_state(wm, cl);

    /* 2) 恢复 frame extents（必须在 resize 之前） */
    ewmh_set_cardinal_list(wm->c, cl->win, wm->atoms.v[MING_ATOM_NET_FRAME_EXTENTS],
                           cl->saved_extents, 4u);

    /* 3) 恢复几何 */
    configure_client_rect(wm, cl, cl->saved_geom);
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
    composite_notify_fullscreen(wm->fullscreen_refcount != 0u);
    if (wm->active == cl->win) { composite_focus_frame(cl->frame, wm->settings_path); }
    printf("[ming-wm] fullscreen leave 0x%08x -> %dx%d+%d+%d refcount=%u\n",
           cl->win, cl->saved_geom.w, cl->saved_geom.h,
           cl->saved_geom.x, cl->saved_geom.y, wm->fullscreen_refcount);
    fflush(stdout);
}

/* ------------------------------------------------------- 最大化（P1-7） */

/* 契约 §8.3 的同一条规则也适用于最大化：铺满**窗口所在的那块屏**，
 * 而不是整个 X screen（否则双屏用户的窗口会横跨两块屏）。
 *
 * DE-MING-2650 P0：目标矩形不是"显示器完整矩形"，而是**该显示器扣除与之
 * 相交的 strut 之后**的矩形 —— 否则最大化窗口会盖住 dock 与顶栏（这正是
 * 本次要修的缺陷的用户可见形态）。契约 §2.8 对这件事有两句话，必须一起满足：
 *   · `_NET_WORKAREA` **只**描述主显示器（ADR-04）；
 *   · "最大化到副屏时由 WM 内部按副屏矩形减去**该屏相交** strut 计算，
 *     不写进 `_NET_WORKAREA`"。
 * 所以这里不能用 wm->workarea（那只对主屏成立），而是按窗口所在显示器现算
 * 一份（ming_strut_workarea），主屏时结果与 wm->workarea 完全相同。
 *
 * 与全屏的区别：最大化保留装饰（标题栏还在）；全屏仍然铺满整块屏、不扣 strut
 * （契约 §8.2 步骤 2 / T-SUP-29）。 */
static void apply_maximized(ming_wm_t *wm, ming_client_t *cl)
{
    const ming_rect_t *mon = client_monitor(wm, cl);
    ming_rect_t screen;
    ming_rect_t area;
    ming_rect_t want;

    if (cl->fullscreen || (!cl->maximized_v && !cl->maximized_h)) {
        return;
    }
    /* 该显示器扣除相交 strut 后的可用矩形（主屏 == wm->workarea）。 */
    wm_screen_rect(wm, &screen);
    area = ming_strut_workarea(&wm->struts, &screen, mon);
    mon = &area;

    /* 单轴最大化：另一个轴保持当前尺寸/位置。 */
    want = cl->client_geom;
    if (cl->maximized_h) {
        want.w = mon->w;
    }
    if (cl->maximized_v) {
        want.h = mon->h;
    }
    /* 扣掉装饰：frame 比 client 大 (left+right, top+bottom)。
     * 要让 **frame** 恰好等于可用矩形（而不是 client 等于），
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
            want.y = mon->y + (int32_t)ming_frame_height;
            want.h -= (int32_t)(ming_frame_height + MING_FRAME_BOTTOM);
        }
    } else {
        /* CSD：没有 frame，client 自己就是顶层 → 直接用显示器矩形。 */
        if (cl->maximized_h) { want.x = mon->x; }
        if (cl->maximized_v) { want.y = mon->y; }
    }
    if (want.w < 1) { want.w = 1; }
    if (want.h < 1) { want.h = 1; }

    configure_client_rect(wm, cl, want);
    titlebar_redraw(wm, cl);
    printf("[ming-wm] maximize 0x%08x mon=%d -> %dx%d+%d+%d (h=%d v=%d)\n",
           cl->win, cl->monitor_index, cl->client_geom.w, cl->client_geom.h,
           cl->client_geom.x, cl->client_geom.y,
           cl->maximized_h ? 1 : 0, cl->maximized_v ? 1 : 0);
    fflush(stdout);
}

/* 退出最大化：恢复快照（契约 §3：状态与几何必须一起回滚）。 */
static void unmaximize(ming_wm_t *wm, ming_client_t *cl)
{
    configure_client_rect(wm, cl, cl->maximized_saved_geom);
    titlebar_redraw(wm, cl);
    client_update_monitor(wm, cl);
    printf("[ming-wm] unmaximize 0x%08x -> %dx%d+%d+%d\n", cl->win,
           cl->client_geom.w, cl->client_geom.h, cl->client_geom.x, cl->client_geom.y);
    fflush(stdout);
}

/* -------------------------------------------------- 窗口吸附/平铺（M7 契约「是」） */

/* 把窗口吸附到 zone（zone == MING_SNAP_NONE 表示还原）。
 *
 * 契约 docs/design/ming-desktop-config-schema.md 快捷键表：
 *   `window.snap_left  <Super>Left  吸附左半屏  是`
 *   `window.snap_right <Super>Right 吸附右半屏  是`
 * 「是」= 必须实现。实现前 src/ 里 grep `tile`/`snap` 全空。
 *
 * ── 四个必须做对的地方（都吃过教训）────────────────────────────────
 *
 * ① **workarea，不是显示器矩形**。
 *    与 apply_maximized 同一条理由：不扣 strut，左半屏会塞到顶栏底下。
 *    这里调 ming_strut_workarea（与最大化、_NET_WORKAREA 同一个来源）。
 *
 * ② **快照只拍一次**。
 *    从左半屏直接切到右半屏时，若每次都把"当前几何"当快照，快照会被
 *    覆盖成半屏尺寸 —— 之后再还原，窗口就永久缩了一半。所以
 *    snap_saved_geom 只在「从未吸附 → 首次吸附」时写。
 *
 * ③ **base 尺寸也用快照，不用当前几何**。
 *    同上：MING_SNAP_BOTTOM（还原）与四分之一屏的兜底都要原始尺寸。
 *
 * ④ **EWMH 状态必须发**（契约 §2.6）。
 *    否则 GTK 的 CSD 阴影、LibreOffice 的滚动条宽度、浏览器的响应式断点
 *    都会按"普通窗口"排版 —— 用户看到的是"吸附了但内容没重排"。
 *    具体发哪两位由 ming_snap_wm_state 决定（左/右只发 HORZ）。
 *
 * 用户主动最大化的窗口**拒绝吸附**（与 ming_drag_allowed 一致）：
 * 两条几何状态机同时生效会让「还原」按钮恢复到一个谁也没预期的位置。 */
static void apply_snap(ming_wm_t *wm, ming_client_t *cl, ming_snap_zone_t zone)
{
    const ming_rect_t *mon;
    ming_rect_t screen;
    ming_rect_t area;
    ming_rect_t cur_frame;
    ming_rect_t want;
    bool st_v = false;
    bool st_h = false;
    bool was_snapped;

    if (cl == NULL) {
        return;
    }
    /* 全屏是独立的更强势状态（契约 §8.2/§8.3）：全屏期间不吸附，
     * 也不改变几何 —— 否则会和全屏快照 saved_geom 互相打架。 */
    if (cl->fullscreen) {
        printf("[ming-wm] snap refused 0x%08x (fullscreen)\n", cl->win);
        fflush(stdout);
        return;
    }

    was_snapped = (cl->snap_zone != MING_SNAP_NONE);

    /* 用户主动最大化（且不是我们吸附造成的）→ 拒绝。 */
    if (!was_snapped && (cl->maximized_v || cl->maximized_h)
        && zone != MING_SNAP_NONE) {
        printf("[ming-wm] snap refused 0x%08x (maximized=%d/%d)\n",
               cl->win, cl->maximized_h ? 1 : 0, cl->maximized_v ? 1 : 0);
        fflush(stdout);
        return;
    }

    /* workarea：显示器矩形扣掉相交 strut（与 apply_maximized 同一来源）。 */
    wm_screen_rect(wm, &screen);
    mon = client_monitor(wm, cl);
    area = ming_strut_workarea(&wm->struts, &screen, mon);

    /* CSD has no extents. Adding them to its restore snapshot makes it
     * drift up and grow on every tile/restore cycle. */
    client_top_rect(cl, &cur_frame);

    if (zone == MING_SNAP_NONE) {
        if (!was_snapped) {
            return;         /* 本来就没吸附，什么都不用做（幂等） */
        }
        /* 还原到吸附前的快照（见字段注释：不是"居中"）。 */
        want = cl->snap_saved_geom;
        cl->snap_saved_valid = false;   /* 用掉了，下次吸附重新记 */
    } else {
        /* 见 ②：快照只在**还没有有效快照**时写。
         * 正常路径下 drag_begin 已经在拖动开始前记好了（那是用户原来的
         * 摆放位置）；这里只是给"没有拖动、直接调 apply_snap"的路径兜底。
         *
         * ⚠️ 真 X 实测发现的 bug：第一版无条件在这里写 cur_frame，
         * 而拖动到边缘时 ming_drag_target 会把 frame 钳到
         * `screen.x - frame_w + MING_DRAG_MIN_VISIBLE`（负值），
         * 于是快照被存成 `201x137+-98+288` —— **还原后窗口在屏幕外**，
         * 用户再也找不回来。 */
        if (!was_snapped && !cl->snap_saved_valid) {
            cl->snap_saved_geom = cur_frame;
            cl->snap_saved_valid = true;
        }
        /* 四角在极小 workarea 上退化成半屏（避免算出比标题栏还窄的窗口）。 */
        if ((zone == MING_SNAP_TOP_LEFT || zone == MING_SNAP_TOP_RIGHT
             || zone == MING_SNAP_BOTTOM_LEFT || zone == MING_SNAP_BOTTOM_RIGHT)
            && !ming_snap_quarter_viable(area)) {
            zone = (zone == MING_SNAP_TOP_RIGHT || zone == MING_SNAP_BOTTOM_RIGHT)
                   ? MING_SNAP_RIGHT : MING_SNAP_LEFT;
        }
        /* 见 ③：base 用快照（首次吸附时刚写好，等于原始几何）。 */
        want = ming_snap_geometry(zone, area, cl->snap_saved_geom.w,
                                  cl->snap_saved_geom.h);
    }

    /* frame → client 的逆向换算（geometry_frame_rect 的逆）。
     * CSD 窗口没有 frame，client 就是顶层，直接用 want。 */
    if (cl->frame != XCB_WINDOW_NONE) {
        cl->client_geom.x = want.x + (int32_t)MING_FRAME_LEFT;
        cl->client_geom.y = want.y + (int32_t)ming_frame_height;
        cl->client_geom.w = want.w - (int32_t)(MING_FRAME_LEFT + MING_FRAME_RIGHT);
        cl->client_geom.h = want.h - (int32_t)(ming_frame_height + MING_FRAME_BOTTOM);
    } else {
        cl->client_geom = want;
    }
    if (cl->client_geom.w < 1) { cl->client_geom.w = 1; }
    if (cl->client_geom.h < 1) { cl->client_geom.h = 1; }

    /* 契约 §2.6：状态位跟着几何一起变，否则应用排版与实际不符。 */
    ming_snap_wm_state(zone, &st_v, &st_h);
    cl->maximized_v = st_v;
    cl->maximized_h = st_h;
    cl->snap_zone = zone;

    /* Move as well as resize CSD windows; synchronize the compositor too. */
    configure_client_rect(wm, cl, cl->client_geom);
    client_top_rect(cl, &cur_frame);
    titlebar_redraw(wm, cl);
    client_update_monitor(wm, cl);
    /* 状态位变了要重发 _NET_WM_STATE（契约 §3.0：内部状态是唯一真相，
     * 属性单向派生 —— 不重发的话应用看不到 MAXIMIZED_HORZ，排版不重排）。 */
    publish_wm_state(wm, cl);
    xcb_flush(wm->c);

    printf("[ming-wm] snap 0x%08x zone=%d -> frame %dx%d+%d+%d "
           "(saved %dx%d+%d+%d)\n",
           cl->win, (int)zone, cur_frame.w, cur_frame.h, cur_frame.x, cur_frame.y,
           cl->snap_saved_geom.w, cl->snap_saved_geom.h,
           cl->snap_saved_geom.x, cl->snap_saved_geom.y);
    fflush(stdout);
}

/* -------------------------------------------------------- PING 心跳 §7 */

/* 契约 §7.3：发送条件必须全部满足；§7.4 均匀错峰；§7.5 八条硬规则。 */
static void wm_ping_sweep(ming_wm_t *wm)
{
    ming_client_t *it;
    uint64_t now = now_ms();
    uint32_t inflight = 0u;
    /* 每一轮检查都要读 WM_CLASS。短于心跳周期的事件流不必反复同步查询。 */
    if (now < wm->next_ping_sweep_ms) {
        return;
    }
    wm->next_ping_sweep_ms = now + 250u;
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
                ewmh_set_cardinal(wm->c, it->win, wm->atoms.v[MING_ATOM_MING_WM_HUNG], 1u);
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
            ev.data.data32[0] = wm->atoms.v[MING_ATOM_NET_WM_PING];
            ev.data.data32[1] = (uint32_t)now;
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

/* Changing workspace or iconifying must also stop painting the frame.
 * A remap creates a new composite pixmap even when its size is unchanged. */
static void set_client_visible(ming_wm_t *wm, ming_client_t *cl, bool visible)
{
    xcb_window_t top = cl->frame ? cl->frame : cl->win;
    ming_rect_t rect;

    if (visible) {
        if (cl->frame) {
            xcb_map_window(wm->c, cl->win);
        }
        xcb_map_window(wm->c, top);
    } else {
        finish_client_input(wm, cl);
        cl->pressed = cl->hover = JADE_NONE;
        cl->ignore_unmap_self = true;
        xcb_unmap_window(wm->c, top);
        if (cl->frame && cl->hidden) {
            /* An iconic client can request restoration with MapWindow. */
            xcb_unmap_window(wm->c, cl->win);
        }
    }
    cl->mapped = visible;
    client_top_rect(cl, &rect);
    composite_update_window(wm->c, top, &rect, visible, cl->fullscreen);
}

static void minimize_client(ming_wm_t *wm, ming_client_t *cl)
{
    if (!cl || cl->hidden || !cl->mapped || cl->showing_desktop_exempt) {
        return;
    }
    present_motion(wm, cl, MING_MOTION_MINIMIZE);
    cl->hidden = true;
    set_client_visible(wm, cl, false);
    publish_icon_state(wm, cl);
    publish_wm_state(wm, cl);
    if (wm->active == cl->win) {
        focus_fallback(wm);
    }
}

static void restore_client(ming_wm_t *wm, ming_client_t *cl)
{
    cl->hidden = false;
    set_client_visible(wm, cl, true);
    present_motion(wm, cl, MING_MOTION_RESTORE);
    publish_icon_state(wm, cl);
    publish_wm_state(wm, cl);
}

static void handle_map_request(ming_wm_t *wm, xcb_map_request_event_t *ev)
{
    ming_client_t *cl;

    /* 契约 §4.1 D1（--minimal）：**直接 map，不进 manage 流程**。
     *
     * 为什么在这里短路，而不是在 decorate_and_map 里判 wm->minimal：
     * manage 流程的后半段（titlebar_redraw / composite_track_window /
     * publish_client_list / focus_window）都是"有装饰有合成"才成立的动作。
     * 只在 decorate_and_map 里分支，就得在 manage_window 里再加四处判断 ——
     * 漏一处就是降级模式里画了标题栏或调了合成器（正是 D1 明令禁止的）。
     * 在入口短路只有一个判断点，且**根本不进**那条代码路径。
     *
     * minimal 模式下不维护 wm->clients：没有 frame 就没有需要清理的每窗口
     * 状态，窗口都是 root 的直接子窗口，query_tree(root) 就是准确列表。
     * 这也意味着 _NET_CLIENT_LIST 不会更新 —— 契约允许（D1 只要求
     * map/raise/close），且 D1 场景下面板/任务栏通常也不在。 */
    if (wm->minimal) {
        if (ming_minimal_handles(MING_MINIMAL_EV_MAP_REQUEST)
            && ming_minimal_does(MING_MINIMAL_OP_MAP)) {
            /* ICCCM 4.1.5：MapRequest 时窗口处于 IsUnmapped 且
             * WM 必须把它 map（除非有正当理由拒绝）。minimal 模式没有
             * 正当理由 —— 拒绝 map 就是"应用打不开"，违反 §4.2 规则 1。 */
            xcb_map_window(wm->c, ev->window);
            xcb_flush(wm->c);
            printf("[ming-wm] minimal: map 0x%08x (no frame, no composite)\n",
                   ev->window);
            fflush(stdout);
        }
        return;
    }

    cl = find_client(wm, ev->window);

    /* 防重入：已管理的窗口**不再 manage**（否则 frame id 递增、无限循环，
     * 实测 xfce4-terminal 循环 4+ 次）。但也不能直接把请求丢掉 ——
     * 客户端自己 unmap 后再 map（GTK 重排、以及 P2-5 要抓的抖动）如果被
     * 静默丢弃，窗口就永久不可见（旧行为的实际后果）。
     * 正确做法：已管理 → 只重新 map 它自己的窗口树，不重建 frame。 */
    if (cl != NULL) {
        if (!ming_workspace_should_show(cl->desktop, wm->current_desktop, cl->sticky)) {
            return;
        }
        if (!cl->mapped && cl->win == ev->window && !(ev->response_type & 0x80u)) {
            agent_prepare_map(wm, cl);
            agent_stack_before_map(wm, cl);
        }
        if (cl->hidden) {
            restore_client(wm, cl);
            if (!cl->agent_map_pending) {
                raise_window(wm, cl);
                focus_window(wm, cl);
            }
        } else {
            set_client_visible(wm, cl, true);
        }
        /* 抖动计数只在 unmap 侧做（一次 unmap 就是一轮抖动），这里不计数：
         * 否则"unmap + remap"会被算成 2，一轮就触发，正常程序的一次隐藏
         * 再显示就会被误判成 CSD。 */
        /* DE-MING-2650 P0：窗口重新可见 → root 子树可能多了一个占位的
         * dock/顶栏（map 就是它们"开始占位"的时刻）→ 重算 workarea。 */
        workarea_recollect(wm);
        return;
    }
    manage_window(wm, ev->window, true, false, !(ev->response_type & 0x80u));
    /* DE-MING-2650 P0：manage 之后重算 workarea。新窗口自己可能是 dock
     * （DOCK 类型不走 manage，但 NORMAL 窗口也可能设 strut），更重要的是
     * "root 子树变了"这件事必须有统一的收口点，而不是散落在各事件分支。 */
    workarea_recollect(wm);
}

/* ICCCM 4.1.5: when the WM refuses a ConfigureRequest there is no real
 * ConfigureNotify. A client waiting for it may stop resizing or repainting. */
static void confirm_client_geometry(ming_wm_t *wm, const ming_client_t *cl,
                                    const xcb_configure_request_event_t *request)
{
    /* SendEvent always consumes 32 bytes, even for a shorter XCB struct. */
    union {
        char wire[32];
        xcb_configure_notify_event_t notify;
    } event = {0};
    uint16_t border = (request->value_mask & XCB_CONFIG_WINDOW_BORDER_WIDTH)
                      ? request->border_width : 0u;

    event.notify.response_type = XCB_CONFIGURE_NOTIFY;
    event.notify.event = event.notify.window = cl->win;
    event.notify.x = (int16_t)(cl->client_geom.x - border);
    event.notify.y = (int16_t)(cl->client_geom.y - border);
    event.notify.width = (uint16_t)cl->client_geom.w;
    event.notify.height = (uint16_t)cl->client_geom.h;
    event.notify.border_width = border;
    xcb_send_event(wm->c, 0, cl->win, XCB_EVENT_MASK_STRUCTURE_NOTIFY,
                   event.wire);
}

static void handle_configure_request(ming_wm_t *wm, xcb_configure_request_event_t *ev)
{
    ming_client_t *cl = find_client(wm, ev->window);
    uint32_t vals[7];
    uint16_t mask = 0u;
    unsigned n = 0u;
    if (wm->frame_stats && (!cl || !cl->frame)) {
        ming_rect_t raw = {ev->x, ev->y, ev->width, ev->height};
        placement_trace(wm, ev->window, "request", raw, ev->value_mask);
    }

    /* 契约 §4.1 D1（--minimal）：几何照做、叠放一律拒绝。
     * 分诊逻辑在 minimal.c（纯逻辑，可单测）：哪个字段满足、哪个字段拒绝、
     * 空 mask 要不要发请求，全部由 ming_minimal_configure_plan 决定。
     * 这里只负责把结论翻译成 xcb 调用 —— 判定与执行分离，才能在没有
     * X server 的机器上验证"minimal 模式拒绝了 stacking 改动"。 */
    if (wm->minimal) {
        ming_minimal_configure_plan_t plan;
        ming_minimal_configure_plan(ev->value_mask, &plan);
        if (plan.stacking_requested) {
            /* 拒绝但不静默：日志里留痕，便于排查"某应用在降级模式下
             * 总是跑到别的窗口后面"这类投诉。 */
            printf("[ming-wm] minimal: refuse stacking change 0x%08x "
                   "(mask=0x%04x)\n", ev->window, (unsigned)ev->value_mask);
            fflush(stdout);
        }
        if (plan.send_configure
            && ming_minimal_does(MING_MINIMAL_OP_CONFIGURE_GEOMETRY)) {
            /* 顺序必须与 XCB_CONFIG_WINDOW_* 的位序一致：x/y/w/h/border。 */
            if (plan.apply_mask & XCB_MINIMAL_CFG_X)            { vals[n++] = ev->x; mask |= XCB_CONFIG_WINDOW_X; }
            if (plan.apply_mask & XCB_MINIMAL_CFG_Y)            { vals[n++] = ev->y; mask |= XCB_CONFIG_WINDOW_Y; }
            if (plan.apply_mask & XCB_MINIMAL_CFG_WIDTH)        { vals[n++] = ev->width; mask |= XCB_CONFIG_WINDOW_WIDTH; }
            if (plan.apply_mask & XCB_MINIMAL_CFG_HEIGHT)       { vals[n++] = ev->height; mask |= XCB_CONFIG_WINDOW_HEIGHT; }
            if (plan.apply_mask & XCB_MINIMAL_CFG_BORDER_WIDTH) { vals[n++] = ev->border_width; mask |= XCB_CONFIG_WINDOW_BORDER_WIDTH; }
            xcb_configure_window(wm->c, ev->window, mask, vals);
            xcb_flush(wm->c);
        }
        return;
    }

    if (cl == NULL) {
        /* 未管理窗口（override-redirect）：原样满足请求 */
        if (ev->value_mask & XCB_CONFIG_WINDOW_X)      { vals[n++] = ev->x; mask |= XCB_CONFIG_WINDOW_X; }
        if (ev->value_mask & XCB_CONFIG_WINDOW_Y)      { vals[n++] = ev->y; mask |= XCB_CONFIG_WINDOW_Y; }
        if (ev->value_mask & XCB_CONFIG_WINDOW_WIDTH)  { vals[n++] = ev->width; mask |= XCB_CONFIG_WINDOW_WIDTH; }
        if (ev->value_mask & XCB_CONFIG_WINDOW_HEIGHT) { vals[n++] = ev->height; mask |= XCB_CONFIG_WINDOW_HEIGHT; }
        xcb_configure_window(wm->c, ev->window, mask, vals);
        return;
    }
    if (cl->fullscreen || (cl->maximized_h && cl->maximized_v)) {
        confirm_client_geometry(wm, cl, ev);
        return;
    }
    /* A reparented client may report its preferred size as it settles.
     * If we keep its real size, the restore snapshot must keep that size too.
     * CSD windows are never reparented: process their first resize normally. */
    if (!cl->geometry_settled && cl->frame != XCB_WINDOW_NONE) {
        cl->geometry_settled = true;
        confirm_client_geometry(wm, cl, ev);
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
        if (want.w == cl->client_geom.w && want.h == cl->client_geom.h) {
            confirm_client_geometry(wm, cl, ev);
            return;
        }
        configure_client_rect(wm, cl, want);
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
    const bool was_max = cl->maximized_v || cl->maximized_h;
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
        /* HIDDEN is WM-owned. Iconification uses WM_CHANGE_STATE. */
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
        if (cl->fullscreen && (tgt[i] == &cl->maximized_v || tgt[i] == &cl->maximized_h)) { continue; }
        if (tgt[i] != NULL) { *tgt[i] = want[i]; }
    }
    /* P1-7：最大化必须真的改几何（以前只翻状态位，窗口尺寸不变 —— 双屏下
     * 这条路径等于什么都没做）。先拍快照再应用；退出时回滚。
     * 全屏优先：全屏期间忽略最大化请求（契约 §8.5 状态互斥）。 */
    {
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

    /* EWMH 6.1: WM_PROTOCOLS is returned to the root window. Match
     * both the original client and the outstanding request timestamp. */
    if (ev->format != 32 || ev->data.data32[0] != wm->atoms.v[MING_ATOM_NET_WM_PING]) {
        return;
    }
    cl = find_client(wm, ev->data.data32[2]);
    if (cl == NULL || !cl->ping_supported || !cl->ping_inflight ||
        ev->data.data32[1] != (uint32_t)cl->ping_sent_ms) {
        return;
    }
    if (cl->ping_missed) {
        xcb_delete_property(wm->c, cl->win, wm->atoms.v[MING_ATOM_MING_WM_HUNG]);
    }
    cl->ping_inflight = false;
    cl->ping_ever_replied = true;
    cl->ping_missed = 0u;
}

static void handle_client_message(ming_wm_t *wm, xcb_client_message_event_t *ev)
{
    /* 契约 §4.1 D1（--minimal）：只认 close 与 raise，其余一概不处理。
     *
     * "仅 map/raise/close"里的 raise 在 minimal 模式下的正确实现是
     * **XRaiseWindow**（服务器自己搬叠放序），而不是我们的 raise_window() ——
     * 后者会去改 _NET_CLIENT_LIST_STACKING、重算层、动合成器，全是
     * minimal 模式明确不做的事（见 minimal.c 的 k_minimal_ops）。
     * close 则完全复用正常模式的判定：有 WM_DELETE_WINDOW 就优雅关，
     * 没有就 kill_client（ICCCM 4.2.8 最后手段）—— 这段逻辑与装饰无关，
     * 复用它才能保证降级模式下"点关闭"的行为与正常模式一致。 */
    if (wm->minimal) {
        if (!ming_minimal_handles(MING_MINIMAL_EV_CLIENT_MESSAGE)) {
            return;
        }
        if (ev->type == wm->atoms.v[MING_ATOM_NET_CLOSE_WINDOW]
            && ming_minimal_does(MING_MINIMAL_OP_CLOSE)) {
            /* minimal 模式没有 cl（不 manage），所以直接按窗口判定协议。
             * 用与 send_wm_delete 相同的两条路径，但作用于裸窗口：
             *   A) 声明了 WM_DELETE_WINDOW → 发 ClientMessage（客户端自己保存退出）
             *   B) 未声明 → xcb_kill_client（ICCCM 4.2.8 最后手段，无保存机会） */
            if (client_declares_delete(wm, ev->window)) {
                xcb_client_message_event_t del;
                memset(&del, 0, sizeof(del));
                del.response_type = XCB_CLIENT_MESSAGE;
                del.format = 32u;
                del.window = ev->window;
                del.type = wm->atoms.v[MING_ATOM_WM_PROTOCOLS];
                del.data.data32[0] = wm->atoms.v[MING_ATOM_WM_DELETE_WINDOW];
                del.data.data32[1] = ev->data.data32[0] != 0u
                                     ? ev->data.data32[0] : XCB_CURRENT_TIME;
                xcb_send_event(wm->c, 0, ev->window, XCB_EVENT_MASK_NO_EVENT,
                               (const char *)&del);
                printf("[ming-wm] minimal: _NET_CLOSE_WINDOW -> WM_DELETE_WINDOW "
                       "0x%08x\n", ev->window);
            } else {
                printf("[ming-wm] minimal: _NET_CLOSE_WINDOW -> kill_client "
                       "0x%08x (no WM_DELETE_WINDOW, no-save-chance)\n",
                       ev->window);
                xcb_kill_client(wm->c, ev->window);
            }
            xcb_flush(wm->c);
        } else if (ev->type == wm->atoms.v[MING_ATOM_NET_ACTIVE_WINDOW]
                   || ev->type == wm->atoms.v[MING_ATOM_NET_RESTACK_WINDOW]) {
            /* raise：XRaiseWindow 是服务器侧操作，不需要我们维护任何状态。 */
            xcb_configure_window(wm->c, ev->window,
                                 XCB_CONFIG_WINDOW_STACK_MODE,
                                 (uint32_t[]){ XCB_STACK_MODE_ABOVE });
            xcb_flush(wm->c);
            printf("[ming-wm] minimal: raise 0x%08x\n", ev->window);
        }
        fflush(stdout);
        return;
    }

    if (ev->type == wm->atoms.v[MING_ATOM_WM_CHANGE_STATE]) {
        if (ev->format == 32 && ev->data.data32[0] == 3u) {
            minimize_client(wm, find_client(wm, ev->window));
        }
    } else if (ev->type == wm->atoms.v[MING_ATOM_NET_WM_STATE]) {
        handle_wm_state_request(wm, ev);
    } else if (ev->type == wm->atoms.v[MING_ATOM_WM_PROTOCOLS] &&
               ev->data.data32[0] == wm->atoms.v[MING_ATOM_NET_WM_PING]) {
        handle_ping_reply(wm, ev);
    } else if (ev->type == wm->atoms.v[MING_ATOM_NET_ACTIVE_WINDOW]) {
        ming_client_t *cl = find_client(wm, ev->window);
        if (cl != NULL) {
            if (!ming_workspace_should_show(cl->desktop, wm->current_desktop, cl->sticky)) {
                /* Only a pager action may take the user to another workspace. */
                if (ev->data.data32[0] != 2u || cl->desktop >= wm->ndesktops) {
                    return;
                }
                switch_workspace(wm, cl->desktop);
            }
            if (cl->hidden) {
                restore_client(wm, cl);
            }
            if (!cl->mapped || cl->showing_desktop_hidden) {
                return;
            }
            /* P0：外部请求激活（面板点任务栏、wmctrl -a）走**同一条**焦点路径 ——
             * 含 WM_TAKE_FOCUS 分派与 _NET_WM_STATE_FOCUSED 派生。不将外部请求当作真实点击。
             * 按 EWMH 惯例同时 raise（用户点任务栏的语义就是"把它拿到前面"）。 */
            raise_window(wm, cl);
            focus_window(wm, cl);
        }
    } else if (ev->type == wm->atoms.v[MING_ATOM_NET_WM_MOVERESIZE]) {
        /* A toolkit chooses its draggable header/resize grips. Never infer
         * a titlebar from client pixels or take a grab from a message alone. */
        ming_client_t *cl = find_client(wm, ev->window);
        if (!cl || cl->frame || ev->format != 32 || cl->win != ev->window) { return; }
        unsigned direction = ev->data.data32[2];
        if (direction == MING_POINTER_CANCEL) {
            if (cl->dragging) { finish_client_input(wm, cl); }
            return;
        }
        if (wm->press_client != cl->win || wm->active != cl->win || cl->agent_map_pending ||
            ev->data.data32[3] != 1 || ev->data.data32[4] > 2 || direction > MING_POINTER_MOVE) {
            return;
        }
        wm->press_client = XCB_WINDOW_NONE;
        (void)drag_begin(wm, cl, wm->press_x, wm->press_y, direction);
    } else if (ev->type == wm->atoms.v[MING_ATOM_NET_MOVERESIZE_WINDOW]) {
        ming_client_t *cl = find_client(wm, ev->window);
        if (cl != NULL && !cl->fullscreen && !cl->maximized_v && !cl->maximized_h) {
            uint32_t fl = ev->data.data32[0];
            ming_rect_t want = cl->client_geom;
            if (fl & (1u << 8))  { want.x = (int32_t)ev->data.data32[1]; }
            if (fl & (1u << 9))  { want.y = (int32_t)ev->data.data32[2]; }
            if (fl & (1u << 10)) { want.w = (int32_t)ev->data.data32[3]; }
            if (fl & (1u << 11)) { want.h = (int32_t)ev->data.data32[4]; }
            placement_trace(wm, cl->win, "move", want, fl);
            /* A later fullscreen restore uses this geometry, so the
             * server and the cached client rect must move together. */
            if (want.w < 1 || want.h < 1 || want.w > UINT16_MAX || want.h > UINT16_MAX
                || want.x < INT16_MIN || want.x > INT16_MAX
                || want.y < INT16_MIN || want.y > INT16_MAX) {
                return;
            }
            configure_client_rect(wm, cl, want);
            client_update_monitor(wm, cl);
            titlebar_redraw(wm, cl);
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
                                ming_frame_height, MING_FRAME_BOTTOM };
        ming_client_t *target = find_client(wm, ev->window);
        if (target ? (target->fullscreen || !target->frame) : client_is_csd(wm, ev->window)) {
            memset(extents, 0, sizeof(extents));
        }
        ewmh_set_cardinal_list(wm->c, ev->window,
                               wm->atoms.v[MING_ATOM_NET_FRAME_EXTENTS], extents, 4u);
        xcb_flush(wm->c);
    } else if (ev->type == wm->atoms.v[MING_ATOM_NET_SHOWING_DESKTOP]) {
        /* 契约 §2.9：`_NET_SHOWING_DESKTOP` 是**根属性 + 客户端消息**。
         * 客户端发 ClientMessage 到 root，data.l[0] = 0/1 **显式指定**目标
         * 状态（不是让 WM 取反 —— 取反会让两条相同消息产生相反效果，
         * 与 §2.9 的幂等要求冲突）。
         *
         * 这是原缺陷缺的最后一块：属性、字段、publish 路径都在，唯独没有
         * 这条分支，于是 shell 侧 ShowDesktop() 只能报 Unavailable。
         *
         * ev->window 应为 root（EWMH 惯例）；不强制校验 —— 有些工具会把
         * 消息发到别的窗口，只要 type 对、目标是 root 就按契约处理更宽容。
         * 全部动作（解析/状态机/隐藏名单/重发属性）都在
         * showing_desktop_apply() 里，此处只做分派。 */
        (void)showing_desktop_apply(wm, ev->data.data32[0]);
    }
}

/* ---------------------------------------------------------------------------
 * 键盘快捷键（契约 config-schema.md §快捷键表 :486-487）
 *
 * 缺陷：契约把 `window.snap_left/<Super>Left` 与 `window.snap_right/<Super>Right`
 * 标为**「是」级**（必须实现），而 `snap.c` + `apply_snap()` 只覆盖了"拖动到
 * 边缘吸附"这条**鼠标**路径 —— 整个 `desktop/wm/src/` 里一条 `xcb_grab_key`
 * 都没有，所以 `<Super>Left` 被原样发给聚焦应用，WM 完全不知情。
 *
 * 为什么键盘路径不能靠"合成一个拖动事件"偷懒：吸附的**触发源**不同（指针
 * 位置 vs 显式动作），状态机也不一样 —— 拖动路径要判断指针是否停在边缘、
 * 要不要防抖，键盘路径是用户明确表达的意图，应当立即生效、不看指针在哪。
 *
 * ## 为什么用 xcb_grab_key_checked + xcb_request_check 而不是等 GRAB_NOTIFY
 * `XCB_GRAB_NOTIFY` 是**主动** grab（`xcb_grab_keyboard` / `xcb_grab_pointer`）
 * 的事件；被动 grab（`xcb_grab_key`）没有同步回复，失败以 `BadAccess` **错误**
 * 的形式返回。所以"证明 grab 真的成功"的正确手段是 checked 请求 + 立即取错误：
 * 它同步、逐键、能拿到具体错误码，比等一个不会来的事件强。
 * （这正是今晚反复出现的"看起来 grab 了但实际被别的客户端抢了"那类静默失效
 * 的对症解法 —— 不靠日志猜，靠协议回复断言。）
 *
 * ## 为什么还要 grab CapsLock / NumLock 变体
 * X11 的被动 grab 是**逐修饰键组合**匹配的：只 grab `Super` 时，CapsLock 亮着
 * 按 `<Super>Left` 的 state 是 `Super|Lock`，匹配不上 → 快捷键"有时候不好使"。
 * 用户不会把 CapsLock 当成"快捷键失效的原因"，只会觉得这系统有毛病。
 * NumLock 的修饰位在 XKB 下不固定，所以先查 modifier map 定位再说。
 * ------------------------------------------------------------------------- */

/* 键符常量：不引 <X11/keysym.h>（WM 刻意只依赖 xcb，头文件里的
 * XK_* 会把人引回 Xlib）。这四个是 X11 协议里固定的 Latin-1 之外的键符。 */
#define MING_KEYSYM_LEFT  0xff51u
#define MING_KEYSYM_UP    0xff52u
#define MING_KEYSYM_RIGHT 0xff53u
#define MING_KEYSYM_DOWN  0xff54u
#define MING_KEYSYM_NUMLOCK 0xff7fu
/* M7：契约 `:490`/`:491` window.cycle / window.cycle_reverse 用的 Tab。 */
#define MING_KEYSYM_TAB   0xff09u
/* 契约 `:498` workspace.switch.1..9 用的数字键（Latin-1 区，0x31 = '1'）。 */
#define MING_KEYSYM_1     0x31u
#define MING_KEYSYM_2     0x32u
#define MING_KEYSYM_3     0x33u
#define MING_KEYSYM_4     0x34u
#define MING_KEYSYM_5     0x35u
#define MING_KEYSYM_6     0x36u
#define MING_KEYSYM_7     0x37u
#define MING_KEYSYM_8     0x38u
#define MING_KEYSYM_9     0x39u

/* M7 补齐契约键位表时新增的键符（X11 keysymdef.h 的固定值）。
 * 都是 ASCII / 标准功能键，不随键盘布局变。 */
#define MING_KEYSYM_F4        0xffc1u
#define MING_KEYSYM_F10       0xffc7u
#define MING_KEYSYM_F11       0xffc8u
#define MING_KEYSYM_F7        0xffc4u
#define MING_KEYSYM_F8        0xffc5u
#define MING_KEYSYM_ESCAPE    0xff1bu
#define MING_KEYSYM_SPACE     0x0020u
#define MING_KEYSYM_COMMA     0x002cu
#define MING_KEYSYM_GRAVE     0x0060u
#define MING_KEYSYM_PAGE_UP   0xff55u
#define MING_KEYSYM_PAGE_DOWN 0xff56u
#define MING_KEYSYM_A         0x0061u
#define MING_KEYSYM_D         0x0064u
#define MING_KEYSYM_H         0x0068u
#define MING_KEYSYM_V         0x0076u
#define MING_KEYSYM_L         0x006cu
/* M7：契约 `:467` launcher.toggle 的**裸 <Super>**。
 * X11 只有左右两个 Super 键符（没有"任意 Super"）—— 两个都要抓，
 * 笔记本键盘常把 Super 映射在右侧。 */
#define MING_KEYSYM_SUPER_L   0xffebu
#define MING_KEYSYM_SUPER_R   0xffecu
#define MING_KEYSYM_Q         0x0071u
#define MING_KEYSYM_S         0x0073u

/* Super 键 = Mod4。这是 X11 桌面环境的通行约定，也是契约快捷键表的前提。 */
#define MING_KEY_SUPER XCB_MOD_MASK_4
/* Alt 键 = Mod1。契约 `:490` window.cycle 用的是 `<Alt>Tab` 而不是 Super ——
 * 这是 Windows/大多数 Linux 桌面的通行约定，小白换过来不用学新键。 */
#define MING_KEY_ALT   XCB_MOD_MASK_1

typedef enum {
    MING_WMKEY_SNAP_LEFT = 0,
    MING_WMKEY_SNAP_RIGHT,
    MING_WMKEY_MAXIMIZE,      /* 契约 window.maximize：最大化/还原 */
    MING_WMKEY_MAXIMIZE_ALT,
    MING_WMKEY_RESTORE,       /* 未在契约表内，作为还原的对称键 */
    MING_WMKEY_CYCLE,         /* 契约 `:490` window.cycle：Alt+Tab */
    MING_WMKEY_CYCLE_REVERSE, /* 契约 `:491` window.cycle_reverse：Shift+Alt+Tab */
    MING_WMKEY_WS_1,          /* 契约 `:498` workspace.switch.1 */
    MING_WMKEY_WS_2,
    MING_WMKEY_WS_3,
    MING_WMKEY_WS_4,
    MING_WMKEY_WS_5,
    MING_WMKEY_WS_6,
    MING_WMKEY_WS_7,
    MING_WMKEY_WS_8,
    MING_WMKEY_WS_9,

    /* ---- M7 补齐：契约键位表里标「是」但一直没 grab 的那些 ---- */
    MING_WMKEY_CLOSE,          /* :485 window.close           <Alt>F4       */
    MING_WMKEY_MINIMIZE,       /* :486 window.minimize        <Super>comma  */
    MING_WMKEY_TOGGLE_ABOVE,   /* :488 window.toggle_above    <Super>a      */
    MING_WMKEY_FULLSCREEN,     /* :487 window.fullscreen      F11           */
    MING_WMKEY_MOVE,            /* :486 window.move             Alt+F7         */
    MING_WMKEY_RESIZE,          /* :487 window.resize           Alt+F8         */
    MING_WMKEY_CYCLE_SAME_APP, /* :492 window.cycle_same_app  <Alt>grave    */

    /* :501 workspace.move.1..9 —— 连续一段 */
    MING_WMKEY_WS_MOVE_1,
    MING_WMKEY_WS_MOVE_2,
    MING_WMKEY_WS_MOVE_3,
    MING_WMKEY_WS_MOVE_4,
    MING_WMKEY_WS_MOVE_5,
    MING_WMKEY_WS_MOVE_6,
    MING_WMKEY_WS_MOVE_7,
    MING_WMKEY_WS_MOVE_8,
    MING_WMKEY_WS_MOVE_9,

    MING_WMKEY_WS_NEXT,        /* :503 workspace.next       <Super>Page_Down */
    MING_WMKEY_WS_PREV,        /* :504 workspace.prev       <Super>Page_Up   */
    MING_WMKEY_WS_MOVE_NEXT,   /* :505 workspace.move_next  <Super><Shift>Page_Down */
    MING_WMKEY_WS_MOVE_PREV,   /* :506 workspace.move_prev  <Super><Shift>Page_Up   */

    /* ---- 外壳动作：WM 只转达，不执行（launcher/dock/桌面都属 shell）---- */
    MING_WMKEY_LAUNCHER_TOGGLE,   /* :467 launcher.toggle     <Super>       */
    MING_WMKEY_LAUNCHER_SEARCH,   /* :468 launcher.search     <Super>space  */
    MING_WMKEY_SHOW_DESKTOP,      /* :469 shell.show_desktop  <Super>d      */
    MING_WMKEY_CLIPBOARD_HISTORY,
    MING_WMKEY_TOGGLE_DOCK,       /* :470 shell.toggle_dock   <Super>h      */

    /* ---- 会话动作：同样只转达（锁屏/关机/注销/挂起 属 ming-session）---- */
    MING_WMKEY_SESSION_LOCK,      /* :511 session.lock            <Super>l        */
    MING_WMKEY_SESSION_LOCK_ALT,  /* :512 session.lock_alt        <Primary><Alt>l */
    MING_WMKEY_SESSION_SHUTDOWN,  /* :513 session.shutdown_dialog <Super>Escape   */
    MING_WMKEY_SESSION_LOGOUT,    /* :514 session.logout          <Super><Shift>q */
    MING_WMKEY_SESSION_SUSPEND,   /* :515 session.suspend         <Super><Shift>s */

    MING_WMKEY_COUNT
} ming_wmkey_action_t;

/* 工作区动作 → 按键数字（1..9）；非工作区动作返回 0。 */
#define MING_WMKEY_WS_FIRST MING_WMKEY_WS_1
#define MING_WMKEY_WS_LAST  MING_WMKEY_WS_9
#define MING_WMKEY_WSMOVE_FIRST MING_WMKEY_WS_MOVE_1
#define MING_WMKEY_WSMOVE_LAST  MING_WMKEY_WS_MOVE_9

typedef struct {
    xcb_keysym_t sym;
    const char *action_id;    /* 契约里的 action_id，日志/排障用 */
    const char *accel;        /* 人类可读加速器，日志用 */
    /* ★ 每个键**自己的**基础修饰键。
     *
     * 原实现把 `MING_KEY_SUPER` 写死在 grab 循环里，加 Alt+Tab 时若不改成
     * 逐项修饰键，Alt+Tab 会被 grab 成 Super+Tab —— 用户按 Alt+Tab 毫无反应，
     * 而日志会照样说 "grab 成功"（因为它真的 grab 了 Super+Tab）。
     * 这是"假成功"的典型形态，所以修饰键必须是**数据**而不是循环里的常量。 */
    uint32_t mod;
} ming_wmkey_t;

/* Alt+Tab 的 Shift 变体单独一项：`mod` 里带上 SHIFT 即得 `<Shift><Alt>Tab`。 */
/* ★ **必须用指定初始化器**（`[ENUM_VALUE] = {...}`），不能用列表顺序。
 *
 * 为什么：`handle_key_press` 把**表下标**强转成动作枚举
 * （`wmkey_dispatch(wm, cl, (ming_wmkey_action_t)i)`）。列表顺序一旦和
 * 枚举顺序错开一格，之后每一项都会**分派到相邻动作** ——
 * 而日志会打出正确的键名、文件里存的是**上一个动作**的名字。
 *
 * 这个 bug 在 M7 补齐时真实发生过：枚举里加了 `LAUNCHER_TOGGLE`
 * 但表里漏了对应条目，结果 Super+d 写的是 `launcher-search`、
 * Super+h 写的是 `show-desktop`……**全都偏移一格，而日志看起来完全正常。**
 * 指定初始化器让下标由枚举决定，漏项归零（`sym == 0` → grab 时明确报缺失），
 * 顺序就再也不会错。
 *
 * `MING_WMKEY_LAUNCHER_TOGGLE` 的 `<Super>` 是**裸 Super 键**，它不能用
 * 普通的抓取-分派做：Super+X 的组合会**先**单独来一个 Super 按键事件，
 * 于是每按一次 Super+D 都会先弹一次启动器。正确做法是等 Super **松开**
 * 且期间没按过别的键才触发。那需要 KeyRelease 处理，本步没做 ——
 * 这里留空（`sym == 0`），grab 阶段会明确打印"键符 0x0 无对应键码"，
 * 不静默。契约 `:467` 的 launcher.toggle 因此**仍未可用**，见交付说明。 */
static const ming_wmkey_t k_wmkeys[MING_WMKEY_COUNT] = {
    [MING_WMKEY_SNAP_LEFT]     = { MING_KEYSYM_LEFT,  "window.snap_left",     "<Super>Left",      MING_KEY_SUPER },
    [MING_WMKEY_SNAP_RIGHT]    = { MING_KEYSYM_RIGHT, "window.snap_right",    "<Super>Right",     MING_KEY_SUPER },
    [MING_WMKEY_MAXIMIZE]      = { MING_KEYSYM_UP,    "window.maximize",     "<Super>Up",        MING_KEY_SUPER },
    [MING_WMKEY_MAXIMIZE_ALT]  = { MING_KEYSYM_F10,   "window.maximize",     "<Alt>F10",         MING_KEY_ALT },
    [MING_WMKEY_RESTORE]       = { MING_KEYSYM_DOWN,  "window.snap_restore", "<Super>Down",      MING_KEY_SUPER },
    [MING_WMKEY_CYCLE]         = { MING_KEYSYM_TAB,   "window.cycle",        "<Alt>Tab",         MING_KEY_ALT   },
    [MING_WMKEY_CYCLE_REVERSE] = { MING_KEYSYM_TAB,   "window.cycle_reverse", "<Shift><Alt>Tab", MING_KEY_ALT | XCB_MOD_MASK_SHIFT },

    [MING_WMKEY_WS_1] = { MING_KEYSYM_1, "workspace.switch.1", "<Super>1", MING_KEY_SUPER },
    [MING_WMKEY_WS_2] = { MING_KEYSYM_2, "workspace.switch.2", "<Super>2", MING_KEY_SUPER },
    [MING_WMKEY_WS_3] = { MING_KEYSYM_3, "workspace.switch.3", "<Super>3", MING_KEY_SUPER },
    [MING_WMKEY_WS_4] = { MING_KEYSYM_4, "workspace.switch.4", "<Super>4", MING_KEY_SUPER },
    [MING_WMKEY_WS_5] = { MING_KEYSYM_5, "workspace.switch.5", "<Super>5", MING_KEY_SUPER },
    [MING_WMKEY_WS_6] = { MING_KEYSYM_6, "workspace.switch.6", "<Super>6", MING_KEY_SUPER },
    [MING_WMKEY_WS_7] = { MING_KEYSYM_7, "workspace.switch.7", "<Super>7", MING_KEY_SUPER },
    [MING_WMKEY_WS_8] = { MING_KEYSYM_8, "workspace.switch.8", "<Super>8", MING_KEY_SUPER },
    [MING_WMKEY_WS_9] = { MING_KEYSYM_9, "workspace.switch.9", "<Super>9", MING_KEY_SUPER },

    /* ---- M7：契约 §3.2 键位表里标「是」但此前完全没 grab 的那些 ---- */
    [MING_WMKEY_CLOSE]       = { MING_KEYSYM_F4,    "window.close",        "<Alt>F4",       MING_KEY_ALT },
    [MING_WMKEY_MINIMIZE]    = { MING_KEYSYM_COMMA, "window.minimize",     "<Super>comma",  MING_KEY_SUPER },
    [MING_WMKEY_TOGGLE_ABOVE]= { MING_KEYSYM_A,     "window.toggle_above", "<Super>a",      MING_KEY_SUPER },
    [MING_WMKEY_FULLSCREEN]  = { MING_KEYSYM_F11,   "window.fullscreen",   "F11",           0u },
    [MING_WMKEY_MOVE]         = { MING_KEYSYM_F7,    "window.move",          "<Alt>F7",       MING_KEY_ALT },
    [MING_WMKEY_RESIZE]       = { MING_KEYSYM_F8,    "window.resize",        "<Alt>F8",       MING_KEY_ALT },
    [MING_WMKEY_CYCLE_SAME_APP] = { MING_KEYSYM_GRAVE, "window.cycle_same_app", "<Alt>grave", MING_KEY_ALT },

    /* `:501` workspace.move.1..9。
     *
     * ⚠ **契约自身冲突**：`:501` 把 `workspace.move.3/4` 绑到 `<Super><Shift>3/4`，
     * 而 `:519`/`:520` 又把 `screenshot.window/region` 绑到同一对组合。
     * `:537` 只声明了「`<Print>` 与 `<Super><Shift>3/4` 双绑，两者不冲突」——
     * **没提 workspace.move.3/4**，说明是契约笔误。
     *
     * 本构建的取舍：**screenshot 尚未实现（缺外部工具）**，所以先把 9 个
     * move 全部 grab 上；等 screenshot 落地时，3/4 两条必须回来重新分配。
     * 这是**已知的临时冲突**，不是遗漏。 */
    [MING_WMKEY_WS_MOVE_1] = { MING_KEYSYM_1, "workspace.move.1", "<Super><Shift>1", MING_KEY_SUPER | XCB_MOD_MASK_SHIFT },
    [MING_WMKEY_WS_MOVE_2] = { MING_KEYSYM_2, "workspace.move.2", "<Super><Shift>2", MING_KEY_SUPER | XCB_MOD_MASK_SHIFT },
    [MING_WMKEY_WS_MOVE_3] = { MING_KEYSYM_3, "workspace.move.3", "<Super><Shift>3", MING_KEY_SUPER | XCB_MOD_MASK_SHIFT },
    [MING_WMKEY_WS_MOVE_4] = { MING_KEYSYM_4, "workspace.move.4", "<Super><Shift>4", MING_KEY_SUPER | XCB_MOD_MASK_SHIFT },
    [MING_WMKEY_WS_MOVE_5] = { MING_KEYSYM_5, "workspace.move.5", "<Super><Shift>5", MING_KEY_SUPER | XCB_MOD_MASK_SHIFT },
    [MING_WMKEY_WS_MOVE_6] = { MING_KEYSYM_6, "workspace.move.6", "<Super><Shift>6", MING_KEY_SUPER | XCB_MOD_MASK_SHIFT },
    [MING_WMKEY_WS_MOVE_7] = { MING_KEYSYM_7, "workspace.move.7", "<Super><Shift>7", MING_KEY_SUPER | XCB_MOD_MASK_SHIFT },
    [MING_WMKEY_WS_MOVE_8] = { MING_KEYSYM_8, "workspace.move.8", "<Super><Shift>8", MING_KEY_SUPER | XCB_MOD_MASK_SHIFT },
    [MING_WMKEY_WS_MOVE_9] = { MING_KEYSYM_9, "workspace.move.9", "<Super><Shift>9", MING_KEY_SUPER | XCB_MOD_MASK_SHIFT },

    [MING_WMKEY_WS_NEXT]      = { MING_KEYSYM_PAGE_DOWN, "workspace.next",      "<Super>Page_Down", MING_KEY_SUPER },
    [MING_WMKEY_WS_PREV]      = { MING_KEYSYM_PAGE_UP,   "workspace.prev",      "<Super>Page_Up",   MING_KEY_SUPER },
    [MING_WMKEY_WS_MOVE_NEXT] = { MING_KEYSYM_PAGE_DOWN, "workspace.move_next", "<Super><Shift>Page_Down", MING_KEY_SUPER | XCB_MOD_MASK_SHIFT },
    [MING_WMKEY_WS_MOVE_PREV] = { MING_KEYSYM_PAGE_UP,   "workspace.move_prev", "<Super><Shift>Page_Up",   MING_KEY_SUPER | XCB_MOD_MASK_SHIFT },

    /* `MING_WMKEY_LAUNCHER_TOGGLE` 故意留空 —— 见本表上方的说明。 */

    /* ---- 外壳动作：WM 只把动作名递给 shell，不自己执行 ---- */
    [MING_WMKEY_LAUNCHER_SEARCH] = { MING_KEYSYM_SPACE, "launcher.search",    "<Super>space", MING_KEY_SUPER },
    [MING_WMKEY_SHOW_DESKTOP]    = { MING_KEYSYM_D,     "shell.show_desktop", "<Super>d",     MING_KEY_SUPER },
    [MING_WMKEY_CLIPBOARD_HISTORY] = { MING_KEYSYM_V, "shell.clipboard_history", "<Super>v", MING_KEY_SUPER },
    [MING_WMKEY_TOGGLE_DOCK]     = { MING_KEYSYM_H,     "shell.toggle_dock",  "<Super>h",     MING_KEY_SUPER },

    /* ---- 会话动作 ---- */
    [MING_WMKEY_SESSION_LOCK]       = { MING_KEYSYM_L,      "session.lock",            "<Super>l",          MING_KEY_SUPER },
    [MING_WMKEY_SESSION_LOCK_ALT]   = { MING_KEYSYM_L,      "session.lock_alt",        "<Primary><Alt>l",   XCB_MOD_MASK_CONTROL | MING_KEY_ALT },
    [MING_WMKEY_SESSION_SHUTDOWN]   = { MING_KEYSYM_ESCAPE, "session.shutdown_dialog", "<Super>Escape",     MING_KEY_SUPER },
    [MING_WMKEY_SESSION_LOGOUT]     = { MING_KEYSYM_Q,      "session.logout",          "<Super><Shift>q",   MING_KEY_SUPER | XCB_MOD_MASK_SHIFT },
    [MING_WMKEY_SESSION_SUSPEND]    = { MING_KEYSYM_S,      "session.suspend",         "<Super><Shift>s",   MING_KEY_SUPER | XCB_MOD_MASK_SHIFT },
};


/* grab 成功后记下键码，KeyPress 时按 keycode 匹配（比每次都查键符映射快，
 * 也避免键盘布局在运行中被切换后与 grab 时的键码对不上）。 */
static xcb_keycode_t g_wmkey_keycode[MING_WMKEY_COUNT];

/* M7：契约 `:467` launcher.toggle 的裸 <Super>。状态机见 superkey.c。 */
static xcb_keycode_t g_super_keycode[2];
static ming_superkey_t g_superkey;

/* 这个 keycode 是不是左右 Super 之一（且真的映射到了）。
 *
 * **按 keycode 判而不是按键符**：KeyPress/KeyRelease 事件里只有 keycode，
 * 现场查键符表要开一次往返；而且键盘布局在运行中切换后，grab 时记下的
 * keycode 才是权威。 */
static bool superkey_is_super_keycode(xcb_keycode_t kc)
{
    if (kc == 0) {
        return false;
    }
    return kc == g_super_keycode[0] || kc == g_super_keycode[1];
}

/* ------------------------------------------------------------------------- *
 * XF86 媒体键（M7，契约 `:471-474` 的 shell.osd_* 四项）
 *
 * 与上面那组 Super 快捷键**是两套东西**，不能合并：
 *   · 这组**不带任何修饰键** —— 用户按音量键不会去按 Super；
 *   · 这组**不需要有聚焦窗口** —— 桌面上没有窗口时音量键也必须有效；
 *   · 这组**不由 WM 执行动作**，只把"用户按了什么"转给 shell。
 *     音量/亮度属于会话层（PulseAudio / sysfs），WM 不该碰。
 *
 * 通信通道：写 $XDG_RUNTIME_DIR/ming/osd-request（一行动作名）。
 * 为什么不走 D-Bus：WM 是纯 C 且不链 libdbus，为一条按键引 D-Bus
 * 客户端（还要处理"shell 还没起"的时序）代价远大于收益。
 * 文件是单向、无握手、天然幂等的 —— shell 那边用 Gio.FileMonitor 收。
 * ------------------------------------------------------------------------- */
#define MING_KEYSYM_XF86_AUDIO_RAISE_VOLUME 0x1008ff13u
#define MING_KEYSYM_XF86_AUDIO_LOWER_VOLUME 0x1008ff11u
#define MING_KEYSYM_XF86_AUDIO_MUTE         0x1008ff12u
#define MING_KEYSYM_XF86_MON_BRIGHTNESS_UP  0x1008ff02u
#define MING_KEYSYM_XF86_MON_BRIGHTNESS_DOWN 0x1008ff03u

typedef enum {
    MING_OSDKEY_VOLUME_UP = 0,
    MING_OSDKEY_VOLUME_DOWN,
    MING_OSDKEY_VOLUME_MUTE,
    MING_OSDKEY_BRIGHTNESS_UP,
    MING_OSDKEY_BRIGHTNESS_DOWN,
    MING_OSDKEY_COUNT
} ming_osdkey_action_t;

typedef struct {
    xcb_keysym_t sym;
    const char *request;      /* 写进 osd-request 的动作名（与 osd_model.parse_request 同一约定） */
    const char *accel;        /* 人类可读键名，日志用 */
} ming_osdkey_t;

static const ming_osdkey_t k_osdkeys[MING_OSDKEY_COUNT] = {
    { MING_KEYSYM_XF86_AUDIO_RAISE_VOLUME,  "volume-up",       "<XF86AudioRaiseVolume>"  },
    { MING_KEYSYM_XF86_AUDIO_LOWER_VOLUME,  "volume-down",     "<XF86AudioLowerVolume>"  },
    { MING_KEYSYM_XF86_AUDIO_MUTE,          "volume-mute",     "<XF86AudioMute>"         },
    { MING_KEYSYM_XF86_MON_BRIGHTNESS_UP,   "brightness-up",   "<XF86MonBrightnessUp>"   },
    { MING_KEYSYM_XF86_MON_BRIGHTNESS_DOWN, "brightness-down", "<XF86MonBrightnessDown>" },
};

/* grab 成功后记键码；KeyPress 时按 keycode 匹配。 */
static xcb_keycode_t g_osdkey_keycode[MING_OSDKEY_COUNT];

/* osd-request 的绝对路径（grab_wm_keys 时算一次；空字符串 = 没算出来）。 */
static char g_osd_request_path[512];

/* shell-request 的绝对路径（M7：外壳动作的转达通道，与 osd 同一套机制）。
 *
 * 为什么要第二条通道而不是复用 osd-request：`osd_model.parse_request` 只认
 * 五个音量/亮度动作，**未知动作一律返回 None 并静默丢弃**（那是刻意的健壮性
 * 设计 —— WM 写坏一次不能让 shell 崩）。把 launch/show-desktop 塞进同一个
 * 文件会让它们被当成"未知动作"丢掉，而且改解析器会削弱那条健壮性。
 * 两条通道各自只管一类，斜度最小。 */
static char g_shell_request_path[512];

/* 请求文件的写入序号：同一次会话里连按，原子 rename 需要一个唯一临时名。 */
static unsigned g_osd_request_seq;
static unsigned g_shell_request_seq;

/* 算出请求文件路径：$XDG_RUNTIME_DIR/ming/<name>，
 * 无 XDG 时退 /tmp/ming-<uid>/<name>（与 app_gtk 的同名函数一致）。 */
static void request_path_init(char *out, size_t cap, const char *name)
{
    const char *xdg = getenv("XDG_RUNTIME_DIR");
    int n;

    if (xdg != NULL && xdg[0] != '\0') {
        n = snprintf(out, cap, "%s/ming/%s", xdg, name);
    } else {
        n = snprintf(out, cap, "/tmp/ming-%u/%s", (unsigned)getuid(), name);
    }
    if (n < 0 || (size_t)n >= cap) {
        out[0] = '\0';
    }
}

static void osd_request_init(void)
{
    request_path_init(g_osd_request_path, sizeof(g_osd_request_path),
                      "osd-request");
    request_path_init(g_shell_request_path, sizeof(g_shell_request_path),
                      "shell-request");
}

/* 把动作名原子地写到请求文件（先写 .tmp 再 rename）。
 *
 * 为什么必须原子：shell 的 FileMonitor 可能在读到半个动作名时醒来 ——
 * 那会解析成"未知动作"并静默丢弃，表现为"偶尔按键没反应"。
 * rename 在同一文件系统内是原子的，读方要么看到旧内容要么看到完整新内容。 */
static void request_write(const char *path, unsigned *seq, const char *tag,
                          const char *action)
{
    char tmp[600];
    int fd;
    size_t len;

    if (path == NULL || path[0] == '\0') {
        return;
    }
    snprintf(tmp, sizeof(tmp), "%s.%u.tmp", path, (*seq)++);
    fd = open(tmp, O_WRONLY | O_CREAT | O_TRUNC, 0600);
    if (fd < 0) {
        printf("[ming-wm] %s: 打不开请求文件 %s（%s）\n", tag, tmp,
               strerror(errno));
        fflush(stdout);
        return;
    }
    len = strlen(action);
    if (write(fd, action, len) != (ssize_t)len || write(fd, "\n", 1u) != 1) {
        printf("[ming-wm] %s: 写请求文件失败（%s）\n", tag, strerror(errno));
        fflush(stdout);
        close(fd);
        unlink(tmp);
        return;
    }
    close(fd);
    if (rename(tmp, path) != 0) {
        printf("[ming-wm] %s: rename 失败（%s）\n", tag, strerror(errno));
        fflush(stdout);
        unlink(tmp);
    }
}

static void osd_write_request(const char *action)
{
    request_write(g_osd_request_path, &g_osd_request_seq, "osd", action);
}

static void shell_write_request(const char *action)
{
    request_write(g_shell_request_path, &g_shell_request_seq, "shell", action);
}
/* NumLock 占用的修饰位（多数键盘是 Mod2，但不保证）。 */
static uint32_t g_numlock_mask = XCB_MOD_MASK_2;

/* 键符 → 键码。直查键盘映射表，不引 xcb-keysyms 依赖。
 * 同一键符可能出现在多个键码上（主键盘 + 小键盘），取**第一个**：箭头键的
 * 主键区键码在所有 PC 布局上都靠前，小键盘的在后面。 */
static bool keysym_to_keycode(xcb_connection_t *c, xcb_keysym_t target,
                              xcb_keycode_t *out)
{
    const xcb_setup_t *setup = xcb_get_setup(c);
    xcb_get_keyboard_mapping_cookie_t ck;
    xcb_get_keyboard_mapping_reply_t *r;
    xcb_keysym_t *syms;
    int per;
    int nkc;
    int k;
    int j;
    bool found = false;

    if (setup == NULL || out == NULL) {
        return false;
    }
    ck = xcb_get_keyboard_mapping(c, setup->min_keycode,
                                  (uint8_t)(setup->max_keycode
                                            - setup->min_keycode + 1u));
    r = xcb_get_keyboard_mapping_reply(c, ck, NULL);
    if (r == NULL) {
        return false;
    }
    per = (int)r->keysyms_per_keycode;
    syms = xcb_get_keyboard_mapping_keysyms(r);
    if (per <= 0 || syms == NULL) {
        free(r);
        return false;
    }
    nkc = (int)r->length / per;
    for (k = 0; k < nkc && !found; k++) {
        for (j = 0; j < per; j++) {
            if (syms[k * per + j] == target) {
                *out = (xcb_keycode_t)(setup->min_keycode + (xcb_keycode_t)k);
                found = true;
                break;
            }
        }
    }
    free(r);
    return found;
}

/* NumLock 占哪个修饰位。XKB 下不固定，所以查 modifier map 定位；
 * 查不到时退到 Mod2（绝大多数 PC 键盘的实际情况），并让调用方记一行日志。 */
static uint32_t numlock_modifier_mask(xcb_connection_t *c, bool *guessed)
{
    xcb_get_modifier_mapping_cookie_t ck;
    xcb_get_modifier_mapping_reply_t *r;
    xcb_keycode_t *map;
    xcb_keycode_t nl = 0;
    uint32_t mask = 0u;
    int per;
    int i;

    if (guessed != NULL) {
        *guessed = false;
    }
    if (!keysym_to_keycode(c, MING_KEYSYM_NUMLOCK, &nl)) {
        if (guessed != NULL) { *guessed = true; }
        return XCB_MOD_MASK_2;
    }
    ck = xcb_get_modifier_mapping(c);
    r = xcb_get_modifier_mapping_reply(c, ck, NULL);
    if (r == NULL) {
        if (guessed != NULL) { *guessed = true; }
        return XCB_MOD_MASK_2;
    }
    per = (int)r->keycodes_per_modifier;
    map = xcb_get_modifier_mapping_keycodes(r);
    if (per <= 0 || map == NULL) {
        free(r);
        if (guessed != NULL) { *guessed = true; }
        return XCB_MOD_MASK_2;
    }
    for (i = 0; i < 8; i++) {
        if (map[i * per] == nl) {
            mask = 1u << i;
            break;
        }
    }
    free(r);
    if (mask == 0u) {
        if (guessed != NULL) { *guessed = true; }
        return XCB_MOD_MASK_2;
    }
    return mask;
}

/* 注册快捷键的被动 grab。
 *
 * 每个键 × 每个修饰键变体都要单独 grab（X11 没有"忽略其它修饰键"的 grab）。
 * 变体集：{}、{Lock}、{NumLock}、{Lock,NumLock} —— 四种覆盖 CapsLock 与
 * NumLock 的开关组合。Shift/Ctrl 组合**故意不 grab**：`<Super><Shift>Left`
 * 在契约里是别的语义（工作区移动），抢过来会让未来那条实现无处落脚。 */
static void grab_wm_keys(ming_wm_t *wm)
{
    uint32_t variant[4];
    size_t nvar = 0u;
    bool nl_guessed = false;
    int i;
    size_t v;
    int grabbed = 0;
    int failed = 0;

    g_numlock_mask = numlock_modifier_mask(wm->c, &nl_guessed);
    if (nl_guessed) {
        printf("[ming-wm] keybind: NumLock 修饰位查不到，按 Mod2(0x%02x) 处理\n",
               (unsigned)g_numlock_mask);
    }

    variant[nvar++] = 0u;
    variant[nvar++] = XCB_MOD_MASK_LOCK;
    if (g_numlock_mask != XCB_MOD_MASK_LOCK) {
        variant[nvar++] = g_numlock_mask;
        variant[nvar++] = XCB_MOD_MASK_LOCK | g_numlock_mask;
    }

    for (i = 0; i < (int)MING_WMKEY_COUNT; i++) {
        xcb_keycode_t kc = 0;

        g_wmkey_keycode[i] = 0;
        if (k_wmkeys[i].sym == 0u) {
            /* 表里**故意留空**的项（见 k_wmkeys 上方说明）。
             * 不能走下面"键符 0x0 无对应键码"那条 —— 那句话会让人以为
             * 是键盘映射问题，实际是"这个动作还没实现"。
             *
             * 注意 accel/action_id 也可能是 NULL（指定初始化器零填充）——
             * 直接 %s 会打出 "(null) ((null))"，排障时毫无信息。
             * 所以按枚举下标找名字，找不到就打印索引。 */
            printf("[ming-wm] keybind: 动作 #%d 尚未实现（表项留空）—— 跳过\n",
                   i);
            continue;
        }
        if (!keysym_to_keycode(wm->c, k_wmkeys[i].sym, &kc)) {
            printf("[ming-wm] keybind %s (%s): 键盘映射里没有这个键符 —— 跳过\n",
                   k_wmkeys[i].accel, k_wmkeys[i].action_id);
            failed++;
            continue;
        }
        g_wmkey_keycode[i] = kc;
        for (v = 0u; v < nvar; v++) {
            /* ★ 用**表项自己的**基础修饰键，不能写死 Super。
             * 写死的话 Alt+Tab 会被 grab 成 Super+Tab —— 用户按 Alt+Tab
             * 毫无反应，而日志说 "grab 成功"。见 k_wmkeys 里 mod 字段的注释。 */
            uint32_t mods = k_wmkeys[i].mod | variant[v];
            xcb_generic_error_t *err;

            /* owner_events = false：事件直接报给我们（WM），而不是指针下的
             * 窗口。这正是"WM 抢在应用之前处理快捷键"的语义。 */
            err = xcb_request_check(wm->c,
                    xcb_grab_key_checked(wm->c, 0, wm->root, (uint16_t)mods, kc,
                                         XCB_GRAB_MODE_ASYNC,
                                         XCB_GRAB_MODE_ASYNC));
            if (err != NULL) {
                /* BadAccess(10)：已被别的客户端 grab。这时快捷键**不会**生效，
                 * 而用户只会觉得"这个系统快捷键没反应" —— 所以必须响亮地报。 */
                printf("[ming-wm] keybind %s (%s): GRAB FAILED mods=0x%02x "
                       "keycode=%u error=%u%s\n",
                       k_wmkeys[i].accel, k_wmkeys[i].action_id,
                       (unsigned)mods, (unsigned)kc, (unsigned)err->error_code,
                       (err->error_code == 10u) ? " (BadAccess: 被其它客户端占用)"
                                                : "");
                free(err);
                failed++;
            } else {
                grabbed++;
            }
        }
    }
    /* ---- 裸 <Super>（契约 `:467` launcher.toggle）----
   *
   * **必须单独处理，不能进上面的主表循环**，两个原因：
   *   ① 表项一个 `sym` 只能表达一个键符，而 Super 有左右两个；
   *   ② 语义不同：普通键位"按下即分派"，裸 Super 要"轻点并松开"才触发
   *      （见 superkey.h 文件头）。
   *
   * 抓 `mods = 0 | 锁键变体`：这正是"单独按 Super、不碰任何修饰键"的组合。
   * 副作用是 WM 会吃掉客户端的裸 Super 按下 —— 与 GNOME 一致，
   * 因为裸 Super 在 Ming OS 里就是启动器键，没有别的语义。 */
  {
      static const uint32_t supers[2] = { MING_KEYSYM_SUPER_L, MING_KEYSYM_SUPER_R };
      size_t si;

      ming_superkey_reset(&g_superkey);
      for (si = 0u; si < 2u; si++) {
          xcb_keycode_t skc = 0;

          g_super_keycode[si] = 0;
          if (!keysym_to_keycode(wm->c, supers[si], &skc)) {
              /* 右侧 Super 在不少键盘上不存在 —— 这**正常**，不报 failed。 */
              printf("[ming-wm] keybind: 键符 0x%04x (Super_%s) 无对应键码 —— 跳过\n",
                     (unsigned)supers[si], (si == 0u) ? "L" : "R");
              continue;
          }
          g_super_keycode[si] = skc;
          for (v = 0u; v < nvar; v++) {
              xcb_generic_error_t *serr = xcb_request_check(wm->c,
                      xcb_grab_key_checked(wm->c, 0, wm->root,
                                           (uint16_t)variant[v], skc,
                                           XCB_GRAB_MODE_ASYNC,
                                           XCB_GRAB_MODE_ASYNC));
              if (serr != NULL) {
                  printf("[ming-wm] keybind launcher.toggle (<Super>): GRAB FAILED "
                         "mods=0x%02x keycode=%u error=%u%s\n",
                         (unsigned)variant[v], (unsigned)skc,
                         (unsigned)serr->error_code,
                         (serr->error_code == 10u)
                             ? " (BadAccess: 被其它客户端占用)" : "");
                  free(serr);
                  failed++;
              } else {
                  grabbed++;
              }
          }
      }
      printf("[ming-wm] keybind: 裸 Super 键码 L=%u R=%u（轻点松开触发 launcher.toggle）\n",
             (unsigned)g_super_keycode[0], (unsigned)g_super_keycode[1]);
  }

  printf("[ming-wm] keybind: %d 个 grab 成功，%d 个失败（%d 个动作）\n",
           grabbed, failed, (int)MING_WMKEY_COUNT);
    fflush(stdout);

    /* X11 的被动 grab 精确匹配修饰位。NumLock / CapsLock 打开时
     * 媒体键的 keysym 不变，但仍需抓取对应的锁键组合。 */
    osd_request_init();
    {
        int osd_grabbed = 0;
        int osd_failed = 0;
        int j;

        for (j = 0; j < (int)MING_OSDKEY_COUNT; j++) {
            xcb_keycode_t kc = 0;
            xcb_generic_error_t *err;

            g_osdkey_keycode[j] = 0;
            if (!keysym_to_keycode(wm->c, k_osdkeys[j].sym, &kc)) {
                /* 不装键盘映射里就没有这个键符 —— 笔记本/虚拟机常见。
                 * 这不是错误，只是这台机器没有这颗键。 */
                printf("[ming-wm] keybind %s: 键盘映射里没有这个键符 —— 跳过\n",
                       k_osdkeys[j].accel);
                osd_failed++;
                continue;
            }
            g_osdkey_keycode[j] = kc;
            for (v = 0u; v < nvar; v++) {
                err = xcb_request_check(wm->c,
                        xcb_grab_key_checked(wm->c, 0, wm->root,
                                             (uint16_t)variant[v], kc,
                                             XCB_GRAB_MODE_ASYNC,
                                             XCB_GRAB_MODE_ASYNC));
                if (err != NULL) {
                    printf("[ming-wm] keybind %s: grab 失败 mods=0x%02x error_code=%u%s\n",
                           k_osdkeys[j].accel, (unsigned)variant[v],
                           (unsigned)err->error_code,
                           err->error_code == 10u ? " (BadAccess: 被其它客户端占用)" : "");
                    free(err);
                    osd_failed++;
                } else {
                    osd_grabbed++;
                }
            }
        }
        printf("[ming-wm] osd-keys: %d 个 grab 成功，%d 个失败（%d 个动作）；"
               "请求文件 %s\n",
               osd_grabbed, osd_failed, (int)MING_OSDKEY_COUNT,
               g_osd_request_path[0] ? g_osd_request_path : "(未算出)");
        fflush(stdout);
    }
}

/* 合成一条 `_NET_WM_STATE` ClientMessage 交给既有处理器。
 *
 * 为什么不直接改 cl->maximized_v/h 再调 apply_maximized：那条路径还要处理
 * 快照（maximized_saved_geom）、unmaximize 回滚、publish_wm_state、
 * publish_allowed_actions、titlebar_redraw、全屏互斥。复制一份必然与
 * handle_wm_state_request 漂移 —— 今晚已经踩过 7 次"两处逻辑不同步"的坑。
 * 复用同一入口，行为天然一致。 */
static void post_wm_state(ming_wm_t *wm, ming_client_t *cl,
                          uint32_t action, xcb_atom_t a0, xcb_atom_t a1)
{
    xcb_client_message_event_t msg;

    if (cl == NULL) {
        return;
    }
    memset(&msg, 0, sizeof(msg));
    msg.response_type = XCB_CLIENT_MESSAGE;
    msg.format = 32u;
    msg.window = cl->win;
    msg.type = wm->atoms.v[MING_ATOM_NET_WM_STATE];
    msg.data.data32[0] = action;    /* 0=remove 1=add 2=toggle（§2.6） */
    msg.data.data32[1] = a0;
    msg.data.data32[2] = a1;
    msg.data.data32[3] = 2u;        /* source indication：pager/快捷键 */
    handle_wm_state_request(wm, &msg);
}

/* ------------------------------------------------------------------------- *
 * M7：窗口循环（Alt+Tab）与工作区切换
 *
 * ## 为什么这两个功能要一起做
 * 它们共享同一个前提：**"哪些窗口现在该被看见"**。
 *   · Alt+Tab 只能切到"当前工作区里、已映射、非最小化"的窗口；
 *   · 切工作区后，不在新工作区的窗口必须藏起来，且**不能再被 Alt+Tab 切到**。
 * 分开做会出现"切了工作区但 Alt+Tab 还能切到别的区的窗口"这种半成品。
 *
 * ## 为什么窗口隐藏用 unmap 而不是复用 showing_desktop 的合成器跳过
 * `showing_desktop` 是**临时**的（松手就回来），所以它选择"不 unmap、只让
 * 合成器跳过绘制"来避免 2GB 机器上的纹理重建。
 * 但工作区是**持久**的：被 unmap 的窗口不该接收点击、不该抢焦点、
 * 不该出现在 _NET_CLIENT_LIST_STACKING 的可见部分。
 * 合成器跳过绘制做不到这些 —— 窗口还在那儿，点下去照样命中。
 * 所以这里用 unmap，并且用 `ignore_unmap_self` 标记成"自己触发的"，
 * 避免被 `csd_note_flicker()` 误判成客户端抖动。
 * ------------------------------------------------------------------------- */

/* 这个窗口现在能不能被 Alt+Tab 切到。
 *
 * 排除项及理由：
 *   · 不在当前工作区（sticky 除外）—— 切到看不见的窗口等于"按了没反应"；
 *   · `mapped == false` —— 最小化/隐藏中的窗口；
 *   · `hidden` —— 图标化；
 *   · `showing_desktop_hidden` —— 显示桌面期间，切过去用户也看不见；
 *   · `skip_taskbar` —— 工具窗口/面板类，不属于"用户眼里的窗口"。 */
static bool cycle_eligible(const ming_wm_t *wm, const ming_client_t *cl)
{
    if (cl == NULL) {
        return false;
    }
    if (!cl->mapped || cl->hidden || cl->showing_desktop_hidden) {
        return false;
    }
    if (cl->skip_taskbar) {
        return false;
    }
    return ming_workspace_should_show(cl->desktop, wm->current_desktop,
                                      cl->sticky) != 0;
}

/* 关闭窗口、移到其他工作区、切换到空工作区都需要真正移交键盘焦点。 */
static void focus_fallback(ming_wm_t *wm)
{
    ming_client_t *it;

    for (it = wm->clients; it != NULL; it = it->next) {
        if (cycle_eligible(wm, it) && !it->showing_desktop_exempt) {
            break;
        }
    }
    focus_window(wm, it);
}

/* Alt+Tab / Shift+Alt+Tab：把焦点移到"下一个"可切窗口并 raise。
 *
 * 遍历顺序用 `wm->clients`（= manage 序 = `_NET_CLIENT_LIST` 序），
 * 不用叠放序：叠放序每次 raise 都在变，用它会"按住 Alt 连按 Tab 时
 * 在两个窗口之间来回跳"（当前窗口被 raise 到顶，下一个永远是同一个）。 */
static void cycle_windows(ming_wm_t *wm, bool reverse)
{
    bool eligible[MING_WM_MAX_CLIENTS] = { false };
    ming_client_t *ordered[MING_WM_MAX_CLIENTS];
    ming_client_t *it;
    size_t n = 0u;
    int from = -1;
    size_t pick;

    for (it = wm->clients; it != NULL && n < MING_WM_MAX_CLIENTS; it = it->next) {
        ordered[n] = it;
        eligible[n] = cycle_eligible(wm, it);
        if (it->win == wm->active) {
            from = (int)n;
        }
        n++;
    }

    pick = ming_cycle_pick(eligible, n, from, reverse);
    if (pick >= n) {
        /* 没有可切的目标（0 个或 1 个窗口）—— 什么都不做，但要出声，
         * 否则用户以为快捷键坏了。 */
        printf("[ming-wm] cycle %s: 无可切换窗口（%zu 个受管，当前=%d）\n",
               reverse ? "reverse" : "forward", n, from);
        fflush(stdout);
        return;
    }
    {
        ming_client_t *target = ordered[pick];
        raise_window(wm, target);
        focus_window(wm, target);
        printf("[ming-wm] cycle %s -> 0x%08x (index %zu/%zu)\n",
               reverse ? "reverse" : "forward", target->win, pick, n);
        fflush(stdout);
    }
}

/* Super+N：切到工作区 N（0 基下标）。
 *
 * 顺序要求：**先藏旧区、再切下标、再显示新区**。
 * 反过来的话，显示新区时 `current_desktop` 还是旧的，
 * `_NET_WM_DESKTOP` 的读写会跟属性对不上（窗口被 map 到错误的工作区）。 */
static void switch_workspace(ming_wm_t *wm, uint32_t target)
{
    ming_client_t *it;
    uint32_t old;
    int shown = 0;
    int hid = 0;

    if (target >= wm->ndesktops) {
        /* 越界：不切，但记日志（不静默）。 */
        printf("[ming-wm] workspace: 目标 %u 越界（共 %u 个）—— 忽略\n",
               target, wm->ndesktops);
        fflush(stdout);
        return;
    }
    old = wm->current_desktop;
    if (target == old) {
        printf("[ming-wm] workspace: 已经在 %u，无动作\n", target);
        fflush(stdout);
        return;
    }

    composite_end_motion();
    /* 1) 藏掉旧区里不属于新区的窗口。sticky 的留着。 */
    for (it = wm->clients; it != NULL; it = it->next) {
        if (!ming_workspace_should_show(it->desktop, target, it->sticky)) {
            if (it->mapped) {
                set_client_visible(wm, it, false);
                hid++;
            }
        }
    }

    /* 2) 切下标 + 发属性（顶栏/外部工具都读它）。 */
    wm->current_desktop = target;
    publish_desktop_props(wm);

    /* 3) 显示新区里的窗口（原来的 unmap 导致 mapped == false）。 */
    for (it = wm->clients; it != NULL; it = it->next) {
        if (ming_workspace_should_show(it->desktop, target, it->sticky)
            && !it->hidden && !it->mapped) {
            set_client_visible(wm, it, true);
            shown++;
        }
    }

    /* 4) 焦点：当前聚焦窗口如果被藏了，把焦点交给新区的第一个窗口。
     * 不交的话焦点还挂在已 unmap 的窗口上 —— 键盘输入会丢进虚空。 */
    {
        ming_client_t *cur = find_client(wm, wm->active);
        if (cur == NULL || !cycle_eligible(wm, cur)) {
            focus_fallback(wm);
        }
    }

    printf("[ming-wm] workspace: %u -> %u（藏 %d / 显 %d）\n",
           old, target, hid, shown);
    fflush(stdout);
    xcb_flush(wm->c);
}

/* ------------------------------------------------------------------------- *
 * M7 补齐：window.close / minimize / toggle_above / fullscreen /
 * cycle_same_app / workspace.move.* 的实现。
 *
 * 全部是 wmkey_dispatch 的分支体，抽出来只是因为它们各自要十来行。
 * ------------------------------------------------------------------------- */

/* `workspace.move.N`：把窗口挪到目标工作区。
 *
 * 语义与 `switch_workspace` 的对偶：那边切"当前区"，这边改"窗口所属区"。
 * 改完必须立刻同步显隐 —— 否则用户按 Super+Shift+2，窗口在当前区还留着，
 * 视觉上像没生效（真到下次切工作区才忽然消失，那时用户已经忘了按过什么）。 */
static void move_client_to_workspace(ming_wm_t *wm, ming_client_t *cl,
                                     uint32_t target)
{
    xcb_atom_t prop;
    uint32_t val;

    if (cl == NULL) {
        return;
    }
    if (target >= wm->ndesktops) {
        printf("[ming-wm] workspace-move: 目标 %u 越界（共 %u 个）—— 忽略\n",
               target, wm->ndesktops);
        fflush(stdout);
        return;
    }
    if (cl->desktop == target) {
        return;
    }
    cl->desktop = target;

    /* EWMH：把 `_NET_WM_DESKTOP` 同步到窗口上（外部工具/恢复逻辑都读它）。 */
    prop = wm->atoms.v[MING_ATOM_NET_WM_DESKTOP];
    if (prop != XCB_ATOM_NONE) {
        val = target;
        xcb_change_property(wm->c, XCB_PROP_MODE_REPLACE, cl->win, prop,
                            XCB_ATOM_CARDINAL, 32u, 1u, &val);
    }

    /* 立刻同步显隐（对偶于 switch_workspace 的第 1/3 步）。 */
    if (ming_workspace_should_show(target, wm->current_desktop, cl->sticky)) {
        if (!cl->mapped && !cl->hidden) {
            set_client_visible(wm, cl, true);
        }
    } else if (cl->mapped) {
        set_client_visible(wm, cl, false);
        /* 被移走的窗口如果正有焦点，焦点必须交出去 —— 否则键盘输入会
         * 打进一个已 unmap 的窗口（用户看起来像"键盘坏了"）。 */
        if (wm->active == cl->win) {
            focus_fallback(wm);
        }
    }

    printf("[ming-wm] workspace-move: win=0x%08x -> %u（当前区 %u）\n",
           cl->win, target, wm->current_desktop);
    fflush(stdout);
    xcb_flush(wm->c);
}

/* `window.toggle_above`：置顶切换。复用 EWMH 的 post_wm_state(TOGGLE)。 */
static void toggle_above(ming_wm_t *wm, ming_client_t *cl)
{
    xcb_atom_t above;

    if (cl == NULL) {
        return;
    }
    above = wm->atoms.v[MING_ATOM_NET_WM_STATE_ABOVE];
    if (above == XCB_ATOM_NONE) {
        printf("[ming-wm] toggle_above: 原子缺失，无法切换\n");
        fflush(stdout);
        return;
    }
    post_wm_state(wm, cl, 2u, above, XCB_ATOM_NONE);   /* 2 = TOGGLE */
    printf("[ming-wm] toggle_above: win=0x%08x -> %s\n", cl->win,
           cl->above ? "above" : "normal");
    fflush(stdout);
}

/* `window.fullscreen`：全屏切换。 */
static void toggle_fullscreen(ming_wm_t *wm, ming_client_t *cl)
{
    xcb_atom_t fs;

    if (cl == NULL) {
        return;
    }
    fs = wm->atoms.v[MING_ATOM_NET_WM_STATE_FULLSCREEN];
    if (fs == XCB_ATOM_NONE) {
        printf("[ming-wm] fullscreen: 原子缺失，无法切换\n");
        fflush(stdout);
        return;
    }
    post_wm_state(wm, cl, 2u, fs, XCB_ATOM_NONE);
    printf("[ming-wm] fullscreen: win=0x%08x -> %s\n", cl->win,
           cl->fullscreen ? "fullscreen" : "normal");
    fflush(stdout);
}

/* 读一个窗口的 WM_CLASS 的 **class** 部分到 buf（NUL 结尾）。
 *
 * 返回 false = 该窗口没有 WM_CLASS（老程序可能有）。调用方要能接受这种情况。
 * 不引入 xcb-icccm 依赖，与文件里其它读 WM_CLASS 的地方同一写法。 */
static bool client_class_name(ming_wm_t *wm, ming_client_t *cl,
                              char *buf, size_t cap)
{
    xcb_get_property_cookie_t ck;
    xcb_get_property_reply_t *rep;
    const char *data;
    int len;

    if (cl == NULL || buf == NULL || cap == 0u) {
        return false;
    }
    buf[0] = '\0';
    ck = xcb_get_property(wm->c, 0, cl->win, XCB_ATOM_WM_CLASS,
                          XCB_ATOM_STRING, 0u, 64u);
    rep = xcb_get_property_reply(wm->c, ck, NULL);
    if (rep == NULL) {
        return false;
    }
    data = (const char *)xcb_get_property_value(rep);
    len = xcb_get_property_value_length(rep);
    if (data != NULL && len > 0) {
        size_t ilen = strnlen(data, (size_t)len);
        /* WM_CLASS 是 "instance\0class\0"；class 在第二个 NUL 段。 */
        if (ilen + 1u < (size_t)len) {
            const char *klass = data + ilen + 1u;
            size_t klen = strnlen(klass, (size_t)len - ilen - 1u);
            if (klen >= cap) {
                klen = cap - 1u;
            }
            memcpy(buf, klass, klen);
            buf[klen] = '\0';
        } else {
            /* 只有 instance 段：退而用它。 */
            size_t n = (ilen >= cap) ? cap - 1u : ilen;
            memcpy(buf, data, n);
            buf[n] = '\0';
        }
    }
    free(rep);
    return buf[0] != '\0';
}

/* `window.cycle_same_app`：在同一应用的多个窗口间循环。
 *
 * "同一应用"的判据用 `WM_CLASS`（ICCCM/EWMH 都认它），**不用 PID**：
 * 一个应用可能多进程（浏览器 tab 分进程），而 PID 还得额外查
 * `_NET_WM_PID` 且老程序没有。WM_CLASS 是每个窗口都有的。 */
static void cycle_same_app(ming_wm_t *wm, ming_client_t *cl)
{
    ming_client_t *it;
    ming_client_t *first = NULL;
    ming_client_t *after = NULL;
    bool seen_current = false;
    char cur_class[128];

    if (cl == NULL) {
        /* 无聚焦窗口时退化成普通 cycle —— 总比什么都不做强。 */
        cycle_windows(wm, false);
        return;
    }
    /* 拿不到 WM_CLASS → 退化成普通 cycle（不能让"没 class"变成"按键无效"）。 */
    if (!client_class_name(wm, cl, cur_class, sizeof(cur_class))) {
        cycle_windows(wm, false);
        return;
    }

    for (it = wm->clients; it != NULL; it = it->next) {
        char klass[128];
        if (!cycle_eligible(wm, it)) {
            continue;
        }
        if (!client_class_name(wm, it, klass, sizeof(klass))) {
            continue;
        }
        if (strcmp(klass, cur_class) != 0) {
            continue;
        }
        if (first == NULL) {
            first = it;
        }
        if (seen_current && after == NULL) {
            after = it;
        }
        if (it == cl) {
            seen_current = true;
        }
    }
    if (first == NULL) {
        return;
    }
    /* 当前窗口之后的下一个；没有就回卷到第一个（契约 workspaces.wrap 同口径）。 */
    focus_window(wm, after != NULL ? after : first);
    printf("[ming-wm] cycle_same_app: class=%s -> win=0x%08x\n",
           cur_class, (after != NULL ? after : first)->win);
    fflush(stdout);
}

static bool keysym_to_keycode(xcb_connection_t *c, xcb_keysym_t target,
                              xcb_keycode_t *out);

static void keyboard_interaction_configure(ming_wm_t *wm, ming_client_t *cl)
{
    ming_rect_t frame;
    uint32_t fv[4];
    uint32_t cv[4];

    frame = geometry_frame_rect(&cl->client_geom, MING_FRAME_LEFT, MING_FRAME_RIGHT,
                                ming_frame_height, MING_FRAME_BOTTOM);
    if (cl->frame != XCB_WINDOW_NONE) {
        fv[0] = (uint32_t)frame.x;
        fv[1] = (uint32_t)frame.y;
        fv[2] = (uint32_t)frame.w;
        fv[3] = (uint32_t)frame.h;
        xcb_generic_error_t *err = xcb_request_check(
            wm->c, xcb_configure_window_checked(wm->c, cl->frame,
                XCB_CONFIG_WINDOW_X | XCB_CONFIG_WINDOW_Y
                | XCB_CONFIG_WINDOW_WIDTH | XCB_CONFIG_WINDOW_HEIGHT, fv));
        if (err != NULL) {
            printf("[ming-wm] keyboard geometry frame configure failed error=%u\n",
                   (unsigned)err->error_code);
            free(err);
        }
    }
    if (cl->frame == XCB_WINDOW_NONE) {
        cv[0] = (uint32_t)cl->client_geom.x;
        cv[1] = (uint32_t)cl->client_geom.y;
        cv[2] = (uint32_t)cl->client_geom.w;
        cv[3] = (uint32_t)cl->client_geom.h;
        xcb_generic_error_t *err = xcb_request_check(
            wm->c, xcb_configure_window_checked(wm->c, cl->win,
                XCB_CONFIG_WINDOW_X | XCB_CONFIG_WINDOW_Y
                | XCB_CONFIG_WINDOW_WIDTH | XCB_CONFIG_WINDOW_HEIGHT, cv));
        if (err != NULL) {
            printf("[ming-wm] keyboard geometry client configure failed error=%u\n",
                   (unsigned)err->error_code);
            free(err);
        }
    } else {
        cv[0] = (uint32_t)cl->client_geom.w;
        cv[1] = (uint32_t)cl->client_geom.h;
        xcb_generic_error_t *err = xcb_request_check(
            wm->c, xcb_configure_window_checked(wm->c, cl->win,
                XCB_CONFIG_WINDOW_WIDTH | XCB_CONFIG_WINDOW_HEIGHT, cv));
        if (err != NULL) {
            printf("[ming-wm] keyboard geometry client configure failed error=%u\n",
                   (unsigned)err->error_code);
            free(err);
        }
    }
    if (cl->frame != XCB_WINDOW_NONE) {
        ming_rect_t tr;
        client_top_rect(cl, &tr);
        composite_update_window(wm->c, cl->frame, &tr, cl->mapped, cl->fullscreen);
        titlebar_redraw(wm, cl);
    }
    client_update_monitor(wm, cl);
    xcb_flush(wm->c);
}

static void keyboard_interaction_end(ming_wm_t *wm, ming_client_t *cl, bool cancel)
{
    if (cancel && cl != NULL) {
        cl->client_geom = wm->keyboard_interaction_saved;
        keyboard_interaction_configure(wm, cl);
    }
    wm->keyboard_interaction_active = false;
    wm->keyboard_interaction_window = XCB_WINDOW_NONE;
    xcb_ungrab_keyboard(wm->c, XCB_CURRENT_TIME);
    xcb_flush(wm->c);
    printf("[ming-wm] keyboard %s: %s\n",
           wm->keyboard_interaction_resize ? "resize" : "move",
           cancel ? "cancelled" : "finished");
    fflush(stdout);
}

static void keyboard_interaction_begin(ming_wm_t *wm, ming_client_t *cl, bool resize)
{
    xcb_grab_keyboard_cookie_t ck;
    xcb_grab_keyboard_reply_t *rep;

    if (cl == NULL || wm->keyboard_interaction_active) { return; }
    ck = xcb_grab_keyboard(wm->c, 0, wm->root, XCB_CURRENT_TIME,
                           XCB_GRAB_MODE_ASYNC, XCB_GRAB_MODE_ASYNC);
    rep = xcb_grab_keyboard_reply(wm->c, ck, NULL);
    if (rep == NULL || rep->status != XCB_GRAB_STATUS_SUCCESS) {
        printf("[ming-wm] keyboard %s: keyboard grab failed%s\n",
               resize ? "resize" : "move", rep == NULL ? " (no reply)" : "");
        if (rep != NULL) { free(rep); }
        fflush(stdout);
        return;
    }
    free(rep);
    wm->keyboard_interaction_active = true;
    wm->keyboard_interaction_resize = resize;
    wm->keyboard_interaction_window = cl->win;
    wm->keyboard_interaction_saved = cl->client_geom;
    printf("[ming-wm] keyboard %s started for 0x%08x (arrows, Enter, Escape)\n",
           resize ? "resize" : "move", cl->win);
    fflush(stdout);
}

static bool keyboard_interaction_key(ming_wm_t *wm, xcb_key_press_event_t *ev)
{
    static const xcb_keysym_t arrows[4] = {
        MING_KEYSYM_LEFT, MING_KEYSYM_RIGHT, MING_KEYSYM_UP, MING_KEYSYM_DOWN
    };
    xcb_keysym_t sym = 0u;
    xcb_keycode_t kc;
    size_t i;
    ming_client_t *cl;
    ming_rect_t want;

    if (!wm->keyboard_interaction_active) { return false; }
    if (keysym_to_keycode(wm->c, 0xff0du, &kc) && ev->detail == kc) {
        keyboard_interaction_end(wm, find_client(wm, wm->keyboard_interaction_window), false);
        return true;
    }
    if (keysym_to_keycode(wm->c, 0xff1bu, &kc) && ev->detail == kc) {
        keyboard_interaction_end(wm, find_client(wm, wm->keyboard_interaction_window), true);
        return true;
    }
    for (i = 0u; i < 4u; i++) {
        if (keysym_to_keycode(wm->c, arrows[i], &kc) && ev->detail == kc) {
            sym = arrows[i];
            break;
        }
    }
    cl = find_client(wm, wm->keyboard_interaction_window);
    if (cl == NULL) {
        keyboard_interaction_end(wm, NULL, false);
        return true;
    }
    if (sym == 0u) { return true; }
    want = cl->client_geom;
    if (wm->keyboard_interaction_resize) {
        if (sym == MING_KEYSYM_LEFT) { want.w -= 10; }
        if (sym == MING_KEYSYM_RIGHT) { want.w += 10; }
        if (sym == MING_KEYSYM_UP) { want.h -= 10; }
        if (sym == MING_KEYSYM_DOWN) { want.h += 10; }
        if (want.w < 80) { want.w = 80; }
        if (want.h < 50) { want.h = 50; }
    } else {
        if (sym == MING_KEYSYM_LEFT) { want.x -= 10; }
        if (sym == MING_KEYSYM_RIGHT) { want.x += 10; }
        if (sym == MING_KEYSYM_UP) { want.y -= 10; }
        if (sym == MING_KEYSYM_DOWN) { want.y += 10; }
        want = geometry_clamp_to_screen(&want, client_monitor(wm, cl));
    }
    cl->client_geom = want;
    keyboard_interaction_configure(wm, cl);
    return true;
}

/* 快捷键分派。cl 是聚焦窗口，可能为 NULL（无焦点）。 */
static void wmkey_dispatch(ming_wm_t *wm, ming_client_t *cl,
                           ming_wmkey_action_t action)
{
    xcb_atom_t maxv = wm->atoms.v[MING_ATOM_NET_WM_STATE_MAXIMIZED_VERT];
    xcb_atom_t maxh = wm->atoms.v[MING_ATOM_NET_WM_STATE_MAXIMIZED_HORZ];

    switch (action) {
    case MING_WMKEY_SNAP_LEFT:
        apply_snap(wm, cl, MING_SNAP_LEFT);
        break;
    case MING_WMKEY_SNAP_RIGHT:
        apply_snap(wm, cl, MING_SNAP_RIGHT);
        break;
    case MING_WMKEY_MAXIMIZE_ALT:
    case MING_WMKEY_MAXIMIZE:
        /* 契约 :486 `window.maximize` = 最大化/还原。
         *
         * 吸附中的窗口先还原再最大化：否则 maximized_saved_geom 记的是
         * 半屏几何，而 snap_zone 还停在 LEFT/RIGHT —— 再按一次还原会退成
         * 半屏但状态位说"没吸附"，两边打架。先 apply_snap(NONE) 把
         * 快照与状态位一起归零，最大化/还原就是干净的完整窗口语义。 */
        if (cl->snap_zone != MING_SNAP_NONE) {
            bool restore = cl->snap_zone == MING_SNAP_TOP;
            apply_snap(wm, cl, MING_SNAP_NONE);
            if (restore) { break; }
        }
        post_wm_state(wm, cl, cl->maximized_h && cl->maximized_v ? 0u : 1u, maxv, maxh);
        break;
    case MING_WMKEY_RESTORE:
        /* 吸附 → 还原吸附；否则最大化中 → 取消最大化；都不是 → 无操作。 */
        if (cl->snap_zone != MING_SNAP_NONE) {
            apply_snap(wm, cl, MING_SNAP_NONE);
        } else if (cl->maximized_v || cl->maximized_h) {
            post_wm_state(wm, cl, 0u, maxv, maxh);   /* REMOVE */
        }
        break;
    case MING_WMKEY_CYCLE:
    case MING_WMKEY_CYCLE_REVERSE:
        /* 契约 `:490`/`:491`。**不需要聚焦窗口** —— 桌面上一个窗口都没有焦点时
         * 按 Alt+Tab 也应该切到第一个窗口（`cl` 为 NULL 是正常情况，
         * 所以这两个分支必须在 `cl == NULL` 的提前 return 之前处理，见
         * handle_key_press）。 */
        cycle_windows(wm, action == MING_WMKEY_CYCLE_REVERSE);
        break;

    /* ---- M7 补齐的窗口动作 ---- */
    case MING_WMKEY_CLOSE:
        /* 契约 :485。复用标题栏关闭按钮的同一条路径（含 ICCCM 兜底）。 */
        if (cl != NULL) {
            (void)send_wm_delete(wm, cl, XCB_CURRENT_TIME);
        }
        break;
    case MING_WMKEY_MINIMIZE:
        minimize_client(wm, cl);
        break;
    case MING_WMKEY_TOGGLE_ABOVE:
        toggle_above(wm, cl);
        break;
    case MING_WMKEY_FULLSCREEN:
        toggle_fullscreen(wm, cl);
        break;
    case MING_WMKEY_MOVE:
        keyboard_interaction_begin(wm, cl, false);
        break;
    case MING_WMKEY_RESIZE:
        keyboard_interaction_begin(wm, cl, true);
        break;
    case MING_WMKEY_CYCLE_SAME_APP:
        cycle_same_app(wm, cl);
        break;

    /* ---- 外壳动作：转达给 shell（WM 不执行）---- */
    case MING_WMKEY_LAUNCHER_TOGGLE:
        shell_write_request("launcher-toggle");
        break;
    case MING_WMKEY_LAUNCHER_SEARCH:
        shell_write_request("launcher-search");
        break;
    case MING_WMKEY_SHOW_DESKTOP:
        shell_write_request("show-desktop");
        break;
    case MING_WMKEY_CLIPBOARD_HISTORY:
        shell_write_request("clipboard-history");
        break;
    case MING_WMKEY_TOGGLE_DOCK:
        shell_write_request("toggle-dock");
        break;

    /* ---- 会话动作：转达给 shell（shell 已有对应 D-Bus 处理器）---- */
    case MING_WMKEY_SESSION_LOCK:
    case MING_WMKEY_SESSION_LOCK_ALT:
        shell_write_request("session-lock");
        break;
    case MING_WMKEY_SESSION_SHUTDOWN:
        shell_write_request("session-shutdown-dialog");
        break;
    case MING_WMKEY_SESSION_LOGOUT:
        shell_write_request("session-logout");
        break;
    case MING_WMKEY_SESSION_SUSPEND:
        shell_write_request("session-suspend");
        break;

    /* ---- workspace.next / prev / move_next / move_prev ---- */
    case MING_WMKEY_WS_NEXT:
    case MING_WMKEY_WS_PREV: {
        uint32_t n = wm->ndesktops;
        uint32_t cur = wm->current_desktop;
            uint32_t tgt = ming_workspace_neighbor(cur, n,
                action == MING_WMKEY_WS_NEXT, wm->workspace_wrap);
            if (tgt != UINT32_MAX && tgt != cur) { switch_workspace(wm, tgt); }
        break;
    }
    case MING_WMKEY_WS_MOVE_NEXT:
    case MING_WMKEY_WS_MOVE_PREV: {
        uint32_t n = wm->ndesktops;
        if (cl != NULL && n != 0u) {
            uint32_t tgt = (action == MING_WMKEY_WS_MOVE_NEXT)
                           ? (cl->desktop + 1u) % n
                           : (cl->desktop + n - 1u) % n;
            move_client_to_workspace(wm, cl, tgt);
        }
        break;
    }

    default:
        /* 契约 `:498` workspace.switch.1..9 —— 动作枚举是连续的一段。 */
        if ((int)action >= (int)MING_WMKEY_WS_FIRST
            && (int)action <= (int)MING_WMKEY_WS_LAST) {
            uint32_t num = (uint32_t)((int)action - (int)MING_WMKEY_WS_FIRST) + 1u;
            /* workspaces.wrap 已从 settings 读取；缺失时使用契约默认 true。 */
            uint32_t target = ming_workspace_for_key(num, wm->ndesktops, wm->workspace_wrap);
            if (target != UINT32_MAX) {
                switch_workspace(wm, target);
            }
        }
        /* 契约 `:501` workspace.move.1..9 —— 同样是一段连续枚举。 */
        else if ((int)action >= (int)MING_WMKEY_WSMOVE_FIRST
                 && (int)action <= (int)MING_WMKEY_WSMOVE_LAST) {
            uint32_t num = (uint32_t)((int)action
                                      - (int)MING_WMKEY_WSMOVE_FIRST) + 1u;
            uint32_t target = ming_workspace_for_key(num, wm->ndesktops, wm->workspace_wrap);
            if (target != UINT32_MAX) {
                move_client_to_workspace(wm, cl, target);
            }
        }
        break;
    }
}

/* KeyPress 入口。
 *
 * 更宽容的匹配：只要求"含 Super、且除 Super/Lock/NumLock 外没有别的修饰键"。
 * 严格的 == Super 会在 CapsLock/NumLock 打开时失效 —— 那是用户侧无法理解的
 * 失败（见 grab_wm_keys 的说明）。 */
static void handle_key_press(ming_wm_t *wm, xcb_key_press_event_t *ev)
{
    uint32_t mods;
    int i;
    ming_client_t *cl;

    if (ev->response_type != XCB_KEY_PRESS) {
        return;
    }

    if (keyboard_interaction_key(wm, ev)) {
        return;
    }

    /* ---- 裸 <Super>（M7，契约 `:467` launcher.toggle）----
     *
     * **必须最先处理，而且必须 return**：
     *   · 最先 —— 否则后面的 XF86 / 主表逻辑会把它当普通键；
     *   · return —— 裸 Super 的"动作"发生在**松开**时（见 handle_key_release），
     *     按下这一下不能分派任何东西。
     *
     * 这里**不看 mods**：用户按 Super 时 state 是 0，但某些输入法/远程桌面
     * 会带上锁键位；键码相同就是同一个物理键，没必要因锁键拒绝。 */
    if (superkey_is_super_keycode(ev->detail)) {
        ming_superkey_press_super(&g_superkey, now_ms());
        return;
    }

    /* **非** Super 的键按下 —— 如果 Super 正按着，说明这是组合键前缀
     * （Super+D / Super+1 …）。把状态弄脏，松手时就不会弹启动器。
     *
     * 这一句是原缺陷的正面修复：没有它，每按一次 Super+D 都会先弹启动器。 */
    (void)ming_superkey_press_other(&g_superkey);

    /* ---- XF86 媒体键（M7）----
     *
     * **必须放在 Super 判断之前**：这组键不带修饰键，而下面的逻辑
     * 第一件事就是"没有 Super 就 return"。放在后面等于永不触发
     * （这正是"按音量键没反应"的断点①）。
     *
     * 不受锁键影响：XF86 键符与 CapsLock/NumLock 无关，但仍然排除掉
     * 锁键位再比 —— 有些键盘把它映射在带 Mod2 的层上。 */
    {
        uint32_t bare = (uint32_t)ev->state
                        & (uint32_t)~(XCB_MOD_MASK_LOCK | g_numlock_mask);
        /* 允许多按 Shift/Ctrl 之外的锁键；其余修饰键一律不认。 */
        if ((bare & (XCB_MOD_MASK_SHIFT | XCB_MOD_MASK_CONTROL
                     | MING_KEY_SUPER | XCB_MOD_MASK_1)) == 0u) {
            int j;
            for (j = 0; j < (int)MING_OSDKEY_COUNT; j++) {
                if (g_osdkey_keycode[j] == 0
                    || ev->detail != g_osdkey_keycode[j]) {
                    continue;
                }
                /* **不在这里执行音量** —— 那是会话层的事。
                 * 只把"用户按了什么"递给 shell（见 osd_write_request）。 */
                osd_write_request(k_osdkeys[j].request);
                xcb_flush(wm->c);
                printf("[ming-wm] keybind %s -> osd-request '%s'\n",
                       k_osdkeys[j].accel, k_osdkeys[j].request);
                fflush(stdout);
                return;
            }
        }
    }

    mods = (uint32_t)ev->state;
    mods &= (uint32_t)~(XCB_MOD_MASK_LOCK | g_numlock_mask);
    /* ★ 不再要求"必须是 Super"。
     *
     * 原来是 `(mods & MING_KEY_SUPER) == 0u || (mods & ~MING_KEY_SUPER) != 0u`
     * —— 除了 Super 一律 return。加 Alt+Tab 后这条会把 Alt+Tab 直接挡掉
     * （grab 成功了，但分派这一步丢掉），表现为"按 Alt+Tab 没反应"。
     *
     * 现在改成**按表项逐个精确比对**：`mods` 必须恰好等于该项的基础修饰键。
     * 这样 Super+Left 不会被 Alt+Left 误触发，反之亦然。 */
    for (i = 0; i < (int)MING_WMKEY_COUNT; i++) {
        if (g_wmkey_keycode[i] == 0 || ev->detail != g_wmkey_keycode[i]) {
            continue;
        }
        if (mods != k_wmkeys[i].mod) {
            continue;
        }
        cl = find_client(wm, wm->active);
        if (!client_visible_here(wm, cl)) {
            cl = NULL;
        }
        /* 窗口类动作（吸附/最大化/还原）需要聚焦窗口；循环与工作区不需要
         * —— 桌面上没窗口时按 Alt+Tab 也应该能切到第一个窗口，
         * Super+2 也应该能切工作区。 */
        if (cl == NULL) {
            bool needs_window = (i == (int)MING_WMKEY_SNAP_LEFT
                                 || i == (int)MING_WMKEY_SNAP_RIGHT
                                 || i == (int)MING_WMKEY_MAXIMIZE
                                 || i == (int)MING_WMKEY_MAXIMIZE_ALT
                                 || i == (int)MING_WMKEY_RESTORE
                                 /* M7 补齐的五个窗口动作同样需要聚焦窗口。
                                  *
                                  * 少了这里的任何一条，行为就是"按了没反应
                                  * 但日志说 -> (无聚焦窗口)" —— 用户看不懂，
                                  * 排障的人也容易当成键位没 grab。 */
                                 || i == (int)MING_WMKEY_CLOSE
                                 || i == (int)MING_WMKEY_MINIMIZE
                                 || i == (int)MING_WMKEY_TOGGLE_ABOVE
                                 || i == (int)MING_WMKEY_FULLSCREEN
                                 || i == (int)MING_WMKEY_MOVE
                                  || i == (int)MING_WMKEY_RESIZE
                                  || i == (int)MING_WMKEY_CYCLE_SAME_APP);
            /* workspace.move.* 也必须有窗口可移（无窗口时 move 无意义）。 */
            if (!needs_window
                && (int)(ming_wmkey_action_t)i >= (int)MING_WMKEY_WSMOVE_FIRST
                && (int)(ming_wmkey_action_t)i <= (int)MING_WMKEY_WSMOVE_LAST) {
                needs_window = true;
            }
            if (!needs_window
                && (i == (int)MING_WMKEY_WS_MOVE_NEXT
                    || i == (int)MING_WMKEY_WS_MOVE_PREV)) {
                needs_window = true;
            }
            if (needs_window) {
                printf("[ming-wm] keybind %s (%s): 无聚焦窗口，忽略\n",
                       k_wmkeys[i].accel, k_wmkeys[i].action_id);
                fflush(stdout);
                return;
            }
        }
        wmkey_dispatch(wm, cl, (ming_wmkey_action_t)i);
        xcb_flush(wm->c);
        printf("[ming-wm] keybind %s (%s) -> %s\n",
               k_wmkeys[i].accel, k_wmkeys[i].action_id,
               (cl != NULL) ? "ok" : "(无聚焦窗口)");
        fflush(stdout);
        return;
    }
}

/* ---- 裸 <Super> 松开（M7，契约 `:467` launcher.toggle）----
 *
 * 这是"轻点 Super 开启动器"的**唯一**触发点。
 *
 * 为什么必须有这个函数：`xcb_grab_key` 的被动 grab 是"按下即匹配"，
 * 但裸 Super 的语义是"轻点**并松开**"。只处理按下的话，
 * 用户按 <Super>d 时第一个 KeyPress 是单独一个 Super —— 于是每次组合键
 * 都会先弹一次启动器。状态机（superkey.c）负责判断：
 *   · 期间有没有按过别的键（组合前缀 → 不触发）
 *   · 有没有按太久（长按 → 不触发）
 *
 * **不看 mods**：松开时 state 里通常还带着 Super 位，用 mods 比对会永远
 * 匹配不上（这是这种手势最经典的坑）。 */
static void handle_key_release(ming_wm_t *wm, xcb_key_release_event_t *ev)
{
    bool fire;

    if (ev->response_type != XCB_KEY_RELEASE) {
        return;
    }
    if (!superkey_is_super_keycode(ev->detail)) {
        return;
    }

    fire = ming_superkey_release_super(&g_superkey, now_ms(),
                                       MING_SUPERKEY_TAP_MS);
    if (fire) {
        /* 与按下路径一致：走同一张表、同一个分派函数 ——
         * 这样"launcher.toggle" 的动作名/日志/接线只有**一处**真相。 */
        ming_client_t *cl = find_client(wm, wm->active);

        wmkey_dispatch(wm, cl, (ming_wmkey_action_t)MING_WMKEY_LAUNCHER_TOGGLE);
        xcb_flush(wm->c);
        printf("[ming-wm] keybind <Super> (launcher.toggle) -> 轻点松开，已分派\n");
        fflush(stdout);
    } else {
        /* **不静默**：区分"组合前缀"和"按太久" —— 排障时这两者的处理
         * 完全不同（前者正常，后者可能是输入法延迟上报）。 */
        printf("[ming-wm] keybind <Super>: 松开但未触发（%s，slow=%u dirty=%u）\n",
               ming_superkey_state_name(g_superkey.state),
               (unsigned)g_superkey.reject_slow,
               (unsigned)g_superkey.reject_dirty);
        fflush(stdout);
    }
}

int wm_run(xcb_connection_t *c, const ming_atoms_t *atoms, bool replace,
           bool minimal)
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
    wm.minimal = minimal;
    const char *stats = getenv("MING_WM_FRAME_STATS");
    wm.frame_stats = stats && strcmp(stats, "1") == 0;
    titlebar_preferences(NULL);
    wm_settings_load(&wm);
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
    /* DE-MING-2650 P0：初始 workarea 也走同一套（此时 strut 集合为空，结果
     * 等于显示器矩形；接管完成后立刻 workarea_recollect() 用真实 strut 重算）。 */
    {
        ming_rect_t screen_rect;

        wm_screen_rect(&wm, &screen_rect);
        wm.workarea = ming_strut_workarea(&wm.struts, &screen_rect, &wm.monitor);
    }

    /* 契约 §1 + §4.1 D2：接管 SubstructureRedirect。
     *
     * 旧行为（缺陷）：直接 change_window_attributes，失败就 return
     * MING_WM_EXIT_ALREADY_WM —— `--replace` 参数虽然解析了，但 wm.replace
     * 只被赋值、从未被读取。后果：D2（wm 运行中崩溃）的重启路径**永远失败**，
     * 用户的窗口失去 WM（不能拖、不能关、新窗口不出现）→ 违反 §4.2 规则 1。
     *
     * 现在的流程按 ICCCM 2.8：
     *   1) 探测 WM_S0 选择是否已有 owner、SubstructureRedirect 是否已被占用；
     *   2) 交给纯逻辑 ming_takeover_decide() 决定 acquire / ask-old-wm / give-up；
     *   3) ask-old-wm → 发 MANAGER ClientMessage 请旧 WM 退出，等它释放；
     *      旧进程一消失，X server 会自动清掉它的选择所有权与 redirect 掩码，
     *      于是下一轮 acquire 必然成功（这就是"保留 X 连接"的含义：
     *      **我们**不重建连接，窗口与资源都还在，只是换了个管理者）。
     * 重试上限 MING_TAKEOVER_MAX_ATTEMPTS 保证不会无限循环 ——
     * 重试用尽 → 返回 ALREADY_WM，由 ming-session 走 D1（--minimal）。 */
    {
        ming_takeover_state tst;
        memset(&tst, 0, sizeof(tst));
        tst.replace = wm.replace;

        mask = XCB_CW_EVENT_MASK;
        vals[0] = XCB_EVENT_MASK_SUBSTRUCTURE_REDIRECT
                  | XCB_EVENT_MASK_SUBSTRUCTURE_NOTIFY
                  | XCB_EVENT_MASK_STRUCTURE_NOTIFY
                  | XCB_EVENT_MASK_PROPERTY_CHANGE;

        for (;;) {
            ming_takeover_action act;

            /* 每轮重新探测两个事实：旧 WM 可能刚刚释放。 */
            {
                xcb_get_selection_owner_cookie_t sck =
                    xcb_get_selection_owner(c, wm.atoms.v[MING_ATOM_WM_S0]);
                xcb_get_selection_owner_reply_t *srep =
                    xcb_get_selection_owner_reply(c, sck, NULL);
                tst.wm_selection_owned =
                    (srep != NULL && srep->owner != XCB_WINDOW_NONE);
                if (srep != NULL) { free(srep); }
            }
            act = ming_takeover_decide(&tst);

            if (act == MING_TAKEOVER_GIVE_UP) {
                fprintf(stderr,
                        "[ming-wm] 无法接管 SubstructureRedirect（已有窗口管理器在运行，"
                        "replace=%s attempts=%u）\n",
                        wm.replace ? "yes" : "no", tst.attempt);
                return MING_WM_EXIT_ALREADY_WM;
            }

            if (act == MING_TAKEOVER_ASK_OLD_WM) {
                /* ICCCM 2.8 MANAGER ClientMessage：
                 *   data32[0] = 时间戳（CURRENT_TIME 表示"尽快"）
                 *   data32[1] = 选择原子 WM_S0
                 *   data32[2] = 请求方窗口（这里用 root，我们还没有自己的窗口） */
                xcb_client_message_event_t msg;
                memset(&msg, 0, sizeof(msg));
                msg.response_type = XCB_CLIENT_MESSAGE;
                msg.format = 32u;
                msg.window = wm.root;
                msg.type = wm.atoms.v[MING_ATOM_MANAGER];
                msg.data.data32[0] = XCB_CURRENT_TIME;
                msg.data.data32[1] = wm.atoms.v[MING_ATOM_WM_S0];
                msg.data.data32[2] = wm.root;
                xcb_send_event(c, 0, wm.root,
                               XCB_EVENT_MASK_STRUCTURE_NOTIFY, (const char *)&msg);
                xcb_flush(c);
                printf("[ming-wm] --replace: 已请旧 WM 释放 WM_S0，等待中（attempt %u）\n",
                       tst.attempt + 1u);
                fflush(stdout);
                {
                    struct timespec ts = { 0, (long)ming_takeover_wait_ms(tst.attempt)
                                               * 1000L * 1000L };
                    nanosleep(&ts, NULL);
                }
                tst.attempt++;
                continue;
            }

            /* MING_TAKEOVER_ACQUIRE：真正设 redirect 掩码。 */
            ck = xcb_change_window_attributes_checked(c, wm.root, mask, vals);
            err = xcb_request_check(c, ck);
            if (err == NULL) {
                break;   /* 接管成功 */
            }
            free(err);
            err = NULL;
            /* redirect 仍被占用：可能是旧 WM 还没完全退出，也可能是
             * 探测与设置之间被第三方抢了。计数后重来一轮。 */
            tst.attempt++;
            if (tst.attempt >= MING_TAKEOVER_MAX_ATTEMPTS) {
                fprintf(stderr,
                        "[ming-wm] 无法接管 SubstructureRedirect（已有窗口管理器在运行，"
                        "replace=%s attempts=%u）\n",
                        wm.replace ? "yes" : "no", tst.attempt);
                return MING_WM_EXIT_ALREADY_WM;
            }
            {
                struct timespec ts = { 0, (long)ming_takeover_wait_ms(tst.attempt)
                                           * 1000L * 1000L };
                nanosleep(&ts, NULL);
            }
        }

        /* 拿到 redirect 后立即 acquire WM_S0（ICCCM 2.8）。失败不致命：
         * 有些服务器/测试环境不允许选择所有权，但 redirect 已经在手，
         * 窗口管理功能不受影响（只有"下一个 WM 用 MANAGER 请我们退出"这条
         * 握手会退化 —— 那种环境下本来也没人用 --replace）。 */
        xcb_set_selection_owner(c, wm.root, wm.atoms.v[MING_ATOM_WM_S0],
                                XCB_CURRENT_TIME);
        xcb_flush(c);
    }

    /* EWMH §「Compositing Manager」：合成器在跑时必须持有 _NET_WM_CM_S0
     * 选择所有权。**这是"我存在"的唯一标准声明**，不是可选装饰：
     *
     *   · 应用读 root 的这个选择区判断"有没有合成器"，没有就关掉自己的
     *     半透明/阴影/自绘动画（GTK/Qt/Electron 都这么做）；
     *   · 截图与录屏工具靠它找到 overlay 窗口去抓**合成结果** ——
     *     没有它，`import -window root` 拿到的是空白
     *     （合成器 redirect=root 之后，root 自己不再显示子窗口内容）；
     *   · 部分 EWMH 一致性检查会读它。
     *
     * 缺陷原形：该原子在 ewmh.c 的原子表里**已经声明**，但从未被
     * set_selection_owner 用过 —— 于是 `xprop -root _NET_WM_CM_S0` 恒为
     * "not found"，外界（包括本项目自己的验收脚本）一直以为没有合成器。
     *
     * **只在合成器真的活跃时申请**：D1 minimal 没有合成器，此时持有这个
     * 选择区等于对外撒谎（应用会以为有合成器而开透明 → 在无合成的裸 X 上
     * 画出黑块）。与契约 §4.1 D1「minimal = 无合成」一致。
     *
     * 失败不致命：拿不到只影响"外界能否检测到合成器"，合成本身不受影响。 */
    {
        bool claimed = cm_selection_claim(&wm, composite_is_active());
        if (!claimed) {
            /* 不致命 —— 但必须留下痕迹，且**不能**说 claimed。 */
            printf("[ming-wm] _NET_WM_CM_S0: 未持有（合成本身不受影响，"
                   "但应用/截图工具会以为没有合成器）\n");
        }
        fflush(stdout);
        xcb_flush(c);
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
    /* 契约 §1：--replace 启动时必须接管已有窗口（否则崩溃重启后用户窗口失去标题栏）。
     *
     * 契约 §4.1 D1（--minimal）：**跳过**接管循环。理由 —— minimal 模式不
     * manage 窗口（不建 frame、不维护 cl 链表），而 manage_window 正是"建
     * frame + 写 CLIENT_LIST + 设焦点"的那条路径。已有的窗口本来就是 root
     * 的直接子窗口，已经 map 着、用户已经能看见能用 —— 此时**什么都不做**
     * 才是正确的接管（"接管"在这里退化成"不要把它们弄坏"）。
     * 反过来若照常跑一遍，D1 场景下会在崩溃恢复的关键路径上再建一遍 frame，
     * 那正是 D1 明令禁止的"有装饰"。 */
    if (!wm.minimal) {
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
                bool iconic;
                if (!should_manage(&wm, children[i], map_state, &iconic)) { continue; }
                manage_window(&wm, children[i], map_state == XCB_MAP_STATE_VIEWABLE, iconic, false);
                adopted++;
            }
            free(trep);
        }
        printf("[ming-wm] adopted=%u existing windows\n", adopted);
        fflush(stdout);
    }
    /* 契约 §4.1 D1：minimal 模式不维护 _NET_CLIENT_LIST / _NET_ACTIVE_WINDOW。
     * 写一份"我们其实没在管这些窗口"的空列表比不写更糟 —— 面板读到空列表
     * 会以为桌面上没有窗口。属性不存在时消费者会回退到 query_tree(root)，
     * 而 minimal 模式下 query_tree 是准确的（窗口都是 root 直接子窗口）。 */
    if (ming_minimal_does(MING_MINIMAL_OP_KEEP_CLIENT_LIST) && !wm.minimal) {
        publish_client_list(&wm);
        publish_active(&wm);
    }
    /* DE-MING-2650 P0：接管完成 → 立刻按真实 strut 重算 workarea 并重发
     * _NET_WORKAREA。--replace 重启时 dock/顶栏可能**已经在跑**（它们的 strut
     * 属性早就设好了），这一步让重启后的 workarea 从第一秒就是对的。
     * 契约 §4.1 D1：minimal 模式不维护 workarea（它只做 map/raise/close）。 */
    if (!wm.minimal) {
        workarea_recollect(&wm);
    }
    xcb_flush(c);

    printf("[ming-wm] 已接管 root=0x%08x screen=%ux%u workarea=%dx%d+%d+%d\n",
           wm.root, wm.screen->width_in_pixels, wm.screen->height_in_pixels,
           wm.workarea.w, wm.workarea.h, wm.workarea.x, wm.workarea.y);
    if (wm.minimal) {
        /* 降级模式必须**可见**（§4.2 规则 3）：这一行是 D1 生效的唯一
         * 机器可读证据，ming-session 会把它写进 degraded.json。 */
        printf("[ming-wm] MINIMAL MODE (D1): map/raise/close only, "
               "no frame, no composite\n");
    } else {
        printf("[ming-wm] renderer=%s\n", composite_renderer_name());
    }
    fflush(stdout);

    /* 标题栏文字渲染器（DE-MING-2650 P1-4）：FreeType + fontconfig 取中文字体，
     * 字形上传到 XRender glyphset。失败只是"标题栏无文字"，不影响其它功能。
     * 契约 §4.1 D1：minimal 模式**不画标题栏** → 连渲染器都不初始化
     * （它要建 glyphset、上传字形、分配 XRender 资源，正是降级机器上
     * 最容易失败的一环，而且没有任何东西需要它）。 */
    if (!wm.minimal) {
        g_title_text = ming_text_init(c, wm.screen->root_depth, title_px);
        if (g_title_text != NULL) {
            titlebar_redraw_all(&wm);   /* 接管已有窗口后补画标题 */
        }
        xcb_flush(c);
    }

    /* 契约 §快捷键表 :486-487：`window.snap_left/<Super>Left` 与
     * `window.snap_right/<Super>Right` 是「是」级，必须真的能按。
     * minimal 模式不 grab：契约 §4.1 D1 把它限定为"仅 map/raise/close"，
     * 在降级路径上叠加吸附只会在最不该出问题的地方出新问题。 */
    if (!wm.minimal) {
        grab_wm_keys(&wm);
    } else {
        printf("[ming-wm] keybind: minimal 模式不注册快捷键（§4.1 D1）\n");
        fflush(stdout);
    }

    /* X 事件直接唤醒。帧预算和维护周期只决定无输入时的最长等待。 */
    struct pollfd xfd = { .fd = xcb_get_file_descriptor(c), .events = POLLIN };
    for (;;) {
        xcb_generic_event_t *ev = xcb_poll_for_event(c);
        if (ev == NULL) {
            if (xcb_connection_has_error(c) != 0) {
                break;
            }
            /* 契约 §4.1 D1：minimal 模式不做 ping 心跳（它要求 _NET_WM_PING
             * 协议与 PING 状态机，而 minimal 模式不维护每窗口状态），也不轮询
             * 显示器（没有 workarea/最大化要重算）。只剩"呼吸"式 flush ——
             * 保持极低的 CPU 占用正是降级机器最需要的。 */
            if (!wm.minimal) {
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
            }
            xcb_flush(c);
            /* 契约 §4.1 D1：minimal 模式**不初始化合成器**，自然也不轮询它。
             * 调 composite_poll() 在未初始化时是 no-op，但"调了"这件事本身
             * 会让后来者以为降级模式在跑合成 —— 所以显式跳过。 */
            if (!wm.minimal) {
                composite_poll();
            }
            /* 上面的同步 X 查询可能已把事件读入 XCB 内部队列，此时 fd 不可读。 */
            ev = xcb_poll_for_queued_event(c);
            if (ev == NULL) {
                int timeout = -1;
                if (!wm.minimal) {
                    uint64_t now = now_ms();
                    uint64_t due = wm.next_ping_sweep_ms;
                    if (wm.randr_available && wm.last_monitor_poll_ms + MING_MONITOR_POLL_MS < due) {
                        due = wm.last_monitor_poll_ms + MING_MONITOR_POLL_MS;
                    }
                    timeout = composite_wait_ms(now < due ? (int)(due - now) : 0);
                }
                if (xcb_connection_has_error(c)
                    || (poll(&xfd, 1, timeout) < 0 && errno != EINTR)) {
                    break;
                }
                continue;
            }
        }
        switch (ev->response_type & ~0x80u) {
        case XCB_KEY_PRESS:
            handle_key_press(&wm, (xcb_key_press_event_t *)ev);
            break;
        case XCB_KEY_RELEASE:
            /* 裸 <Super> 的触发点在**松开**（契约 `:467` launcher.toggle）。
             * 只有按下分支的话，用户轻点 Super 什么都不会发生 ——
             * 而那正是"这个快捷键看起来没实现"的形态。 */
            handle_key_release(&wm, (xcb_key_release_event_t *)ev);
            break;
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
            /* 契约 §4.1 D1：minimal 模式没有标题栏 → 没有要刷新的文字。
             * 跳过整段（titlebar_redraw 在 g_title_text 为 NULL 时虽然安全，
             * 但"为不存在的东西找客户端"只会让人误以为降级模式在画标题）。 */
            if (wm.minimal) {
                break;
            }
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
            /* DE-MING-2650 P0：strut 变化 → 立刻重算 workarea。
             *
             * 这是"dock 改了尺寸/自动隐藏，但没 map/unmap"的唯一信号来源。
             * 注意 pn->window 可以**不是** managed client —— dock/顶栏是
             * override-redirect 窗口，永远不在 wm.clients 里，所以这里
             * **不能**用 `cl != NULL` 做前置条件（这正是原缺陷的同款陷阱）。
             * 我们对 root 子树的每个窗口都 select 了 PROPERTY_CHANGE
             * （见 struts_recollect），所以 OR 窗口的 strut 变化也能收到。 */
            if (pn->atom == wm.atoms.v[MING_ATOM_NET_WM_STRUT_PARTIAL]
                || pn->atom == wm.atoms.v[MING_ATOM_NET_WM_STRUT]) {
                printf("[ming-wm] strut property changed on 0x%08x (%s) -> recompute\n",
                       pn->window,
                       pn->atom == wm.atoms.v[MING_ATOM_NET_WM_STRUT_PARTIAL]
                           ? "_NET_WM_STRUT_PARTIAL" : "_NET_WM_STRUT");
                fflush(stdout);
                workarea_recollect(&wm);
            }
            break;
        }
        case XCB_BUTTON_PRESS: {
            /* DE-MING-2650 P0：按下 = raise + 聚焦 + （标题栏）开始拖动。
             *
             * 两个来源都要处理：
             *   ① bp->event == cl->frame：标题栏（frame 自己的 BUTTON_PRESS）。
             *   ② bp->event == cl->win：**客户区**。客户区事件能到我们手里，靠的是
             *      decorate_and_map 里对客户端窗口装的**被动 grab**
             *      （xcb_grab_button，见那里的说明）—— 不是掩码：客户端自己
             *      select 了 ButtonPress，掩码这条路轮不到 WM。
             *
             * 客户区必须 xcb_allow_events(XCB_ALLOW_REPLAY_POINTER)：被动 grab
             * 期间指针事件被冻结在服务器，REPLAY_POINTER 让 grab 结束后把这次
             * 按下**重放**给客户端，否则应用表现为"点一下没反应"（我们白吃了
             * 用户每一次点击）。标题栏的按下不重放（那是我们自己的交互）。
             *
             * 两种来源都必须 raise + 聚焦：这是"点哪都能把窗口提到前面"，
             * 也是"点击切换焦点"的全部实现。 */
            xcb_button_press_event_t *bp = (xcb_button_press_event_t *)ev;
            ming_client_t *cl = find_client(&wm, bp->event);
            if (bp->response_type & 0x80u) { break; }
            wm.press_client = XCB_WINDOW_NONE;
            wm.click_time = bp->time;
            if (cl != NULL && bp->event == cl->frame && bp->detail == 1) {
                (void)handle_pointer_press(&wm, cl, false, bp->event_x, bp->event_y,
                                           bp->root_x, bp->root_y);
            } else if (cl != NULL && bp->event == cl->win) {
                bool forward = handle_pointer_press(&wm, cl, true, bp->event_x, bp->event_y,
                                                    bp->root_x, bp->root_y);
                if (forward && !cl->frame && bp->detail == 1 && client_visible_here(&wm, cl)) {
                    wm.press_client = cl->win;
                    wm.press_x = bp->root_x;
                    wm.press_y = bp->root_y;
                }
                xcb_allow_events(wm.c, XCB_ALLOW_REPLAY_POINTER, bp->time);
            } else {
                /* 不属于任何客户端的按下（root / 桌面 / OR 窗口）：被动 grab 已经
                 * 冻结了指针，这里必须放行，否则整块桌面会"点不动"（连桌面菜单
                 * 都打不开）。没有这一条，grab 就是全局的指针黑洞。 */
                xcb_allow_events(wm.c, XCB_ALLOW_REPLAY_POINTER, bp->time);
            }
            wm.click_time = XCB_CURRENT_TIME;
            break;
        }
        case XCB_BUTTON_RELEASE: {
            /* 拖动结束的唯一出口。没有这条分支，cl->dragging 永远为真 ——
             * 之后任何一次指针移动都会继续搬窗口（"窗口粘在鼠标上"）。
             * 这里不校验 detail：拖动是左键开始的，但用户可能在按住左键时
             * 同时按右键再松开；任何松开都应当结束拖动（宁可早停，不可粘住）。 */
            xcb_button_release_event_t *br = (xcb_button_release_event_t *)ev;
            if (br->response_type & 0x80u) { break; }
            ming_client_t *cl = find_client(&wm, br->event);
            if (cl && br->detail == 1 && br->event == cl->frame && cl->pressed != JADE_NONE) {
                jade_button start = cl->pressed;
                jade_button end = titlebar_at(cl, br->event_x, br->event_y);
                titlebar_pointer(&wm, cl, end, JADE_NONE);
                if (start == end && client_visible_here(&wm, cl)) {
                    if (end == JADE_CLOSE) { (void)send_wm_delete(&wm, cl, br->time); }
                    else if (end == JADE_MIN) { minimize_client(&wm, cl); }
                    else { wmkey_dispatch(&wm, cl, MING_WMKEY_MAXIMIZE); }
                }
                break;
            }
            if (cl != NULL && cl->dragging) {
                if (br->detail == 1) { drag_motion(&wm, cl, br->root_x, br->root_y); }
                cl->dragging = false;
                /* 与 drag_begin 的 grab_pointer 成对：不 ungrab 会把整个桌面的
                 * 指针永久锁在这个 frame 上（连点别的窗口都没反应）。
                 * 无论这次 release 是哪个键，都无条件释放（宁可早放，不可锁死）。 */
                xcb_ungrab_pointer(wm.c, XCB_CURRENT_TIME);
                if (!cl->drag_moved || cl->drag_direction != MING_POINTER_MOVE) { break; }
                printf("[ming-wm] drag end 0x%08x -> %dx%d+%d+%d (pointer %d,%d)\n",
                       cl->win, cl->client_geom.w, cl->client_geom.h,
                       cl->client_geom.x, cl->client_geom.y,
                       br->root_x, br->root_y);
                fflush(stdout);
                /* 松手后看指针落点是否在 workarea 的边缘带内 → 吸附。
                 *
                 * 为什么判定放在**松手**而不是拖动过程中：拖动中每帧都吸附会让
                 * 窗口在边缘来回跳（用户只是把窗口拖到边上想放那儿，并不想半屏）；
                 * 松手才表达"我把它放在这儿"。这也是所有现代桌面的做法。
                 *
                 * 用 br->root_x/root_y（松开时的指针根坐标）而不是窗口位置 ——
                 * 窗口可能被 ming_drag_target 钳在屏内，指针已经跑到屏外了。 */
                {
                    ming_rect_t screen;
                    ming_rect_t area;
                    const ming_rect_t *mon = client_monitor(&wm, cl);
                    ming_snap_zone_t zone;

                    wm_screen_rect(&wm, &screen);
                    area = ming_strut_workarea(&wm.struts, &screen, mon);
                    if (!wm.snap_windows) {
                        printf("[ming-wm] snap disabled by desktop.snap_windows=false\n");
                        fflush(stdout);
                    } else {
                        zone = ming_snap_zone_at(br->root_x, br->root_y, area,
                                                 (int32_t)wm.snap_threshold);
                        printf("[ming-wm] snap probe: pointer %d,%d workarea "
                               "%dx%d+%d+%d edge=%u -> zone=%d\n",
                               br->root_x, br->root_y, area.w, area.h,
                               area.x, area.y, wm.snap_threshold, (int)zone);
                        fflush(stdout);
                        if (zone == MING_SNAP_BOTTOM) {
                            apply_snap(&wm, cl, MING_SNAP_NONE);
                        } else if (zone != MING_SNAP_NONE) {
                            apply_snap(&wm, cl, zone);
                        }
                    }
                    /* A free drag ends the transaction. A later keyboard
                     * snap must save the new position, not the old one. */
                    if (cl->snap_zone == MING_SNAP_NONE) { cl->snap_saved_valid = false; }
                }
            }
            break;
        }
        case XCB_MOTION_NOTIFY: {
            /* 只在拖动状态里搬窗口。用 bp->root_x/root_y（指针**绝对**位置）
             * 减固定偏移求新位置，不做增量累加 —— X 会合并 MotionNotify，
             * 累加会把丢掉的位移永久丢失（见 interact.c 的说明）。 */
            xcb_motion_notify_event_t *mo = (xcb_motion_notify_event_t *)ev;
            if (mo->response_type & 0x80u) { break; }
            ming_client_t *cl = find_client(&wm, mo->event);
            if (cl != NULL && cl->dragging) {
                drag_motion(&wm, cl, mo->root_x, mo->root_y);
            } else if (cl && mo->event == cl->frame) {
                titlebar_pointer(&wm, cl, titlebar_at(cl, mo->event_x, mo->event_y), cl->pressed);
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
                titlebar_pointer(&wm, cl, titlebar_at(cl, en->event_x, en->event_y), cl->pressed);
            }
            break;
        }
        case XCB_LEAVE_NOTIFY: {
            xcb_leave_notify_event_t *lv = (xcb_leave_notify_event_t *)ev;
            ming_client_t *cl = find_client(&wm, lv->event);
            if (cl && lv->event == cl->frame) {
                titlebar_pointer(&wm, cl, JADE_NONE, cl->pressed);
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
                composite_note_popup_change(dw);
                /* DE-MING-2650 P0：root 子窗口没了 → 可能少了一条 strut
                 * （dock 退出）。注意 managed 客户端的窗口此刻在 frame 里，
                 * 它们的销毁走下面的 unmanage 分支（那里也会重算）。 */
                if (!wm.minimal) {
                    workarea_recollect(&wm);
                }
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
                composite_note_popup_change(un->window);
                /* DE-MING-2650 P0：契约 §2.8/T-SUP-27 —— dock 自动隐藏
                 * （unmap）后 workarea 必须回到整屏。struts_recollect 只认
                 * mapped 的窗口，所以重扫一次就能正确地把这条 strut 去掉。 */
                if (!wm.minimal) {
                    workarea_recollect(&wm);
                }
            }
            {
                ming_client_t *cl = find_client(&wm, un->window);
                if (cl != NULL && un->window == cl->win) {
                    /* P2-5：用**每客户端**标志判断这条 unmap 是不是我们 reparent
                     * 造成的。是 → 消费标志、不计数；不是 → 客户端自己的 unmap，
                     * 这才是抖动信号。全局 g_ignore_unmap 会被无关窗口吃掉，不能用。 */
                    bool self_inflicted = cl->ignore_unmap_self;
                    cl->ignore_unmap_self = false;
                    /* The close request can be refused (e.g. unsaved work).
                     * Only the real withdrawal may start the visual tail. */
                    if (!self_inflicted && cl->mapped && !(un->response_type & 0x80u)) {
                        present_motion(&wm, cl, MING_MOTION_CLOSE);
                    }
                    finish_client_input(&wm, cl);
                    cl->mapped = false;
                    /* 合成器：unmap 的窗口释放离屏捕获（不占内存）。 */
                    composite_update_window(wm.c, cl->frame != XCB_WINDOW_NONE ? cl->frame : cl->win,
                                            &cl->client_geom, false, cl->fullscreen);
                    if (wm.active == cl->win && !self_inflicted) {
                        focus_fallback(&wm);
                    }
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
                composite_note_popup_change(mn->window);
                /* DE-MING-2650 P0：OR 窗口 map 是它"开始占位"的时刻 ——
                 * dock/顶栏**不会**触发 MapRequest（override-redirect），
                 * 所以这里是没有 MapRequest 的那条路径上唯一的触发点。 */
                if (!wm.minimal) {
                    workarea_recollect(&wm);
                }
            }
            /* P2-5：客户端自己重新 map（抖动周期的后半程）→ 恢复可见性状态，
             * 否则 unmap 计数后合成器会一直认为它不可见。
             * 计数只在 unmap 一侧做：我们自己的 map 也会产生 MapNotify，
             * 在这里计数会让每个 SSD 窗口刚加框就白拿 1 分（误判 CSD）。 */
            {
                ming_client_t *cl = find_client(&wm, mn->window);
                if (cl != NULL && mn->window == cl->win && !cl->mapped && !cl->hidden
                    && ming_workspace_should_show(cl->desktop, wm.current_desktop, cl->sticky)) {
                    cl->mapped = true;
                    composite_update_window(wm.c,
                                            cl->frame != XCB_WINDOW_NONE ? cl->frame : cl->win,
                                            &cl->client_geom, true, cl->fullscreen);
                }
                if (cl && cl->win == mn->window && !(mn->response_type & 0x80u) &&
                    mn->event == (cl->frame ? cl->frame : wm.root)) {
                    agent_mapped(&wm, cl);
                }
            }
            break;
        }
        case XCB_CONFIGURE_NOTIFY: {
            xcb_configure_notify_event_t *cn = (xcb_configure_notify_event_t *)ev;
            if (cn->event == wm.root) {
                /* GTK client-decorated windows have no frame. XComposite
                 * replaces the backing pixmap on every resize. Refresh from
                 * the actual ConfigureNotify geometry, including fullscreen. */
                ming_client_t *client = find_client(&wm, cn->window);
                if (client && !client->frame && client->win == cn->window && client->mapped) {
                    ming_rect_t actual = {cn->x, cn->y, cn->width, cn->height};
                    placement_trace(&wm, client->win, "actual", actual, client->fullscreen);
                    composite_update_window(wm.c, client->win, &actual, true, client->fullscreen);
                }
                composite_note_configure(cn->window, cn->above_sibling,
                                         cn->border_width || (cn->response_type & 0x80u));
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
    /* 必须在 composite_shutdown() 之前捕获：那个函数会把 active 置 false。 */
    const bool composite_was_active = composite_is_active();
    composite_shutdown();       /* 连接断开：释放离屏 pixmap/picture/damage */
    ming_text_shutdown(g_title_text);   /* 标题栏 glyphset / 字体 / 纯色源 */
    g_title_text = NULL;
    /* ICCCM 2.8：退出时释放 WM_S0 选择所有权，让下一个 --replace 能
     * 走"探测到无 owner → 直接 acquire"的快路径，而不必等 MANAGER 握手。
     * minimal 模式同样要放（它也可能被 --replace 顶替）。 */
    xcb_set_selection_owner(c, XCB_WINDOW_NONE, wm.atoms.v[MING_ATOM_WM_S0],
                            XCB_CURRENT_TIME);
    /* 同时释放 _NET_WM_CM_S0。
     *
     * 现在 owner 是 `wm.cm_owner`（我们自己建的窗口）而不是 root：
     *   · 正常退出 → cm_selection_release() 主动放掉并销毁窗口；
     *   · **崩溃**（SIGSEGV / SIGKILL / X 错误）→ 进程死了 X 自动销毁这个
     *     窗口 → 所有权随之自动释放。这条是旧实现（owner=root，永不销毁）
     *     做不到的 —— 那时一次崩溃就会让选择区**永久卡死**。
     *
     * `composite_was_active` 仍然保留：合成器没起来时我们根本没申请过，
     * 什么都不用放。 */
    if (composite_was_active || wm.cm_owner != XCB_WINDOW_NONE) {
        cm_selection_release(&wm);
    }
    wm_settings_save_last_active(&wm);
    xcb_flush(c);
    return MING_WM_EXIT_OK;
}
