#ifndef MING_POINTER_DRAG_H
#define MING_POINTER_DRAG_H

#include <stdint.h>
#include <stdbool.h>

enum { MING_POINTER_MOVE = 8, MING_POINTER_CANCEL = 11 };

static inline bool ming_drag_threshold(int32_t dx, int32_t dy)
{
    return dx >= 4 || dx <= -4 || dy >= 4 || dy <= -4;
}

/* Keep the original horizontal fraction under the pointer after restoring. */
static inline int32_t ming_restore_anchor(int32_t x, int32_t width, int32_t restored)
{
    if (width <= 0 || restored <= 0 || x <= 0) { return 0; }
    if (x >= width) { return restored - 1; }
    return (int32_t)((int64_t)x * restored / width);
}

/* EWMH 0..7 clockwise, starting at top left. */
static inline int ming_resize_axis(unsigned direction, bool horizontal)
{
    static const int8_t x[8] = {-1, 0, 1, 1, 1, 0, -1, -1};
    static const int8_t y[8] = {-1, -1, -1, 0, 1, 1, 1, 0};
    return direction < 8 ? (horizontal ? x[direction] : y[direction]) : 0;
}
#endif
