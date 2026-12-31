/* 职责：EWMH 原子 intern、属性写入、类型表与状态排序（纯逻辑 + xcb 属性写）。
 * 契约：docs/design/ming-desktop-ewmh-matrix.md §0.2（原子写入/格式/截断）、
 *       §2.1（_NET_SUPPORTED 诚实声明）、§2.7（DESKTOP_NAMES \0 分隔）、
 *       §3.0（状态排序稳定）、§4.0（单张类型表派生层级/装饰/焦点/任务栏）
 * 状态：M1 实现
 * 负责人：ming-wm
 */
/* 契约 §7.4：CLOCK_MONOTONIC/nanosleep 需要 POSIX 特性宏，必须在所有系统头之前。 */
#ifndef _POSIX_C_SOURCE
#define _POSIX_C_SOURCE 200809L
#endif

#include <stdlib.h>
#include <string.h>

#include "ming-wm.h"

/* 契约 §4.0 的单张内部表：层级/装饰/可聚焦/任务栏四列都由它派生。
 * 顺序与契约文档表格一致；未知类型回退 NORMAL。 */
static const ming_wintype_row_t k_wintypes[] = {
    { "_NET_WM_WINDOW_TYPE_DESKTOP",       MING_LAYER_DESKTOP, false, false, false, false },
    { "_NET_WM_WINDOW_TYPE_DOCK",          MING_LAYER_DOCK,    false, false, false, false },
    { "_NET_WM_WINDOW_TYPE_TOOLBAR",       MING_LAYER_NORMAL,  true,  true,  false, false },
    { "_NET_WM_WINDOW_TYPE_MENU",          MING_LAYER_ABOVE,   false, true,  false, false },
    { "_NET_WM_WINDOW_TYPE_UTILITY",       MING_LAYER_NORMAL,  false, true,  false, false },
    { "_NET_WM_WINDOW_TYPE_SPLASH",        MING_LAYER_ABOVE,   false, false, false, false },
    { "_NET_WM_WINDOW_TYPE_DIALOG",        MING_LAYER_NORMAL,  true,  true,  true,  false },
    { "_NET_WM_WINDOW_TYPE_DROPDOWN_MENU", MING_LAYER_ABOVE,   false, true,  false, false },
    { "_NET_WM_WINDOW_TYPE_POPUP_MENU",    MING_LAYER_ABOVE,   false, true,  false, false },
    { "_NET_WM_WINDOW_TYPE_TOOLTIP",       MING_LAYER_TOP,     false, false, false, true  },
    { "_NET_WM_WINDOW_TYPE_NOTIFICATION",  MING_LAYER_ABOVE,   false, false, false, false },
    { "_NET_WM_WINDOW_TYPE_COMBO",         MING_LAYER_ABOVE,   false, true,  false, false },
    { "_NET_WM_WINDOW_TYPE_DND",           MING_LAYER_TOP,     false, false, false, true  },
    { "_NET_WM_WINDOW_TYPE_NORMAL",        MING_LAYER_NORMAL,  true,  true,  true,  false },
};

#define K_WINTYPE_COUNT (sizeof(k_wintypes) / sizeof(k_wintypes[0]))

const ming_wintype_row_t *ewmh_wintype_lookup(const char *atom_name)
{
    size_t i;

    if (atom_name == NULL) {
        return &k_wintypes[K_WINTYPE_COUNT - 1u]; /* NORMAL */
    }
    for (i = 0u; i < K_WINTYPE_COUNT; i++) {
        if (strcmp(k_wintypes[i].atom_name, atom_name) == 0) {
            return &k_wintypes[i];
        }
    }
    /* 契约 §4.0：未知类型回退 NORMAL，不得崩溃、不得拒绝管理。 */
    return &k_wintypes[K_WINTYPE_COUNT - 1u];
}

