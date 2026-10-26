/* 职责：`ming-wm --replace`（契约 §4.1 D2 的接管握手）的**纯逻辑**。
 *       回答一个问题：现在该"直接接管"、"先请旧 WM 退出再接管"、还是"放弃"。
 *       不碰 xcb（所有事实由调用方探测后传进来），可在无 X server 的机器上穷举单测。
 *
 * 契约：docs/design/ming-desktop-ipc-summary.md §4.1 D2
 *   「ming-wm 运行中崩溃 → 立即 ming-wm --replace（**保留 X 连接**）；
 *     连续 3 次 → 进 D1」
 *       与 §4.2 规则 1「桌面永远可用」、规则 5「不连锁」。
 *
 * 状态：DE-MING-2650 P0（降级矩阵 D1–D4 的最后一个 P0）
 * 负责人：ming-wm
 *
 * --- 为什么需要这段逻辑，而不是"再设一次 SubstructureRedirect" ---
 *
 * 旧实现在 wm.c 里只做了一件事：`xcb_change_window_attributes` 设
 * SubstructureRedirect，失败就 `return MING_WM_EXIT_ALREADY_WM`。于是
 * `--replace` 这个参数**解析了但从未被使用**（grep 只有赋值与 usage 文本）——
 * 崩溃重启时新进程直接以退出码 5 退出，用户的窗口永久失去 WM（不能拖、不能
 * 关闭、新窗口不出现），也就是 §4.2 规则 1 说的"桌面不可用"。
 *
 * 真正的接管要按 ICCCM 2.8 走两步：
 *   1) 看 WM_S0 选择是否已有 owner；有则给它发 MANAGER ClientMessage
 *      （data32 = [CURRENT_TIME, WM_S0, <我们自己的窗口>]），请它释放；
 *   2) 等它释放（有超时上限）后 acquire WM_S0 并设 SubstructureRedirect。
 * 关键点：SubstructureRedirect 是**服务器侧的独占资源**，旧 WM 进程一退出，
 * 内核/X server 会自动清掉它的选择所有权与 redirect 掩码 —— 所以只要
 * 旧进程真的死了（D2 的前提），第 2 步一定成功。需要重试的是"旧进程还在
 * 退出过程中"的那几百毫秒。
 *
 * 为什么重试上限是 3 而不是无限：契约要求"桌面永远可用"，无限重试会让
 * ming-session 的监督循环一直认为"wm 还在恢复中"，而 D2 的第三条规则是
 * "连续 3 次崩溃 → 进 D1（minimal）"。接管重试同样必须有限，否则一次
 * 有 bug 的接管会让会话永远卡在"正在重启 wm"，连 minimal 兜底都到不了。
 * 注意这两个"3"是**不同**的计数（崩溃次数 vs 单次启动内的接管重试次数），
 * 不要合并：合并会让"一次启动里重试 3 次"被误当成"崩溃 3 次"直接跳 D1。
 */

#include <stddef.h>

#include "ming-wm.h"

ming_takeover_action ming_takeover_decide(const ming_takeover_state *st)
{
    bool busy;

    if (st == NULL) {
        /* 没有事实就没有授权：默认放弃，绝不"乐观接管"。
         * 乐观接管在已有 WM 的情况下会让两个 WM 同时以为自己拥有
         * SubstructureRedirect（其中一个不断被 BadAccess 打回），
         * 表现是窗口随机加框/不加框 —— 比"没接管"更难排查。 */
        return MING_TAKEOVER_GIVE_UP;
    }

    busy = st->wm_selection_owned || st->redirect_taken;
    if (!busy) {
        return MING_TAKEOVER_ACQUIRE;   /* 干净桌面：直接接管 */
    }
    if (!st->replace) {
        /* 没有 --replace 且已有 WM → 契约允许的**唯一**放弃路径
         * （退出码 MING_WM_EXIT_ALREADY_WM，由调用方负责）。
         * 这是"用户手工再起一个 wm"时的正常行为，不是故障。 */
        return MING_TAKEOVER_GIVE_UP;
    }
    if (st->attempt >= MING_TAKEOVER_MAX_ATTEMPTS) {
        /* 反复重试仍被拒：放弃，让 ming-session 走 D1（--minimal）。
         * 这条分支是"桌面永远可用"的最后一道闸 —— 绝不允许无限循环。 */
        return MING_TAKEOVER_GIVE_UP;
    }
    if (st->attempt == 0u) {
        /* 第一次发现有人占着：按 ICCCM 2.8 请它退出（而不是硬抢）。 */
        return MING_TAKEOVER_ASK_OLD_WM;
    }
    /* 已经请求过、且还没到上限：再试一次真正接管。
     * 旧 WM 已经释放选择但进程尚未完全退出时，这一轮就会成功。 */
    return MING_TAKEOVER_ACQUIRE;
}

const char *ming_takeover_action_name(ming_takeover_action a)
{
    switch (a) {
    case MING_TAKEOVER_ACQUIRE:     return "acquire";
    case MING_TAKEOVER_ASK_OLD_WM:  return "ask-old-wm";
    case MING_TAKEOVER_GIVE_UP:     return "give-up";
    }
    return "?";
}

/* 等待旧 WM 释放选择的上限（毫秒）。取值理由：
 *   · 下限：D2 要求"窗口不闪"，即用户不应察觉。超过 ~300ms 的空白期
 *     用户会看到窗口装饰消失，所以总预算必须小。
 *   · 上限：旧 WM 若死在持锁状态，X server 清理所有权是即时的（进程消失
 *     即触发），但进程退出本身可能卡在析构（合成器释放离屏 pixmap）。
 *     150ms × 3 次尝试 = 450ms 总预算，仍在上限内。
 *   · 与 session 侧的关系：session 的重启退避首档是 1000ms（D4 要求 shell
 *     ≤1s），wm 的接管预算必须显著小于它，否则监督循环会把"正在接管"
 *     误判成"又崩了"。 */
#define MING_TAKEOVER_WAIT_MS 150

unsigned ming_takeover_wait_ms(unsigned attempt)
{
    if (attempt >= MING_TAKEOVER_MAX_ATTEMPTS) {
        return 0u;   /* 不再等待：调用方应当直接走 GIVE_UP */
    }
    return MING_TAKEOVER_WAIT_MS;
}
