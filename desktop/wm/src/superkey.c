/* superkey.c —— 「裸 <Super> 松开」手势的纯逻辑实现。语义见 superkey.h。
 *
 * 本文件不 include 任何 xcb/GTK 头，也不碰全局状态 ——
 * 全部输入通过参数传入，全部输出通过返回值传出。
 */
#include <stddef.h>   /* NULL */

#include "superkey.h"

void ming_superkey_reset(ming_superkey_t *sk)
{
    if (sk == NULL) {
        return;
    }
    sk->state = MING_SUPERKEY_IDLE;
    sk->down_at_ms = 0u;
    sk->tap_count = 0u;
    sk->reject_slow = 0u;
    sk->reject_dirty = 0u;
}

void ming_superkey_press_super(ming_superkey_t *sk, uint64_t now_ms)
{
    if (sk == NULL) {
        return;
    }
    /* 已经在 DOWN_* 状态：这是键盘自动重复（或用户同时按了左右 Super）。
     * **不能重置 down_at_ms** —— 否则按住不放时每次重复都把计时器清零，
     * 永远到不了阈值，"长按不触发"的保护就形同虚设。
     * 状态也保持不变：已经脏的不能被一次重复洗白。 */
    if (sk->state != MING_SUPERKEY_IDLE) {
        return;
    }
    sk->state = MING_SUPERKEY_DOWN_CLEAN;
    sk->down_at_ms = now_ms;
}

bool ming_superkey_press_other(ming_superkey_t *sk)
{
    if (sk == NULL) {
        return false;
    }
    if (sk->state == MING_SUPERKEY_DOWN_CLEAN) {
        sk->state = MING_SUPERKEY_DOWN_DIRTY;
        return true;
    }
    return false;
}

bool ming_superkey_release_super(ming_superkey_t *sk, uint64_t now_ms,
                                 uint32_t tap_ms)
{
    bool fire = false;

    if (sk == NULL) {
        return false;
    }

    if (sk->state == MING_SUPERKEY_DOWN_CLEAN) {
        /* 单调时钟，理论上不会倒退；但若倒退（跨时钟源/调试注入），
         * 差值当 0 处理 —— 宁可判成"极快轻点"，也不要因为下溢成
         * 一个天文数字把轻点判成长按（那会让功能看起来完全没实现）。 */
        uint64_t held = (now_ms >= sk->down_at_ms)
                        ? (now_ms - sk->down_at_ms) : 0u;
        if (held < (uint64_t)tap_ms) {
            sk->tap_count++;
            fire = true;
        } else {
            sk->reject_slow++;
        }
    } else if (sk->state == MING_SUPERKEY_DOWN_DIRTY) {
        sk->reject_dirty++;
    }
    /* IDLE 时收到 release（按下事件被别的客户端吃掉、或 WM 启动前就按着）：
     * 什么都不做，也**不计入统计** —— 那不是用户的一次手势。 */

    sk->state = MING_SUPERKEY_IDLE;
    sk->down_at_ms = 0u;
    return fire;
}

bool ming_superkey_is_down(const ming_superkey_t *sk)
{
    if (sk == NULL) {
        return false;
    }
    return sk->state != MING_SUPERKEY_IDLE;
}

const char *ming_superkey_state_name(ming_superkey_state_t state)
{
    switch (state) {
    case MING_SUPERKEY_IDLE:       return "idle";
    case MING_SUPERKEY_DOWN_CLEAN: return "down-clean";
    case MING_SUPERKEY_DOWN_DIRTY: return "down-dirty";
    default:                       return "unknown";
    }
}
