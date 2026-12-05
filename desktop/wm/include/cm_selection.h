/* cm_selection.h —— `_NET_WM_CM_S0` 选择所有权申请的**纯逻辑**决策。
 *
 * 契约：`docs/design/ming-desktop-ewmh-matrix.md` §「Compositing Manager」
 *       EWMH：合成器必须持有 `_NET_WM_CM_S0` 选择区，外界据此判断"有没有合成器"。
 *
 * ## 为什么需要这个模块
 *
 * 原来的实现把 **root 窗口**当作选择区的 owner：
 *
 *     xcb_set_selection_owner(c, wm.root, _NET_WM_CM_S0, ...);   // ← 错的 owner
 *
 * root 窗口**永不销毁**，而 X 服务器的语义是「owner 窗口销毁时才清掉选择所有权」。
 * 于是只要 WM 有一次没走到退出清理（SIGSEGV / SIGKILL / X 错误 / OOM），
 * 选择区就被一个永存的窗口占着 —— **之后再也没有工具能检测到合成器**，
 * 而应用会一直关着自己的半透明/阴影/自绘动画。
 *
 * 正确做法（picom / xcompmgr 都是这样）：
 *   · 合成器建一个**自己的、长命的窗口**当 owner；
 *   · WM 进程死掉 → X 自动销毁它的窗口 → **选择所有权自动释放**；
 *   · 下一个合成器启动时看到"无 owner"，走快路径直接拿到。
 *
 * ## 本模块负责什么（纯逻辑，不碰 xcb）
 *
 * 1. `ming_cm_decide()` —— 给定「合成器是否活跃」「当前 owner」「我们的窗口」，
 *    决定**跳过 / 直接申请 / 抢占**。
 * 2. `ming_cm_claim_confirmed()` —— 申请之后**再读一次** owner，判断是不是真的成了。
 *    `xcb_request_check` 返回 NULL 只表示"没有协议错误"，**不代表我们拿到了**：
 *    可能被别的合成器占着而 set_selection_owner 只是把请求发了出去。
 *    这正是本项目反复踩的"返回成功但没做事"。
 *
 * 实际发 X 请求的部分在 wm.c（它持有连接），本文件只管判断。
 */

#ifndef MING_WM_CM_SELECTION_H
#define MING_WM_CM_SELECTION_H

#include <stdbool.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

/* 决策结果。 */
typedef enum {
    /* 合成器不活跃（D1 minimal / --no-composite / 初始化失败）：
     * **不许申请**。持有选择区等于对外撒谎 —— 应用会以为有合成器而开透明，
     * 在无合成的裸 X 上画出黑块。与契约 §4.1 D1「minimal = 无合成」一致。 */
    MING_CM_ACTION_SKIP = 0,

    /* 当前没有 owner（XCB_WINDOW_NONE）：直接申请。正常启动路径。 */
    MING_CM_ACTION_CLAIM,

    /* 有 owner，**但不是我们**：可能是上一个崩溃的合成器残留、或者是别的
     * 合成器。两种情况都尝试抢占（本项目的 --replace 语义也是这样）。
     * 抢占失败不致命，只是外界检测不到合成器。 */
    MING_CM_ACTION_TAKEOVER,

    /* 有 owner 且**就是我们自己的窗口**：已经是我们的，什么都不用做。
     * 正常情况下启动时不可能出现（窗口是本进程刚建的），
     * 但 --replace 在同一进程内重建合成器时会遇到，且重复申请无害 ——
     * 这里单列一档是为了**日志能说清"为什么没发请求"**。 */
    MING_CM_ACTION_REUSE,
} ming_cm_action_t;

/* 给定状态决定动作。
 *
 * 参数：
 *   composite_active  —— 合成器是否真的活跃（false 时一律 SKIP，优先级最高）
 *   current_owner     —— `xcb_get_selection_owner` 读到的 owner；
 *                        没有 owner 时传 `XCB_WINDOW_NONE`（== 0）
 *   our_window        —— 我们用来申请的窗口 id（不能是 0）
 *
 * 注意：`our_window == 0` 是调用方 bug（还没建窗口就来问）。此时返回 SKIP，
 * 不让它去申请 —— 0 就是 XCB_WINDOW_NONE，"申请给 0"等于释放，语义完全相反。
 */
ming_cm_action_t ming_cm_decide(bool composite_active,
                                uint32_t current_owner,
                                uint32_t our_window);

/* 申请**之后**读回 owner，判断是不是真的拿到了。
 *
 * 参数：
 *   owner_after  —— 申请后再读一次的 owner（`xcb_get_selection_owner` 的结果）
 *   our_window   —— 我们申请的窗口 id
 *
 * 返回 true 仅当 `owner_after == our_window` 且 `our_window != 0`。
 * **只凭"没有 X 错误"不能判定成功** —— 那是本项目的已知病。
 */
bool ming_cm_claim_confirmed(uint32_t owner_after, uint32_t our_window);

/* 给日志用的动作名（"skip" / "claim" / "takeover" / "reuse"）。
 * 未知值返回 "unknown"（永不返回 NULL，调用方可以直接 %s）。 */
const char *ming_cm_action_name(ming_cm_action_t action);

#ifdef __cplusplus
}
#endif

#endif /* MING_WM_CM_SELECTION_H */
