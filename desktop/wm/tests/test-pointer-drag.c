#include <assert.h>
#include "pointer-drag.h"

int main(void)
{
    assert(!ming_drag_threshold(3, -3));
    assert(ming_drag_threshold(4, 0));
    assert(ming_drag_threshold(0, -4));
    assert(ming_restore_anchor(960, 1280, 640) == 480);
    assert(ming_restore_anchor(-10, 1280, 640) == 0);
    assert(ming_restore_anchor(1280, 1280, 640) == 639);
    assert(ming_restore_anchor(300, 0, 640) == 0);
    assert(ming_restore_anchor(65534, 65535, 65535) == 65534);
    for (unsigned i = 0; i < 8; ++i) {
        int x = ming_resize_axis(i, true), y = ming_resize_axis(i, false);
        assert(x || y);
        assert(x == -ming_resize_axis((i + 4) % 8, true));
        assert(y == -ming_resize_axis((i + 4) % 8, false));
    }
    assert(ming_resize_axis(1, false) == -1);
    assert(ming_resize_axis(3, true) == 1);
    assert(ming_resize_axis(4, false) == 1);
    assert(ming_resize_axis(7, true) == -1);
    assert(!ming_resize_axis(MING_POINTER_MOVE, true));
    assert(!ming_resize_axis(MING_POINTER_CANCEL, false));
    return 0;
}
