/* 职责：合盖 / 电源键 / 睡眠的**纯逻辑**单测（cmocka）。
 *
 *       覆盖 session-power-events.c 的全部决策：
 *         · Lock 信号 → LOCK（B22 的主路径：合盖必须锁屏）
 *         · 重复 Lock → 幂等（action=NONE，suppressed++）
 *         · 解锁后再次 Lock → 重新 LOCK（幂等标记必须能被复位）
 *         · PrepareForSleep(true) → LOCK（受 session.lock_on_suspend 控制）
 *         · PrepareForSleep(false) → NONE（唤醒不锁，也不清锁屏标记）
 *         · 未知信号 / PrepareForShutdown → 忽略
 *         · system bus 不可用 → 动作恒为 NONE，状态机其余部分不受影响
 *         · 锁屏失败 → D13 loginctl 兜底 + 清幂等标记（下次还能重试）
 *         · 电源键四档 + 缺省值 + 非法值 + ask 在 shell 不可用时降级为 NONE
 *         · D-Bus 成员名 → 信号种类的映射（逐字比较，不前缀匹配）
 *         · 零依赖 JSON 字符串取值
 *
 *       这些用例不依赖 D-Bus、不依赖 logind、不依赖真合盖 —— 真信号
 *       只有在真 systemd 机器上合盖才能验证（见交付说明的"必须真机"清单）。
 *
 * 契约：docs/design/ming-desktop-dbus-api.md §2.1 / §7.2 / §7.3
 *       docs/design/ming-desktop-config-schema.md §1.9 / §2.5
 * 状态：de-ming-2650 B22（合盖不锁屏）
 * 负责人：ming-session（会话总管）
 */
#define _POSIX_C_SOURCE 200809L

#include <setjmp.h>
#include <stdarg.h>
#include <stddef.h>
#include <stdbool.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>       /* struct timespec（电源键事件判据） */

#include <cmocka.h>

#include "session-power-events.h"

/* 统一的"已连上 system bus"的初态。 */
static void state_enabled(ming_power_state *st)
{
    ming_power_state_init(st);
    ming_power_set_enabled(st, true);
}

/* ================================================================== */
/* 一、Lock 信号（B22 主路径：合盖 → 立即锁屏）                         */
/* ================================================================== */

/* HandleLidSwitch=lock 时 logind 发 Session.Lock。收到就必须锁屏 ——
 * 这条用例就是 B22 缺陷的"回归钉子"：改成忽略它必须让整个套件红。 */
static void test_lock_signal_locks(void **state)
{
    (void)state;
    ming_power_state st;
    state_enabled(&st);

    ming_power_decision d = ming_power_decide(&st, MING_POWER_SIGNAL_LOCK, true);
    assert_int_equal(d.action, MING_POWER_ACTION_LOCK);
    assert_non_null(d.reason);
    assert_true(st.lock_requested);
    assert_int_equal(st.locks, 1u);
    assert_int_equal(st.suppressed, 0u);
}

/* 1 秒内连发多次（合盖抖动 / logind 重发）只能 spawn 一次 ming-lock。 */
static void test_lock_signal_duplicate_is_idempotent(void **state)
{
    (void)state;
    ming_power_state st;
    state_enabled(&st);

    assert_int_equal(ming_power_decide(&st, MING_POWER_SIGNAL_LOCK, true).action,
                     MING_POWER_ACTION_LOCK);
    for (int i = 0; i < 20; i++) {
        ming_power_decision d = ming_power_decide(&st, MING_POWER_SIGNAL_LOCK, true);
        assert_int_equal(d.action, MING_POWER_ACTION_NONE);
        assert_non_null(d.reason);
    }
    assert_int_equal(st.locks, 1u);
    assert_int_equal(st.suppressed, 20u);
}

