/* 职责：_NET_WM_STRUT / _NET_WM_STRUT_PARTIAL 的收集与汇总（纯逻辑，无 X 依赖）。
 * 契约：docs/design/ming-desktop-ewmh-matrix.md §2.8（_NET_WORKAREA）、§5.1（裁剪）、
 *       §5.2（同侧取 max、partial 优先）、§0.2 规则 5（长度不符不得部分采用）、
 *       ADR-04（_NET_WORKAREA 只描述主显示器）、§8.2/§8.3（全屏/最大化）。
 * 状态：DE-MING-2650 P0 修复（"strut 从未被收集"）
 * 负责人：ming-wm
 *
 * ── 为什么需要这个模块 ────────────────────────────────────────────────
 * 缺陷形态：wm.c 算 workarea 时写的是
 *     wm->workarea = geometry_workarea(&wm->monitor, NULL, 0u);
 * struts 恒为 NULL / count 恒为 0 ⇒ 扣减逻辑一次都没跑过 ⇒ dock 与顶栏设的
 * strut 全被忽略 ⇒ 最大化窗口盖住 dock 与顶栏。
 * 解析函数（geometry_parse_strut_partial / geometry_parse_strut）和扣减函数
 * （geometry_workarea）都早已存在且被单测覆盖 —— 缺的**只有**"把 root 子树的
 * strut 收上来、汇总成每块屏该扣多少"这一层。本文件就是这一层。
 *
 * ── 为什么是"纯逻辑" ──────────────────────────────────────────────────
 * 读属性需要 X 连接（在 wm.c）。这里只处理"已经读到的 32 位值"，因此可以在
 * 没有 X server 的机器上用 cmocka 直接验证：单 dock / 顶栏 / 左右 dock /
 * 多 strut 共存 / 超屏钳制 / 畸形值 / 无 strut / 多屏跨度 / OR 窗口来源。
 */

#ifndef _POSIX_C_SOURCE
#define _POSIX_C_SOURCE 200809L
#endif

#include <string.h>

#include "ming-wm.h"

/* 四条边全为 0 = "这个窗口不占位"（契约 §2.8 边界：dock 自动隐藏 → 整屏）。
 * 不能当成"扣 0 的一条 strut"留在集合里 —— 那样日志和项数都会骗人。 */
static bool strut_is_empty(const ming_strut_t *s)
{
    return s->left == 0u && s->right == 0u && s->top == 0u && s->bottom == 0u;
}

/* 跨度自洽性（契约 §0.2 规则 5：畸形就整项放弃，不得部分采用）。
 * 只有"该边真的占位"时才校验它的跨度 —— 一条 bottom=64 的 strut 不必关心
 * left_start_y 之类无关字段是不是 0。 */
static bool strut_partial_spans_ok(const ming_strut_t *s)
{
    if (s->left != 0u && s->left_end_y < s->left_start_y) {
        return false;
    }
    if (s->right != 0u && s->right_end_y < s->right_start_y) {
        return false;
    }
    if (s->top != 0u && s->top_end_x < s->top_start_x) {
        return false;
    }
    if (s->bottom != 0u && s->bottom_end_x < s->bottom_start_x) {
        return false;
    }
    return true;
}

void ming_strut_set_reset(ming_strut_set_t *set)
{
    if (set == NULL) {
        return;
    }
    memset(set, 0, sizeof(*set));
}

size_t ming_strut_candidate_windows(const xcb_window_t *root_children, size_t n_root,
                                    const xcb_window_t *client_wins, size_t n_clients,
                                    xcb_window_t *out, size_t cap)
{
    size_t n = 0u;
    size_t i;
    size_t j;

    if (out == NULL || cap == 0u) {
        return 0u;
    }
    for (i = 0u; root_children != NULL && i < n_root; i++) {
        if (n >= cap) {
            return n;
        }
        out[n++] = root_children[i];
    }
    for (i = 0u; client_wins != NULL && i < n_clients; i++) {
        bool dup = false;

        if (client_wins[i] == XCB_WINDOW_NONE) {
            continue;
        }
        /* 去重：正常路径下受管窗口在 frame 里、不会同时是 root 子窗口，
         * 但 reparent 尚未生效的那一瞬两者可能同时可见 —— 重复只会让同一
         * 条 strut 被算两遍（同侧取 max 所以结果不变，但项数会骗人）。 */
        for (j = 0u; j < n; j++) {
            if (out[j] == client_wins[i]) {
                dup = true;
                break;
            }
        }
        if (dup) {
            continue;
        }
        if (n >= cap) {
            return n;
        }
        out[n++] = client_wins[i];
    }
    return n;
}

