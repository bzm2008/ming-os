/* 职责：ming-session 纯逻辑单测（cmocka）。覆盖：
 *       - 组件表完整性 / 命名查找 / 别名
 *       - 启动顺序决策（settings 必须最先；wm 先于 shell；通知守护最后注册）
 *       - 就绪探测决策（settings 超时→继续；wm/shell 超时→重试一次→降级）
 *       - 降级矩阵 D1..D4（关键组件失败 vs 可选组件失败）
 *       - 监督循环决策与退避策略（1s..16s 封顶、连续崩溃阈值、放弃条件）
 *       这些用例不依赖真进程、不依赖 X。
 * 契约：docs/design/ming-desktop-ipc-summary.md §3/§4
 * 状态：M2 实现
 */
#include <setjmp.h>
#include <stdarg.h>
#include <stddef.h>
#include <string.h>

#include <cmocka.h>

#include "session-launch.h"

/* ------------------------------------------------------------------ */
/* 组件表                                                              */
/* ------------------------------------------------------------------ */

static void test_component_table_size(void **state)
{
    (void)state;
    size_t n = 0;
    const ming_component_spec *t = ming_component_table(&n);
    assert_non_null(t);
    assert_int_equal((int)n, (int)COMP_COUNT);
    /* 当前 13 项：settings, wm, shell, store, updated, notifications,
     * input-method, audio, power, read-aloud（care.read_aloud）, oobe,
     * restore, startup-apps。read-aloud 是后续加入的可选组件。 */
    assert_int_equal(n, 13);
}

static void test_component_lookup_by_name(void **state)
{
    (void)state;
    assert_non_null(ming_component_by_name("settings"));
    assert_non_null(ming_component_by_name("wm"));
    assert_non_null(ming_component_by_name("shell"));
    assert_null(ming_component_by_name("dock"));      /* 别名在 IPC 层处理 */
    assert_null(ming_component_by_name("topbar"));
    assert_null(ming_component_by_name("nonexistent"));
    assert_null(ming_component_by_name(NULL));
}

static void test_component_criticality(void **state)
{
    (void)state;
    const ming_component_spec *t = ming_component_table(NULL);
    /* 关键组件：settings / wm / shell（失败会降级但必须有专门决策）。 */
    assert_true(t[COMP_SETTINGS].critical);
    assert_true(t[COMP_WM].critical);
    assert_true(t[COMP_SHELL].critical);
    /* 可选组件：store / updated / 通知 / 输入法 / 音频 / 电源 / OOBE。 */
    assert_false(t[COMP_STORE].critical);
    assert_false(t[COMP_UPDATED].critical);
    assert_false(t[COMP_NOTIFICATIONS].critical);
    assert_false(t[COMP_INPUT_METHOD].critical);
    assert_false(t[COMP_AUDIO].critical);
    assert_false(t[COMP_POWER].critical);
    assert_false(t[COMP_OOBE].critical);
}

/* ------------------------------------------------------------------ */
/* 启动顺序决策（§3 硬约束）                                            */
/* ------------------------------------------------------------------ */

static void test_startup_order_frozen(void **state)
{
    (void)state;
    const ming_component_spec *t = ming_component_table(NULL);
    /* settings 必须最先（其余组件要读配置）。 */
    assert_int_equal(t[COMP_SETTINGS].phase, PHASE_SETTINGS);
    assert_int_equal(COMP_SETTINGS, 0);
    /* wm 先于 shell（SHELL 需要 EWMH 属性）。 */
    assert_true(t[COMP_WM].phase < t[COMP_SHELL].phase);
    assert_true(COMP_WM < COMP_SHELL);
    /* store/updated/通知/输入法/音频/电源 在 shell 之后、可并行（同一 phase）。 */
    int parallel_ids[] = { COMP_STORE, COMP_UPDATED, COMP_NOTIFICATIONS,
                           COMP_INPUT_METHOD, COMP_AUDIO, COMP_POWER };
    for (size_t i = 0; i < sizeof(parallel_ids) / sizeof(parallel_ids[0]); i++)
        assert_int_equal(t[parallel_ids[i]].phase, PHASE_PARALLEL);
    assert_true(t[COMP_SHELL].phase < PHASE_PARALLEL);
    /* OOBE 在恢复之前；恢复在 startup_apps 之前。 */
    assert_true(t[COMP_OOBE].phase < t[COMP_RESTORE].phase);
    assert_true(t[COMP_RESTORE].phase < t[COMP_STARTUP_APPS].phase);
    /* 通知守护在输入法之前注册（同批次内的相对顺序）。 */
    assert_true(COMP_NOTIFICATIONS < COMP_INPUT_METHOD);
}

