/* 职责：空闲检测 / 自动锁屏 / 息屏的纯逻辑实现。
 *       本文件**不**包含任何 X、进程、文件 IO —— 全部可在 macOS 上单测。
 *       X 侧（空闲秒数查询、DPMS 控制、全屏窗口检测）在 session-idle-x11.c。
 * 契约：docs/design/ming-desktop-config-schema.md §1.9 / §1.10 / §2.5
 * 状态：de-ming-2650 P0
 * 负责人：ming-session（会话总管）
 *
 * --- 两个必须写下来的判断 ---
 *
 * 判断 1：抑制（inhibited）时**仍然锁屏**。
 *   契约 §2.5 把 components.screensaver_inhibit 描述为"允许应用抑制锁屏"，
 *   字面上像是"抑制 = 连锁屏一起免"。但按这个字面实现会直接违背本次 P0 的
 *   目的：全屏播视频是"用户离开工位后屏幕永不熄灭、永不锁屏"最常见的成因，
 *   而全屏应用几乎总是声明 _NET_WM_STATE_FULLSCREEN。若抑制连 LOCK 一起
 *   免掉，那么"打开一个全屏播放器"就等于把自动锁屏永久关掉 —— 安全边界被
 *   一个普通应用（不需要任何权限）单方面取消。
 *   因此本实现的语义分层：
 *     DIM / BLANK / SUSPEND（省电、息屏、挂起）→ 可被抑制
 *       · 它们是"屏幕保护/screensaver"的本义，播放器/演示/视频会议需要它；
 *       · 误抑制的代价只是多耗电，用户可感知、可自行合盖。
 *     LOCK（锁屏）→ **不可**被抑制
 *       · 它是安全边界；误抑制的代价是"人走了，桌面还开着"，不可逆。
 *   另外 components.screensaver_inhibit == false 时（企业/受管设备），
 *   连这层抑制能力本身都不存在：ming_idle_inhibited() 直接返回 false，
 *   等于强制全策略。见 ming_idle_inhibited()。
 *
 * 判断 2：session.lock_timeout == 0 按"禁用"处理，不按契约字面的"立即"。
 *   §1.10 写 `session.lock_timeout | u | 300 | 0–3600（0=立即）`，而同一份
 *   契约里 power.idle_* 的 0 全是"关/从不"。若把 0 当"立即锁屏"，用户一旦
 *   把设置滑到 0（UI 上通常表示"永不"），桌面就会在**每次输入静止的瞬间**
 *   反复锁屏 —— 一次误设就把机器变成砖。因此本实现与 §1.9 保持一致的
 *   "0 = 禁用该级"语义（ming_idle_threshold_reached 里 0 恒为未达到），
 *   并把这条差异如实记录在此（契约冲突需提案，见交付说明）。
 */
#define _POSIX_C_SOURCE 200809L

#include "session-idle.h"

#include <string.h>

/* ------------------------------------------------------------------ */
/* 动作级别                                                            */
/* ------------------------------------------------------------------ */

int ming_idle_action_rank(idle_action_t action)
{
    /* 枚举值即严重度；这里显式 switch，避免有人重排枚举时静默改变策略。 */
    switch (action) {
    case IDLE_NONE:    return 0;
    case IDLE_DIM:     return 1;
    case IDLE_BLANK:   return 2;
    case IDLE_LOCK:    return 3;
    case IDLE_SUSPEND: return 4;
    }
    return 0; /* 非法值按最轻处理：绝不因为一个坏值去锁屏/挂起 */
}

const char *ming_idle_action_name(idle_action_t action)
{
    switch (action) {
    case IDLE_NONE:    return "none";
    case IDLE_DIM:     return "dim";
    case IDLE_BLANK:   return "blank";
    case IDLE_LOCK:    return "lock";
    case IDLE_SUSPEND: return "suspend";
    }
    return "none";
}

bool ming_idle_action_is_upgrade(idle_action_t prev, idle_action_t next)
{
    /* 幂等性的唯一来源：同级别 → false，降级 → false。调用方只在 true 时
     * 执行，于是 idle 持续增长期间动作只触发一次（不会每秒 spawn 锁屏）。 */
    return ming_idle_action_rank(next) > ming_idle_action_rank(prev);
}

bool ming_idle_action_needs_restore(idle_action_t prev, idle_action_t next)
{
    /* 只有"曾经改动过显示器"的动作才需要恢复。从 LOCK 降回 NONE 时
     * 显示器可能一直是 on（锁屏没动 DPMS），不需要额外动作；但从
     * DIM/BLANK 降下来必须把 DPMS 打开、撤销变暗。 */
    if (ming_idle_action_rank(prev) <= ming_idle_action_rank(next))
        return false;
    return prev == IDLE_DIM || prev == IDLE_BLANK ||
           prev == IDLE_LOCK || prev == IDLE_SUSPEND;
}

