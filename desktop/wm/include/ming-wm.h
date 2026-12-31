/* 职责：ming-wm 的公共类型、常量与对外声明。
 * 契约：docs/design/ming-desktop-ewmh-matrix.md（§0 通用规则、§1 所有权、§2 根属性、
 *       §3 窗口状态、§4 窗口类型、§5 几何、§6 ICCCM、§7 PING、§8 全屏、§9 显示器）
 * 状态：M1 垂直切片实现中
 * 负责人：ming-wm（窗口管理 + 合成，C11 + xcb，单进程）
 */
#ifndef MING_WM_H
#define MING_WM_H

/* 契约 §7.4 要求 CLOCK_MONOTONIC；-Wpedantic + c11 下需显式开启 POSIX 特性。
 * 放在所有 #include 之前，供全部 .c 共用。 */
#ifndef _POSIX_C_SOURCE
#define _POSIX_C_SOURCE 200809L
#endif

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#include <xcb/xcb.h>
#include "window-motion.h"

#ifdef __cplusplus
extern "C" {
#endif

#define MING_WM_NAME    "ming-wm"
#define MING_WM_VERSION "26.5.0-m1"

/* 契约 §7.4 冻结的计时参数（毫秒）。禁止在此之外硬编码这些数字。 */
#define MING_PING_INTERVAL_MS        5000
#define MING_PING_TIMEOUT_MS        12000
#define MING_MAP_GRACE_MS           15000
#define MING_RESUME_GRACE_MS         8000
#define MING_RESIZE_GRACE_MS         1000
#define MING_HUNG_DIALOG_DELAY_MS    3000
#define MING_MAX_CONCURRENT_PINGS       8
#define MING_FULLSCREEN_GRACE_MS    10000
#define MING_PING_UNSUPPORTED_CYCLES    3

/* 契约 §5.3：SSD 窗口的默认边框厚度（left, right, top, bottom）。 */
#define MING_FRAME_LEFT     1
#define MING_FRAME_RIGHT    1
#define MING_FRAME_TOP     28
extern int ming_frame_height; /* Fixed per session before the first window. */
#define MING_FRAME_BOTTOM   1

/* DE-MING-2650 P2-5：自适应 CSD 判定的抖动观察窗口与阈值。
 * 加框后 FLICKER_WINDOW_MS 内累计 FLICKER_THRESHOLD 次 unmap/remap →
 * 认定客户端其实自绘装饰，撤框改 CSD。白名单只是快速路径，此路径是兜底。 */
#define MING_CSD_FLICKER_WINDOW_MS  500
#define MING_CSD_FLICKER_THRESHOLD    2

/* 标题栏文字（DE-MING-2650 P1-4）。字号与内边距都是像素。
 * 28px 标题栏 + 13px 字号 = 上下各留 ~6px 呼吸空间，13px 中文在 2GB 地板机
 * 的 1280×800 上仍清晰可辨（更小就糊，更大标题栏放不下）。 */
#define MING_TB_FONT_PX     13
#define MING_TB_TEXT_PAD    8   /* 文字距标题栏左边缘 */
#define MING_TB_TEXT_GAP    6   /* 文字距关闭按钮的左间隙 */
/* 标题缓冲上限：200 字符的长标题足够，超出由截断逻辑加省略号。 */
#define MING_TB_TITLE_MAX 512

/* 省略号 U+2026（超长标题截断时追加）。 */
#define MING_TEXT_ELLIPSIS  0x2026u



/* 契约 §2.5/§2.6：工作区默认数量。 */
#define MING_DEFAULT_DESKTOPS 4

/* 契约 §2.2/§2.3：_NET_CLIENT_LIST(_STACKING) 的静态缓冲上限。
 * 与 publish_client_list 的栈上数组同源 —— 两个属性必须用同一个上限，
 * 否则 STACKING 会被静默截断成 CLIENT_LIST 的前缀（层级错乱）。 */
#define MING_WM_MAX_CLIENTS 256

/* 退出码，供构建机 smoke test 断言（见 docs/build/desktop-build.md）。 */
enum ming_wm_exit_code {
    MING_WM_EXIT_OK           = 0,
    MING_WM_EXIT_USAGE        = 1,
    MING_WM_EXIT_NO_DISPLAY   = 2,
    MING_WM_EXIT_X_ERROR      = 3,
    MING_WM_EXIT_NO_PROPERTY  = 4,
    MING_WM_EXIT_ALREADY_WM   = 5
};

/* ---------------------------------------------------------------------------
 * 集中式原子表（契约 §0.2 规则：禁止散落硬编码原子名）
 *
 * 顺序即 MING_WM_ATOMS(X) 宏的展开顺序；ewmh.c 负责一次性 intern 全部原子。
 * _NET_SUPPORTED 的内容由 ewmh_supported_atoms() 按契约 §2.1 生成，
 * 只包含**真正实现**的原子（契约要求"完整且诚实"）。
 * ------------------------------------------------------------------------- */
#define MING_WM_ATOM_LIST(XN, XRAW)                                    \
    /* --- 根属性（§2）--- */                                    \
    XN(NET_SUPPORTED)                                            \
    XN(NET_CLIENT_LIST)                                          \
    XN(NET_CLIENT_LIST_STACKING)                                 \
    XN(NET_ACTIVE_WINDOW)                                        \
    XN(NET_NUMBER_OF_DESKTOPS)                                   \
    XN(NET_CURRENT_DESKTOP)                                      \
    XN(NET_DESKTOP_NAMES)                                        \
    XN(NET_WORKAREA)                                             \
    XN(NET_SHOWING_DESKTOP)                                      \
    XN(NET_SUPPORTING_WM_CHECK)                                  \
    XN(NET_DESKTOP_GEOMETRY)                                     \
    XN(NET_DESKTOP_VIEWPORT)                                     \
    XN(NET_CLOSE_WINDOW)                                         \
    XN(NET_WM_MOVERESIZE)                                       \
    XN(NET_MOVERESIZE_WINDOW)                                    \
    XN(NET_RESTACK_WINDOW)                                       \
    XN(NET_REQUEST_FRAME_EXTENTS)                                \
    XN(NET_WM_NAME)                                              \
    /* --- 窗口状态（§3）--- */                                  \
    XN(NET_WM_STATE)                                             \
    XN(NET_WM_STATE_MODAL)                                       \
    XN(NET_WM_STATE_STICKY)                                      \
    XN(NET_WM_STATE_MAXIMIZED_VERT)                              \
    XN(NET_WM_STATE_MAXIMIZED_HORZ)                              \
    XN(NET_WM_STATE_SHADED)                                      \
    XN(NET_WM_STATE_SKIP_TASKBAR)                                \
    XN(NET_WM_STATE_SKIP_PAGER)                                  \
    XN(NET_WM_STATE_HIDDEN)                                      \
    XN(NET_WM_STATE_FULLSCREEN)                                  \
    XN(NET_WM_STATE_ABOVE)                                       \
    XN(NET_WM_STATE_BELOW)                                       \
    XN(NET_WM_STATE_DEMANDS_ATTENTION)                           \
    XN(NET_WM_STATE_FOCUSED)                                     \
    XN(NET_WM_ALLOWED_ACTIONS)                                   \
    XN(NET_WM_ACTION_MOVE)                                       \
    XN(NET_WM_ACTION_RESIZE)                                     \
    XN(NET_WM_ACTION_MINIMIZE)                                   \
    XN(NET_WM_ACTION_SHADE)                                      \
    XN(NET_WM_ACTION_MAXIMIZE_HORZ)                              \
    XN(NET_WM_ACTION_MAXIMIZE_VERT)                              \
    XN(NET_WM_ACTION_FULLSCREEN)                                 \
    XN(NET_WM_ACTION_CHANGE_DESKTOP)                             \
    XN(NET_WM_ACTION_CLOSE)                                      \
    /* --- 窗口类型（§4）--- */                                  \
    XN(NET_WM_WINDOW_TYPE)                                       \
    XN(NET_WM_WINDOW_TYPE_DESKTOP)                               \
    XN(NET_WM_WINDOW_TYPE_DOCK)                                  \
    XN(NET_WM_WINDOW_TYPE_TOOLBAR)                               \
    XN(NET_WM_WINDOW_TYPE_MENU)                                  \
    XN(NET_WM_WINDOW_TYPE_UTILITY)                               \
    XN(NET_WM_WINDOW_TYPE_SPLASH)                                \
    XN(NET_WM_WINDOW_TYPE_DIALOG)                                \
    XN(NET_WM_WINDOW_TYPE_DROPDOWN_MENU)                         \
    XN(NET_WM_WINDOW_TYPE_POPUP_MENU)                            \
    XN(NET_WM_WINDOW_TYPE_TOOLTIP)                               \
    XN(NET_WM_WINDOW_TYPE_NOTIFICATION)                          \
    XN(NET_WM_WINDOW_TYPE_COMBO)                                 \
    XN(NET_WM_WINDOW_TYPE_DND)                                   \
    XN(NET_WM_WINDOW_TYPE_NORMAL)                                \
    /* --- 几何与状态细节（§5）--- */                            \
    XN(NET_FRAME_EXTENTS)                                        \
    XN(NET_WM_DESKTOP)                                           \
    XN(NET_WM_STRUT)                                             \
    XN(NET_WM_STRUT_PARTIAL)                                     \
    XN(NET_WM_PID)                                               \
    XN(NET_WM_ICON)                                              \
    XN(NET_WM_ICON_GEOMETRY)                                     \
    XN(NET_WM_USER_TIME)                                         \
    XN(NET_WM_USER_TIME_WINDOW)                                  \
    XN(NET_WM_OPAQUE_REGION)                                     \
    /* --- ICCCM / 协议（§6）--- 这些是 X 标准原子，名字【无下划线前缀】 */ \
    XRAW(WM_PROTOCOLS)                                            \
    XRAW(WM_DELETE_WINDOW)                                        \
    XRAW(WM_TAKE_FOCUS)                                           \
    XRAW(WM_STATE)                                                \
    XRAW(WM_NORMAL_HINTS)                                         \
    XRAW(WM_HINTS)                                                \
    XRAW(WM_TRANSIENT_FOR)                                        \
    /* 这两个**带**下划线（"_MOTIF_WM_HINTS"/"_GTK_FRAME_EXTENTS"），必须用 XN。
     * 早先误用 XRAW → intern 成不带下划线的名字 → 属性永远读不到 →
     * wm.c 的 client_is_csd() 两个判定恒为 false，所有 CSD 应用被多套 28px 外框。 */ \
    XN(MOTIF_WM_HINTS)                                            \
    XN(GTK_FRAME_EXTENTS)                                         \
    XN(GTK_APPLICATION_ID)                                        \
    XRAW(UTF8_STRING)                                             \
    /* --- EWMH（带 _NET_ 前缀）--- */ \
    XN(NET_WM_PING)                                              \
    XN(MING_WM_HUNG)                                              \
    XN(NET_WM_CM_S0)                                             \
    XN(NET_WM_BYPASS_COMPOSITOR)                                 \
    /* --- WM 选择所有者（契约 §4.1 D2：--replace 的接管握手）---
     * 标准 ICCCM 2.8 的做法：新 WM 先看 WM_S0 是否已有 owner，有则给它发
     * MANAGER ClientMessage 请它退出，等它释放后再 acquire。**不能**只靠
     * "再设一次 SubstructureRedirect" —— 已接管时那会直接 BadAccess，
     * 而契约要求 --replace **接管**而不是失败退出（见 wm.c:takeover_redirect）。 */ \
    XRAW(WM_S0)                                                  \
    XRAW(MANAGER)                                                \
    /* --- M7：window.minimize 需要 ICCCM 4.1.4 的 WM_CHANGE_STATE ---
     * 最小化必须让**客户端知道**（它要保存"曾被最小化"的状态，有些程序
     * 把它当暂停信号）。直接 unmap 客户端会以为是被切走，恢复时行为不同。 */ \
    XRAW(WM_CHANGE_STATE)

/* 原子索引枚举，名字与上表一一对应。 */
enum ming_wm_atom {
#define MING_WM_ATOM_ENUM(name) MING_ATOM_##name,
#define MING_WM_ATOM_ENUM0(name) MING_ATOM_##name,
    MING_WM_ATOM_LIST(MING_WM_ATOM_ENUM, MING_WM_ATOM_ENUM0)
#undef MING_WM_ATOM_ENUM
#undef MING_WM_ATOM_ENUM0
    MING_ATOM_COUNT
};

/* intern 后的原子句柄表。下标即 enum ming_wm_atom。 */
typedef struct {
    xcb_atom_t v[MING_ATOM_COUNT];
} ming_atoms_t;

/* 契约 §4.0 的层级表：由同一张内部表派生层级/装饰/焦点/任务栏四列。 */
enum ming_layer {
    MING_LAYER_DESKTOP = 0,
    MING_LAYER_BELOW,
    MING_LAYER_NORMAL,
    MING_LAYER_ABOVE,
    MING_LAYER_DOCK,
    MING_LAYER_FULLSCREEN,
    MING_LAYER_TOP
};

/* 契约 §4.0 单张表的一行。 */
typedef struct {
    const char *atom_name;   /* 例如 "_NET_WM_WINDOW_TYPE_DIALOG" */
    enum ming_layer layer;
    bool decorated;
    bool focusable;
    bool in_taskbar;
    bool override_redirect;
} ming_wintype_row_t;

/* 矩形（屏幕绝对坐标，契约 §9.3）。 */
typedef struct {
    int32_t x, y;
    int32_t w, h;
} ming_rect_t;

/* 契约 §9：WM 跟踪的显示器数量上限（静态数组，避免热插拔时的堆所有权问题）。
 * 8 屏工作站是现实上限，16 留一倍余量。 */
#define MING_MAX_MONITORS 16

/* 契约 §9 热插拔兜底轮询周期（毫秒）。
 *
 * 为什么需要兜底：RandR 的 ScreenChangeNotify 由 CRTC/output 变化触发，但
 * **RRSetMonitor（--setmonitor）本身不保证发事件** —— 实测 Xvfb 上完全不发
 * （xrandr --delmonitor/--setmonitor 静默，只有 --output 改动才发）。
 * 只靠事件会让"手工改显示器布局"这条路径永远不生效。
 * 500ms 一次 get_monitors 的代价可以忽略（一次 round-trip，比 20ms 的主循环
 * 空转便宜得多），且只在布局真变了时才做几何重算。 */
#define MING_MONITOR_POLL_MS 500

/* 契约 §5.1/§5.2 的 strut（已归一化到屏幕坐标，恒 >= 0）。 */
typedef struct {
    uint32_t left, right, top, bottom;
    uint32_t left_start_y, left_end_y;
    uint32_t right_start_y, right_end_y;
    uint32_t top_start_x, top_end_x;
    uint32_t bottom_start_x, bottom_end_x;
} ming_strut_t;

/* ---------------------------------------------------------------------------
 * ewmh.c —— 纯逻辑 + 属性写入
 * ------------------------------------------------------------------------- */
/* 一次性 intern 全部原子；返回 false 表示连接已断。 */
bool ewmh_intern_atoms(xcb_connection_t *c, ming_atoms_t *out);

/* 契约 §0.2：按 enum ming_wm_atom 下标回读"将要 intern 的字符串"（只读）。
 * 供单测在**无 X server** 时断言原子名表的前缀正确性（"_NET_"/"_MOTIF_"
 * 带下划线，"WM_" 系与 UTF8_STRING 不带）。i 越界返回 NULL。 */
const char *ewmh_atom_name(size_t i);

/* 契约 §2.1：_NET_SUPPORTED 的原子集合（只含已实现项，诚实声明）。
 * 返回写入 out 的原子个数；out 容量不足时返回需要的总数且不写。 */
size_t ewmh_supported_atoms(const ming_atoms_t *atoms, xcb_atom_t *out, size_t cap);

/* 契约 §0.2 规则 2：format=32 的属性必须显式截断到 32 位后单次 Replace 写入。 */
void ewmh_set_cardinal(xcb_connection_t *c, xcb_window_t win, xcb_atom_t prop,
                       uint32_t value);
void ewmh_set_cardinal_list(xcb_connection_t *c, xcb_window_t win, xcb_atom_t prop,
                            const uint32_t *values, size_t count);
void ewmh_set_atom_list(xcb_connection_t *c, xcb_window_t win, xcb_atom_t prop,
                        const xcb_atom_t *values, size_t count);
void ewmh_set_window_list(xcb_connection_t *c, xcb_window_t win, xcb_atom_t prop,
                          const xcb_window_t *values, size_t count);
/* _NET_DESKTOP_NAMES：UTF8_STRING[]，以 \0 分隔（契约 §2.7）。
 * type 由调用方传入 intern 后的 UTF8_STRING 原子（atoms.v[MING_ATOM_UTF8_STRING]）；
 * 传 XCB_ATOM_NONE 时不写属性（绝不退回 STRING —— 那会让中文名乱码，P2-3）。 */
void ewmh_set_utf8_list(xcb_connection_t *c, xcb_window_t win, xcb_atom_t prop,
                        xcb_atom_t type, const char *const *names, size_t count);

/* 契约 §4.0：按窗口类型原子名查表；未知类型回退 NORMAL。 */
const ming_wintype_row_t *ewmh_wintype_lookup(const char *atom_name);

/* 契约 §3.0：把状态原子集合按原子名排序输出（稳定顺序，便于测试比对）。
 * in/out 可为同一数组。返回排序后元素个数。 */
size_t ewmh_sort_state_atoms(const char *const *names, const char **out, size_t count);

/* ---------------------------------------------------------------------------
 * geometry.c —— 纯逻辑，无 X 依赖（可 cmocka 单测）
 * ------------------------------------------------------------------------- */
/* 契约 §5.1：把任意 strut 值裁剪到屏幕尺寸内（防止 workarea 被打成 0）。 */
uint32_t geometry_clamp_strut(uint32_t value, uint32_t screen_extent);

/* 契约 §5.2：同一屏同一侧多个 strut 取 max（不是求和）。 */
uint32_t geometry_merge_side_max(const uint32_t *values, size_t count);

/* 契约 §5.1/§2.8：由 strut 集合计算 workarea（扣 left/right/top/bottom）。
 * screen 为显示器矩形；结果保证 w/h >= 1（契约 §5.1 T-GEO-02）。 */
ming_rect_t geometry_workarea(const ming_rect_t *screen, const ming_strut_t *struts,
                              size_t count);

/* 契约 §5.2：把 _NET_WM_STRUT_PARTIAL 的 12 个 CARDINAL 解析为 ming_strut_t。
 * 长度不足 12 时按契约 §0.2 规则 5 回退（返回 false，调用方用默认值）。 */
bool geometry_parse_strut_partial(const uint32_t *values, size_t count,
                                  ming_strut_t *out);
/* 旧式 _NET_WM_STRUT（4 个 CARDINAL）；partial 缺失时的退化路径。 */
bool geometry_parse_strut(const uint32_t *values, size_t count, ming_strut_t *out);

/* 契约 §8.2 步骤 2：全屏目标矩形 = 窗口所在显示器的完整矩形（不扣 strut）。 */
ming_rect_t geometry_fullscreen_rect(const ming_rect_t *monitor);

/* 契约 §5.3：frame extents 的应用——客户端内容矩形 → 外框矩形。 */
ming_rect_t geometry_frame_rect(const ming_rect_t *client,
                                uint32_t left, uint32_t right,
                                uint32_t top, uint32_t bottom);

/* 契约 §6.2：WM_NORMAL_HINTS 约束应用顺序 min/max → base → resize_inc → aspect。
 * 返回满足全部约束的宽度/高度（整数运算，无浮点漂移）。 */
void geometry_apply_size_hints(int32_t *w, int32_t *h,
                               int32_t min_w, int32_t min_h,
                               int32_t max_w, int32_t max_h,
                               int32_t base_w, int32_t base_h,
                               int32_t inc_w, int32_t inc_h,
                               int32_t aspect_min_num, int32_t aspect_min_den,
                               int32_t aspect_max_num, int32_t max_den_placeholder);

/* 契约 §6.2：把矩形约束在给定屏幕内（窗口不越界，T-MON-04/06）。 */
ming_rect_t geometry_clamp_to_screen(const ming_rect_t *rect, const ming_rect_t *screen);
bool geometry_center_initial(ming_rect_t *client, const ming_rect_t *area);

/* ---------------------------------------------------------------------------
 * strut.c —— _NET_WM_STRUT(_PARTIAL) 的收集与汇总（纯逻辑，无 X 依赖）
 *
 * 背景（DE-MING-2650 缺陷）：wm.c 以前用 `geometry_workarea(&monitor, NULL, 0)`
 * 算 workarea —— struts 恒为 NULL，于是 dock 与顶栏设的 strut **全部被忽略**，
 * 最大化窗口必然盖住它们。解析函数（geometry_parse_strut*）早就存在，缺的是
 * "把 root 子树的 strut 收上来汇总"这一层。
 *
 * 本模块只做纯计算：把「每个候选窗口的属性值」变成「某显示器要扣多少」。
 * 读属性（get_property / query_tree）在 wm.c，因为它需要 X 连接。
 * ------------------------------------------------------------------------- */
/* 一次最多跟踪多少个设了 strut 的窗口。桌面真实场景是个位数（dock、顶栏、
 * 也许一两个面板）；64 已经远大于任何合理布局，超出按"先到先得"截断。 */
#define MING_MAX_STRUTS 64

/* 边的编号（与 ming_strut_side_applies 的 side 参数对应）。 */
#define MING_STRUT_SIDE_LEFT    0
#define MING_STRUT_SIDE_RIGHT   1
#define MING_STRUT_SIDE_TOP     2
#define MING_STRUT_SIDE_BOTTOM  3

typedef struct {
    xcb_window_t win;    /* 设 strut 的窗口；**可以**是 override-redirect（dock/顶栏） */
    ming_strut_t strut;
    /* true = 值来自 _NET_WM_STRUT_PARTIAL（带"边跨度"），false = 旧式
     * _NET_WM_STRUT（无跨度信息，按整条屏边处理）。两者在多屏下的语义不同，
     * 见 ming_strut_side_applies()。 */
    bool partial;
} ming_strut_entry_t;

typedef struct {
    ming_strut_entry_t items[MING_MAX_STRUTS];
    size_t count;
} ming_strut_set_t;

/* 清空集合（每次重扫前调用）。 */
void ming_strut_set_reset(ming_strut_set_t *set);

/* 用某窗口**当前**的属性值更新/新增/移除集合项。
 *   partial/partial_count：_NET_WM_STRUT_PARTIAL 的原始 32 位值（可为 NULL）
 *   basic/basic_count    ：_NET_WM_STRUT 的原始 32 位值（可为 NULL）
 * 规则（契约 §5.2 + §0.2 规则 5）：
 *   1) partial 完整（>=12 且跨度自洽）→ 用它，partial = true；
 *   2) partial 缺失/长度不足 → 退回 basic（>=4）；两者都无效 → 移除该项；
 *   3) 四条边全为 0 → 视为"没有 strut"，移除该项（不是"扣 0"）；
 *   4) 跨度倒挂（start > end 且该边 > 0）→ 整项视为畸形，忽略（不部分采用）。
 * 返回 true 表示集合里现在存在该窗口的有效 strut。 */
bool ming_strut_set_update(ming_strut_set_t *set, xcb_window_t win,
                           const uint32_t *partial, size_t partial_count,
                           const uint32_t *basic, size_t basic_count);

/* 移除某窗口的项（窗口销毁 / unmap 时）。返回是否真的移除了。 */
bool ming_strut_set_remove(ming_strut_set_t *set, xcb_window_t win);

/* 候选窗口清单 = root 直接子窗口 ∪ 已 manage 的客户端窗口（保序、不重复）。
 *
 * 为什么必须是**并集**（本次修复最关键的一个判断，也是变异测试的靶点）：
 *   · 只扫 root 子树 → 收不到**受管**的 dock。契约 ADR-01 要求 dock 是真实
 *     X11 窗口；ming-shell 的退化路径（没有 Xlib / 不是 X11 会话）正是
 *     "受管窗口 + set_decorated(False) + 自己写 _NET_WM_STRUT_PARTIAL"。
 *     受管窗口被 WM reparent 进 frame，**已经不是 root 的直接子窗口**。
 *   · 只扫 clients → 收不到 OR 的 dock/顶栏。它们 override-redirect，
 *     should_manage() 直接拒绝（契约 §3.12/§4.0），永远不在 clients 里。
 * 真实产品里两条路径都存在，所以两个来源都要扫。
 *
 * root_children 按 query_tree 的顺序（底→顶）；client_wins 按 manage 序。
 * 返回写入 out 的个数（<= cap）。入参为 NULL 时按空集处理。 */
size_t ming_strut_candidate_windows(const xcb_window_t *root_children, size_t n_root,
                                    const xcb_window_t *client_wins, size_t n_clients,
                                    xcb_window_t *out, size_t cap);

/* 集合里有效项的个数（给日志/单测用）。 */
size_t ming_strut_set_size(const ming_strut_set_t *set);

/* 某条边是否对这块显示器生效（多屏关键）：
 *   - partial：按跨度（top/bottom 看 start_x 与 end_x，left/right 看 start_y 与
 *     end_y，闭区间）与该显示器相交才生效；跨度为 0（客户端没填）时退化为
 *     整条边（兼容老客户端）。
 *   - 非 partial：无跨度信息 → 只有"贴着对应屏边"的显示器才算（否则主屏底部
 *     dock 的 64px 会去扣一块根本不挨着底边的副屏）。 */
bool ming_strut_side_applies(const ming_strut_entry_t *entry, int side,
                             const ming_rect_t *screen, const ming_rect_t *monitor);

/* 汇总"对这块显示器生效"的 strut 列表（每项只保留生效的边）。
 * screen 用于判定非 partial 项的屏边归属；monitor 是要算的目标显示器。
 * 返回写入 out 的项数（<= cap）。 */
size_t ming_strut_collect_for_monitor(const ming_strut_set_t *set,
                                      const ming_rect_t *screen,
                                      const ming_rect_t *monitor,
                                      ming_strut_t *out, size_t cap);

/* 某显示器扣除相交 strut 后的 workarea（= 最大化目标矩形）。
 * 契约 §2.8/ADR-04：_NET_WORKAREA 只发布**主显示器**的这一份；
 * 副屏的最大化用同一函数按副屏算，不写进 _NET_WORKAREA。 */
ming_rect_t ming_strut_workarea(const ming_strut_set_t *set,
                                const ming_rect_t *screen,
                                const ming_rect_t *monitor);

/* ---------------------------------------------------------------------------
 * showing-desktop.c —— _NET_SHOWING_DESKTOP 的状态机（纯逻辑，无 X 依赖）
 *
 * 背景（本次修复的缺陷）：wm.c 里 `bool showing_desktop;` 只在第 127 行声明、
 * 第 250 行被读出来写进 root 属性 —— **全仓没有一处写它**，也没有
 * `_NET_SHOWING_DESKTOP` 的 ClientMessage 分支。于是属性恒为 0，shell 侧的
 * `ShowDesktop()` 只能对用户报 `Unavailable`，按了没反应。
 *
 * ── 实现方式：契约指定的"合成器不绘制"，**不是** unmap ────────────────
 * 契约 docs/design/ming-desktop-ewmh-matrix.md §2.9（第 227-231 行）明文规定：
 *   "进入时**不销毁、不 unmap** 客户端窗口（避免应用感知到 `UnmapNotify` 后
 *    自行退出或暂停渲染）；正确做法是合成器层把窗口透明度降到 0 并停止绘制，
 *    同时保持输入区域为空。"
 * 配套断言：T-SUP-31（窗口仍 `IsViewable`）、T-STA-25（期间不含 HIDDEN）、
 * §3.8（`_NET_SHOWING_DESKTOP=1` 时**不**设 HIDDEN）。
 *
 * 所以"隐藏"在这里是**合成器层面的不绘制**：窗口保持 mapped/viewable，
 * 每客户端一个 marker 位（见 ming_client_t.showing_desktop_hidden）。好处是
 * 恢复不需要 unmap/map 一批窗口（2GB 机器上那会触发大量重绘与纹理重建），
 * 且天然幂等。
 *
 * 为什么不给离屏 picture 加 0 的 alpha：root 的 pictformat 是
 * query_root_pictformat() 按 screen->root_depth 选的第一种 DIRECT 格式，
 * 24 位屏上**没有 alpha 通道**；XRender 在无 alpha 的目标上会把源 alpha 当
 * 1.0 处理（PictOpOver 的约定），"alpha=0 即不可见"不成立。绘制循环里跳过
 * 才是确定的正确做法，也省掉一次全屏混合。
 * ------------------------------------------------------------------------- */

/* 客户端消息里 data.l[0] 的取值（EWMH：0/1，显式设置而非取反）。 */
#define MING_SHOWING_DESKTOP_OFF 0u
#define MING_SHOWING_DESKTOP_ON  1u

/* 一次最多跟踪多少个"进入显示桌面时被隐藏"的窗口（= 叠放序快照容量）。
 * 与 MING_WM_MAX_CLIENTS 一致，正常桌面远达不到。 */
#define MING_SHOWING_DESKTOP_MAX_HIDDEN 256

/* 解析 `_NET_SHOWING_DESKTOP` ClientMessage 的 data.l[0]。
 *
 * 契约 §2.9 要求"显式设置"：客户端发 0/1 指定目标状态，**不是**让 WM 取反。
 * 两者在"重复发同一个值"时行为不同 —— 取反会让两次 ShowDesktop 变成
 * 一次进一次出，而显式设置是幂等的（契约 §2.9"重复 ShowDesktop 不叠加状态"、
 * dbus-api §1.4 的 I-1）。
 *
 * 返回值：1 = 进入显示桌面；0 = 退出；-1 = **忽略**（其它值一律不动作，
 * 不做"非 0 即真"的宽松解释 —— 那会把 data.l[0]=2 这种畸形消息当成进入）。 */
int ming_showing_desktop_parse_request(uint32_t data_l0);

/* 该窗口类型是否**不受**"显示桌面"影响（即进入时**不**隐藏它）。
 *
 * 依据契约 §2.9 第 226 行"1 = 所有普通窗口被隐藏、只留桌面与 dock"：
 *   · DESKTOP —— 桌面窗口本身就是"桌面"，藏了就没有东西可显示；
 *   · DOCK    —— dock/顶栏是用户**唯一**的应用入口，藏了用户只能干瞪眼
 *                （这正是 D3 降级矩阵里的残留风险）；
 *   · 其它 OR 窗口（菜单/tooltip/通知/锁屏/IME 候选）—— 它们不进 manage
 *                流程，本来就不由本 marker 控制，返回 true 保持一致。
 * 入参是 `_NET_WM_WINDOW_TYPE` 的**首个** atom 对应的名字（与
 * wintype_is_unmanaged() 一样只看 list[0]）；NULL = 未设置 → 按 NORMAL 处理。 */
bool ming_showing_desktop_type_exempt(const char *wintype_atom_name);

/* 该客户端是否应当在"显示桌面"期间被隐藏（= 不绘制）。
 *   exempt      ：ming_showing_desktop_type_exempt() 的结果
 *   skip_taskbar：_NET_WM_STATE_SKIP_TASKBAR（面板自己/纯装饰窗口）
 *   is_fullscreen：全屏窗口 —— 契约 §2.9 第 234 行规定**存在全屏窗口时
 *                  ShowDesktop 直接拒绝（Busy）**，所以正常情况下走不到这里；
 *                  但"已经在显示桌面期间，某个窗口后来才变成全屏"是可能的，
 *                  此时按"不隐藏全屏窗口"处理更安全（用户正在看视频）。
 *   mapped      ：未 mapped 的窗口无需隐藏（它本来就不可见）。 */
bool ming_showing_desktop_should_hide(bool exempt, bool skip_taskbar,
                                      bool is_fullscreen, bool mapped);

/* 计算"进入显示桌面"时要隐藏的窗口集合。
 *
 * 输入四个等长数组（第 i 个窗口的四个属性），输出被选中窗口的**下标**，
 * 顺序 = 调用方给出的顺序（调用方传叠放序，于是快照天然记录叠放序）。
 * 返回写入 out 的个数（<= cap）；入参为 NULL / count==0 时返回 0（空窗口列表）。
 *
 * 为什么不直接返回窗口 XID：下标让"恢复顺序 == 隐藏顺序"可以用纯整数验证，
 * 不必在单测里伪造 xcb 连接。 */
size_t ming_showing_desktop_select_hidden(const bool *exempt,
                                          const bool *skip_taskbar,
                                          const bool *is_fullscreen,
                                          const bool *mapped,
                                          size_t count,
                                          size_t *out, size_t cap);

/* 状态机：给定当前状态与请求值，算出新状态与"是否需要真的动作"。
 *
 *   current_on   ：当前是否处于显示桌面
 *   request      ：ming_showing_desktop_parse_request() 的返回值（-1 = 忽略）
 *   has_fullscreen：当前工作区是否存在全屏窗口（契约 §2.9 第 234 行 → 拒绝）
 *   *out_on      ：新状态（仅在返回 true 时有效）
 *
 * 返回 true = 状态**需要改变**（调用方据此做隐藏/恢复 + 重发属性）；
 * false = 什么都不做（幂等重复、畸形值、或因全屏被拒绝）。
 *
 * 为什么把"拒绝"也归到 false：契约要求全屏时 `_NET_SHOWING_DESKTOP` **保持 0**
 * （T-SUP-33）。从"当前为 0"的角度看，拒绝的结果就是"状态不变"，与幂等
 * 重复是同一个动作集（不隐藏、不恢复、不改属性）。差别只在日志与 D-Bus 返回
 * 值，那属于调用方（wm.c 打日志、shell 侧返回 Busy），不属于纯状态机。 */
bool ming_showing_desktop_transition(bool current_on, int request,
                                     bool has_fullscreen, bool *out_on);

/* "进入显示桌面时被隐藏"的窗口集合（= 恢复时的清单 + 叠放序快照）。
 *
 * 为什么必须显式记录：marker 位在 client 上（谁被藏了一眼可见），但**退出**
 * 时还要能回答"这次进入到底藏了哪些" —— 显示桌面期间可能有窗口被销毁、
 * 也可能有新窗口 map 进来后被自动隐藏（契约隐含要求：否则用户点一下通知
 * 就露出一个窗口）。只靠"遍历所有 client 清 marker"会漏掉已销毁的窗口、
 * 也会把"本来就不该显示"的窗口误算进恢复集合。所以进入时拍一张名单，
 * 退出时**只按这张名单**恢复，顺序与进入时一致。 */
typedef struct {
    xcb_window_t wins[MING_SHOWING_DESKTOP_MAX_HIDDEN];
    size_t count;
} ming_showing_desktop_set_t;

/* 清空集合（进入/退出时各调用一次）。 */
void ming_showing_desktop_set_reset(ming_showing_desktop_set_t *set);

/* 追加一个被隐藏的窗口（重复追加不产生重复项，保持首次出现的顺序）。
 * 返回 true = 本次真的新增了（调用方据此决定要不要设 marker）。
 * 容量满时返回 false（不覆盖已有项 —— 丢掉早先的记录会让退出恢复漏窗口）。 */
bool ming_showing_desktop_set_add(ming_showing_desktop_set_t *set, xcb_window_t win);

/* 移除一个窗口（显示桌面期间该窗口被销毁时必须调用，否则退出恢复会去碰
 * 一个已经失效的 XID）。返回是否真的移除了。 */
bool ming_showing_desktop_set_remove(ming_showing_desktop_set_t *set, xcb_window_t win);

/* 该窗口是否在名单里。 */
bool ming_showing_desktop_set_contains(const ming_showing_desktop_set_t *set,
                                       xcb_window_t win);

/* 恢复顺序 = 名单顺序（契约 §2.9 最后一条"退出时必须恢复进入前的叠放顺序"）。
 * 本函数把名单**原序**拷到 out，返回拷贝个数（<= cap）。
 * 之所以单独给一个函数：调用方若直接遍历结构体内部数组，很容易写成逆序或
 * 排序，而"恢复顺序必须与隐藏顺序一致"是需要被单测钉住的不变量。 */
size_t ming_showing_desktop_restore_order(const ming_showing_desktop_set_t *set,
                                          xcb_window_t *out, size_t cap);

/* ---------------------------------------------------------------------------
 * monitor.c —— 显示器枚举与窗口归属（DE-MING-2650 P1-7）
 *
 * 契约 §8.3：全屏只覆盖"窗口所在的那一块屏"；§9：多显示器几何与热插拔。
 * ADR-04 不变：_NET_WORKAREA / _NET_DESKTOP_GEOMETRY 仍然只描述主显示器
 * （调用方用 monitors[0]），窗口几何用 monitors[cl->monitor_index]。
 * ------------------------------------------------------------------------- */
/* 枚举活动显示器矩形，返回写入 out 的个数（>= 1；最差退化为整个 screen）。
 * 退化顺序：RandR 1.5 Monitor → RandR 1.2 CRTC 拼接 → 整个 screen（打日志）。
 * active_only=false 时连非活动 Monitor 一起返回（诊断用）。 */
size_t ming_monitors_query(xcb_connection_t *c, xcb_window_t root,
                           const xcb_screen_t *screen, bool active_only,
                           ming_rect_t *out, size_t cap);

/* 契约 §9：矩形（窗口）中心点是否落在 area 内。边界含左/上，不含右/下。 */
bool ming_rect_center_in(const ming_rect_t *rect, const ming_rect_t *area);

/* 契约 §9：窗口归属哪块屏 —— 中心点所在的那块；中心点都不在则取重叠面积
 * 最大者；完全在屏外则归 0（主显示器）。count==0 返回 0。 */
int ming_monitor_for_rect(const ming_rect_t *rect, const ming_rect_t *monitors,
                          size_t count);

/* 打印显示器列表（验收要求：日志里能看到每个显示器的 x/y/w/h）。 */
void ming_monitor_log(const ming_rect_t *monitors, size_t count);

/* ---------------------------------------------------------------------------
 * ping.c —— _NET_WM_PING 心跳状态机（纯逻辑，时钟可注入，可 cmocka 单测）
 *
 * 契约 §7.4 的 7 个冻结参数 + §7.5 的 8 条"不能误杀"硬规则。
 * 时钟可注入是**必须**的：契约要求用假时钟加速断言 100 个周期（T-PING-01），
 * 靠真实 sleep 跑 60 秒既慢又不稳。
 * ------------------------------------------------------------------------- */
typedef uint64_t (*ming_clock_fn)(void *ctx);

/* 一个被 ping 的窗口的判定状态。 */
typedef enum {
    MING_PING_IDLE = 0,      /* 未在途 */
    MING_PING_INFLIGHT,      /* 已发、等回显 */
    MING_PING_HUNG,          /* 曾回显过、本次超时 → 可报"无响应"（永不自动杀） */
    MING_PING_UNSUPPORTED    /* 从未回显且连续 3 周期 → 永久停 ping，永不弹窗 */
} ming_ping_state_t;

typedef struct {
    ming_ping_state_t state;
    uint64_t mapped_at_ms;     /* MAP_GRACE 基准 */
    uint64_t last_ping_ms;
    uint64_t sent_ms;
    bool ever_replied;
    uint32_t missed;
    bool fullscreen;
    bool exempt;               /* 契约 §7.5 规则 6：系统级豁免 */
    bool declares_ping;        /* WM_PROTOCOLS 含 _NET_WM_PING（规则 3 前置） */
} ming_ping_t;

/* 判定是否应在当前时刻发 ping（§7.3 五个条件全部满足）。
 * 返回 true 时 *out_phase 给出错峰相位要求（调用方用它决定是否真的发）。 */
bool ping_should_send(const ming_ping_t *p, uint64_t now_ms, uint32_t xid_hash,
                      bool wm_grab_active, uint32_t inflight);

/* 标记已发出 ping。 */
void ping_mark_sent(ming_ping_t *p, uint64_t now_ms);

/* 收到回显。 */
void ping_mark_replied(ming_ping_t *p);

/* 推进一次 tick，返回本 tick 产生的状态转移（供日志/断言）。
 * 返回 MING_PING_HUNG 表示"可报无响应"（**不是**杀）；MING_PING_UNSUPPORTED 表示永久停 ping。 */
ming_ping_state_t ping_tick(ming_ping_t *p, uint64_t now_ms, bool wm_grab_active);

/* ---------------------------------------------------------------------------
 * snap.c —— 窗口吸附/平铺（纯逻辑，无 X 依赖）
 *
 * 背景：契约 config-schema.md 的快捷键表把 `window.snap_left/<Super>Left` 与
 * `window.snap_right/<Super>Right` 标为**「是」级**（必须实现），但实现前
 * `desktop/wm/src/` 里 grep `tile`/`snap` 全空 —— 一条都没有。
 *
 * 对小白来说这是**最关键的缺失**：「拖到屏幕边缘自动半屏」是现代桌面的
 * 基本手势；不会这个的人会一直用"最大化/还原"两个按钮反复切。
 *
 * 与 interact.c / strut.c / showing-desktop.c 同一套做法：几何数学抽成纯函数，
 * 真 X 层（wm.c）只负责"把算出来的矩形 configure 出去 + 发 EWMH 状态"。
 * ------------------------------------------------------------------------- */

typedef enum {
    MING_SNAP_NONE = 0,     /* 不吸附（或从吸附状态还原） */
    MING_SNAP_LEFT,         /* 左半屏 */
    MING_SNAP_RIGHT,        /* 右半屏 */
    MING_SNAP_TOP,          /* 整个 workarea（= 最大化语义） */
    MING_SNAP_BOTTOM,       /* 还原到 base_w × base_h 居中 */
    MING_SNAP_TOP_LEFT,
    MING_SNAP_TOP_RIGHT,
    MING_SNAP_BOTTOM_LEFT,
    MING_SNAP_BOTTOM_RIGHT
} ming_snap_zone_t;

/* 指针位置 → 吸附区域。**角落优先于单边**（见 snap.c 文件头决定 ②）。
 *
 * px/py 是**根窗口坐标**（xcb_query_pointer 的 root_x/root_y）。
 * workarea 必须是扣除顶栏与 dock strut 后的矩形（不是屏幕矩形）。
 * edge_px 是触发边距（px）；<=0 时退化成"不触发边缘吸附，只留快捷键"。
 * workarea 退化（w/h <= 0）时恒返回 MING_SNAP_NONE。 */
ming_snap_zone_t ming_snap_zone_at(int32_t px, int32_t py, ming_rect_t workarea,
                                   int32_t edge_px);

/* 吸附区域 → 目标 **frame** 矩形（含装饰，调用方直接 configure frame）。
 *
 * 只有 MING_SNAP_BOTTOM 与 MING_SNAP_NONE 用到 base_w/base_h（还原落点），
 * 其余区域的尺寸完全由 workarea 决定。base_w/base_h < 1 会被钳到 1。
 * 奇数尺寸的对半分保证 left.w + right.w == workarea.w（见 snap.c 决定 ③）。 */
ming_rect_t ming_snap_geometry(ming_snap_zone_t zone, ming_rect_t workarea,
                               int32_t base_w, int32_t base_h);

/* 该区域是否应被理解为"退出吸附/还原"而不是"吸附到下半屏"。 */
bool ming_snap_is_restore(ming_snap_zone_t zone);

/* 吸附后要发哪些 _NET_WM_STATE_MAXIMIZED_*（契约 §2.6，EWMH 兼容）。
 * 左/右半屏只发 HORZ；TOP 两个都发；四角两个都不发。out_v/out_h 允许为 NULL。 */
void ming_snap_wm_state(ming_snap_zone_t zone, bool *out_v, bool *out_h);

/* 已吸附的窗口被拖动超过阈值时应解除吸附（防手抖误散）。 */
bool ming_snap_should_break(ming_snap_zone_t current, int32_t moved_x,
                            int32_t moved_y);

/* 把 snap_edge 钳进 0–64（从 settings 读入时用）。 */
int32_t ming_snap_clamp_edge(int32_t edge_px);

/* workarea 是否还容得下四分之一屏（太小则角落吸附退化）。 */
bool ming_snap_quarter_viable(ming_rect_t workarea);

/* 默认触发边距。 */
int32_t ming_snap_default_edge(void);

/* ---------------------------------------------------------------------------
 * composite.c —— 合成器（WM + 合成同一进程，契约 §8.2 步骤 9 / §8.5 / ADR-03）
 * ------------------------------------------------------------------------- */
/* 合成帧率上限（硬指标：空闲 CPU < 5%；无 damage 不重绘）。 */
#define MING_COMPOSITE_MAX_FPS 60
/* settings.json / 壁纸路径缓冲上限。 */
#define MING_COMPOSITE_PATH_MAX 512
/* assets 目录（默认壁纸所在，ADR-03）。构建机上的绝对路径由 meson 定义
 * MING_ASSETS_DIR 注入；头文件只声明占位宏防止编译失败。 */
#ifndef MING_ASSETS_DIR
#define MING_ASSETS_DIR "/usr/share/ming-os"
#endif

/* 合成器：初始化（XRender/Damage/Composite 探测 + compositor.enabled +
 * 壁纸加载 + 根级 MANUAL redirect）。返回 false 表示连接已断。
 * enabled=false 时完全不 redirect，等价普通 WM（2GB/安全模式退路）。 */
bool composite_init(xcb_connection_t *c, xcb_screen_t *screen, bool enabled);
/* 合成器：软件渲染路径标记（R4 门禁会 grep .rodata 里的
 * software-renderer / low-memory）。返回值来自真实探测结果。 */
const char *composite_renderer_name(void);
/* 合成器：当前硬件档位标记（default / low-memory）。 */
const char *composite_profile_name(void);
/* 合成器：active = enabled && 扩展可用 && redirect 成功（诊断用）。 */
bool composite_is_active(void);
/* 合成器主循环钩子：由 wm_run 在事件轮空闲时调用（damage 合并 + 60fps 节流）。 */
void composite_poll(void);
/* 毫秒，空闲时不改变主循环的维护定时器。 */
int composite_wait_ms(int idle_ms);
void composite_note_configure(xcb_window_t win, xcb_window_t below, bool unsafe_bounds);
void composite_invalidate_layout(void);
void composite_focus_frame(xcb_window_t frame, const char *settings_path);
void composite_transition(xcb_window_t top, ming_motion_kind_t kind, const ming_rect_t *monitor,
                          const ming_rect_t *icon, const char *settings_path, bool framed);
void composite_prepare_close(xcb_window_t frame, const char *settings_path);
void composite_end_motion(void);
/* 合成器：管理/放弃一个客户端窗口（wm.c 的 manage/unmanage 调用）。 */
void composite_track_window(xcb_connection_t *c, xcb_window_t win, bool tracked, bool local_csd);
/* 合成器：窗口几何/映射/全屏状态同步（wm.c 在几何变化后调用）。 */
void composite_update_window(xcb_connection_t *c, xcb_window_t win,
                             const ming_rect_t *geom, bool mapped, bool fullscreen);
/* 合成器：DAMAGE 事件入口（wm.c 主事件循环转发）。 */
void composite_handle_damage_event(xcb_generic_event_t *ev);
/* 合成器：全屏状态切换通知（wm.c 的 fullscreen_enter/leave 调用）。 */
void composite_notify_fullscreen(bool any_fullscreen);
/* 合成器：某顶层窗口在 _NET_SHOWING_DESKTOP 期间是否"不绘制"（契约 §2.9）。
 *
 * 契约要求的效果是"合成器层停止绘制，同时保持输入区域为空"，而**不是**
 * unmap —— 窗口仍 mapped/viewable（T-SUP-31 / T-STA-25）。所以这只是绘制
 * 循环里的一个跳过条件，不触碰任何 X 映射状态。
 *
 * 由 wm.c 在进入/退出显示桌面、以及新窗口被自动隐藏时调用；传入的是
 * 合成器跟踪的顶层窗口（SSD=frame / CSD=客户端窗口），与
 * composite_update_window 的口径一致。 */
void composite_set_showing_desktop_hidden(xcb_connection_t *c, xcb_window_t win,
                                          bool hidden);
/* 合成器：root 子窗口栈序/映射/内容变化（override-redirect 的 Map/
 * Configure/Circulate/Unmap/Destroy/Damage）→ 下一帧重建绘制序列。
 * OR 窗口不进 manage 流程，这是合成器看见它们的唯一入口（DE-MING-2650）。 */
void composite_note_root_change(void);
void composite_note_popup_change(xcb_window_t win);
/* 合成器：连接断开前释放全部离屏资源（离屏 pixmap/picture/damage）。 */
void composite_shutdown(void);

/* ---- 纯逻辑（cmocka 单测，不依赖 X）---- */
/* damage 矩形并入 dirty 区域（包围盒合并）。 */
ming_rect_t composite_damage_merge(const ming_rect_t *dirty, const ming_rect_t *damage);
/* 矩形裁剪到屏幕内（完全越界 → w=h=0）。 */
ming_rect_t composite_rect_clip(const ming_rect_t *r, int32_t screen_w, int32_t screen_h);
/* 壁纸适配矩形（cover/contain/stretch/center，纯整数）。 */
void composite_wallpaper_fit_rect(const char *fit, int32_t img_w, int32_t img_h,
                                  int32_t screen_w, int32_t screen_h,
                                  ming_rect_t *out);
/* 帧预算（60fps 节流；可注入时钟单测）。 */
bool composite_frame_budget(uint64_t *last_ms, uint64_t now_ms);
int composite_frame_wait(uint64_t last_ms, uint64_t now_ms);
bool composite_intersects(const ming_rect_t *a, const ming_rect_t *b);
bool composite_motion_allowed(const char *text);
#define MING_FOCUS_TRANSITION_MS 160u
unsigned composite_focus_step(unsigned level, bool gain, uint64_t elapsed);
/* 壁纸路径解析（"default"/相对 → assets 默认壁纸；绝对路径原样）。 */
char *composite_wallpaper_path(const char *config_value, const char *assets_dir);
/* settings.json 两层键的字符串/布尔值提取（零依赖 JSON 读取）。 */
const char *composite_config_string_value(const char *text, const char *dotkey,
                                          size_t *len);
bool composite_config_bool_value(const char *text, const char *dotkey,
                                 bool default_value);
/* settings.json 两层键的无符号整数值提取；缺失/非法时返回默认值。 */
uint32_t composite_config_uint_value(const char *text, const char *dotkey,
                                     uint32_t default_value);

/* 输入：抓键/指针的辅助（M1 只做事件分发，不做 grab 策略）。
 * 契约 §7.5 规则 1：WM 持有 grab 期间 ping 计时器必须暂停。 */
void input_handle_event(void *state, xcb_generic_event_t *ev);
bool input_grab_active(void);
void input_set_grab_active(bool active);
/* 合成器状态查询。 */
bool composite_is_enabled(void);

/* ---------------------------------------------------------------------------
 * titlebar-text.c —— 标题栏文字（UTF-8 → XRender 字形，DE-MING-2650 P1-4）
 *
 * 为什么需要独立模块：合成器是纯 xcb + Render，没有 Pango/Xft。core font
 * （xcb_open_font + xcb_image_text_8）只支持 Latin-1，中文必然乱码，因此
 * 走 FreeType 取字形位图 → xcb_render_add_glyphs 上传 → composite_glyphs_32。
 * ------------------------------------------------------------------------- */
typedef struct ming_text_renderer ming_text_renderer_t;

/* 初始化：fontconfig 选字体（Noto Sans CJK SC 优先）→ FreeType 建 face →
 * 建 A8 glyphset。返回 NULL 表示文字渲染不可用（标题栏退化为无文字，
 * 不影响 WM 其它功能；日志会写明原因）。 */
ming_text_renderer_t *ming_text_init(xcb_connection_t *c, uint8_t win_depth, unsigned font_px);
/* 释放 glyphset / picture / FreeType / fontconfig 资源。 */
void ming_text_shutdown(ming_text_renderer_t *tr);
/* 在窗口 win 上绘制 UTF-8 文本（基线坐标），返回绘制的像素宽度。
 * 超长自动截断并加省略号；非法 UTF-8 / 字体缺字 → 跳过该码点。
 * tr==NULL、空串、max_w<=0 都是合法的"不画"。 */
int32_t ming_text_draw(ming_text_renderer_t *tr, xcb_window_t win,
                       int16_t x, int16_t baseline_y, uint32_t max_w,
                       const char *utf8, uint32_t color_rgb);
/* 在高度 box_h 的条带内垂直居中时的基线 y 偏移（用首个 face 的度量）。 */
int16_t ming_text_baseline(ming_text_renderer_t *tr, int16_t box_h);
/* 读窗口标题（UTF-8）。优先级 _NET_WM_NAME(UTF8_STRING) → WM_NAME；
 * WM_NAME 为 STRING 时按 Latin-1 转码，避免乱码。返回 true = 取到非空标题。 */
bool ming_window_title(xcb_connection_t *c, xcb_window_t win,
                       xcb_atom_t net_wm_name_atom, xcb_atom_t utf8_atom,
                       char *out, size_t out_cap);

/* ---- 纯逻辑（cmocka 单测，不依赖 X / FreeType）---- */
/* 解码一个 UTF-8 码点；返回消耗字节数（>=1），*out_cp=0 表示非法序列。 */
size_t ming_utf8_next(const char *s, uint32_t *out_cp);
/* ISO-8859-1 → UTF-8。返回写入字节数（不含 NUL）。 */
size_t ming_latin1_to_utf8(const char *src, size_t src_len, char *dst, size_t dst_cap);
/* 宽度预算内挑码点（超长 → 末尾换 U+2026）。返回写入 out 的码点数。 */
size_t ming_text_fit(const uint32_t *cps, size_t n, int32_t max_w,
                     int32_t (*advance_fn)(void *ctx, uint32_t cp), void *ctx,
                     uint32_t *out, size_t out_cap);

/* ---------------------------------------------------------------------------
 * interact.c —— 窗口交互的纯逻辑（拖动 / 点击命中 / 焦点 / 叠放序）
 *
 * DE-MING-2650 P0：修"窗口不能拖动、不能点选切换、不能 raise"。
 * 这些函数**不碰 xcb 连接**（只用 XID 整数），可在无 X server 的机器上单测 ——
 * 拖动/raise/焦点的行为验证必须等真 X，但坐标数学与状态判定不必等。
 * ------------------------------------------------------------------------- */
/* 契约 §5.3：最大化 / 全屏期间禁止拖动（见 interact.c 顶部的选择说明）。 */
bool ming_drag_allowed(bool maximized_v, bool maximized_h, bool fullscreen);

/* 拖动起点偏移 = 指针根坐标 − frame 根坐标。frame 为 NULL 返回 false。 */
bool ming_drag_begin(const ming_rect_t *frame, int32_t pointer_root_x,
                     int32_t pointer_root_y, int32_t *out_dx, int32_t *out_dy);

/* 由指针**绝对位置**与固定偏移求新 frame 矩形（绝不做增量累加，避免事件
 * 合并造成漂移）。screen 为 NULL 时不裁剪；否则水平至少留 MING_DRAG_MIN_VISIBLE
 * 可见、垂直保证标题栏完整留在屏内（不可恢复状态的硬闸）。 */
void ming_drag_target(int32_t frame_w, int32_t frame_h, int32_t dx, int32_t dy,
                      int32_t pointer_root_x, int32_t pointer_root_y,
                      const ming_rect_t *screen, ming_rect_t *out);

/* 点击命中位置（x/y 为 frame 内坐标）。 */
typedef enum {
    MING_HIT_NONE = 0,      /* 落在 frame 外（含越界坐标） */
    MING_HIT_CLOSE,         /* 标题栏关闭控件 */
    MING_HIT_TITLEBAR,      /* 标题栏（可拖动区） */
    MING_HIT_CLIENT         /* 客户区（要转交给客户端） */
} ming_hit_t;

/* 先判关闭控件再判标题栏（关闭控件落在标题栏带内，顺序反了就永远点不到）。 */
ming_hit_t ming_hit_test(int32_t frame_w, int32_t frame_h,
                         const ming_rect_t *close_rect, int32_t x, int32_t y);

/* 客户区事件（event == client 窗口）的命中判定。
 *
 * 坐标语义与 ming_hit_test 不同：客户区事件带的是**客户端窗口内**坐标，
 * 与 frame 内坐标只在 SSD 窗口上相差 (MING_FRAME_LEFT, MING_FRAME_TOP)。
 * CSD 窗口没有 frame → 一律返回 MING_HIT_CLIENT（否则应用自绘的顶部
 * 28px 会被判成我们的标题栏，那片区域变成点不动的死区）。 */
ming_hit_t ming_hit_test_client_event(bool has_frame, const ming_rect_t *close_rect,
                                      int32_t frame_w, int32_t frame_h,
                                      int32_t client_x, int32_t client_y);

/* 一次左键按下要执行的动作用位（wm.c 只执行，不再二次判断）。 */
typedef struct {
    bool raise;         /* 提到最上层 + 更新 STACKING */
    bool focus;         /* 成为焦点窗口 */
    bool begin_drag;    /* 进入拖动状态 */
    bool close_click;   /* 走关闭序列 */
    bool forward;       /* 客户区：allow_events(REPLAY_POINTER) 转交给客户端 */
} ming_press_plan_t;

void ming_press_plan(ming_hit_t hit, bool can_drag, ming_press_plan_t *out);

/* ICCCM 4.1.7：声明了 WM_TAKE_FOCUS 的客户端走 ClientMessage，否则强设 input focus。 */
typedef enum {
    MING_FOCUS_SET_INPUT = 0,   /* xcb_set_input_focus */
    MING_FOCUS_SEND_TAKE_FOCUS  /* 发 WM_TAKE_FOCUS ClientMessage */
} ming_focus_mode_t;

typedef struct {
    uint32_t active;            /* 新的 _NET_ACTIVE_WINDOW 值 */
    bool changed;               /* 焦点真的变了 → 重画所有标题栏 */
    ming_focus_mode_t mode;
} ming_focus_transition_t;

void ming_focus_transition(uint32_t current_active, uint32_t clicked_win,
                           bool declares_take_focus, ming_focus_transition_t *out);

/* 叠放序映射用的客户端快照（win = 客户端窗口，frame = 外框，CSD 时为 NONE）。 */
typedef struct {
    uint32_t win;
    uint32_t frame;
} ming_stack_client_t;

/* 契约 §2.3：把 query_tree(root) 的 children 序（底→顶）映射回客户端窗口序。
 * 树里没有的客户端追加到末尾，保证与 _NET_CLIENT_LIST 集合相等。
 * 返回需要的条目数；cap 不足或 out==NULL 时不写 out。 */
size_t ming_stack_order(const uint32_t *children, size_t nchild,
                        const ming_stack_client_t *clients, size_t nclients,
                        uint32_t *out, size_t cap);

/* ---------------------------------------------------------------------------
 * minimal.c —— `--minimal`（契约 §4.1 D1 内置最小 WM）的纯逻辑
 *
 * DE-MING-2650 P0：D1 的降级模式**复用同一个 ming-wm 进程**，因此差异必须
 * 收敛成"少数可穷举的判定"，否则漏一处就是行为泄漏（例如降级后还在建 frame）。
 * 这些函数不碰 xcb 连接，可在无 X server 的机器上全量单测。
 * ------------------------------------------------------------------------- */

/* minimal 模式"做/不做"的动作清单。前 5 项是契约点名的 map/raise/close
 * 与接管、写 WM check；后 4 项是契约明令**不做**的（无装饰无合成）。
 * 用清单而不是散落的 if，是为了让"降级模式到底降了什么"可以一眼读完、
 * 也可以被单测逐条钉住。 */
typedef enum {
    MING_MINIMAL_OP_SUBSTRUCTURE_REDIRECT = 0, /* 接管 SubstructureRedirect（必须） */
    MING_MINIMAL_OP_SUPPORTING_WM_CHECK,       /* 写 _NET_SUPPORTING_WM_CHECK（必须） */
    MING_MINIMAL_OP_MAP,                       /* MapRequest → xcb_map_window（必须） */
    MING_MINIMAL_OP_CONFIGURE_GEOMETRY,        /* ConfigureRequest 的尺寸/位置（必须） */
    MING_MINIMAL_OP_CLOSE,                     /* _NET_CLOSE_WINDOW（必须） */
    MING_MINIMAL_OP_CREATE_FRAME,              /* 建 frame / 画标题栏（**必须不做**） */
    MING_MINIMAL_OP_COMPOSITE,                 /* 初始化合成器（**必须不做**） */
    MING_MINIMAL_OP_MANAGE_FOCUS,              /* 管理 input focus（**必须不做**） */
    MING_MINIMAL_OP_KEEP_CLIENT_LIST,          /* 维护 _NET_CLIENT_LIST（**必须不做**） */
    MING_MINIMAL_OP_COUNT
} ming_minimal_op;

/* minimal 模式是否执行该动作。越界 op 一律 false（宁可少做，不可越界乱做）。 */
bool ming_minimal_does(ming_minimal_op op);

/* minimal 模式关心的事件类别（与 XCB_* 事件号**解耦**：纯逻辑模块不 include
 * xcb，映射在 wm.c 里做，由接线用例兜住）。 */
typedef enum {
    MING_MINIMAL_EV_MAP_REQUEST = 0,
    MING_MINIMAL_EV_CONFIGURE_REQUEST,
    MING_MINIMAL_EV_CLIENT_MESSAGE,
    MING_MINIMAL_EV_DESTROY_NOTIFY,
    MING_MINIMAL_EV_UNMAP_NOTIFY,
    MING_MINIMAL_EV_BUTTON_PRESS,
    MING_MINIMAL_EV_BUTTON_RELEASE,
    MING_MINIMAL_EV_MOTION_NOTIFY,
    MING_MINIMAL_EV_EXPOSE,
    MING_MINIMAL_EV_ENTER_NOTIFY,
    MING_MINIMAL_EV_LEAVE_NOTIFY,
    MING_MINIMAL_EV_OTHER
} ming_minimal_event;

/* minimal 模式是否处理该事件。只有 map / configure / client-message 三类。 */
bool ming_minimal_handles(ming_minimal_event ev);

/* ConfigureRequest 字段位（与 XCB_CONFIG_WINDOW_* 数值相同，但独立命名：
 * 纯逻辑模块不依赖 xcb 头，且这些位是 ICCCM 语义而不是某个库的常量）。 */
#define XCB_MINIMAL_CFG_X              0x0001u
#define XCB_MINIMAL_CFG_Y              0x0002u
#define XCB_MINIMAL_CFG_WIDTH          0x0004u
#define XCB_MINIMAL_CFG_HEIGHT         0x0008u
#define XCB_MINIMAL_CFG_BORDER_WIDTH   0x0010u
#define XCB_MINIMAL_CFG_SIBLING        0x0020u
#define XCB_MINIMAL_CFG_STACK_MODE     0x0040u

typedef struct {
    uint16_t apply_mask;         /* 要原样满足给客户端的字段（几何 + 边框） */
    bool     stacking_requested; /* 客户端请求了叠放改动 */
    bool     stacking_refused;   /* minimal 模式拒绝叠放改动（恒等于上者） */
    bool     send_configure;     /* apply_mask 非空才发 configure（空 mask 会 BadValue） */
} ming_minimal_configure_plan_t;

/* 契约"仅 map/raise/close"：几何照做，叠放一律拒绝（minimal 模式没有层级
 * 维护机制，接了也无法保持一致）。out 为 NULL 时安全返回。 */
void ming_minimal_configure_plan(uint16_t request_mask,
                                 ming_minimal_configure_plan_t *out);

const char *ming_minimal_op_name(ming_minimal_op op);
const char *ming_minimal_event_name(ming_minimal_event ev);

/* ---------------------------------------------------------------------------
 * takeover.c —— `--replace` 接管握手（契约 §4.1 D2）的纯逻辑
 *
 * 旧实现里 `--replace` **解析了但从未使用**：只赋值给 wm.replace 就再没人读，
 * 于是崩溃重启时新进程照样以 MING_WM_EXIT_ALREADY_WM 退出，用户窗口永久
 * 失去 WM。这段逻辑把"该不该接管 / 该不该先请旧 WM 退出 / 什么时候放弃"
 * 抽出来，好让"3 次上限""没有 --replace 就放弃"这些边界被单测钉住。
 * ------------------------------------------------------------------------- */

/* 单次启动内允许的接管重试次数。**不是** D2 的"连续 3 次崩溃"计数：
 * 那个计数在 session 侧（session-degrade.c），两者的窗口期语义不同。 */
#define MING_TAKEOVER_MAX_ATTEMPTS 3u

typedef struct {
    bool     replace;              /* 命令行给了 --replace */
    bool     wm_selection_owned;   /* WM_S0 选择已有 owner（XGetSelectionOwner 非 None） */
    bool     redirect_taken;       /* SubstructureRedirect 已被别的客户端占用 */
    unsigned attempt;              /* 本次启动内已尝试接管的次数（从 0 起） */
} ming_takeover_state;

typedef enum {
    MING_TAKEOVER_ACQUIRE = 0,  /* 直接 acquire WM_S0 + 设 SubstructureRedirect */
    MING_TAKEOVER_ASK_OLD_WM,   /* 发 MANAGER ClientMessage 请旧 WM 退出，等它释放 */
    MING_TAKEOVER_GIVE_UP       /* 放弃（无 --replace，或重试用尽 → 调用方走 D1） */
} ming_takeover_action;

ming_takeover_action ming_takeover_decide(const ming_takeover_state *st);

/* 等旧 WM 释放选择的时间上限（毫秒）；attempt 超过上限时返回 0。 */
unsigned ming_takeover_wait_ms(unsigned attempt);

const char *ming_takeover_action_name(ming_takeover_action a);

/* ---------------------------------------------------------------------------
 * wm.c / input.c 的对外入口
 * ------------------------------------------------------------------------- */
/* 主事件循环；接管 SubstructureRedirect 并运行直到连接断开或收到退出请求。
 * minimal = true 时进入契约 §4.1 D1 的内置最小 WM 模式（不建 frame、
 * 不初始化合成器、不画标题栏），见 minimal.c 顶部的设计说明。 */
int wm_run(xcb_connection_t *c, const ming_atoms_t *atoms, bool replace,
           bool minimal);

#ifdef __cplusplus
}
#endif

#endif /* MING_WM_H */