/* 用户解锁（ming-lock 退出）后必须能再锁 —— 否则整个会话只锁一次。 */
static void test_lock_after_unlock_relocks(void **state)
{
    (void)state;
    ming_power_state st;
    state_enabled(&st);

    assert_int_equal(ming_power_decide(&st, MING_POWER_SIGNAL_LOCK, true).action,
                     MING_POWER_ACTION_LOCK);
    ming_power_notify_unlocked(&st);
    assert_false(st.lock_requested);
    assert_int_equal(ming_power_decide(&st, MING_POWER_SIGNAL_LOCK, true).action,
                     MING_POWER_ACTION_LOCK);
    assert_int_equal(st.locks, 2u);
}

/* ================================================================== */
/* 二、PrepareForSleep                                                 */
/* ================================================================== */

/* 契约 §7.3 步骤 3：睡眠前必须先锁屏（"带着未锁的屏幕休眠会泄露内容"）。 */
static void test_prepare_for_sleep_enter_locks(void **state)
{
    (void)state;
    ming_power_state st;
    state_enabled(&st);

    ming_power_decision d =
        ming_power_decide(&st, MING_POWER_SIGNAL_PREPARE_FOR_SLEEP_ENTER, true);
    assert_int_equal(d.action, MING_POWER_ACTION_LOCK);
    assert_true(st.sleeping);
    assert_true(st.lock_requested);
}

/* session.lock_on_suspend=false（契约 §2.5 的危险键）→ 不锁。
 * 但仍然要置 sleeping：否则唤醒时的 LEAVE 分支会被当成野信号。 */
static void test_prepare_for_sleep_enter_respects_lock_on_suspend(void **state)
{
    (void)state;
    ming_power_state st;
    state_enabled(&st);

    ming_power_decision d =
        ming_power_decide(&st, MING_POWER_SIGNAL_PREPARE_FOR_SLEEP_ENTER, false);
    assert_int_equal(d.action, MING_POWER_ACTION_NONE);
    assert_non_null(d.reason);
    assert_true(st.sleeping);
    assert_false(st.lock_requested);
    assert_int_equal(st.locks, 0u);
}

/* 已经锁着了（例如先合盖锁屏、再休眠）→ 睡眠前那次锁屏要求被吞掉。 */
static void test_prepare_for_sleep_enter_duplicate(void **state)
{
    (void)state;
    ming_power_state st;
    state_enabled(&st);

    assert_int_equal(ming_power_decide(&st, MING_POWER_SIGNAL_LOCK, true).action,
                     MING_POWER_ACTION_LOCK);
    ming_power_decision d =
        ming_power_decide(&st, MING_POWER_SIGNAL_PREPARE_FOR_SLEEP_ENTER, true);
    assert_int_equal(d.action, MING_POWER_ACTION_NONE);
    assert_int_equal(st.locks, 1u);
    assert_int_equal(st.suppressed, 1u);
}

/* 唤醒 → NONE（契约 §7.2：false 只做"重算拓扑/重置计时/刷新通知"）。 */
static void test_prepare_for_sleep_leave_no_lock(void **state)
{
    (void)state;
    ming_power_state st;
    state_enabled(&st);

    ming_power_decide(&st, MING_POWER_SIGNAL_PREPARE_FOR_SLEEP_ENTER, true);
    ming_power_decision d =
        ming_power_decide(&st, MING_POWER_SIGNAL_PREPARE_FOR_SLEEP_LEAVE, true);
    assert_int_equal(d.action, MING_POWER_ACTION_NONE);
    assert_false(st.sleeping);
}

/* 唤醒**不**清 lock_requested：唤醒后屏幕仍然是锁着的（§7.3 步骤 7），
 * 清了会让开盖瞬间再锁一次 = 自己锁自己。 */
static void test_wake_does_not_clear_lock_request(void **state)
{
    (void)state;
    ming_power_state st;
    state_enabled(&st);

    ming_power_decide(&st, MING_POWER_SIGNAL_LOCK, true);
    ming_power_decide(&st, MING_POWER_SIGNAL_PREPARE_FOR_SLEEP_LEAVE, true);
    assert_true(st.lock_requested);
    assert_int_equal(ming_power_decide(&st, MING_POWER_SIGNAL_LOCK, true).action,
                     MING_POWER_ACTION_NONE);
    assert_int_equal(st.locks, 1u);
}