size_t ming_strut_set_size(const ming_strut_set_t *set)
{
    return (set == NULL) ? 0u : set->count;
}

bool ming_strut_set_remove(ming_strut_set_t *set, xcb_window_t win)
{
    size_t i;

    if (set == NULL || win == XCB_WINDOW_NONE) {
        return false;
    }
    for (i = 0u; i < set->count; i++) {
        if (set->items[i].win == win) {
            /* 保序删除：把后面的整体前移（项数极少，不值得用 swap-remove ——
             * 顺序稳定能让日志与单测的断言不随插入顺序漂移）。 */
            size_t j;
            for (j = i + 1u; j < set->count; j++) {
                set->items[j - 1u] = set->items[j];
            }
            set->count--;
            memset(&set->items[set->count], 0, sizeof(set->items[0]));
            return true;
        }
    }
    return false;
}

bool ming_strut_set_update(ming_strut_set_t *set, xcb_window_t win,
                           const uint32_t *partial, size_t partial_count,
                           const uint32_t *basic, size_t basic_count)
{
    ming_strut_entry_t entry;
    size_t i;

    if (set == NULL || win == XCB_WINDOW_NONE) {
        return false;
    }
    memset(&entry, 0, sizeof(entry));
    entry.win = win;

    /* 1) partial 优先（EWMH：_NET_WM_STRUT_PARTIAL 存在时它是权威值）。
     *    长度不足 12 → 按 §0.2 规则 5 整体回退，**不**部分采用。 */
    if (partial != NULL && partial_count >= 12u
        && geometry_parse_strut_partial(partial, partial_count, &entry.strut)) {
        if (!strut_partial_spans_ok(&entry.strut)) {
            (void)ming_strut_set_remove(set, win);   /* 畸形：忽略该项 */
            return false;
        }
        entry.partial = true;
    } else if (basic != NULL && basic_count >= 4u
               && geometry_parse_strut(basic, basic_count, &entry.strut)) {
        /* 2) 旧式 _NET_WM_STRUT（4 个 CARDINAL）退化路径。 */
        entry.partial = false;
    } else {
        /* 两个属性都没有（或都太短）：该窗口现在没有 strut。 */
        (void)ming_strut_set_remove(set, win);
        return false;
    }

    /* 3) 四条边全 0 → 没有占位。 */
    if (strut_is_empty(&entry.strut)) {
        (void)ming_strut_set_remove(set, win);
        return false;
    }

    /* 4) 已存在 → 原地更新（保持顺序稳定）；否则追加。 */
    for (i = 0u; i < set->count; i++) {
        if (set->items[i].win == win) {
            set->items[i] = entry;
            return true;
        }
    }
    if (set->count >= MING_MAX_STRUTS) {
        return false;   /* 防御：极端布局下截断，绝不越界写 */
    }
    set->items[set->count] = entry;
    set->count++;
    return true;
}

/* 取某条边在这项里的 (value, start, end)。value == 0 表示该边不占位。 */
static void strut_side_values(const ming_strut_entry_t *e, int side,
                              uint32_t *value, uint32_t *start, uint32_t *end)
{
    switch (side) {
    case MING_STRUT_SIDE_LEFT:
        *value = e->strut.left;
        *start = e->strut.left_start_y;
        *end = e->strut.left_end_y;
        break;
    case MING_STRUT_SIDE_RIGHT:
        *value = e->strut.right;
        *start = e->strut.right_start_y;
        *end = e->strut.right_end_y;
        break;
    case MING_STRUT_SIDE_TOP:
        *value = e->strut.top;
        *start = e->strut.top_start_x;
        *end = e->strut.top_end_x;
        break;
    case MING_STRUT_SIDE_BOTTOM:
        *value = e->strut.bottom;
        *start = e->strut.bottom_start_x;
        *end = e->strut.bottom_end_x;
        break;
    default:
        *value = 0u;
        *start = 0u;
        *end = 0u;
        break;
    }
}

