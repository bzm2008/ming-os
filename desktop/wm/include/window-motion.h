/* Geometry only. The X11 compositor owns the live picture and frame clock. */
#ifndef MING_WINDOW_MOTION_H
#define MING_WINDOW_MOTION_H
#include <stdint.h>
#include <stdbool.h>

typedef enum {
    MING_MOTION_IDLE, MING_MOTION_OPEN, MING_MOTION_MINIMIZE,
    MING_MOTION_RESTORE, MING_MOTION_CLOSE
} ming_motion_kind_t;

typedef struct {
    int32_t x, y, w, h;
    uint16_t alpha;
} ming_pose_t;

static inline unsigned ming_motion_duration(ming_motion_kind_t kind)
{
    switch (kind) {
    case MING_MOTION_OPEN: return 112;
    case MING_MOTION_MINIMIZE: return 154;
    case MING_MOTION_RESTORE: return 144;
    case MING_MOTION_CLOSE: return 105;
    default: return 0;
    }
}

/* Reject stale or cross-monitor _NET_WM_ICON_GEOMETRY. The fallback is
 * the bottom centre of the window's own monitor, never the combined root. */
static inline ming_pose_t ming_motion_anchor(ming_pose_t screen, ming_pose_t icon)
{
    int32_t side = screen.h >= 1200 ? 64 : 44;
    if (icon.w < 8 || icon.h < 8 || icon.w > 256 || icon.h > 256 ||
        icon.x < screen.x || icon.y < screen.y ||
        (int64_t)icon.x + icon.w > (int64_t)screen.x + screen.w ||
        (int64_t)icon.y + icon.h > (int64_t)screen.y + screen.h) {
        return (ming_pose_t){screen.x + (screen.w - side) / 2,
                             screen.y + screen.h - side - 10, side, side, 0};
    }
    icon.alpha = 0;
    return icon;
}

static inline ming_pose_t ming_motion_end(ming_motion_kind_t kind, ming_pose_t full,
                                          ming_pose_t anchor)
{
    if (kind == MING_MOTION_RESTORE || kind == MING_MOTION_MINIMIZE) {
        /* Preserve the window aspect ratio even for a square launcher. */
        int32_t w = anchor.w, h = anchor.h;
        if ((int64_t)full.w * h > (int64_t)full.h * w) {
            h = (int32_t)((int64_t)full.h * w / full.w);
        } else {
            w = (int32_t)((int64_t)full.w * h / full.h);
        }
        if (w < 1) { w = 1; }
        if (h < 1) { h = 1; }
        return (ming_pose_t){anchor.x + (anchor.w - w) / 2, anchor.y + (anchor.h - h) / 2,
                             w, h, 0};
    }
    int32_t dx = (full.w + 32) / 52, dy = (full.h + 32) / 52;
    return (ming_pose_t){full.x + dx, full.y + dy + 7,
                         full.w - 2 * dx, full.h - 2 * dy, 0};
}

static inline int32_t ming_interpolate(int32_t a, int32_t b, uint32_t weight)
{
    return (int32_t)(((int64_t)a * (65536 - weight) + (int64_t)b * weight + 65536LL * 32768 + 32768)
                     / 65536 - 32768);
}

static inline ming_pose_t ming_motion_sample(ming_pose_t a, ming_pose_t b, uint64_t elapsed,
                                             unsigned duration)
{
    if (!duration || elapsed >= duration) { return b; }
    uint32_t t = (uint32_t)((duration - elapsed) * 65536u / duration);
    uint32_t weight = 65536u - (uint32_t)(((uint64_t)t * t * t) >> 32);
    return (ming_pose_t){ming_interpolate(a.x, b.x, weight), ming_interpolate(a.y, b.y, weight),
                         ming_interpolate(a.w, b.w, weight), ming_interpolate(a.h, b.h, weight),
                         (uint16_t)ming_interpolate(a.alpha, b.alpha, weight)};
}
#endif