/* ================================================================== */
/* 三、忽略类信号                                                      */
/* ================================================================== */

static void test_unknown_signal_ignored(void **state)
{
    (void)state;
    ming_power_state st;
    state_enabled(&st);

    ming_power_decision d = ming_power_decide(&st, MING_POWER_SIGNAL_UNKNOWN, true);
    assert_int_equal(d.action, MING_POWER_ACTION_NONE);
    assert_non_null(d.reason);
    assert_int_equal(st.locks, 0u);
    assert_false(st.lock_requested);
}

/* 关机/重启已由 logind 排定；屏幕马上就没了，锁屏反而挡住关机动画。 */
static void test_prepare_for_shutdown_ignored(void **state)
{
    (void)state;
    ming_power_state st;
    state_enabled(&st);

    ming_power_decision d =
        ming_power_decide(&st, MING_POWER_SIGNAL_PREPARE_FOR_SHUTDOWN, true);
    assert_int_equal(d.action, MING_POWER_ACTION_NONE);
    assert_int_equal(st.locks, 0u);
}

/* ================================================================== */
/* 四、D-Bus 不可用 → 功能停用，但不影响其它                            */
/* ================================================================== */

/* 容器/CI 里没有 system bus。此时即使适配层出 bug 把信号送进来，
 * 决策层也必须拒绝动作（防御性，不依赖适配层正确）。 */
static void test_dbus_unavailable_no_action(void **state)
{
    (void)state;
    ming_power_state st;
    ming_power_state_init(&st); /* enabled = false */

    assert_false(ming_power_available(&st));
    assert_int_equal(ming_power_decide(&st, MING_POWER_SIGNAL_LOCK, true).action,
                     MING_POWER_ACTION_NONE);
    assert_int_equal(
        ming_power_decide(&st, MING_POWER_SIGNAL_PREPARE_FOR_SLEEP_ENTER, true).action,
        MING_POWER_ACTION_NONE);
    assert_int_equal(st.locks, 0u);
}

/* 停用只影响"动作"，状态机其它字段（sleeping / 计数 / 幂等标记）照常维护：
 * 这样总线恢复后不需要重新初始化，也不会因为漏看一条信号而错位。 */
static void test_dbus_unavailable_keeps_state_machine(void **state)
{
    (void)state;
    ming_power_state st;
    ming_power_state_init(&st);

    ming_power_decide(&st, MING_POWER_SIGNAL_PREPARE_FOR_SLEEP_ENTER, true);
    assert_true(st.sleeping);          /* 状态机照常走 */
    assert_int_equal(st.locks, 0u);    /* 但没有任何动作 */
    ming_power_decide(&st, MING_POWER_SIGNAL_PREPARE_FOR_SLEEP_LEAVE, true);
    assert_false(st.sleeping);

    /* 重新连上总线后立刻可用（不需要重置）。 */
    ming_power_set_enabled(&st, true);
    assert_true(ming_power_available(&st));
    assert_int_equal(ming_power_decide(&st, MING_POWER_SIGNAL_LOCK, true).action,
                     MING_POWER_ACTION_LOCK);
}

/* ================================================================== */
/* 五、锁屏失败 → D13 兜底                                             */
/* ================================================================== */

/* do_lock() 起不来时绝不能静默：必须给出 loginctl 兜底，并计数。 */
static void test_lock_failed_uses_d13_fallback(void **state)
{
    (void)state;
    ming_power_state st;
    state_enabled(&st);

    ming_power_decide(&st, MING_POWER_SIGNAL_LOCK, true);
    ming_power_fallback fb = ming_power_lock_failed(&st);
    assert_int_equal(fb, MING_POWER_FALLBACK_LOGINCTL);
    assert_int_equal(st.failures, 1u);
}

