/* 职责：输入事件分发（M1 只做按键/指针事件到 WM 动作的映射骨架）。
 * 契约：docs/design/ming-desktop-ewmh-matrix.md §7.5 规则 1（WM grab 期间暂停 ping）、
 *       §8.3（系统级快捷键仍然有效——安全底线）
 * 状态：M1 骨架
 * 负责人：ming-wm
 */
/* 契约 §7.4：CLOCK_MONOTONIC/nanosleep 需要 POSIX 特性宏，必须在所有系统头之前。 */
#ifndef _POSIX_C_SOURCE
#define _POSIX_C_SOURCE 200809L
#endif

#include <stddef.h>

#include "ming-wm.h"

/* 契约 §7.5 规则 1：WM 持有 grab 期间必须暂停 ping 计时器。
 * 这里只暴露状态查询，计时器管理在 wm.c。 */
static bool g_grab_active = false;

bool input_grab_active(void)
{
    return g_grab_active;
}

void input_set_grab_active(bool active)
{
    g_grab_active = active;
}

/* M1：按键分发骨架。真正的快捷键表在 shell 侧，WM 只处理 WM 级组合。 */
void input_handle_event(void *state, xcb_generic_event_t *ev)
{
    (void)state;
    (void)ev;
}
