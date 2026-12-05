/* 职责：_NET_SHOWING_DESKTOP 的状态机（纯逻辑，无 X 依赖）。
 * 契约：docs/design/ming-desktop-ewmh-matrix.md §2.9（_NET_SHOWING_DESKTOP）、
 *       §3.8（_NET_WM_STATE_HIDDEN 与显示桌面的关系）、§4.0（窗口类型层级表）、
 *       §8.4（全屏 + 显示桌面 → Busy）；
 *       docs/design/ming-desktop-dbus-api.md §1.4（Shell1.ShowDesktop 语义）。
 * 状态：修复"showing_desktop 只读不写"缺陷
 * 负责人：ming-wm
 *
 * ── 这个文件为什么存在 ────────────────────────────────────────────────
 * 缺陷形态与 strut 那次一模一样：**结构体字段、读它的代码、写属性的代码都
 * 在，唯独没有一处给它赋值**。
 *     wm.c:127   bool showing_desktop;                            ← 声明
 *     wm.c:250   uint32_t showing = wm->showing_desktop ? 1u : 0u; ← 读
 *     wm.c:263   ewmh_set_cardinal(..., SHOWING_DESKTOP, showing); ← 写属性
 * 于是 `_NET_SHOWING_DESKTOP` 恒为 0，也没有 ClientMessage 分支，
 * shell 侧 `ShowDesktop()` 只能报 Unavailable（dbus-api §1.4 错误列）。
 *
 * ── 为什么"隐藏"不是 unmap ────────────────────────────────────────────
 * 契约 §2.9 第 227-231 行**明文禁止** unmap：
 *   "进入时不销毁、不 unmap 客户端窗口（避免应用感知到 UnmapNotify 后自行
 *    退出或暂停渲染）；正确做法是合成器层把窗口透明度降到 0 并停止绘制，
 *    同时保持输入区域为空。"
 * 配套断言 T-SUP-31（窗口仍 IsViewable）、T-STA-25（期间不含 HIDDEN）也只在
 * 窗口保持 mapped 时才可能通过。所以本模块算的是"哪些窗口**不该被绘制**"，
 * 由 composite.c 的绘制循环跳过；窗口本身不动。
 *
 * ── 为什么这些函数是纯逻辑 ────────────────────────────────────────────
 * 读 _NET_WM_WINDOW_TYPE、维护 per-client marker、发属性都要 X 连接（在
 * wm.c）。这里只处理"已经读到的布尔值/名字"，于是可以在没有 X server 的
 * 机器上用 cmocka 验证：0/1/畸形值解析、幂等、dock/桌面豁免、空列表、
 * 顺序保持、全屏拒绝。gpuhome 停机时这是唯一能跑真验证的地方。
 */

#ifndef _POSIX_C_SOURCE
#define _POSIX_C_SOURCE 200809L
#endif

#include <string.h>

#include "ming-wm.h"

/* `_NET_SHOWING_DESKTOP` 的 data.l[0] → 目标状态。
 *
 * EWMH 只定义了 0 和 1。这里**不**用"非 0 即真"：客户端/脚本传 2 或
 * 0xFFFFFFFF 时更可能是版本错位或内存垃圾，猜成"进入显示桌面"会让用户的
 * 桌面突然变空，而拒绝处理的代价只是那一条消息无效。
 * 契约 §2.9 的幂等要求（"重复 ShowDesktop 不叠加状态"）也只有在"显式值"
 * 语义下才成立 —— 取反语义会让两条相同消息产生相反效果。 */
int ming_showing_desktop_parse_request(uint32_t data_l0)
{
    if (data_l0 == MING_SHOWING_DESKTOP_ON) {
        return 1;
    }
    if (data_l0 == MING_SHOWING_DESKTOP_OFF) {
        return 0;
    }
    return -1;      /* 其它值一律忽略（调用方不动作、不改属性） */
}