/* 失败后必须清幂等标记：否则一次失败会让本会话永久无法再锁屏
 * （所有后续合盖都被当成"重复信号"吞掉），比不锁更糟。 */
static void test_lock_failed_clears_idempotency(void **state)
{
    (void)state;
    ming_power_state st;
    state_enabled(&st);

    ming_power_decide(&st, MING_POWER_SIGNAL_LOCK, true);
    ming_power_lock_failed(&st);
    assert_false(st.lock_requested);
    /* 下一次合盖必须重新尝试（而不是 duplicate）。 */
    assert_int_equal(ming_power_decide(&st, MING_POWER_SIGNAL_LOCK, true).action,
                     MING_POWER_ACTION_LOCK);
    assert_int_equal(st.locks, 2u);
}

/* 连续失败：每次都要给兜底（不是"只兜第一次"）。 */
static void test_lock_failed_twice_keeps_fallback(void **state)
{
    (void)state;
    ming_power_state st;
    state_enabled(&st);

    for (int i = 0; i < 2; i++) {
        ming_power_decide(&st, MING_POWER_SIGNAL_LOCK, true);
        assert_int_equal(ming_power_lock_failed(&st), MING_POWER_FALLBACK_LOGINCTL);
    }
    assert_int_equal(st.failures, 2u);
}

/* ================================================================== */
/* 六、电源键                                                          */
/* ================================================================== */

static void test_power_key_ask(void **state)
{
    (void)state;
    assert_int_equal(ming_power_key_decide("ask"), MING_POWER_KEY_ASK);
}

static void test_power_key_suspend(void **state)
{
    (void)state;
    assert_int_equal(ming_power_key_decide("suspend"), MING_POWER_KEY_SUSPEND);
}

static void test_power_key_shutdown(void **state)
{
    (void)state;
    assert_int_equal(ming_power_key_decide("shutdown"), MING_POWER_KEY_SHUTDOWN);
}

static void test_power_key_nothing(void **state)
{
    (void)state;
    assert_int_equal(ming_power_key_decide("nothing"), MING_POWER_KEY_NONE);
}

/* 缺键 / 空串 → 契约默认值 "ask"。 */
static void test_power_key_default_is_ask(void **state)
{
    (void)state;
    assert_int_equal(ming_power_key_decide(NULL), MING_POWER_KEY_ASK);
    assert_int_equal(ming_power_key_decide(""), MING_POWER_KEY_ASK);
}

/* 非法值**绝不能**退化成 shutdown（那就把"防误触"变成了"必误触"）。 */
static void test_power_key_invalid_is_ask_not_shutdown(void **state)
{
    (void)state;
    ming_power_key_action a = ming_power_key_decide("poweroff");
    assert_int_equal(a, MING_POWER_KEY_ASK);
    assert_int_not_equal(a, MING_POWER_KEY_SHUTDOWN);
    assert_int_equal(ming_power_key_decide("ASK"), MING_POWER_KEY_ASK); /* 大小写敏感 → 默认 */
}

/* shell 不可用（M2 还没有 os.ming.Shell1）→ ask 降级为 NONE，
 * **不是**降级为 shutdown。 */
static void test_power_key_ask_degrades_to_none(void **state)
{
    (void)state;
    assert_int_equal(ming_power_key_degrade(MING_POWER_KEY_ASK, false),
                     MING_POWER_KEY_NONE);
    assert_int_equal(ming_power_key_degrade(MING_POWER_KEY_ASK, true),
                     MING_POWER_KEY_ASK);
}