bool ming_strut_side_applies(const ming_strut_entry_t *entry, int side,
                             const ming_rect_t *screen, const ming_rect_t *monitor)
{
    uint32_t value = 0u, start = 0u, end = 0u;
    bool along_x;

    if (entry == NULL || monitor == NULL) {
        return false;
    }
    strut_side_values(entry, side, &value, &start, &end);
    if (value == 0u) {
        return false;
    }
    along_x = (side == MING_STRUT_SIDE_TOP || side == MING_STRUT_SIDE_BOTTOM);

    if (entry->partial) {
        /* 客户端没填跨度（start == end == 0）→ 兼容处理成整条边。
         * 真实 dock 都会填满跨度；填 0 的只能是老客户端或实现不全的面板，
         * 把它们当成"不占位"会让整个 dock 消失，代价远大于收益。 */
        if (start == 0u && end == 0u) {
            return true;
        }
        if (end < start) {
            return false;   /* 倒挂（update 已拒绝，这里再防御一次） */
        }
        {
            int32_t lo = (int32_t)start;
            int32_t hi = (int32_t)end;
            int32_t mlo = along_x ? monitor->x : monitor->y;
            int32_t mhi = mlo + (along_x ? monitor->w : monitor->h) - 1;

            /* 闭区间相交（EWMH：start/end 都是包含端点的坐标）。 */
            return (lo <= mhi) && (hi >= mlo);
        }
    }

    /* 旧式 _NET_WM_STRUT：没有跨度信息，语义是"整条屏边"。
     * 多屏下不能无脑套到每一块屏 —— 主屏底部 dock 的 64px 与一块根本不挨着
     * 底边的副屏无关。所以只有"贴着对应屏边"的显示器才扣这一侧。 */
    if (screen == NULL) {
        return true;
    }
    switch (side) {
    case MING_STRUT_SIDE_LEFT:
        return monitor->x == screen->x;
    case MING_STRUT_SIDE_TOP:
        return monitor->y == screen->y;
    case MING_STRUT_SIDE_RIGHT:
        return monitor->x + monitor->w == screen->x + screen->w;
    case MING_STRUT_SIDE_BOTTOM:
        return monitor->y + monitor->h == screen->y + screen->h;
    default:
        return false;
    }
}

size_t ming_strut_collect_for_monitor(const ming_strut_set_t *set,
                                      const ming_rect_t *screen,
                                      const ming_rect_t *monitor,
                                      ming_strut_t *out, size_t cap)
{
    size_t i;
    size_t n = 0u;

    if (set == NULL || monitor == NULL || out == NULL || cap == 0u) {
        return 0u;
    }
    for (i = 0u; i < set->count; i++) {
        ming_strut_t filtered;

        memset(&filtered, 0, sizeof(filtered));
        if (ming_strut_side_applies(&set->items[i], MING_STRUT_SIDE_LEFT,
                                    screen, monitor)) {
            filtered.left = set->items[i].strut.left;
        }
        if (ming_strut_side_applies(&set->items[i], MING_STRUT_SIDE_RIGHT,
                                    screen, monitor)) {
            filtered.right = set->items[i].strut.right;
        }
        if (ming_strut_side_applies(&set->items[i], MING_STRUT_SIDE_TOP,
                                    screen, monitor)) {
            filtered.top = set->items[i].strut.top;
        }
        if (ming_strut_side_applies(&set->items[i], MING_STRUT_SIDE_BOTTOM,
                                    screen, monitor)) {
            filtered.bottom = set->items[i].strut.bottom;
        }
        if (strut_is_empty(&filtered)) {
            continue;   /* 这块屏与它的跨度不相交：整项跳过 */
        }
        if (n >= cap) {
            break;      /* 容量用尽（防御；MING_MAX_STRUTS 远大于真实场景） */
        }
        out[n] = filtered;
        n++;
    }
    return n;
}

ming_rect_t ming_strut_workarea(const ming_strut_set_t *set,
                                const ming_rect_t *screen,
                                const ming_rect_t *monitor)
{
    ming_strut_t relevant[MING_MAX_STRUTS];
    size_t n;

    /* 汇总交给 geometry_workarea —— **不在这里重复实现一遍**：
     * 裁剪（§5.1）、同侧取 max（§5.2）、占满全屏时回退整屏（§2.8 边界）、
     * w/h 至少 1 的保证都在那里，且已有单测（T-GEO-02/T-SUP-26）。
     * 两处各写一份"扣减算法"就是两套真相，迟早不一致。 */
    n = ming_strut_collect_for_monitor(set, screen, monitor, relevant,
                                       MING_MAX_STRUTS);
    return geometry_workarea(monitor, relevant, n);
}
