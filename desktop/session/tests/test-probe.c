/* 职责：ming-session 就绪探测**判据**的纯逻辑单测（cmocka）。
 *       这些用例直接钉住 P0 缺陷（de-ming-2650）的修复口径：
 *       - 组件 → 判据的映射（wm 走 EWMH、settings/shell/notifications 走 IPC、
 *         其余走 settle、internal 无判据）
 *       - settle 判据必须"等满一个探测周期"，不能立刻为真（旧缺陷的根因）
 *       - IPC 合成规则：通道在就听通道的，通道不在才退回 settle
 *       - WM 判据必须 present + name 匹配 "ming-wm" 双重成立
 *       - 判据失败后的动作：关键组件走契约链，可选组件不阻塞会话
 *       不依赖真进程、不依赖 X server、不依赖 socket。
 * 契约：docs/design/ming-desktop-ipc-summary.md §3/§4
 * 状态：P0 修复（de-ming-2650）
 */
#include <setjmp.h>
#include <stdarg.h>
#include <stddef.h>
#include <stdio.h>
#include <string.h>

#include <cmocka.h>

#include "session-launch.h"
#include "session-probe.h"

/* ------------------------------------------------------------------ */
/* 1. 组件 → 判据映射                                                   */
/* ------------------------------------------------------------------ */

static void test_kind_wm_uses_ewmh(void **state)
{
    (void)state;
    /* wm 是唯一能自证"已接管"的组件：必须读 EWMH 身份属性，
     * 绝不能退化成"进程还活着"。 */
    assert_int_equal(ming_probe_kind_for(COMP_WM), MING_PROBE_KIND_WM);
}

static void test_kind_ipc_components(void **state)
{
    (void)state;
    assert_int_equal(ming_probe_kind_for(COMP_SETTINGS), MING_PROBE_KIND_IPC);
    assert_int_equal(ming_probe_kind_for(COMP_SHELL), MING_PROBE_KIND_IPC);
    assert_int_equal(ming_probe_kind_for(COMP_NOTIFICATIONS), MING_PROBE_KIND_IPC);
}

static void test_kind_settle_and_none(void **state)
{
    (void)state;
    /* 没有 IPC 契约的可选组件：只要求撑过一个探测周期（够发现 exec 127）。 */
    const ming_component settle_components[] = {
        COMP_STORE, COMP_UPDATED, COMP_INPUT_METHOD, COMP_AUDIO, COMP_POWER,
        COMP_OOBE,
    };
    for (size_t i = 0; i < sizeof(settle_components) / sizeof(settle_components[0]); i++)
        assert_int_equal(ming_probe_kind_for(settle_components[i]),
                         MING_PROBE_KIND_SETTLE);
    /* internal 步骤没有进程，proc 层不该给它判据。 */
    assert_int_equal(ming_probe_kind_for(COMP_RESTORE), MING_PROBE_KIND_NONE);
    assert_int_equal(ming_probe_kind_for(COMP_STARTUP_APPS), MING_PROBE_KIND_NONE);
}

/* ------------------------------------------------------------------ */
/* 2. settle 判据：必须真的等，不能恒真                                  */
/* ------------------------------------------------------------------ */

static void test_settle_rejects_instant_liveness(void **state)
{
    (void)state;
    /* 旧缺陷的核心：spawn 后同一毫秒就判 ready。settle 判据必须拒绝它。 */
    assert_false(ming_probe_settle_ok(0));
    assert_false(ming_probe_settle_ok(1));
    assert_false(ming_probe_settle_ok(100));
    assert_false(ming_probe_settle_ok((uint64_t)MING_PROBE_SETTLE_MS - 1));
    /* 撑满一个探测周期才算"没立刻死"。 */
    assert_true(ming_probe_settle_ok((uint64_t)MING_PROBE_SETTLE_MS));
    assert_true(ming_probe_settle_ok((uint64_t)MING_PROBE_SETTLE_MS + 1));
}

static void test_wait_window_outlasts_exec_failure(void **state)
{
    (void)state;
    /* 探测窗口必须 ≥ 一个探测周期，否则 exec 失败（127）来不及被发现。 */
    const ming_component_spec *t = ming_component_table(NULL);
    for (int i = 0; i < COMP_COUNT; i++) {
        unsigned w = ming_probe_wait_ms((ming_component)i, t[i].ready_ms);
        if (ming_probe_kind_for((ming_component)i) == MING_PROBE_KIND_NONE) {
            assert_int_equal(w, 0);
            continue;
        }
        assert_true(w >= (unsigned)MING_PROBE_SETTLE_MS);
    }
    /* 契约上限优先：wm 2s / settings 3s / shell 5s 不被放大或缩小。 */
    assert_int_equal(ming_probe_wait_ms(COMP_WM, 2000), 2000);
    assert_int_equal(ming_probe_wait_ms(COMP_SETTINGS, 3000), 3000);
    assert_int_equal(ming_probe_wait_ms(COMP_SHELL, 5000), 5000);
    /* 表里没写上限的组件（store 等）：给 settle + 余量。 */
    assert_true(ming_probe_wait_ms(COMP_STORE, 0) >= (unsigned)MING_PROBE_SETTLE_MS);
}

/* ------------------------------------------------------------------ */
/* 3. IPC 判据与"拿不到就退回 settle"的合成                              */
/* ------------------------------------------------------------------ */