/* 其余三档与 shell 无关：shell 挂了不该影响 suspend/shutdown/nothing。 */
static void test_power_key_other_actions_ignore_shell(void **state)
{
    (void)state;
    assert_int_equal(ming_power_key_degrade(MING_POWER_KEY_SUSPEND, false),
                     MING_POWER_KEY_SUSPEND);
    assert_int_equal(ming_power_key_degrade(MING_POWER_KEY_SHUTDOWN, false),
                     MING_POWER_KEY_SHUTDOWN);
    assert_int_equal(ming_power_key_degrade(MING_POWER_KEY_NONE, false),
                     MING_POWER_KEY_NONE);
}

/* 动作名与设置字符串必须是契约 §1.9 的那四个词（日志与配置对得上）。 */
static void test_power_key_names(void **state)
{
    (void)state;
    assert_string_equal(ming_power_key_action_name(MING_POWER_KEY_ASK), "ask");
    assert_string_equal(ming_power_key_action_name(MING_POWER_KEY_SUSPEND), "suspend");
    assert_string_equal(ming_power_key_action_name(MING_POWER_KEY_SHUTDOWN), "shutdown");
    assert_string_equal(ming_power_key_action_name(MING_POWER_KEY_NONE), "nothing");
    assert_string_equal(ming_power_key_setting_name(MING_POWER_KEY_ASK), "ask");
}

/* ================================================================== */
/* 七、D-Bus 成员名映射                                               */
/* ================================================================== */

static void test_signal_from_member(void **state)
{
    (void)state;
    assert_int_equal(ming_power_signal_from_member("Lock", false),
                     MING_POWER_SIGNAL_LOCK);
    assert_int_equal(ming_power_signal_from_member("PrepareForSleep", true),
                     MING_POWER_SIGNAL_PREPARE_FOR_SLEEP_ENTER);
    assert_int_equal(ming_power_signal_from_member("PrepareForSleep", false),
                     MING_POWER_SIGNAL_PREPARE_FOR_SLEEP_LEAVE);
    assert_int_equal(ming_power_signal_from_member("PrepareForShutdown", true),
                     MING_POWER_SIGNAL_PREPARE_FOR_SHUTDOWN);
    assert_int_equal(ming_power_signal_from_member(NULL, false),
                     MING_POWER_SIGNAL_UNKNOWN);
    assert_int_equal(ming_power_signal_from_member("", false),
                     MING_POWER_SIGNAL_UNKNOWN);
}

/* 逐字比较、**不做前缀匹配**：logind 还有 Unlock / LockSessions 等相似成员。
 * 把 Unlock 误判成 Lock 会让"用户主动解锁"变成"立刻再锁"—— 死循环。 */
static void test_signal_member_not_prefix_matched(void **state)
{
    (void)state;
    assert_int_equal(ming_power_signal_from_member("Unlock", false),
                     MING_POWER_SIGNAL_UNKNOWN);
    assert_int_equal(ming_power_signal_from_member("LockSessions", false),
                     MING_POWER_SIGNAL_UNKNOWN);
    assert_int_equal(ming_power_signal_from_member("Lock ", false),
                     MING_POWER_SIGNAL_UNKNOWN);
}

static void test_names_never_null(void **state)
{
    (void)state;
    const ming_power_signal sigs[] = {
        MING_POWER_SIGNAL_UNKNOWN, MING_POWER_SIGNAL_LOCK,
        MING_POWER_SIGNAL_PREPARE_FOR_SLEEP_ENTER,
        MING_POWER_SIGNAL_PREPARE_FOR_SLEEP_LEAVE,
        MING_POWER_SIGNAL_PREPARE_FOR_SHUTDOWN,
    };
    for (size_t i = 0; i < sizeof(sigs) / sizeof(sigs[0]); i++)
        assert_non_null(ming_power_signal_name(sigs[i]));
    assert_string_equal(ming_power_signal_name(MING_POWER_SIGNAL_LOCK), "lock");
    assert_string_equal(ming_power_signal_name(MING_POWER_SIGNAL_UNKNOWN), "unknown");
    assert_string_equal(ming_power_action_name(MING_POWER_ACTION_LOCK), "lock");
    assert_string_equal(ming_power_action_name(MING_POWER_ACTION_NONE), "none");
    assert_non_null(ming_power_fallback_name(MING_POWER_FALLBACK_LOGINCTL));
}

