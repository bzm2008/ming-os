/* 职责：纯几何/约束计算，无任何 X 依赖（cmocka 可直接单测）。
 * 契约：docs/design/ming-desktop-ewmh-matrix.md §5.1/§5.2/§5.3/§6.2/§8.2/§9
 * 状态：M1 实现
 * 负责人：ming-wm
 */
/* 契约 §7.4：CLOCK_MONOTONIC/nanosleep 需要 POSIX 特性宏，必须在所有系统头之前。 */
#ifndef _POSIX_C_SOURCE
#define _POSIX_C_SOURCE 200809L
#endif

#include <string.h>

#include "ming-wm.h"

/* 只对能完整放入可用区、尚未定位的普通窗口使用。保留客户端尺寸。 */
bool geometry_center_initial(ming_rect_t *client, const ming_rect_t *area)
{
    if (client->x || client->y || client->w < 160 || client->h < 100
        || client->w > area->w || client->h > area->h) {
        return false;
    }
    client->x = area->x + (area->w - client->w) / 2;
    client->y = area->y + (area->h - client->h) / 2;
    return true;
}

/* 契约 §5.1 边界：超过屏幕尺寸的值被裁剪到屏幕尺寸（防止 workarea 被打成 0）。 */
uint32_t geometry_clamp_strut(uint32_t value, uint32_t screen_extent)
{
    if (screen_extent == 0u) {
        return 0u;
    }
    return value > screen_extent ? screen_extent : value;
}

/* 契约 §5.2：同一屏同一侧有多个 strut 时取 max（不是求和）。 */
uint32_t geometry_merge_side_max(const uint32_t *values, size_t count)
{
    uint32_t best = 0u;
    size_t i;

    if (values == NULL) {
        return 0u;
    }
    for (i = 0u; i < count; i++) {
        if (values[i] > best) {
            best = values[i];
        }
    }
    return best;
}

/* 契约 §5.1/§2.8：workarea = 屏幕矩形扣掉四条边的 max strut。
 * 结果保证 w/h >= 1（T-GEO-02：值 99999 被裁剪后不回绕）。 */
ming_rect_t geometry_workarea(const ming_rect_t *screen, const ming_strut_t *struts,
                              size_t count)
{
    ming_rect_t area;
    uint32_t left = 0u, right = 0u, top = 0u, bottom = 0u;
    uint32_t screen_w, screen_h;
    size_t i;

    if (screen == NULL) {
        area.x = 0; area.y = 0; area.w = 1; area.h = 1;
        return area;
    }
    screen_w = (uint32_t)(screen->w > 0 ? screen->w : 0);
    screen_h = (uint32_t)(screen->h > 0 ? screen->h : 0);

    if (struts != NULL) {
        for (i = 0u; i < count; i++) {
            uint32_t l = geometry_clamp_strut(struts[i].left, screen_w);
            uint32_t r = geometry_clamp_strut(struts[i].right, screen_w);
            uint32_t t = geometry_clamp_strut(struts[i].top, screen_h);
            uint32_t b = geometry_clamp_strut(struts[i].bottom, screen_h);
            if (l > left)   { left = l; }
            if (r > right)  { right = r; }
            if (t > top)    { top = t; }
            if (b > bottom) { bottom = b; }
        }
    }

    /* 两侧预留之和可能超过屏幕：此时按"各占一半"退化，保证至少 1px。 */
    if (left + right >= screen_w) {
        left = 0u;
        right = 0u;
    }
    if (top + bottom >= screen_h) {
        top = 0u;
        bottom = 0u;
    }

    area.x = screen->x + (int32_t)left;
    area.y = screen->y + (int32_t)top;
    area.w = (int32_t)(screen_w - left - right);
    area.h = (int32_t)(screen_h - top - bottom);
    if (area.w < 1) { area.w = 1; }
    if (area.h < 1) { area.h = 1; }
    return area;
}

/* 契约 §0.2 规则 5：长度不符时回退，不得部分采用。 */
bool geometry_parse_strut_partial(const uint32_t *values, size_t count,
                                  ming_strut_t *out)
{
    if (values == NULL || out == NULL || count < 12u) {
        return false;
    }
    memset(out, 0, sizeof(*out));
    out->left = values[0];
    out->right = values[1];
    out->top = values[2];
    out->bottom = values[3];
    out->left_start_y = values[4];
    out->left_end_y = values[5];
    out->right_start_y = values[6];
    out->right_end_y = values[7];
    out->top_start_x = values[8];
    out->top_end_x = values[9];
    out->bottom_start_x = values[10];
    out->bottom_end_x = values[11];
    return true;
}

bool geometry_parse_strut(const uint32_t *values, size_t count, ming_strut_t *out)
{
    if (values == NULL || out == NULL || count < 4u) {
        return false;
    }
    memset(out, 0, sizeof(*out));
    out->left = values[0];
    out->right = values[1];
    out->top = values[2];
    out->bottom = values[3];
    return true;
}

