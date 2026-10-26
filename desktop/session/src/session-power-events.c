/* 职责：合盖 / 电源键 / 睡眠的纯逻辑实现（无 D-Bus、无 libsystemd、无 IO）。
 *       每条规则都在 tests/test-power-events.c 里有离线用例。
 *
 * 契约：docs/design/ming-desktop-dbus-api.md §2.1 / §7.2 / §7.3
 *       docs/design/ming-desktop-config-schema.md §1.9 / §1.10
 * 状态：de-ming-2650 B22（合盖不锁屏）
 * 负责人：ming-session（会话总管）
 */
#include "session-power-events.h"

#include <string.h>

/* ================================================================== */
/* 一、信号分类                                                        */
/* ================================================================== */

ming_power_signal ming_power_signal_from_member(const char *member, bool bool_arg)
{
    if (member == NULL)
        return MING_POWER_SIGNAL_UNKNOWN;

    /* 逐字比较，**不做前缀匹配**：logind 还有 LockSessions / Unlock 等
     * 相似成员，前缀匹配会把它们误当成我们要的（Unlock 尤其危险 ——
     * 它是"要求解锁"，绝不能被当成 Lock）。 */
    if (strcmp(member, "Lock") == 0)
        return MING_POWER_SIGNAL_LOCK;
    if (strcmp(member, "PrepareForSleep") == 0) {
        /* true = 即将睡眠（契约 §7.2）；false = 已唤醒。
         * 两者的决策完全不同，所以在这里就分开，决策层不必再看 bool。 */
        return bool_arg ? MING_POWER_SIGNAL_PREPARE_FOR_SLEEP_ENTER
                        : MING_POWER_SIGNAL_PREPARE_FOR_SLEEP_LEAVE;
    }
    if (strcmp(member, "PrepareForShutdown") == 0)
        return MING_POWER_SIGNAL_PREPARE_FOR_SHUTDOWN;

    return MING_POWER_SIGNAL_UNKNOWN;
}

const char *ming_power_signal_name(ming_power_signal sig)
{
    switch (sig) {
    case MING_POWER_SIGNAL_LOCK:
        return "lock";
    case MING_POWER_SIGNAL_PREPARE_FOR_SLEEP_ENTER:
        return "prepare-for-sleep-enter";
    case MING_POWER_SIGNAL_PREPARE_FOR_SLEEP_LEAVE:
        return "prepare-for-sleep-leave";
    case MING_POWER_SIGNAL_PREPARE_FOR_SHUTDOWN:
        return "prepare-for-shutdown";
    case MING_POWER_SIGNAL_UNKNOWN:
        break;
    }
    return "unknown";
}

const char *ming_power_action_name(ming_power_action action)
{
    switch (action) {
    case MING_POWER_ACTION_LOCK:
        return "lock";
    case MING_POWER_ACTION_NONE:
        break;
    }
    return "none";
}

const char *ming_power_fallback_name(ming_power_fallback fb)
{
    switch (fb) {
    case MING_POWER_FALLBACK_LOGINCTL:
        return "loginctl-lock-session";
    case MING_POWER_FALLBACK_NONE:
        break;
    }
    return "none";
}

/* ================================================================== */
/* 二、状态                                                            */
/* ================================================================== */

void ming_power_state_init(ming_power_state *st)
{
    if (st == NULL)
        return;
    st->enabled = false;
    st->lock_requested = false;
    st->sleeping = false;
    st->locks = 0u;
    st->suppressed = 0u;
    st->failures = 0u;
}

void ming_power_set_enabled(ming_power_state *st, bool enabled)
{
    if (st == NULL)
        return;
    st->enabled = enabled;
    /* 停用时**不**清 lock_requested：总线断了不代表屏幕已经解锁。
     * 反过来清会让"总线抖动 → 用户重新解锁 → 再合盖"这条路径下多锁一次
     * （多锁是安全的，但会 spawn 两个 ming-lock 抢 X grab，是新的 bug）。
     * 真正的复位只有一个入口：ming_power_notify_unlocked()。 */
}

bool ming_power_available(const ming_power_state *st)
{
    return st != NULL && st->enabled;
}

/* ================================================================== */
/* 三、核心决策                                                        */
/* ================================================================== */

/* 一个"锁屏要求"被接受：置标记、计数。 */
static ming_power_decision accept_lock(ming_power_state *st, const char *reason)
{
    st->lock_requested = true;
    st->locks++;
    ming_power_decision d = { MING_POWER_ACTION_LOCK, reason };
    return d;
}