/* ================================================================== */
/* 八、零依赖 JSON 取值                                               */
/* ================================================================== */

static void test_json_str_dotted(void **state)
{
    (void)state;
    char out[16] = "";
    const char *text = "{\"power.power_key\": \"suspend\", \"a\": 1}";
    assert_true(ming_power_json_str(text, "power.power_key", out, sizeof(out)));
    assert_string_equal(out, "suspend");
}

static void test_json_str_nested(void **state)
{
    (void)state;
    char out[16] = "";
    const char *text = "{\"power\": {\"power_key\": \"shutdown\"}, \"x\": true}";
    assert_true(ming_power_json_str(text, "power.power_key", out, sizeof(out)));
    assert_string_equal(out, "shutdown");
}

static void test_json_str_missing_or_invalid(void **state)
{
    (void)state;
    char out[16] = "";
    assert_false(ming_power_json_str("{\"power\": {}}", "power.power_key", out,
                                     sizeof(out)));
    assert_false(ming_power_json_str(NULL, "power.power_key", out, sizeof(out)));
    /* 非字符串（数字）→ false，调用方回退契约默认值 */
    assert_false(ming_power_json_str("{\"power.power_key\": 3}", "power.power_key",
                                     out, sizeof(out)));
    /* 超长（截断会得到半个单词）→ false */
    assert_false(ming_power_json_str("{\"power.power_key\": \"nothing-very-long\"}",
                                     "power.power_key", out, sizeof(out)));
}

/* ================================================================== */
/* 九、端到端（纯逻辑层内）：一次完整的合盖-解锁-再合盖                 */
/* ================================================================== */

static void test_full_lid_cycle(void **state)
{
    (void)state;
    ming_power_state st;
    state_enabled(&st);

    /* 合盖 1 */
    assert_int_equal(ming_power_decide(&st, MING_POWER_SIGNAL_LOCK, true).action,
                     MING_POWER_ACTION_LOCK);
    /* 合盖抖动，重复信号 */
    assert_int_equal(ming_power_decide(&st, MING_POWER_SIGNAL_LOCK, true).action,
                     MING_POWER_ACTION_NONE);
    /* 用户解锁 */
    ming_power_notify_unlocked(&st);
    /* 合盖 2 */
    assert_int_equal(ming_power_decide(&st, MING_POWER_SIGNAL_LOCK, true).action,
                     MING_POWER_ACTION_LOCK);
    /* 锁屏进程起不来 → D13 */
    assert_int_equal(ming_power_lock_failed(&st), MING_POWER_FALLBACK_LOGINCTL);
    /* 修好后下一次合盖仍然能锁 */
    assert_int_equal(ming_power_decide(&st, MING_POWER_SIGNAL_LOCK, true).action,
                     MING_POWER_ACTION_LOCK);
    assert_int_equal(st.locks, 3u);
    assert_int_equal(st.suppressed, 1u);
    assert_int_equal(st.failures, 1u);
}

/* ================================================================== */
/* 十、电源键事件文件：该不该消费（de-ming-2650）                        */
/* ================================================================== */

/* 第一次见到合法事件文件（never consumed）→ 消费。 */
static void test_key_consume_first_valid(void **state)
{
    (void)state;
    struct timespec cur = { 1000, 5 };
    ming_power_key_seen prev = { { 0, 0 }, false };
    assert_true(ming_power_key_should_consume(&prev, &cur, true, true));
}

/* 同一 mtime 已消费过 → 不重复消费（同一事件不能触发两次 suspend/shutdown）。 */
static void test_key_consume_same_mtime_not_twice(void **state)
{
    (void)state;
    struct timespec cur = { 1000, 5 };
    ming_power_key_seen prev = { { 1000, 5 }, true };
    assert_false(ming_power_key_should_consume(&prev, &cur, true, true));
}

