/* 职责：显示器枚举（RandR 1.5 Monitor 对象）与窗口→显示器的归属计算。
 * 契约：docs/design/ming-desktop-ewmh-matrix.md §8.3（全屏只覆盖所在显示器）、
 *       §9（显示器：多屏几何、窗口归属、热插拔）、ADR-04（workarea 仅主显示器）
 * 状态：DE-MING-2650 P1-7 多显示器支持
 * 负责人：ming-wm
 *
 * 为什么用 RandR 1.5 的 Monitor 而不是 CRTC/output：
 *   1) Monitor 是"逻辑显示器"，天然包含 xrandr --setmonitor 造的虚拟显示器
 *      （双屏测试与用户手工布局都靠它）；
 *   2) 一个 Monitor 可能由多个 output 拼成，按 CRTC 拼需要自己做拼接；
 *   3) 读取只需一次 round-trip（get_monitors），CRTC 路径要 resources + 每个
 *      CRTC 各一次 get_crtc_info。
 * 退化顺序（契约 §9.6 单屏退化）：
 *   1.5 Monitor → 1.2 CRTC 拼接 → 整个 screen 一个显示器（打日志说明）。
 */
#ifndef _POSIX_C_SOURCE
#define _POSIX_C_SOURCE 200809L
#endif

#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include <xcb/xcb.h>
#include <xcb/randr.h>

#include "ming-wm.h"

/* 静态存储：显示器数不会超过这个量（8 屏工作站是上限）。
 * 静态而不是堆分配，是为了让 monitor_list_t 可以按值传递/拷贝而不必管所有权。 */
#define MING_MONITOR_STATIC_MAX 16

/* 把 RandR 的 int16/uint16 字段收敛到 ming_rect_t 的 int32。
 * RandR 的 x/y 是 int16，坐标超出 ±32767 本来就不可能出现。 */
static void rect_from_monitor_info(const xcb_randr_monitor_info_t *mi, ming_rect_t *out)
{
    out->x = (int32_t)mi->x;
    out->y = (int32_t)mi->y;
    out->w = (int32_t)mi->width;
    out->h = (int32_t)mi->height;
}

/* 退化路径 3：整个 X screen 当一个显示器（即 P1-7 之前的行为）。
 * 保留这条路径是契约要求：没有 RandR 时 WM 必须照常工作，只是所有窗口都在
 * 同一块"屏"上。 */
static size_t monitors_fallback_screen(const xcb_screen_t *screen, ming_rect_t *out,
                                       size_t cap, const char *why)
{
    if (out == NULL || cap == 0u) {
        return 0u;
    }
    out[0].x = 0;
    out[0].y = 0;
    out[0].w = (int32_t)screen->width_in_pixels;
    out[0].h = (int32_t)screen->height_in_pixels;
    printf("[ming-wm] monitors: fallback to whole screen %dx%d (%s)\n",
           out[0].w, out[0].h, why);
    fflush(stdout);
    return 1u;
}

/* 退化路径 2：RandR 1.5 不可用（服务端 < 1.5）→ 按 CRTC 的当前模式矩形拼。
 * 只统计**已启用且有 mode** 的 CRTC；坐标是相对 screen 的绝对坐标。
 * 完全没有启用的 CRTC（无头 Xvfb）时返回 0，由调用方再退化。 */
