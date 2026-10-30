/* cycle.c —— 见 cycle.h 的契约引用与设计说明。 */
#include "cycle.h"

int ming_cycle_step(int cur, size_t n, bool reverse)
{
    if (n == 0u) {
        return 0;
    }
    /* 先把 cur 钳进 [0, n)：调用方可能传 -1（无当前窗口）或脏值。 */
    if (cur < 0) {
        cur = 0;
    }
    if ((size_t)cur >= n) {
        cur = (int)(n - 1u);
    }
    if (reverse) {
        return (cur == 0) ? (int)(n - 1u) : (cur - 1);
    }
    return ((size_t)cur + 1u == n) ? 0 : (cur + 1);
}

size_t ming_cycle_pick(const bool *eligible, size_t n, int from, bool reverse)
{
    size_t i;

    if (eligible == NULL || n == 0u) {
        return n;
    }
    /* 起点：from 的下一个 / 上一个。
     * from == -1（无当前窗口）时正向从 0、反向从 n-1 开始 —— 这两种情况下
     * `ming_cycle_step` 的钳位会把 -1 变成 0，方向就不对了，所以单独处理。 */
    if (from < 0) {
        i = reverse ? (n - 1u) : 0u;
    } else {
        i = (size_t)ming_cycle_step(from, n, reverse);
    }
    {
        size_t walked = 0u;
        while (walked < n) {
            if (eligible[i]) {
                return i;
            }
            i = (size_t)ming_cycle_step((int)i, n, reverse);
            walked++;
        }
    }
    return n;
}

uint32_t ming_workspace_for_key(uint32_t num, uint32_t ndesktops, bool wrap)
{
    if (ndesktops == 0u) {
        return UINT32_MAX;
    }
    /* 契约 `:498` 只有 1..9 这九个键。 */
    if (num < 1u || num > 9u) {
        return UINT32_MAX;
    }
    if (num > ndesktops) {
        if (!wrap) {
            /* 契约 `:177` workspaces.wrap=false ⇒ 超出范围的键无动作。 */
            return UINT32_MAX;
        }
        /* wrap=true（默认）：9 个键对 N 个工作区做环绕映射，
         * 这样用户按 Super+5（默认 4 个工作区）会回到第 1 个 ——
         * 与"首尾循环切换"的直觉一致。 */
        return (num - 1u) % ndesktops;
    }
    return num - 1u;
}

uint32_t ming_workspace_neighbor(uint32_t current, uint32_t count, bool next,
                                 bool wrap)
{
    if (count == 0u || current >= count) {
        return UINT32_MAX;
    }
    if (next) {
        if (current + 1u < count) { return current + 1u; }
        return wrap ? 0u : UINT32_MAX;
    }
    if (current > 0u) { return current - 1u; }
    return wrap ? count - 1u : UINT32_MAX;
}

int ming_workspace_should_show(uint32_t cl_desktop, uint32_t current,
                               bool sticky)
{
    if (sticky || cl_desktop == 0xFFFFFFFFu) {
        return 1;
    }
    return (cl_desktop == current) ? 1 : 0;
}