/* mtime 变了（新按键）→ 消费。秒和纳秒任一变化都算新事件。 */
static void test_key_consume_new_mtime(void **state)
{
    (void)state;
    ming_power_key_seen prev = { { 1000, 5 }, true };
    struct timespec later_sec = { 1001, 5 };
    struct timespec later_nsec = { 1000, 6 };
    assert_true(ming_power_key_should_consume(&prev, &later_sec, true, true));
    assert_true(ming_power_key_should_consume(&prev, &later_nsec, true, true));
}

/* 父目录不可信（非 root 属主 / 组或其他可写）→ 拒绝，哪怕 mtime 是新的。 */
static void test_key_consume_untrusted_dir(void **state)
{
    (void)state;
    struct timespec cur = { 2000, 0 };
    ming_power_key_seen prev = { { 1000, 5 }, true };
    assert_false(ming_power_key_should_consume(&prev, &cur, false, true));
    ming_power_key_seen none = { { 0, 0 }, false };
    assert_false(ming_power_key_should_consume(&none, &cur, false, true));
}

/* 尺寸非法（0 字节 / 超过 64 字节上限）→ 拒绝。 */
static void test_key_consume_bad_size(void **state)
{
    (void)state;
    struct timespec cur = { 3000, 0 };
    ming_power_key_seen prev = { { 1000, 5 }, true };
    assert_false(ming_power_key_should_consume(&prev, &cur, true, false));
    ming_power_key_seen none = { { 0, 0 }, false };
    assert_false(ming_power_key_should_consume(&none, &cur, true, false));
}

/* 空指针防御：调用方不该崩（prev/cur 任一为 NULL → 拒绝）。 */
static void test_key_consume_null_args(void **state)
{
    (void)state;
    struct timespec cur = { 1000, 5 };
    ming_power_key_seen prev = { { 0, 0 }, false };
    assert_false(ming_power_key_should_consume(NULL, &cur, true, true));
    assert_false(ming_power_key_should_consume(&prev, NULL, true, true));
}

/* 被拒的坏文件**不得**更新"已消费"身份：修好之后（新 mtime）仍可消费。
 * 这里验证判据本身不吞合法事件：目录可信恢复 + 新 mtime → true。 */
static void test_key_consume_reject_keeps_state(void **state)
{
    (void)state;
    struct timespec bad = { 4000, 0 };
    ming_power_key_seen prev = { { 1000, 5 }, true };
    assert_false(ming_power_key_should_consume(&prev, &bad, false, true));
    /* 写入者修好目录（仍是新 mtime）→ 必须能消费，不能被卡死。 */
    struct timespec fixed = { 5000, 0 };
    assert_true(ming_power_key_should_consume(&prev, &fixed, true, true));
}

/* 硬约束（de-ming-2650）：ASK + shell 不可用 → 绝不是 SHUTDOWN。
 * M2 没有 Shell1 通道，会话侧只能不动作（degrade 成 NONE）+ 留痕。 */
static void test_key_ask_without_shell_is_not_shutdown(void **state)
{
    (void)state;
    ming_power_key_action a = ming_power_key_degrade(MING_POWER_KEY_ASK, false);
    assert_int_equal(a, MING_POWER_KEY_NONE);
    assert_int_not_equal(a, MING_POWER_KEY_SHUTDOWN);
    assert_int_not_equal(a, MING_POWER_KEY_SUSPEND);
    /* 事件驱动路径的完整决策链（与 power_events_tick 相同的两次调用）：
     * 设置缺失 → 默认 ask → 无 shell → NONE，仍然不是 shutdown。 */
    ming_power_key_action full =
        ming_power_key_degrade(ming_power_key_decide(NULL), false);
    assert_int_equal(full, MING_POWER_KEY_NONE);
    assert_int_not_equal(full, MING_POWER_KEY_SHUTDOWN);
}