static size_t monitors_from_crtcs(xcb_connection_t *c, xcb_window_t root,
                                  ming_rect_t *out, size_t cap)
{
    xcb_randr_get_screen_resources_cookie_t rck;
    xcb_randr_get_screen_resources_reply_t *rrep;
    xcb_randr_crtc_t *crtcs;
    int ncrtc, i;
    size_t n = 0u;

    if (out == NULL || cap == 0u) {
        return 0u;
    }
    rck = xcb_randr_get_screen_resources(c, root);
    rrep = xcb_randr_get_screen_resources_reply(c, rck, NULL);
    if (rrep == NULL) {
        return 0u;
    }
    crtcs = xcb_randr_get_screen_resources_crtcs(rrep);
    ncrtc = xcb_randr_get_screen_resources_crtcs_length(rrep);

    for (i = 0; i < ncrtc && n < cap; i++) {
        xcb_randr_get_crtc_info_cookie_t cck;
        xcb_randr_get_crtc_info_reply_t *crep;

        cck = xcb_randr_get_crtc_info(c, crtcs[i], XCB_CURRENT_TIME);
        crep = xcb_randr_get_crtc_info_reply(c, cck, NULL);
        if (crep == NULL) {
            continue;
        }
        /* mode == 0 表示该 CRTC 未启用（没有扫描输出）→ 不是显示器。 */
        if (crep->mode != XCB_NONE && crep->width > 0 && crep->height > 0) {
            out[n].x = (int32_t)crep->x;
            out[n].y = (int32_t)crep->y;
            out[n].w = (int32_t)crep->width;
            out[n].h = (int32_t)crep->height;
            n++;
        }
        free(crep);
    }
    free(rrep);
    return n;
}

size_t ming_monitors_query(xcb_connection_t *c, xcb_window_t root,
                           const xcb_screen_t *screen, bool active_only,
                           ming_rect_t *out, size_t cap)
{
    xcb_randr_query_version_cookie_t vck;
    xcb_randr_query_version_reply_t *vrep;
    xcb_randr_get_monitors_cookie_t mck;
    xcb_randr_get_monitors_reply_t *mrep;
    xcb_randr_monitor_info_iterator_t it;
    size_t n = 0u;

    if (c == NULL || screen == NULL || out == NULL || cap == 0u) {
        return 0u;
    }

    /* 1) 确认服务端 RandR >= 1.5（get_monitors 是 1.5 才有的请求）。
     * 请求 1.5：服务端返回它支持的**最高**版本，所以 major 相同即视为可用。 */
    vck = xcb_randr_query_version(c, 1, 5);
    vrep = xcb_randr_query_version_reply(c, vck, NULL);
    if (vrep == NULL) {
        /* 完全没有 RandR 扩展 → 直接退化到整屏。 */
        return monitors_fallback_screen(screen, out, cap, "no RandR extension");
    }
    if (vrep->major_version != 1u || vrep->minor_version < 5u) {
        size_t crtc_n;
        printf("[ming-wm] monitors: RandR %u.%u < 1.5, trying CRTC fallback\n",
               vrep->major_version, vrep->minor_version);
        fflush(stdout);
        free(vrep);
        crtc_n = monitors_from_crtcs(c, root, out, cap);
        if (crtc_n > 0u) {
            return crtc_n;
        }
        return monitors_fallback_screen(screen, out, cap, "RandR < 1.5 and no active CRTC");
    }
    free(vrep);

    /* 2) RandR 1.5 Monitor 对象。get_active=true 只返回"活动"显示器
     * （有 output 的，或 --setmonitor 手工建的）。 */
    mck = xcb_randr_get_monitors(c, root, active_only ? 1u : 0u);
    mrep = xcb_randr_get_monitors_reply(c, mck, NULL);
    if (mrep == NULL) {
        size_t crtc_n = monitors_from_crtcs(c, root, out, cap);
        if (crtc_n > 0u) {
            return crtc_n;
        }
        return monitors_fallback_screen(screen, out, cap, "get_monitors failed");
    }

    it = xcb_randr_get_monitors_monitors_iterator(mrep);
    for (; it.rem > 0 && n < cap; xcb_randr_monitor_info_next(&it)) {
        /* 退化保护：宽或高为 0 的 Monitor 无法作为全屏目标（全屏矩形会变成
         * 0x0，窗口"消失"）。跳过并记日志，比让窗口塌成一条线好。 */
        if (it.data->width == 0u || it.data->height == 0u) {
            printf("[ming-wm] monitors: skip zero-sized monitor %ux%u+%d+%d\n",
                   it.data->width, it.data->height, it.data->x, it.data->y);
            fflush(stdout);
            continue;
        }
        rect_from_monitor_info(it.data, &out[n]);
        n++;
    }
    free(mrep);

    if (n == 0u) {
        size_t crtc_n = monitors_from_crtcs(c, root, out, cap);
        if (crtc_n > 0u) {
            return crtc_n;
        }
        return monitors_fallback_screen(screen, out, cap, "get_monitors returned none");
    }
    return n;
}