/* 一个"锁屏要求"被幂等吞掉。 */
static ming_power_decision suppress_lock(ming_power_state *st, const char *reason)
{
    st->suppressed++;
    ming_power_decision d = { MING_POWER_ACTION_NONE, reason };
    return d;
}

static ming_power_decision ignore(const char *reason)
{
    ming_power_decision d = { MING_POWER_ACTION_NONE, reason };
    return d;
}

ming_power_decision ming_power_decide(ming_power_state *st, ming_power_signal sig,
                                      bool lock_on_suspend)
{
    if (st == NULL)
        return ignore("no-state");

    switch (sig) {
    case MING_POWER_SIGNAL_LOCK:
        /* 契约 §7.2：logind 的 `Lock` 信号 = 外部（loginctl lock-session /
         * 合盖 / 电源键）要求锁屏。这是 B22 的**主路径**：
         * HandleLidSwitch=lock 让 logind 在合盖时发它。 */
        if (!st->enabled)
            return ignore("logind-unavailable");
        if (st->lock_requested)
            return suppress_lock(st, "duplicate-lock-signal");
        return accept_lock(st, "lock-signal");

    case MING_POWER_SIGNAL_PREPARE_FOR_SLEEP_ENTER:
        /* 契约 §7.3 步骤 3：休眠前必须先锁屏（"带着未锁的屏幕休眠会泄露
         * 内容"）。这里不是**发起**休眠，是 logind 已经决定要睡了 ——
         * 我们只把"睡之前屏幕必须是锁的"这条落实。
         * 注意即使 lock_on_suspend=false 也要置 sleeping：状态机要知道
         * 现在在睡眠中，否则唤醒时的 LEAVE 分支会以为是野信号。 */
        st->sleeping = true;
        if (!st->enabled)
            return ignore("logind-unavailable");
        if (!lock_on_suspend)
            return ignore("lock-on-suspend-disabled");
        if (st->lock_requested)
            return suppress_lock(st, "duplicate-prepare-for-sleep");
        return accept_lock(st, "prepare-for-sleep");

    case MING_POWER_SIGNAL_PREPARE_FOR_SLEEP_LEAVE:
        /* 契约 §7.2：false = 已唤醒 → "重算拓扑、重置计时、刷新通知"。
         * 这三件事都不是锁屏，所以动作是 NONE。
         * **不清 lock_requested**：唤醒后屏幕仍然是锁着的（§7.3 步骤 7
         * "恢复锁屏层"），清了会让开盖后立刻再锁一次 = 自己锁自己。 */
        st->sleeping = false;
        return ignore("wake-no-lock");

    case MING_POWER_SIGNAL_PREPARE_FOR_SHUTDOWN:
        /* 关机/重启已由 logind 排定，会话侧无事可做；记一条日志即可
         * （不锁屏：屏幕马上就没了，锁屏反而会挡住关机动画）。 */
        return ignore("prepare-for-shutdown");

    case MING_POWER_SIGNAL_UNKNOWN:
        break;
    }
    /* 不认识的信号一律忽略 —— 不猜、不"顺手锁一下"。
     * 猜错的代价是"用户正在看视频时屏幕被锁"，比漏一次更糟。 */
    return ignore("unknown-signal");
}

void ming_power_notify_unlocked(ming_power_state *st)
{
    if (st == NULL)
        return;
    st->lock_requested = false;
}

ming_power_fallback ming_power_lock_failed(ming_power_state *st)
{
    if (st != NULL) {
        st->failures++;
        /* 必须清：幂等标记会把后续所有合盖都吞成 duplicate，等于一次
         * 失败就让本会话永久不锁屏 —— 那比不锁更糟（用户以为修好了）。 */
        st->lock_requested = false;
    }
    /* 恒为 LOGINCTL：do_lock() 这条路断了，loginctl 是另一条独立的路
     * （它自己走 system bus 调 Session.Lock()）。调用方在 loginctl 也
     * 失败时记 event=lid-lock-failed 的第二条 detail。 */
    return MING_POWER_FALLBACK_LOGINCTL;
}

/* ================================================================== */
/* 四、电源键                                                          */
/* ================================================================== */

