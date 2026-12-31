/* No display needed. Exercise the exact interpolation used by XRender. */
#include <assert.h>
#include "window-motion.h"

static void same(ming_pose_t a, ming_pose_t b)
{
    assert(a.x == b.x && a.y == b.y && a.w == b.w && a.h == b.h && a.alpha == b.alpha);
}

int main(void)
{
    const ming_pose_t monitor = {1280, 0, 1920, 1080, 0};
    const ming_pose_t left = {-1280, 0, 1280, 800, 0};
    const ming_pose_t icon = {1850, 1000, 52, 44, 0};
    const ming_pose_t normal = {1390, 65, 1024, 576, 65535};
    same(ming_motion_anchor(monitor, icon), icon);
    same(ming_motion_anchor(left, icon), (ming_pose_t){-662, 746, 44, 44, 0});
    same(ming_motion_anchor(monitor, (ming_pose_t){INT32_MAX, 30, 64, 64, 0}),
         ming_motion_anchor(monitor, (ming_pose_t){0}));
    same(ming_motion_anchor(monitor, (ming_pose_t){1500, 30, -32, 64, 0}),
         ming_motion_anchor(monitor, (ming_pose_t){0}));
    for (int i = MING_MOTION_OPEN; i <= MING_MOTION_CLOSE; ++i) {
        unsigned end = ming_motion_duration((ming_motion_kind_t)i);
        assert(end >= 100 && end <= 180);
        ming_pose_t collapsed = ming_motion_end((ming_motion_kind_t)i, normal, icon);
        assert(collapsed.w > 0 && collapsed.h > 0 && collapsed.w < normal.w && !collapsed.alpha);
        if (i == MING_MOTION_RESTORE || i == MING_MOTION_MINIMIZE) {
            assert(collapsed.x >= icon.x && collapsed.y >= icon.y);
            assert(collapsed.x + collapsed.w <= icon.x + icon.w);
            assert(collapsed.y + collapsed.h <= icon.y + icon.h);
        }
        same(ming_motion_sample(collapsed, normal, 0, end), collapsed);
        same(ming_motion_sample(collapsed, normal, end, end), normal);
        same(ming_motion_sample(collapsed, normal, UINT64_MAX, end), normal);
        ming_pose_t prev = normal;
        for (unsigned t = 0; t <= end; t++) {
            ming_pose_t next = ming_motion_sample(normal, collapsed, t, end);
            assert(next.w <= prev.w && next.h <= prev.h && next.alpha <= prev.alpha);
            assert(next.w >= collapsed.w && next.h >= collapsed.h);
            same(ming_motion_sample(next, normal, 0, end), next);
            prev = next;
        }
        same(prev, collapsed);
    }
    assert(ming_interpolate(-1200,-700,32768)==-950);
    assert(ming_interpolate(500,-1000,32768)==-250);
    assert(ming_motion_duration(MING_MOTION_IDLE)==0);
    return 0;
}