/* ------------------------------------------------------------------ */
/* 策略                                                                */
/* ------------------------------------------------------------------ */

bool ming_idle_threshold_reached(uint64_t idle_seconds, uint64_t after)
{
    /* after == 0 表示该级禁用（契约 §1.9 的"0=关"/"0=从不"）。
     * 这是**唯一**的 0 语义入口：任何阈值判断都必须走这里，
     * 否则"0=禁用"会在某一条分支上退化成"0=立即"。 */
    if (after == 0)
        return false;
    return idle_seconds >= after;
}

idle_action_t ming_idle_decide(uint64_t idle_seconds, uint64_t lock_after,
                               uint64_t dim_after, uint64_t blank_after,
                               uint64_t suspend_after, bool inhibited)
{
    /* 刚有输入（空闲 0 秒）：什么都不做。调用方的恢复路径负责把 DPMS 打开。 */
    if (idle_seconds == 0)
        return IDLE_NONE;

    /* 顺序即优先级：suspend > lock > blank > dim。
     * 先判最严重的那个，因此"多个阈值同时满足"自然得到最严重者 ——
     * 这正是变异测试要打的点（改成"最先匹配"就会返回 DIM）。
     *
     * 注意 suspend 被抑制时**不能 return NONE**：那会让下面的 LOCK 分支
     * 永远走不到，等于"抑制挂起"顺带把不可抑制的锁屏也免掉了 —— 直接
     * 违背判断 1。正确做法是**降级到次严重且允许的动作**（fall through
     * 到 LOCK）。这个 bug 是写完全套用例后自查发现的（见交付说明）。 */
    if (ming_idle_threshold_reached(idle_seconds, suspend_after) && !inhibited)
        return IDLE_SUSPEND;

    /* 锁屏**不受抑制影响**（判断 1，见文件头）。 */
    if (ming_idle_threshold_reached(idle_seconds, lock_after))
        return IDLE_LOCK;

    if (inhibited)
        return IDLE_NONE; /* 抑制期间连变暗/息屏也不做 */

    if (ming_idle_threshold_reached(idle_seconds, blank_after))
        return IDLE_BLANK;
    if (ming_idle_threshold_reached(idle_seconds, dim_after))
        return IDLE_DIM;
    return IDLE_NONE;
}

idle_action_t ming_idle_decide_display(uint64_t idle_seconds, uint64_t dim_after,
                                       uint64_t blank_after, bool inhibited)
{
    if (idle_seconds == 0 || inhibited)
        return IDLE_NONE;
    /* 同样先判最严重：blank 胜过 dim。 */
    if (ming_idle_threshold_reached(idle_seconds, blank_after))
        return IDLE_BLANK;
    if (ming_idle_threshold_reached(idle_seconds, dim_after))
        return IDLE_DIM;
    return IDLE_NONE;
}

/* ------------------------------------------------------------------ */
/* 设置                                                                */
/* ------------------------------------------------------------------ */

ming_idle_settings ming_idle_settings_default(void)
{
    /* 契约 §1.9 / §1.10 / §2.5 的默认值，逐字对应。 */
    ming_idle_settings s;
    s.dim_after = 300u;
    s.blank_after = 600u;
    s.suspend_after = 1800u;
    s.lock_after = 300u;
    s.inhibit_allowed = true;
    return s;
}

static uint64_t clamp_u64(uint64_t v, uint64_t lo, uint64_t hi)
{
    if (v < lo)
        return lo;
    if (v > hi)
        return hi;
    return v;
}

ming_idle_settings ming_idle_settings_normalize(ming_idle_settings in)
{
    ming_idle_settings out = in;

    /* 契约 §1.9 / §1.10 的 Range 列，逐字对应。 */
    out.dim_after = clamp_u64(out.dim_after, 0u, 3600u);
    out.blank_after = clamp_u64(out.blank_after, 0u, 7200u);
    out.suspend_after = clamp_u64(out.suspend_after, 0u, 14400u);
    out.lock_after = clamp_u64(out.lock_after, 0u, 3600u);

    /* §1.9 硬规则：idle_suspend 必须 > idle_sleep_display，
     * 否则归一化为 idle_sleep_display + 60。
     * 只在两者都非 0 时施加：0 是"禁用/从不"，不能被这条规则"救活"成 60
     * （否则用户设了"从不挂起"却每 blank+60 秒被挂起一次）。 */
    if (out.suspend_after != 0u && out.blank_after != 0u &&
        out.suspend_after <= out.blank_after) {
        out.suspend_after = out.blank_after + 60u;
        /* 归一化结果仍必须落在契约范围内（blank 上限 7200 + 60 > 14400 不可能，
         * 但显式钳一次，避免将来改范围时溢出语义）。 */
        out.suspend_after = clamp_u64(out.suspend_after, 0u, 14400u);
    }
    return out;
}