/* 该窗口类型是否不受"显示桌面"影响。
 *
 * 契约 §2.9 第 226 行："1 = 所有普通窗口被隐藏、只留桌面与 dock。"
 * 这两类**必须**留在屏幕上，理由各不相同：
 *   · DOCK：dock + 顶栏是用户启动应用、打开菜单的**唯一**入口。把 dock 一起
 *     藏掉，用户面对一张空桌面既看不到已开的窗口、也没有任何可点的地方 ——
 *     这是"显示桌面"变成"桌面死机"的经典事故。
 *   · DESKTOP：桌面窗口本身就是被显示的对象，藏掉它连壁纸都没了。
 * 菜单/tooltip/通知/锁屏等 OR 窗口不进 manage 流程（wintype_is_unmanaged），
 * 不受 per-client marker 控制；这里一并返回 true，让判定与"实际会隐藏谁"
 * 保持一致（否则单测会与运行时行为对不上）。
 * NULL = 客户端没设 _NET_WM_WINDOW_TYPE → EWMH 规定按 NORMAL 处理。 */
bool ming_showing_desktop_type_exempt(const char *wintype_atom_name)
{
    static const char *const k_exempt[] = {
        "_NET_WM_WINDOW_TYPE_DESKTOP",
        "_NET_WM_WINDOW_TYPE_DOCK",
    };
    size_t i;

    if (wintype_atom_name == NULL) {
        return false;       /* NORMAL：普通窗口，要隐藏 */
    }
    for (i = 0u; i < sizeof(k_exempt) / sizeof(k_exempt[0]); i++) {
        if (strcmp(wintype_atom_name, k_exempt[i]) == 0) {
            return true;
        }
    }
    return false;
}

/* 单个客户端在"显示桌面"期间是否应当被隐藏。
 *
 * 四个条件都要过，任何一个不满足就不隐藏：
 *   · exempt        → 不隐藏（dock/桌面，见上）
 *   · skip_taskbar  → 不隐藏。SKIP_TASKBAR 的窗口按契约 §3.x 不进任务栏，
 *                     通常是面板/托盘/纯装饰；用户按"显示桌面"想收拾的是
 *                     **任务栏里的窗口**，把面板一起藏掉反而少了一块可点区域。
 *   · is_fullscreen → 不隐藏（契约 §2.9 第 234 行：有全屏窗口时应当直接拒绝，
 *                     所以正常走不到；但"显示桌面期间某窗口变全屏"是可能的，
 *                     此时保留它比藏掉更安全 —— 用户正在看视频/演示）
 *   · !mapped       → 不隐藏。它本来就不可见，藏它没有意义；更重要的是
 *                     **不把它记进隐藏集合**，否则退出时要为它多算一次恢复。
 *
 * 注意这里**不**看"是否在当前工作区"：本项目的 _NET_SHOWING_DESKTOP 是全局
 * 状态（契约 §2.9 未定义按工作区），进入时所有工作区的普通窗口都不绘制。
 */
bool ming_showing_desktop_should_hide(bool exempt, bool skip_taskbar,
                                      bool is_fullscreen, bool mapped)
{
    if (exempt || skip_taskbar || is_fullscreen || !mapped) {
        return false;
    }
    return true;
}

/* 选出要隐藏的窗口下标集合。
 *
 * 为什么输出**下标**而不是窗口 XID：调用方（wm.c）按叠放序传入数组，于是
 * out[] 的顺序天然就是"隐藏顺序"，而退出时按 out[] 逆序/同序恢复都能用
 * 纯整数验证。单测因此不需要伪造 xcb 连接或真实窗口。
 *
 * 空窗口列表（count==0 或入参 NULL）→ 返回 0，调用方据此知道"进入了一个
 * 没有任何窗口的显示桌面"，不需要分配快照。
 */
size_t ming_showing_desktop_select_hidden(const bool *exempt,
                                          const bool *skip_taskbar,
                                          const bool *is_fullscreen,
                                          const bool *mapped,
                                          size_t count,
                                          size_t *out, size_t cap)
{
    size_t i;
    size_t n = 0u;

    if (exempt == NULL || skip_taskbar == NULL || is_fullscreen == NULL
        || mapped == NULL || out == NULL || count == 0u || cap == 0u) {
        return 0u;
    }
    for (i = 0u; i < count; i++) {
        if (!ming_showing_desktop_should_hide(exempt[i], skip_taskbar[i],
                                              is_fullscreen[i], mapped[i])) {
            continue;
        }
        if (n >= cap) {
            break;      /* 截断：容量上限（正常桌面远达不到） */
        }
        out[n++] = i;
    }
    return n;
}