/* 面积重叠（契约 §9：窗口跨屏时以中心点为准，中心点都不在时才看重叠）。
 * 用 int64 算，1280×800 级别不会溢出，但 4K 多屏拼接后乘积仍在 32 位内；
 * 用 int64 是为了不依赖"屏幕一定小于 46341px"这种隐含假设。 */
static int64_t overlap_area(const ming_rect_t *a, const ming_rect_t *b)
{
    int64_t ax2, ay2, bx2, by2;
    int64_t ow, oh;

    if (a == NULL || b == NULL) {
        return 0;
    }
    ax2 = (int64_t)a->x + (int64_t)a->w;
    ay2 = (int64_t)a->y + (int64_t)a->h;
    bx2 = (int64_t)b->x + (int64_t)b->w;
    by2 = (int64_t)b->y + (int64_t)b->h;

    ow = (ax2 < bx2 ? ax2 : bx2) - ((int64_t)a->x > (int64_t)b->x ? (int64_t)a->x : (int64_t)b->x);
    oh = (ay2 < by2 ? ay2 : by2) - ((int64_t)a->y > (int64_t)b->y ? (int64_t)a->y : (int64_t)b->y);
    if (ow <= 0 || oh <= 0) {
        return 0;
    }
    return ow * oh;
}

bool ming_rect_center_in(const ming_rect_t *rect, const ming_rect_t *area)
{
    int64_t cx, cy;
    int64_t ax2, ay2;

    if (rect == NULL || area == NULL || area->w <= 0 || area->h <= 0) {
        return false;
    }
    /* 中心点用 2x 坐标做整数比较，避免 (w/2) 的取整让 1px 窗口判错。
     * 2*(x + w/2) 在 w 为奇数时等于 2x+w-1；这里改用 rect 的几何中点
     * 的 2 倍：cx2 = 2*x + w，落在 [2*ax, 2*ax2) 即中心在 area 内。 */
    cx = 2 * (int64_t)rect->x + (int64_t)rect->w;
    cy = 2 * (int64_t)rect->y + (int64_t)rect->h;
    ax2 = 2 * ((int64_t)area->x + (int64_t)area->w);
    ay2 = 2 * ((int64_t)area->y + (int64_t)area->h);

    return cx >= 2 * (int64_t)area->x && cx < ax2
        && cy >= 2 * (int64_t)area->y && cy < ay2;
}

int ming_monitor_for_rect(const ming_rect_t *rect, const ming_rect_t *monitors,
                          size_t count)
{
    size_t i;
    int best = -1;
    int64_t best_area = 0;

    if (rect == NULL || monitors == NULL || count == 0u) {
        return 0;
    }
    /* 第一优先：窗口中心点落在哪个显示器矩形内（契约 §9，简单且符合直觉）。 */
    for (i = 0u; i < count; i++) {
        if (ming_rect_center_in(rect, &monitors[i])) {
            return (int)i;
        }
    }
    /* 第二优先：中心点都不在任何显示器内（窗口大部分在屏外）→ 选重叠面积
     * 最大的那块；面积相同取下标小的（确定性，避免热插拔后归属漂移）。 */
    for (i = 0u; i < count; i++) {
        int64_t a = overlap_area(rect, &monitors[i]);
        if (a > best_area) {
            best_area = a;
            best = (int)i;
        }
    }
    /* 完全在屏外（面积全 0）→ 归主显示器，保证窗口还能被找回。 */
    return best < 0 ? 0 : best;
}

void ming_monitor_log(const ming_rect_t *monitors, size_t count)
{
    size_t i;

    if (monitors == NULL || count == 0u) {
        printf("[ming-wm] monitors: none\n");
        fflush(stdout);
        return;
    }
    printf("[ming-wm] monitors: %zu active\n", count);
    for (i = 0u; i < count; i++) {
        printf("[ming-wm]   [%zu] %dx%d+%d+%d%s\n", i,
               monitors[i].w, monitors[i].h, monitors[i].x, monitors[i].y,
               i == 0u ? " (primary)" : "");
    }
    fflush(stdout);
}