/* 契约 §0.2：原子名必须精确。EWMH 原子带 "_NET_"/"_GTK_" 等下划线前缀，
 * ICCCM 标准原子（WM_PROTOCOLS/WM_DELETE_WINDOW/UTF8_STRING/…）**无**前缀。
 * 早先用单一宏统一加 "_" 导致 WM_PROTOCOLS 被 intern 成 "_WM_PROTOCOLS"
 * （不存在的原子）→ ping 永远判定"未声明"（实测踩到）。反向的错误同样致命：
 * _MOTIF_WM_HINTS/_GTK_FRAME_EXTENTS 被当成 XRAW → 少了 "_" → client_is_csd()
 * 读不到属性、CSD 判定恒 false（P2-5 之后才暴露）。
 *
 * 提为文件级 static：ewmh_atom_name() 要按索引回读它，单测据此断言名字表，
 * 无需 X server 即可覆盖"前缀写错"这类 bug（这是唯一的无 X 验证手段）。 */
static const char *const k_names[MING_ATOM_COUNT] = {
#define MING_WM_ATOM_STR(name) "_" #name,
#define MING_WM_ATOM_STR_RAW(name) #name,
    MING_WM_ATOM_LIST(MING_WM_ATOM_STR, MING_WM_ATOM_STR_RAW)
#undef MING_WM_ATOM_STR
#undef MING_WM_ATOM_STR_RAW
};

const char *ewmh_atom_name(size_t i)
{
    if (i >= (size_t)MING_ATOM_COUNT) {
        return NULL;
    }
    return k_names[i];
}

bool ewmh_intern_atoms(xcb_connection_t *c, ming_atoms_t *out)
{
    xcb_intern_atom_cookie_t cookies[MING_ATOM_COUNT];
    size_t i;

    if (c == NULL || out == NULL) {
        return false;
    }
    for (i = 0u; i < MING_ATOM_COUNT; i++) {
        cookies[i] = xcb_intern_atom(c, 0u, (uint16_t)strlen(k_names[i]), k_names[i]);
    }
    for (i = 0u; i < MING_ATOM_COUNT; i++) {
        xcb_intern_atom_reply_t *reply = xcb_intern_atom_reply(c, cookies[i], NULL);
        if (reply == NULL) {
            return false;
        }
        out->v[i] = reply->atom;
        free(reply);
    }
    return true;
}

/* 契约 §2.1：只声明**真正实现**的原子（"完整且诚实"）。
 * 不含 _NET_WM_FULLSCREEN_MONITORS（v1 不支持，契约 §2.1 明确禁止）。 */