/* 状态机。
 *
 * 分支按"最省动作"排序：
 *   1) request == -1（畸形/未知值）→ 不动。**先于**幂等判断：畸形消息不该
 *      因为"恰好等于当前状态"而被当成合法请求（否则日志会骗人）。
 *   2) 请求值 == 当前状态 → 幂等，不动（契约 §2.9"重复 ShowDesktop 不叠加"、
 *      dbus-api §1.4 的 I-1）。
 *   3) 进入 + 有全屏窗口 → 拒绝，不动（契约 §2.9 第 234 行；
 *      T-SUP-33 要求此时属性仍为 0）。
 *   4) 其余 → 真的切换。
 *
 * 退出（request==0）**不受**全屏限制：已经在显示桌面期间变成全屏，用户再按
 * 一次必须能退出来，否则就被卡住了。
 */
bool ming_showing_desktop_transition(bool current_on, int request,
                                     bool has_fullscreen, bool *out_on)
{
    if (out_on == NULL) {
        return false;
    }
    *out_on = current_on;
    if (request != 0 && request != 1) {
        return false;               /* 畸形值：忽略 */
    }
    if ((request == 1) == current_on) {
        return false;               /* 幂等：目标状态 == 当前状态 */
    }
    if (request == 1 && has_fullscreen) {
        return false;               /* 契约 §2.9：全屏 → 拒绝（属性保持 0） */
    }
    *out_on = (request == 1);
    return true;
}

/* ---------------------------------------------------------------------------
 * 隐藏集合（进入时的名单 + 恢复顺序）
 * ------------------------------------------------------------------------- */

void ming_showing_desktop_set_reset(ming_showing_desktop_set_t *set)
{
    if (set == NULL) {
        return;
    }
    memset(set, 0, sizeof(*set));
}

/* 追加。重复项直接返回 false 而不是"再记一次"：进入显示桌面期间可能有
 * 多个事件路径都想隐藏同一个窗口（新窗口 map、类型变化、几何变化），
 * 不去重会让名单膨胀，退出时对同一窗口做多次恢复动作。 */
bool ming_showing_desktop_set_add(ming_showing_desktop_set_t *set, xcb_window_t win)
{
    size_t i;

    if (set == NULL || win == XCB_WINDOW_NONE) {
        return false;
    }
    for (i = 0u; i < set->count; i++) {
        if (set->wins[i] == win) {
            return false;       /* 已在名单里 */
        }
    }
    if (set->count >= MING_SHOWING_DESKTOP_MAX_HIDDEN) {
        return false;           /* 容量满：宁可不记，也不覆盖早先的记录 */
    }
    set->wins[set->count++] = win;
    return true;
}

/* 移除。用"后面元素整体前移"保序 —— 交换到末尾会把恢复顺序打乱，
 * 而顺序正是契约要求的（§2.9"退出时必须恢复进入前的叠放顺序"）。 */
bool ming_showing_desktop_set_remove(ming_showing_desktop_set_t *set, xcb_window_t win)
{
    size_t i;

    if (set == NULL) {
        return false;
    }
    for (i = 0u; i < set->count; i++) {
        if (set->wins[i] == win) {
            size_t k;
            for (k = i; k + 1u < set->count; k++) {
                set->wins[k] = set->wins[k + 1u];
            }
            set->count--;
            return true;
        }
    }
    return false;
}

bool ming_showing_desktop_set_contains(const ming_showing_desktop_set_t *set,
                                       xcb_window_t win)
{
    size_t i;

    if (set == NULL) {
        return false;
    }
    for (i = 0u; i < set->count; i++) {
        if (set->wins[i] == win) {
            return true;
        }
    }
    return false;
}

/* 原序拷贝。故意**不**做任何排序/反转：名单是进入时按叠放序拍的快照，
 * 原序就是契约要求恢复的顺序。 */
size_t ming_showing_desktop_restore_order(const ming_showing_desktop_set_t *set,
                                          xcb_window_t *out, size_t cap)
{
    size_t n;

    if (set == NULL || out == NULL || cap == 0u) {
        return 0u;
    }
    n = set->count < cap ? set->count : cap;
    memcpy(out, set->wins, n * sizeof(xcb_window_t));
    return n;
}