static void test_ready_probe_deadlines(void **state)
{
    (void)state;
    const ming_component_spec *t = ming_component_table(NULL);
    /* 契约 §3：settings 3s / wm 2s / shell 5s。 */
    assert_int_equal(t[COMP_SETTINGS].ready_ms, 3000);
    assert_int_equal(t[COMP_WM].ready_ms, 2000);
    assert_int_equal(t[COMP_SHELL].ready_ms, 5000);
    assert_int_equal(t[COMP_STORE].ready_ms, 0);
}

/* ------------------------------------------------------------------ */
/* 就绪探测决策                                                        */
/* ------------------------------------------------------------------ */

static void test_ready_decision_settings_proceeds_with_warning(void **state)
{
    (void)state;
    /* settings 超时：用默认值继续，记 warning（不阻塞会话）。 */
    assert_int_equal(ming_ready_decision(COMP_SETTINGS, 1), READY_ACTION_PROCEED_WARN);
    assert_int_equal(ming_ready_decision(COMP_SETTINGS, 2), READY_ACTION_PROCEED_WARN);
}

static void test_ready_decision_wm_retry_then_degrade(void **state)
{
    (void)state;
    /* wm：2s 超时 → 重试一次 → 仍失败降级 D1。 */
    assert_int_equal(ming_ready_decision(COMP_WM, 1), READY_ACTION_RETRY_ONCE);
    assert_int_equal(ming_ready_decision(COMP_WM, 2), READY_ACTION_DEGRADE);
    assert_int_equal(ming_ready_decision(COMP_WM, 3), READY_ACTION_DEGRADE);
}

static void test_ready_decision_shell_retry_then_degrade(void **state)
{
    (void)state;
    /* shell：5s 超时 → 重试一次 → 仍失败降级 D3。 */
    assert_int_equal(ming_ready_decision(COMP_SHELL, 1), READY_ACTION_RETRY_ONCE);
    assert_int_equal(ming_ready_decision(COMP_SHELL, 2), READY_ACTION_DEGRADE);
}

static void test_ready_decision_unprobed_component_is_fatal_guard(void **state)
{
    (void)state;
    /* 无就绪探测的组件不该进入此函数；防御性返回 FATAL。 */
    assert_int_equal(ming_ready_decision(COMP_STORE, 1), READY_ACTION_FATAL);
}

/* ------------------------------------------------------------------ */
/* 降级矩阵 D1..D4                                                     */
/* ------------------------------------------------------------------ */

static void test_crash_decision_wm_d2_then_d1(void **state)
{
    (void)state;
    /* D2：wm 运行中崩溃 → 立即重启；连续 3 次 → 进 D1。 */
    assert_int_equal(ming_crash_decision(COMP_WM, 1), DEGRADE_RESTART);
    assert_int_equal(ming_crash_decision(COMP_WM, 2), DEGRADE_RESTART);
    assert_int_equal(ming_crash_decision(COMP_WM, 3), DEGRADE_WM_BUILTIN_AFTER3);
    assert_int_equal(ming_crash_decision(COMP_WM, 4), DEGRADE_WM_BUILTIN_AFTER3);
}

static void test_crash_decision_shell_d4(void **state)
{
    (void)state;
    /* D4：shell 崩溃 → 立即重启（≤1s），不进降级。 */
    assert_int_equal(ming_crash_decision(COMP_SHELL, 1), DEGRADE_SHELL_RESTARTED);
    assert_int_equal(ming_crash_decision(COMP_SHELL, 5), DEGRADE_SHELL_RESTARTED);
}

static void test_crash_decision_optional_components_restart_no_chain(void **state)
{
    (void)state;
    /* D5..D8：可选组件崩溃 → 重启；不连锁（settings 崩溃不触发其他组件）。 */
    assert_int_equal(ming_crash_decision(COMP_SETTINGS, 1), DEGRADE_RESTART);
    assert_int_equal(ming_crash_decision(COMP_SETTINGS, 3), DEGRADE_RESTART);
    assert_int_equal(ming_crash_decision(COMP_STORE, 1), DEGRADE_RESTART);
    assert_int_equal(ming_crash_decision(COMP_AUDIO, 9), DEGRADE_RESTART);
}

static void test_crash_decision_oobe_d14(void **state)
{
    (void)state;
    /* D14：OOBE 连续 3 次 → 标记完成跳过，不把用户卡在引导里。 */
    assert_int_equal(ming_crash_decision(COMP_OOBE, 1), DEGRADE_RESTART);
    assert_int_equal(ming_crash_decision(COMP_OOBE, 3), DEGRADE_OOBE_SKIP);
}

/* ------------------------------------------------------------------ */
/* 监督循环                                                            */
/* ------------------------------------------------------------------ */

static ming_supervision_state fresh_state(void)
{
    ming_supervision_state st = {
        .restart_count = 0, .crash_streak = 0,
        .last_restart_ms = 0, .degraded = false, .given_up = false,
    };
    return st;
}

