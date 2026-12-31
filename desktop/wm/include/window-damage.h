#ifndef MING_WINDOW_DAMAGE_H
#define MING_WINDOW_DAMAGE_H

#include <stdbool.h>
#include <stdint.h>

/* Same representation as xcb_window_t, testable without X11. */
typedef struct comp_order_entry {
    uint32_t win;
    bool managed;
} comp_order_entry_t;

/* A structural update has stricter bounds than ordinary clipped content
 * damage. In particular a negative/oversized frame must not wrap at XRender. */
static inline bool ming_local_surface(int32_t x, int32_t y, int32_t w, int32_t h,
                                      int32_t sw, int32_t sh)
{
    return x >= 0 && y >= 0 && w > 0 && h > 0 && sw <= INT16_MAX && sh <= INT16_MAX &&
           (int64_t)x + w <= sw && (int64_t)y + h <= sh && (w != sw || h != sh);
}

/* The query-tree order is unique by XID. Permit a single insertion, removal
 * or move of the named surface, with identical membership, roles and order
 * everywhere else. A managed lifecycle must not alias a cached popup. */
static inline bool same_stack_except(const comp_order_entry_t *before, uint32_t old_len,
                                     const comp_order_entry_t *after, uint32_t new_len,
                                     uint32_t win, bool lifecycle)
{
    bool old_seen = false, new_seen = false;
    if (!win || !before || !after) { return false; }
    for (uint32_t i = 0, j = 0; i < old_len || j < new_len;) {
        if (i < old_len && before[i].win == win) {
            if (old_seen || (lifecycle && !before[i].managed)) { return false; }
            old_seen = true;
            ++i;
        } else if (j < new_len && after[j].win == win) {
            if (new_seen || (lifecycle && !after[j].managed)) { return false; }
            new_seen = true;
            ++j;
        } else if (i == old_len || j == new_len ||
                   before[i].win != after[j].win || before[i].managed != after[j].managed) {
            return false;
        } else {
            ++i;
            ++j;
        }
    }
    return !lifecycle || old_seen || new_seen;
}

#endif