ming_power_key_action ming_power_key_decide(const char *setting)
{
    if (setting == NULL || setting[0] == '\0')
        return MING_POWER_KEY_ASK; /* 契约 §1.9 默认值 */

    if (strcmp(setting, "nothing") == 0)
        return MING_POWER_KEY_NONE;
    if (strcmp(setting, "suspend") == 0)
        return MING_POWER_KEY_SUSPEND;
    if (strcmp(setting, "shutdown") == 0)
        return MING_POWER_KEY_SHUTDOWN;
    if (strcmp(setting, "ask") == 0)
        return MING_POWER_KEY_ASK;

    /* 未知值 → 契约默认值 ask。绝不退化成 shutdown（见头文件说明）。 */
    return MING_POWER_KEY_ASK;
}

ming_power_key_action ming_power_key_degrade(ming_power_key_action action,
                                             bool shell_available)
{
    if (action == MING_POWER_KEY_ASK && !shell_available)
        return MING_POWER_KEY_NONE; /* 宁可电源键不响应，也不误关机 */
    return action;
}

const char *ming_power_key_action_name(ming_power_key_action action)
{
    switch (action) {
    case MING_POWER_KEY_ASK:
        return "ask";
    case MING_POWER_KEY_SUSPEND:
        return "suspend";
    case MING_POWER_KEY_SHUTDOWN:
        return "shutdown";
    case MING_POWER_KEY_NONE:
        break;
    }
    return "nothing";
}

const char *ming_power_key_setting_name(ming_power_key_action action)
{
    /* 动作名与设置字符串逐字相同（schema §1.9 的四档），
     * 但保留独立函数：以后 schema 加档位时两者会分叉。 */
    return ming_power_key_action_name(action);
}

/* ================================================================== */
/* 五、零依赖 JSON 取值（字符串键）                                     */
/* ================================================================== */

/* 找 "key" : 之后的值起点。与 session-idle.c 的 json_value_pos 同一套
 * 规则（扁平扫描 + 必须紧邻冒号），但只用于本模块，避免跨模块链接依赖。 */
static const char *power_json_value_pos(const char *text, const char *key,
                                        size_t klen)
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

/* 逐层下降到 dotkey（支持 "power.power_key" 点分字面键与嵌套对象两种形态）。 */
static const char *power_json_descend(const char *text, const char *dotkey)
{
    const char *dot;
    const char *p;
    size_t seglen;

    p = power_json_value_pos(text, dotkey, strlen(dotkey));
    if (p != NULL)
        return p;

    dot = strchr(dotkey, '.');
    if (dot == NULL)
        return power_json_value_pos(text, dotkey, strlen(dotkey));

    seglen = (size_t)(dot - dotkey);
    p = power_json_value_pos(text, dotkey, seglen);
    if (p == NULL || *p != '{')
        return NULL; /* 中间段必须是对象，否则不是我们认识的形态 */
    p++;
    return power_json_descend(p, dot + 1);
}

bool ming_power_json_str(const char *text, const char *dotkey,
                         char *out, size_t out_len)
{
    const char *p;
    size_t n = 0u;

    if (text == NULL || dotkey == NULL || out == NULL || out_len == 0u)
        return false;
    p = power_json_descend(text, dotkey);
    if (p == NULL)
        return false;
    if (*p != '"')
        return false; /* 不是字符串（数字/布尔/对象）→ 非法值，回退默认 */

    p++;
    while (*p != '\0' && *p != '"') {
        /* 只处理无需转义的字符；遇到 '\\' 直接判非法（契约里这四档值
         * 都是纯 ASCII 单词，出现转义说明配置被手改坏了）。 */
        if (*p == '\\')
            return false;
        if (n + 1u >= out_len)
            return false; /* 超长：非法值，不截断（截断会得到半个单词） */
        out[n++] = *p++;
    }
    if (*p != '"')
        return false; /* 没闭合的字符串 */
    out[n] = '\0';
    return true;
}

/* ================================================================== */
/* 六、电源键事件文件：该不该消费（de-ming-2650）                        */
/* ================================================================== */

bool ming_power_key_should_consume(const ming_power_key_seen *prev,
                                   const struct timespec *cur_mtime,
                                   bool dir_ok, bool size_ok)
{
    if (!dir_ok || !size_ok)
        return false;
    if (prev == NULL || cur_mtime == NULL)
        return false;
    if (!prev->have)
        return true; /* 第一次见到合法事件文件 */
    /* timespec 逐字段比较：任一不同 = 新事件。 */
    if (cur_mtime->tv_sec != prev->mtime.tv_sec)
        return true;
    return cur_mtime->tv_nsec != prev->mtime.tv_nsec;
}
