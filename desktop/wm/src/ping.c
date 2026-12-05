/* 职责：_NET_WM_PING 心跳状态机（纯逻辑，无 X 依赖，时钟可注入）。
 * 契约：docs/design/ming-desktop-ewmh-matrix.md §7.3（发送条件）、
 *       §7.4（7 个冻结计时参数）、§7.5（8 条不能误杀硬规则）
 * 状态：M1 实现
 * 负责人：ming-wm
 */
#ifndef _POSIX_C_SOURCE
#define _POSIX_C_SOURCE 200809L
#endif

#include <stddef.h>

#include "ming-wm.h"

/* 契约 §7.3：五个发送条件必须全部满足。
 * 返回 true 表示"本 tick 可以发"，false 表示跳过。 */
bool ping_should_send(const ming_ping_t *p, uint64_t now_ms, uint32_t xid_hash,
                      bool wm_grab_active, uint32_t inflight)
{
    if (p == NULL) {
        return false;
    }
    /* 条件 2：未声明 _NET_WM_PING 的窗口永不 ping（否则必然误判） */
    if (!p->declares_ping) {
        return false;
    }
    /* 规则 3 兜底：已判定 ping_unsupported 的窗口永久停 ping */
    if (p->state == MING_PING_UNSUPPORTED) {
        return false;
    }
    /* 规则 6：系统级豁免（SHELL/输入法/锁屏等）永不参与 */
    if (p->exempt) {
        return false;
    }
    /* 条件 1：已被 manage；inflight 由调用方保证 */
    if (p->state == MING_PING_INFLIGHT) {
        return false;
    }
    /* 条件 3：map 完成后的 grace 期 */
    if (now_ms < p->mapped_at_ms + MING_MAP_GRACE_MS) {
        return false;
    }
    /* 条件 5：全屏首帧渲染宽限 */
    if (p->fullscreen && now_ms < p->mapped_at_ms + MING_FULLSCREEN_GRACE_MS) {
        return false;
    }
    /* 条件 4 / 规则 1：WM 持有 grab 期间不发（计时暂停，不是延后） */
    if (wm_grab_active) {
        return false;
    }
    /* §7.4：MAX_CONCURRENT_PINGS 上限 */
    if (inflight >= MING_MAX_CONCURRENT_PINGS) {
        return false;
    }
    /* §7.4：均匀错峰——按 XID 哈希分散到周期内的槽位 */
    {
        uint32_t slot_ms = xid_hash % MING_PING_INTERVAL_MS;
        uint64_t phase = (now_ms - p->mapped_at_ms) % MING_PING_INTERVAL_MS;
        if (phase < slot_ms) {
            return false;
        }
    }
    /* 周期节流：距上次 ping 不足一个周期则跳过 */
    if (p->last_ping_ms != 0u && now_ms - p->last_ping_ms < MING_PING_INTERVAL_MS) {
        return false;
    }
    return true;
}

void ping_mark_sent(ming_ping_t *p, uint64_t now_ms)
{
    if (p == NULL) {
        return;
    }
    p->state = MING_PING_INFLIGHT;
    p->sent_ms = now_ms;
    p->last_ping_ms = now_ms;
}

void ping_mark_replied(ming_ping_t *p)
{
    if (p == NULL) {
        return;
    }
    p->state = MING_PING_IDLE;
    p->ever_replied = true;
    p->missed = 0u;
}

/* 契约 §7.5 规则 3：从未回显 + 连续 3 周期无回显 → ping_unsupported（永久停，永不弹窗）。
 * 契约 §7.5 规则 4：超时**永不自动 kill**，只产生"可报无响应"状态。 */
ming_ping_state_t ping_tick(ming_ping_t *p, uint64_t now_ms, bool wm_grab_active)
{
    if (p == NULL) {
        return MING_PING_IDLE;
    }
    if (p->state == MING_PING_UNSUPPORTED) {
        return MING_PING_UNSUPPORTED;
    }
    /* 规则 1：grab 期间计时暂停——不推进超时，也不清零（恢复后继续等） */
    if (wm_grab_active) {
        return p->state;
    }
    if (p->state == MING_PING_INFLIGHT
        && now_ms - p->sent_ms > MING_PING_TIMEOUT_MS) {
        p->state = MING_PING_IDLE;
        p->missed++;
        if (!p->ever_replied && p->missed >= MING_PING_UNSUPPORTED_CYCLES) {
            /* 兜底：声明了协议但从不回显 → 实现有误，降级为不 ping，永不弹窗 */
            p->state = MING_PING_UNSUPPORTED;
            return MING_PING_UNSUPPORTED;
        }
        if (p->ever_replied) {
            /* 曾正常回显过、这次超时 → 可报"无响应"（用户决定，不自动杀） */
            p->state = MING_PING_HUNG;
            return MING_PING_HUNG;
        }
    }
    return p->state;
}