size_t ewmh_supported_atoms(const ming_atoms_t *atoms, xcb_atom_t *out, size_t cap)
{
    static const enum ming_wm_atom k_supported[] = {
        /* §2 根属性 */
        MING_ATOM_NET_SUPPORTED,
        MING_ATOM_NET_CLIENT_LIST,
        MING_ATOM_NET_CLIENT_LIST_STACKING,
        MING_ATOM_NET_ACTIVE_WINDOW,
        MING_ATOM_NET_NUMBER_OF_DESKTOPS,
        MING_ATOM_NET_CURRENT_DESKTOP,
        MING_ATOM_NET_DESKTOP_NAMES,
        MING_ATOM_NET_WORKAREA,
        MING_ATOM_NET_SHOWING_DESKTOP,
        MING_ATOM_NET_SUPPORTING_WM_CHECK,
        MING_ATOM_NET_DESKTOP_GEOMETRY,
        MING_ATOM_NET_DESKTOP_VIEWPORT,
        MING_ATOM_NET_CLOSE_WINDOW,
        MING_ATOM_NET_MOVERESIZE_WINDOW,
        MING_ATOM_NET_WM_MOVERESIZE,
        MING_ATOM_NET_RESTACK_WINDOW,
        MING_ATOM_NET_REQUEST_FRAME_EXTENTS,
        MING_ATOM_NET_WM_NAME,
        /* §3 窗口状态（13 条全部） */
        MING_ATOM_NET_WM_STATE,
        MING_ATOM_NET_WM_STATE_MODAL,
        MING_ATOM_NET_WM_STATE_STICKY,
        MING_ATOM_NET_WM_STATE_MAXIMIZED_VERT,
        MING_ATOM_NET_WM_STATE_MAXIMIZED_HORZ,
        MING_ATOM_NET_WM_STATE_SHADED,
        MING_ATOM_NET_WM_STATE_SKIP_TASKBAR,
        MING_ATOM_NET_WM_STATE_SKIP_PAGER,
        MING_ATOM_NET_WM_STATE_HIDDEN,
        MING_ATOM_NET_WM_STATE_FULLSCREEN,
        MING_ATOM_NET_WM_STATE_ABOVE,
        MING_ATOM_NET_WM_STATE_BELOW,
        MING_ATOM_NET_WM_STATE_DEMANDS_ATTENTION,
        MING_ATOM_NET_WM_STATE_FOCUSED,
        MING_ATOM_NET_WM_ALLOWED_ACTIONS,
        /* §5 几何 */
        MING_ATOM_NET_FRAME_EXTENTS,
        MING_ATOM_NET_WM_DESKTOP,
        MING_ATOM_NET_WM_STRUT,
        MING_ATOM_NET_WM_STRUT_PARTIAL,
        MING_ATOM_NET_WM_PID,
        MING_ATOM_NET_WM_ICON,
        MING_ATOM_NET_WM_ICON_GEOMETRY,
        MING_ATOM_NET_WM_USER_TIME,
        MING_ATOM_NET_WM_OPAQUE_REGION,
        /* §4 窗口类型 */
        MING_ATOM_NET_WM_WINDOW_TYPE,
        MING_ATOM_NET_WM_WINDOW_TYPE_DESKTOP,
        MING_ATOM_NET_WM_WINDOW_TYPE_DOCK,
        MING_ATOM_NET_WM_WINDOW_TYPE_TOOLBAR,
        MING_ATOM_NET_WM_WINDOW_TYPE_MENU,
        MING_ATOM_NET_WM_WINDOW_TYPE_UTILITY,
        MING_ATOM_NET_WM_WINDOW_TYPE_SPLASH,
        MING_ATOM_NET_WM_WINDOW_TYPE_DIALOG,
        MING_ATOM_NET_WM_WINDOW_TYPE_DROPDOWN_MENU,
        MING_ATOM_NET_WM_WINDOW_TYPE_POPUP_MENU,
        MING_ATOM_NET_WM_WINDOW_TYPE_TOOLTIP,
        MING_ATOM_NET_WM_WINDOW_TYPE_NOTIFICATION,
        MING_ATOM_NET_WM_WINDOW_TYPE_COMBO,
        MING_ATOM_NET_WM_WINDOW_TYPE_DND,
        MING_ATOM_NET_WM_WINDOW_TYPE_NORMAL,
        /* §6 协议 */
        MING_ATOM_WM_PROTOCOLS,
        MING_ATOM_WM_DELETE_WINDOW,
        MING_ATOM_WM_TAKE_FOCUS,
        MING_ATOM_NET_WM_PING,
        /* 合成器 */
        MING_ATOM_NET_WM_CM_S0,
    };
    const size_t need = sizeof(k_supported) / sizeof(k_supported[0]);
    size_t i;

    if (atoms == NULL) {
        return need;
    }
    if (out == NULL || cap < need) {
        return need;
    }
    for (i = 0u; i < need; i++) {
        out[i] = atoms->v[k_supported[i]];
    }
    return need;
}

/* 契约 §0.2 规则 1+2：单次 Replace 写入，format=32 的值显式截断到 32 位。 */
void ewmh_set_cardinal(xcb_connection_t *c, xcb_window_t win, xcb_atom_t prop,
                       uint32_t value)
{
    if (c == NULL || prop == XCB_ATOM_NONE) {
        return;
    }
    xcb_change_property(c, XCB_PROP_MODE_REPLACE, win, prop, XCB_ATOM_CARDINAL,
                        32u, 1u, &value);
}