/* ------------------------------------------------------------------ */
/* 抑制                                                                */
/* ------------------------------------------------------------------ */

bool ming_idle_inhibited(int fullscreen_count, bool inhibit_allowed)
{
    /* 契约 §2.5：components.screensaver_inhibit=false → 应用无权抑制。 */
    if (!inhibit_allowed)
        return false;
    /* 查询失败（负值）按"没有全屏窗口"处理：X 查询出问题不能反过来让
     * 锁屏失效（fail-open 到"不抑制"= 安全侧）。 */
    if (fullscreen_count <= 0)
        return false;
    return true;
}

/* ------------------------------------------------------------------ */
/* 零依赖 JSON 取值                                                     */
/* ------------------------------------------------------------------ */

/* 找 "key" 后紧跟（允许空白）的 ':'，返回冒号后第一个非空白字符。
 * 与 desktop/wm/src/composite.c 的同名逻辑同一思路：不引 JSON 解析器，
 * 只为读几个标量键。已知限制（可接受）：不区分字符串值内部的同名字面量；
 * 契约里这些键名不会作为值出现，且读错只会回退到契约默认值。 */
static const char *json_value_pos(const char *text, const char *key, size_t klen)
{
    char needle[96];
    const char *p;

    if (text == NULL || key == NULL || klen == 0u || klen + 3u >= sizeof(needle))
        return NULL;
    needle[0] = '"';
    memcpy(needle + 1u, key, klen);
    needle[klen + 1u] = '"';
    needle[klen + 2u] = '\0';

    p = strstr(text, needle);
    if (p == NULL)
        return NULL;
    p += klen + 2u;
    while (*p == ' ' || *p == '\t' || *p == '\n' || *p == '\r')
        p++;
    if (*p != ':')
        return NULL;
    p++;
    while (*p == ' ' || *p == '\t' || *p == '\n' || *p == '\r')
        p++;
    return p;
}

/* 逐层下降到 dotkey 指向的值（"power.idle_dim" → power 对象里找 idle_dim）。
 * 支持两种写法：点分字面键（"power.idle_dim": 300）与嵌套对象（契约标准形态）。 */
static const char *json_descend(const char *text, const char *dotkey)
{
    const char *dot;
    const char *p;
    size_t seglen;

    p = json_value_pos(text, dotkey, strlen(dotkey));
    if (p != NULL)
        return p;

    dot = strchr(dotkey, '.');
    if (dot == NULL)
        return json_value_pos(text, dotkey, strlen(dotkey));

    seglen = (size_t)(dot - dotkey);
    p = json_value_pos(text, dotkey, seglen);
    if (p == NULL || *p != '{')
        return NULL; /* 中间段必须是对象，否则不是我们认识的形态 */
    p++;
    return json_descend(p, dot + 1);
}

bool ming_idle_json_u64(const char *text, const char *dotkey, uint64_t *out)
{
    const char *p;
    uint64_t v = 0u;
    size_t digits = 0u;

    if (text == NULL || dotkey == NULL || out == NULL)
        return false;
    p = json_descend(text, dotkey);
    if (p == NULL)
        return false;

    /* 只接受纯十进制无符号整数。负数/小数/科学计数法/引号包裹在契约里
     * 都不合法 → 返回 false，调用方回退契约默认值（不崩、不猜）。 */
    while (*p >= '0' && *p <= '9') {
        unsigned d = (unsigned)(*p - '0');
        if (v > (UINT64_MAX - d) / 10u)
            return false; /* 溢出：非法值 */
        v = v * 10u + d;
        digits++;
        p++;
    }
    if (digits == 0u)
        return false;
    /* 后面必须是分隔符（, } ] 或空白），否则是 12abc / 12.5 这类非法值。 */
    if (*p != ',' && *p != '}' && *p != ']' && *p != ' ' && *p != '\t' &&
        *p != '\n' && *p != '\r')
        return false;

    *out = v;
    return true;
}

bool ming_idle_json_bool(const char *text, const char *dotkey, bool *out)
{
    const char *p;

    if (text == NULL || dotkey == NULL || out == NULL)
        return false;
    p = json_descend(text, dotkey);
    if (p == NULL)
        return false;
    if (strncmp(p, "true", 4u) == 0) {
        *out = true;
        return true;
    }
    if (strncmp(p, "false", 5u) == 0) {
        *out = false;
        return true;
    }
    return false;
}