static void test_supervise_alive_resets_streak(void **state)
{
    (void)state;
    ming_supervision_state st = fresh_state();
    st.crash_streak = 2;
    assert_int_equal(ming_supervise_decision(COMP_SHELL, &st, false), SUPERVISE_OK);
}

static void test_supervise_dead_restart(void **state)
{
    (void)state;
    ming_supervision_state st = fresh_state();
    assert_int_equal(ming_supervise_decision(COMP_SHELL, &st, true), SUPERVISE_RESTART);
    assert_int_equal(ming_supervise_decision(COMP_WM, &st, true), SUPERVISE_RESTART);
    assert_int_equal(ming_supervise_decision(COMP_STORE, &st, true), SUPERVISE_RESTART);
}

static void test_supervise_wm_streak3_degrades(void **state)
{
    (void)state;
    ming_supervision_state st = fresh_state();
    st.crash_streak = 2; /* 本次再死 = 第 3 次 → D1 */
    assert_int_equal(ming_supervise_decision(COMP_WM, &st, true),
                     SUPERVISE_DEGRADE_WM);
}

static void test_supervise_oobe_streak3_skips(void **state)
{
    (void)state;
    ming_supervision_state st = fresh_state();
    st.crash_streak = 2;
    assert_int_equal(ming_supervise_decision(COMP_OOBE, &st, true),
                     SUPERVISE_SKIP_OOBE);
}

static void test_supervise_give_up(void **state)
{
    (void)state;
    ming_supervision_state st = fresh_state();
    st.given_up = true;
    assert_int_equal(ming_supervise_decision(COMP_STORE, &st, true),
                     SUPERVISE_GIVE_UP);
    /* 已放弃的组件即使存活也不动。 */
    assert_int_equal(ming_supervise_decision(COMP_STORE, &st, false), SUPERVISE_OK);
}

static void test_supervise_null_state_safe(void **state)
{
    (void)state;
    assert_int_equal(ming_supervise_decision(COMP_SHELL, NULL, true), SUPERVISE_OK);
}

static void test_backoff_sequence(void **state)
{
    (void)state;
    assert_int_equal(ming_backoff_ms(1), 1000);
    assert_int_equal(ming_backoff_ms(2), 2000);
    assert_int_equal(ming_backoff_ms(3), 4000);
    assert_int_equal(ming_backoff_ms(4), 8000);
    assert_int_equal(ming_backoff_ms(5), 16000);
    assert_int_equal(ming_backoff_ms(6), 16000);  /* 封顶 */
    assert_int_equal(ming_backoff_ms(99), 16000);
}

/* ------------------------------------------------------------------ */
/* session.json                                                        */
/* ------------------------------------------------------------------ */

static void test_save_reason_strings(void **state)
{
    (void)state;
    assert_string_equal(ming_save_reason_str(SAVE_REASON_LOGOUT), "logout");
    assert_string_equal(ming_save_reason_str(SAVE_REASON_SHUTDOWN), "shutdown");
    assert_string_equal(ming_save_reason_str(SAVE_REASON_REBOOT), "reboot");
    assert_string_equal(ming_save_reason_str(SAVE_REASON_SUSPEND), "suspend");
    assert_string_equal(ming_save_reason_str(SAVE_REASON_CRASH), "crash");
}

int main(void)
{
    const struct CMUnitTest tests[] = {
        cmocka_unit_test(test_component_table_size),
        cmocka_unit_test(test_component_lookup_by_name),
        cmocka_unit_test(test_component_criticality),
        cmocka_unit_test(test_startup_order_frozen),
        cmocka_unit_test(test_ready_probe_deadlines),
        cmocka_unit_test(test_ready_decision_settings_proceeds_with_warning),
        cmocka_unit_test(test_ready_decision_wm_retry_then_degrade),
        cmocka_unit_test(test_ready_decision_shell_retry_then_degrade),
        cmocka_unit_test(test_ready_decision_unprobed_component_is_fatal_guard),
        cmocka_unit_test(test_crash_decision_wm_d2_then_d1),
        cmocka_unit_test(test_crash_decision_shell_d4),
        cmocka_unit_test(test_crash_decision_optional_components_restart_no_chain),
        cmocka_unit_test(test_crash_decision_oobe_d14),
        cmocka_unit_test(test_supervise_alive_resets_streak),
        cmocka_unit_test(test_supervise_dead_restart),
        cmocka_unit_test(test_supervise_wm_streak3_degrades),
        cmocka_unit_test(test_supervise_oobe_streak3_skips),
        cmocka_unit_test(test_supervise_give_up),
        cmocka_unit_test(test_supervise_null_state_safe),
        cmocka_unit_test(test_backoff_sequence),
        cmocka_unit_test(test_save_reason_strings),
    };
    return cmocka_run_group_tests(tests, NULL, NULL);
}