/* 契约 §8.2 步骤 2：全屏矩形 = 显示器完整矩形，不扣 strut、不扣 dock。 */
ming_rect_t geometry_fullscreen_rect(const ming_rect_t *monitor)
{
    ming_rect_t r;
    if (monitor == NULL) {
        r.x = 0; r.y = 0; r.w = 1; r.h = 1;
        return r;
    }
    return *monitor;
}

/* 契约 §5.3：客户端内容矩形 → 外框矩形（外框比内容大 extents 之和）。 */
ming_rect_t geometry_frame_rect(const ming_rect_t *client,
                                uint32_t left, uint32_t right,
                                uint32_t top, uint32_t bottom)
{
    ming_rect_t r;
    if (client == NULL) {
        r.x = 0; r.y = 0; r.w = 1; r.h = 1;
        return r;
    }
    r.x = client->x - (int32_t)left;
    r.y = client->y - (int32_t)top;
    r.w = client->w + (int32_t)(left + right);
    r.h = client->h + (int32_t)(top + bottom);
    if (r.w < 1) { r.w = 1; }
    if (r.h < 1) { r.h = 1; }
    return r;
}

/* 契约 §6.2：约束应用顺序必须固定 —— min/max → base_size → resize_inc → aspect。
 * 全部整数运算，避免浮点累积漂移（T-ICC-06）。 */
void geometry_apply_size_hints(int32_t *w, int32_t *h,
                               int32_t min_w, int32_t min_h,
                               int32_t max_w, int32_t max_h,
                               int32_t base_w, int32_t base_h,
                               int32_t inc_w, int32_t inc_h,
                               int32_t aspect_min_num, int32_t aspect_min_den,
                               int32_t aspect_max_num, int32_t max_den_placeholder)
{
    int32_t width, height;

    if (w == NULL || h == NULL) {
        return;
    }
    width = *w;
    height = *h;

    /* 1) min/max（冲突时以 min 为准，契约 §6.2 边界） */
    if (min_w > 0 && width < min_w)   { width = min_w; }
    if (min_h > 0 && height < min_h)  { height = min_h; }
    if (max_w > 0 && max_w >= min_w && width > max_w)   { width = max_w; }
    if (max_h > 0 && max_h >= min_h && height > max_h)  { height = max_h; }

    /* 2) base_size + resize_inc：w = base + floor((w-base)/inc)*inc */
    if (inc_w > 0) {
        int32_t origin = (base_w > 0) ? base_w : 0;
        int32_t delta = width - origin;
        if (delta < 0) { delta = 0; }
        width = origin + (delta / inc_w) * inc_w;
    }
    if (inc_h > 0) {
        int32_t origin = (base_h > 0) ? base_h : 0;
        int32_t delta = height - origin;
        if (delta < 0) { delta = 0; }
        height = origin + (delta / inc_h) * inc_h;
    }

    /* 3) aspect：用整数乘法判定，避免浮点误差 */
    if (aspect_min_num > 0 && aspect_min_den > 0) {
        /* w/h >= num/den  →  w*den >= h*num */
        while ((int64_t)width * aspect_min_den < (int64_t)height * aspect_min_num) {
            if (inc_w > 0) { width += inc_w; } else { width += 1; }
        }
    }
    if (aspect_max_num > 0 && max_den_placeholder > 0) {
        /* w/h <= num/den  →  w*den <= h*num */
        while ((int64_t)width * max_den_placeholder > (int64_t)height * aspect_max_num) {
            if (inc_h > 0) { height += inc_h; } else { height += 1; }
        }
    }

    /* 4) 再次保证 min/max（aspect 调整可能越界） */
    if (min_w > 0 && width < min_w)   { width = min_w; }
    if (min_h > 0 && height < min_h)  { height = min_h; }
    if (max_w > 0 && max_w >= min_w && width > max_w)   { width = max_w; }
    if (max_h > 0 && max_h >= min_h && height > max_h)  { height = max_h; }

    *w = width;
    *h = height;
}

/* 契约 §9.4 T-MON-04/06：窗口必须完全在屏内；完全在屏外时移入主屏。 */
ming_rect_t geometry_clamp_to_screen(const ming_rect_t *rect, const ming_rect_t *screen)
{
    ming_rect_t r;

    if (rect == NULL || screen == NULL) {
        r.x = 0; r.y = 0; r.w = 1; r.h = 1;
        return r;
    }
    r = *rect;

    if (r.w > screen->w) { r.w = screen->w; }
    if (r.h > screen->h) { r.h = screen->h; }
    if (r.w < 1) { r.w = 1; }
    if (r.h < 1) { r.h = 1; }

    if (r.x < screen->x) { r.x = screen->x; }
    if (r.y < screen->y) { r.y = screen->y; }
    if (r.x + r.w > screen->x + screen->w) {
        r.x = screen->x + screen->w - r.w;
    }
    if (r.y + r.h > screen->y + screen->h) {
        r.y = screen->y + screen->h - r.h;
    }
    if (r.x < screen->x) { r.x = screen->x; }
    if (r.y < screen->y) { r.y = screen->y; }
    return r;
}
