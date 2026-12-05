/* cm_selection.c —— `_NET_WM_CM_S0` 申请决策的纯逻辑实现。
 *
 * 见 cm_selection.h 的模块说明。本文件**不引用任何 xcb 符号** ——
 * 所有参数都是整数，于是能在没有 X server 的构建机上单测。
 */

#include "cm_selection.h"

/* XCB_WINDOW_NONE == 0。这里不 include xcb 就为了保持本文件纯逻辑；
 * 定义常量并把 0 的含义写死在这里，比引一个库进来更清楚。 */
#define MING_CM_WINDOW_NONE 0u

ming_cm_action_t ming_cm_decide(bool composite_active,
                                uint32_t current_owner,
                                uint32_t our_window)
{
    /* 顺序有讲究：
     *   ① 先看"该不该申请"（合成器不活跃就一律不申请，哪怕别人占着）；
     *   ② 再看我们自己有没有窗口可申请；
     *   ③ 最后才看当前 owner 决定 claim 还是 takeover。
     *
     * 反过来的话，"合成器不活跃 + 别人占着选择区" 会被判成 TAKEOVER，
     * 于是 D1 minimal 模式下会把别人的选择区抢过来 —— 正是要避免的撒谎。 */
    if (!composite_active) {
        return MING_CM_ACTION_SKIP;
    }
    if (our_window == MING_CM_WINDOW_NONE) {
        /* 调用方还没建窗口。0 是 XCB_WINDOW_NONE，"set_selection_owner(0)" 的
         * 语义是**释放**，跟"申请"正好相反 —— 绝不能放行。 */
        return MING_CM_ACTION_SKIP;
    }
    if (current_owner == MING_CM_WINDOW_NONE) {
        return MING_CM_ACTION_CLAIM;
    }
    if (current_owner == our_window) {
        return MING_CM_ACTION_REUSE;
    }
    return MING_CM_ACTION_TAKEOVER;
}

bool ming_cm_claim_confirmed(uint32_t owner_after, uint32_t our_window)
{
    /* 两个都必须非 0 —— 否则 "0 == 0" 会把"没人拥有"判成"我们拥有"。 */
    if (our_window == MING_CM_WINDOW_NONE) {
        return false;
    }
    return owner_after == our_window;
}

const char *ming_cm_action_name(ming_cm_action_t action)
{
    switch (action) {
    case MING_CM_ACTION_SKIP:
        return "skip";
    case MING_CM_ACTION_CLAIM:
        return "claim";
    case MING_CM_ACTION_TAKEOVER:
        return "takeover";
    case MING_CM_ACTION_REUSE:
        return "reuse";
    }
    /* 枚举被写坏时不要返回 NULL —— 调用方是要直接 %s 的。 */
    return "unknown";
}