static void test_ipc_sock_path(void **state)
{
    (void)state;
    char buf[256];
    assert_string_equal(ming_probe_sock_path(buf, sizeof(buf), "/run/user/1000",
                                             "settings"),
                        "/run/user/1000/ming/settings.sock");
    assert_string_equal(ming_probe_sock_path(buf, sizeof(buf), NULL, "shell"),
                        "/tmp/ming/shell.sock");
    assert_null(ming_probe_sock_path(buf, sizeof(buf), "/run", NULL));
    assert_null(ming_probe_sock_path(buf, sizeof(buf), "/run", ""));
    /* 缓冲区太小必须失败，不能截断出错误路径。 */
    char tiny[8];
    assert_null(ming_probe_sock_path(tiny, sizeof(tiny), "/run/user/1000", "settings"));
}

static void test_ipc_verdict(void **state)
{
    (void)state;
    assert_true(ming_probe_ipc_verdict("{\"result\":\"ok\"}", 5, 100));
    assert_false(ming_probe_ipc_verdict("{\"result\":\"error\"}", 5, 100));
    assert_false(ming_probe_ipc_verdict(NULL, 5, 100));
    /* 超时判失败：回包再对也不算就绪。 */
    assert_false(ming_probe_ipc_verdict("{\"result\":\"ok\"}", 200, 100));
    /* deadline 为 0 表示"不限时"。 */
    assert_true(ming_probe_ipc_verdict("{\"result\":\"ok\"}", 200, 0));
}

static void test_ipc_or_settle_composition(void **state)
{
    (void)state;
    /* 通道存在：以 ping 结果为准，settle 不能救场。 */
    assert_true(ming_probe_ipc_or_settle(true, true, 0));
    assert_false(ming_probe_ipc_or_settle(true, false, 100000));
    /* 通道不存在：退回 settle（老构建 / 组件尚未建 socket）。 */
    assert_false(ming_probe_ipc_or_settle(false, false, 0));
    assert_true(ming_probe_ipc_or_settle(false, false,
                                         (uint64_t)MING_PROBE_SETTLE_MS));
}

/* ------------------------------------------------------------------ */
/* 4. WM 判据：present + name 双重成立                                   */
/* ------------------------------------------------------------------ */

static void test_wm_verdict_requires_both(void **state)
{
    (void)state;
    ming_wm_probe_result r;
    memset(&r, 0, sizeof(r));

    /* 什么都没读到（实测现场：_NET_SUPPORTING_WM_CHECK: not found）。 */
    assert_false(ming_probe_wm_verdict(&r));

    /* 有 check 窗口但没读到名字：不能判就绪。 */
    r.present = true;
    r.check_window = 0x400001;
    assert_false(ming_probe_wm_verdict(&r));

    /* 名字读到了但内容不是 ming-wm（别的 WM 在跑）：不能判就绪。 */
    r.name_matches = true;
    snprintf(r.wm_name, sizeof(r.wm_name), "xfwm4");
    assert_false(ming_probe_wm_verdict(&r));

    /* 只有两项都成立且名字正确才 ready。 */
    snprintf(r.wm_name, sizeof(r.wm_name), "%s", MING_PROBE_WM_NAME);
    assert_true(ming_probe_wm_verdict(&r));

    assert_false(ming_probe_wm_verdict(NULL));
}

/* ------------------------------------------------------------------ */
/* 5. 判据失败后的动作                                                   */
/* ------------------------------------------------------------------ */

static void test_ready_action_keeps_contract_chain(void **state)
{
    (void)state;
    /* 关键组件：沿用 §3/§4 的冻结链（settings 继续 / wm 重试→D1 / shell 重试→D3）。 */
    assert_int_equal(ming_probe_ready_action(COMP_SETTINGS, true, 1),
                     READY_ACTION_PROCEED_WARN);
    assert_int_equal(ming_probe_ready_action(COMP_WM, true, 1),
                     READY_ACTION_RETRY_ONCE);
    assert_int_equal(ming_probe_ready_action(COMP_WM, true, 2),
                     READY_ACTION_DEGRADE);
    assert_int_equal(ming_probe_ready_action(COMP_SHELL, true, 1),
                     READY_ACTION_RETRY_ONCE);
    assert_int_equal(ming_probe_ready_action(COMP_SHELL, true, 2),
                     READY_ACTION_DEGRADE);
}

static void test_ready_action_optional_does_not_block(void **state)
{
    (void)state;
    /* §4.2 规则 1：可选组件不就绪 → 带 warning 继续，不阻塞会话。 */
    const ming_component optional[] = {
        COMP_STORE, COMP_UPDATED, COMP_NOTIFICATIONS, COMP_INPUT_METHOD,
        COMP_AUDIO, COMP_POWER, COMP_OOBE,
    };
    for (size_t i = 0; i < sizeof(optional) / sizeof(optional[0]); i++) {
        assert_int_equal(ming_probe_ready_action(optional[i], false, 1),
                         READY_ACTION_PROCEED_WARN);
        /* 防御分支：可选组件被误标成关键 → FATAL（宁可报错也不假装成功）。 */
        assert_int_equal(ming_probe_ready_action(optional[i], true, 1),
                         READY_ACTION_FATAL);
    }
}

int main(void)
{
    const struct CMUnitTest tests[] = {
        cmocka_unit_test(test_kind_wm_uses_ewmh),
        cmocka_unit_test(test_kind_ipc_components),
        cmocka_unit_test(test_kind_settle_and_none),
        cmocka_unit_test(test_settle_rejects_instant_liveness),
        cmocka_unit_test(test_wait_window_outlasts_exec_failure),
        cmocka_unit_test(test_ipc_sock_path),
        cmocka_unit_test(test_ipc_verdict),
        cmocka_unit_test(test_ipc_or_settle_composition),
        cmocka_unit_test(test_wm_verdict_requires_both),
        cmocka_unit_test(test_ready_action_keeps_contract_chain),
        cmocka_unit_test(test_ready_action_optional_does_not_block),
    };
    return cmocka_run_group_tests(tests, NULL, NULL);
}
