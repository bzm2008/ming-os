/* Exercise the exact geometry and QueryTree predicates; no display required. */
#include <assert.h>
#include <stddef.h>
#include "window-damage.h"

#define CHECK(before, after, win, is_client) \
    same_stack_except(before, sizeof(before) / sizeof((before)[0]), \
                      after, sizeof(after) / sizeof((after)[0]), win, is_client)

int main(void)
{
    /* The unmodified panel and lock must stay in their original relative order. */
    const comp_order_entry_t old[] = {{1, true}, {2, false}, {4, false}};
    const comp_order_entry_t opened[] = {{1, true}, {2, false}, {3, true}, {4, false}};
    const comp_order_entry_t lowered[] = {{3, true}, {1, true}, {2, false}, {4, false}};
    const comp_order_entry_t covered[] = {{1, true}, {2, false}, {3, true}, {4, false}, {5, false}};
    const comp_order_entry_t reordered[] = {{1, true}, {4, false}, {3, true}, {2, false}};
    const comp_order_entry_t changed_role[] = {{1, true}, {2, true}, {3, true}, {4, false}};
    const comp_order_entry_t recycled[] = {{1, true}, {2, false}, {3, false}, {4, false}};
    const comp_order_entry_t duplicate[] = {{3, true}, {1, true}, {2, false}, {3, true}, {4, false}};
    assert(CHECK(old, opened, 3, true));
    assert(CHECK(opened, old, 3, true));
    assert(CHECK(opened, opened, 3, true));
    assert(CHECK(opened, lowered, 3, true));
    assert(CHECK(old, recycled, 3, false)); /* existing popup path */
    assert(!CHECK(old, old, 3, true));
    assert(!CHECK(old, covered, 3, true));
    assert(!CHECK(old, reordered, 3, true));
    assert(!CHECK(old, changed_role, 3, true));
    assert(!CHECK(old, recycled, 3, true));
    assert(!CHECK(recycled, opened, 3, true));
    assert(!CHECK(duplicate, old, 3, true));
    assert(!CHECK(old, duplicate, 3, true));
    assert(!CHECK(old, opened, 0, true));
    assert(!same_stack_except(NULL, 0, opened, 4, 3, true));
    assert(!same_stack_except(old, 3, NULL, 0, 3, true));

    assert(ming_local_surface(0, 0, 640, 480, 1280, 800));
    assert(ming_local_surface(640, 320, 640, 480, 1280, 800));
    assert(!ming_local_surface(0, 0, 1280, 800, 1280, 800));
    assert(!ming_local_surface(-1, 0, 640, 480, 1280, 800));
    assert(!ming_local_surface(641, 320, 640, 480, 1280, 800));
    assert(!ming_local_surface(640, 321, 640, 480, 1280, 800));
    assert(!ming_local_surface(1, 1, 0, 480, 1280, 800));
    assert(!ming_local_surface(0, INT32_MAX, 640, 480, 1280, 800));
    assert(!ming_local_surface(INT32_MAX, 0, 640, 480, 1280, 800));
    assert(!ming_local_surface(0, 0, 640, 480, INT32_MAX, 800));
    return 0;
}