void ewmh_set_cardinal_list(xcb_connection_t *c, xcb_window_t win, xcb_atom_t prop,
                            const uint32_t *values, size_t count)
{
    if (c == NULL || prop == XCB_ATOM_NONE) {
        return;
    }
    /* 单次 Replace：契约 §0.2 规则 1 禁止 Append 增量构建。 */
    xcb_change_property(c, XCB_PROP_MODE_REPLACE, win, prop, XCB_ATOM_CARDINAL,
                        32u, (uint32_t)count, values);
}

void ewmh_set_atom_list(xcb_connection_t *c, xcb_window_t win, xcb_atom_t prop,
                        const xcb_atom_t *values, size_t count)
{
    if (c == NULL || prop == XCB_ATOM_NONE) {
        return;
    }
    xcb_change_property(c, XCB_PROP_MODE_REPLACE, win, prop, XCB_ATOM_ATOM,
                        32u, (uint32_t)count, values);
}

void ewmh_set_window_list(xcb_connection_t *c, xcb_window_t win, xcb_atom_t prop,
                          const xcb_window_t *values, size_t count)
{
    if (c == NULL || prop == XCB_ATOM_NONE) {
        return;
    }
    xcb_change_property(c, XCB_PROP_MODE_REPLACE, win, prop, XCB_ATOM_WINDOW,
                        32u, (uint32_t)count, values);
}

/* 契约 §2.7：UTF8_STRING[]，元素以 '\0' 分隔（不是 STRING 数组）。
 * type 必须由调用方传入已 intern 的 UTF8_STRING 原子（从 wm->atoms 取）：
 * EWMH 规定 _NET_DESKTOP_NAMES 的类型是 UTF8_STRING，写成 STRING 会让
 * 第三方面板/工具按 Latin-1 解码中文工作区名 → 乱码（DE-MING-2650 P2-3）。
 * 本文件是纯逻辑层，不持有连接级原子表，故不在此处硬编码原子名。 */
void ewmh_set_utf8_list(xcb_connection_t *c, xcb_window_t win, xcb_atom_t prop,
                        xcb_atom_t type, const char *const *names, size_t count)
{
    size_t total = 0u, i, off = 0u;
    char *buf;

    /* 类型缺失时**不写**：宁可属性缺席，也不能退回 STRING ——
     * 那正是 P2-3 要修的乱码根因（调用方 wm.c 恒传 atoms[UTF8_STRING]）。 */
    if (c == NULL || prop == XCB_ATOM_NONE || type == XCB_ATOM_NONE
        || names == NULL || count == 0u) {
        return;
    }
    for (i = 0u; i < count; i++) {
        total += strlen(names[i]) + 1u;
    }
    buf = calloc(total, 1u);
    if (buf == NULL) {
        return;
    }
    for (i = 0u; i < count; i++) {
        size_t len = strlen(names[i]);
        memcpy(buf + off, names[i], len);
        off += len + 1u;
    }
    xcb_change_property(c, XCB_PROP_MODE_REPLACE, win, prop,
                        type,   /* 必须是 UTF8_STRING，不是 STRING（P2-3） */
                        8u, (uint32_t)total, buf);
    free(buf);
}

/* 契约 §3.0：输出按原子名排序（稳定顺序，便于测试逐字节比对）。 */
static int cmp_cstr(const void *a, const void *b)
{
    const char *const *lhs = a;
    const char *const *rhs = b;
    return strcmp(*lhs, *rhs);
}

size_t ewmh_sort_state_atoms(const char *const *names, const char **out, size_t count)
{
    size_t i;

    if (names == NULL || out == NULL || count == 0u) {
        return 0u;
    }
    for (i = 0u; i < count; i++) {
        out[i] = names[i];
    }
    qsort((void *)out, count, sizeof(out[0]), cmp_cstr);
    return count;
}
