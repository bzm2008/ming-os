/* cycle.h —— 窗口循环（Alt+Tab）与工作区切换的**纯逻辑**。
 *
 * 契约：
 *   `:490` window.cycle          <Alt>Tab        切换窗口        是
 *   `:491` window.cycle_reverse  <Alt><Shift>Tab 反向切换        是
 *   `:498` workspace.switch.1..9 <Super>1..9     切到工作区 N    是
 *   `:175` workspaces.count      默认 4，范围 1–9
 *   `:176` workspaces.names      ["主","工作","娱乐","其他"]
 *   `:177` workspaces.wrap       默认 true（首尾循环）
 *
 * 本文件不碰 X，只做下标算术 —— 这样能在 Mac 上用普通单测覆盖，
 * 不需要 Xvfb（照 `snap.c` 的模式）。
 *
 * ## 为什么循环与"切换"要分开成两个函数
 * `ming_cycle_step()` 只管"下一步走到哪个下标"，`ming_cycle_pick()` 才管
 * "那个下标的窗口合不合格"。混在一起的话，"跳过不可切窗口"和"首尾环绕"
 * 两种边界会互相污染 —— 例如 3 个窗口里只有 1 个合格时，
 * 直接 `(cur+1)%n` 会绕回自己，表现为"按 Alt+Tab 没反应"。
 */
#ifndef MING_WM_CYCLE_H
#define MING_WM_CYCLE_H

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

/* 环形步进：把 `cur` 在 `[0, n)` 里前后移动一格。
 * `n == 0` 时返回 0（无窗口的调用方应自己先判断，这里只保证不越界/不崩）。
 * `cur` 越界时先钳进 `[0, n)` 再步进 —— 调用方传进脏值也不产生非法下标。 */
int ming_cycle_step(int cur, size_t n, bool reverse);

/* 从 `from` 的**下一个**开始按 `reverse` 方向找第一个 `eligible[i] == true`
 * 的下标并返回；一个都没有（或 `n == 0`）时返回 `n`。
 *
 * **从 from 的下一个开始**：Alt+Tab 的语义是"切到别的窗口"，
 * 从自己开始找会原地不动（当年 Windows 的经典 bug）。
 *
 * `from` 传 -1 表示"没有当前窗口"，此时从 0（正向）或 n-1（反向）开始。 */
size_t ming_cycle_pick(const bool *eligible, size_t n, int from, bool reverse);

/* 契约 `:498` workspace.switch.N：按键数字 `num`（1..9）→ 工作区下标。
 * 返回 `UINT32_MAX` 表示"这个键不该切"（num 超出 1..9，或 num > ndesktops
 * 且不 wrap，或 ndesktops == 0）。
 *
 * `wrap == false` 时 `num > ndesktops` 的键**无动作**（契约 `:177` 的语义），
 * 而不是钳到最后一个 —— 钳位会让 Super+9 在 4 个工作区时跳到第 4 个，
 * 用户按 9 却到 4，属于"看起来成功了但做错事"。 */
uint32_t ming_workspace_for_key(uint32_t num, uint32_t ndesktops, bool wrap);

/* 邻接工作区切换；无效范围或 wrap=false 的边界返回 UINT32_MAX 表示不动作。 */
uint32_t ming_workspace_neighbor(uint32_t current, uint32_t count, bool next,
                                 bool wrap);

/* 这个窗口该不该在当前工作区显示。
 *   · `sticky`（`_NET_WM_DESKTOP == 0xFFFFFFFF`）→ 所有工作区都显示；
 *   · 其余按 `cl_desktop == current` 判定。
 * `current` 越界（>= ndesktops）时返回 false —— 宁可少显示一个窗口，
 * 也不要因为脏值把所有窗口都放出来。 */
int ming_workspace_should_show(uint32_t cl_desktop, uint32_t current,
                               bool sticky);

#endif /* MING_WM_CYCLE_H */