/* 设置 = shutdown 时事件驱动路径仍然直接 shutdown（不被去重挡住）：
 * should_consume 对新事件放行，decide 保真。 */
static void test_key_shutdown_setting_passes_through(void **state)
{
    (void)state;
    struct timespec cur = { 6000, 0 };
    ming_power_key_seen prev = { { 5000, 0 }, true };
    assert_true(ming_power_key_should_consume(&prev, &cur, true, true));
    assert_int_equal(ming_power_key_decide("shutdown"), MING_POWER_KEY_SHUTDOWN);
    assert_int_equal(ming_power_key_degrade(MING_POWER_KEY_SHUTDOWN, false),
                     MING_POWER_KEY_SHUTDOWN);
}

int main(void)
{
    const struct CMUnitTest tests[] = {
        /* 一、Lock 信号 */
        cmocka_unit_test(test_lock_signal_locks),
        cmocka_unit_test(test_lock_signal_duplicate_is_idempotent),
        cmocka_unit_test(test_lock_after_unlock_relocks),
        /* 二、PrepareForSleep */
        cmocka_unit_test(test_prepare_for_sleep_enter_locks),
        cmocka_unit_test(test_prepare_for_sleep_enter_respects_lock_on_suspend),
        cmocka_unit_test(test_prepare_for_sleep_enter_duplicate),
        cmocka_unit_test(test_prepare_for_sleep_leave_no_lock),
        cmocka_unit_test(test_wake_does_not_clear_lock_request),
        /* 三、忽略类 */
        cmocka_unit_test(test_unknown_signal_ignored),
        cmocka_unit_test(test_prepare_for_shutdown_ignored),
        /* 四、总线不可用 */
        cmocka_unit_test(test_dbus_unavailable_no_action),
        cmocka_unit_test(test_dbus_unavailable_keeps_state_machine),
        /* 五、失败兜底 */
        cmocka_unit_test(test_lock_failed_uses_d13_fallback),
        cmocka_unit_test(test_lock_failed_clears_idempotency),
        cmocka_unit_test(test_lock_failed_twice_keeps_fallback),
        /* 六、电源键 */
        cmocka_unit_test(test_power_key_ask),
        cmocka_unit_test(test_power_key_suspend),
        cmocka_unit_test(test_power_key_shutdown),
        cmocka_unit_test(test_power_key_nothing),
        cmocka_unit_test(test_power_key_default_is_ask),
        cmocka_unit_test(test_power_key_invalid_is_ask_not_shutdown),
        cmocka_unit_test(test_power_key_ask_degrades_to_none),
        cmocka_unit_test(test_power_key_other_actions_ignore_shell),
        cmocka_unit_test(test_power_key_names),
        /* 七、成员名映射 */
        cmocka_unit_test(test_signal_from_member),
        cmocka_unit_test(test_signal_member_not_prefix_matched),
        cmocka_unit_test(test_names_never_null),
        /* 八、JSON */
        cmocka_unit_test(test_json_str_dotted),
        cmocka_unit_test(test_json_str_nested),
        cmocka_unit_test(test_json_str_missing_or_invalid),
        /* 九、端到端 */
        cmocka_unit_test(test_full_lid_cycle),
        /* 十、电源键事件文件（de-ming-2650） */
        cmocka_unit_test(test_key_consume_first_valid),
        cmocka_unit_test(test_key_consume_same_mtime_not_twice),
        cmocka_unit_test(test_key_consume_new_mtime),
        cmocka_unit_test(test_key_consume_untrusted_dir),
        cmocka_unit_test(test_key_consume_bad_size),
        cmocka_unit_test(test_key_consume_null_args),
        cmocka_unit_test(test_key_consume_reject_keeps_state),
        cmocka_unit_test(test_key_ask_without_shell_is_not_shutdown),
        cmocka_unit_test(test_key_shutdown_setting_passes_through),
    };
    return cmocka_run_group_tests(tests, NULL, NULL);
}
