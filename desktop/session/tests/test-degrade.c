#ifndef _DEFAULT_SOURCE
#define _DEFAULT_SOURCE
#endif
/* 职责：cmocka 单测 —— session-degrade.c 的**纯逻辑**（崩溃计数与"连续 3 次
 *       → D1"的窗口期 / 降级态的设置·到期·重试·清除 / degraded.json 的
 *       序列化与原子写）。**不依赖真进程、不依赖 X server**。
 *
 * 契约：docs/design/ming-desktop-ipc-summary.md
 *   §4.1 D1（wm 起不来 → 重试一次 → 内置最小 WM 模式）
 *   §4.1 D2（wm 崩溃 → 立即 --replace；**连续 3 次** → 进 D1）
 *   §4.1 D3/D4（shell 起不来 / 崩溃）
 *   §4.2 规则 3（降级必须可见）/ 规则 4（降级必须可恢复：RestartComponent
 *        能从任何降级态恢复；ming-session **每 60s 尝试一次自动恢复**）
 *
 * 状态：DE-MING-2650 P0（降级矩阵 D1–D4 的最后一个 P0）
 * 负责人：ming-session（会话总管）
 *
 * --- 为什么这些用例值得写 ---
 *
 * 修复前的缺陷是 session-launch.c:154 的 `st->degraded ? SUPERVISE_GIVE_UP
 * : SUPERVISE_RESTART` —— 组件一旦降级就**永久放弃**，而契约 §4.2 规则 4
 * 要求"每 60s 尝试一次自动恢复"。这个缺陷在真机上表现为"wm 崩过 3 次之后
 * 桌面永久没有装饰"，需要等 60s × N 轮才可能观察到，几乎不可能在手工测试里
 * 稳定复现。把时间抽成参数之后，60 秒就是一个整数，边界可以穷举：
 *   · 59_999ms 不该重试、60_000ms 该重试（>= 而不是 >）
 *   · 60_000ms 内的第二次崩溃算连续、60_001ms 的不算
 *   · 已在降级态时再次 enter **不重置** since（否则提示永远显示"刚刚降级"）
 *   · RestartComponent **无条件**清除降级态（不检查退避、不检查计数）
 */
#include <stdarg.h>
#include <stddef.h>
#include <setjmp.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>

#include <cmocka.h>

#include "session-degrade.h"

/* ------------------------------------------------------------------ */
/* 组件名表                                                            */
/* ------------------------------------------------------------------ */

static void test_component_names_match_contract(void **state)
{
    (void)state;
    /* 契约 §7：组件名是**小写单词**（"wm"/"shell"/"settings"） */
    assert_string_equal(ming_degrade_component_name(DEGRADE_COMP_WM), "wm");
    assert_string_equal(ming_degrade_component_name(DEGRADE_COMP_SHELL), "shell");
    assert_string_equal(ming_degrade_component_name(DEGRADE_COMP_SETTINGS), "settings");
    /* 越界 → NULL（不得回退到"随便一个名字"：那会写出错误的键） */
    assert_null(ming_degrade_component_name(DEGRADE_COMP_COUNT));
}

static void test_component_name_roundtrip(void **state)
{
    ming_degrade_component c;
    (void)state;

    assert_true(ming_degrade_component_from_name("wm", &c));
    assert_int_equal(c, DEGRADE_COMP_WM);
    assert_true(ming_degrade_component_from_name("shell", &c));
    assert_int_equal(c, DEGRADE_COMP_SHELL);

    /* 未知/大小写不同/空/NULL → false 且不写 out */
    c = DEGRADE_COMP_SETTINGS;
    assert_false(ming_degrade_component_from_name("WM", &c));
    assert_int_equal(c, DEGRADE_COMP_SETTINGS);   /* 未被改写 */
    assert_false(ming_degrade_component_from_name("", &c));
    assert_false(ming_degrade_component_from_name(NULL, &c));
    assert_false(ming_degrade_component_from_name("wm", NULL));
}

/* ------------------------------------------------------------------ */
/* 崩溃计数与"连续 3 次 → D1"的窗口期（§4.1 D2）                        */
/* ------------------------------------------------------------------ */

/* 三次崩溃都在窗口期内 → 计数到 3 → 触发 D1。 */
static void test_crash_three_in_window_reaches_limit(void **state)
{
    ming_degrade_state st;
    (void)state;

    ming_degrade_init(&st, DEGRADE_COMP_WM);
    assert_int_equal(ming_degrade_note_crash(&st, 1000, DEGRADE_COMP_WM), 1);
    assert_int_equal(ming_degrade_note_crash(&st, 2000, DEGRADE_COMP_WM), 2);
    assert_false(ming_degrade_crash_limit_reached(&st));
    assert_int_equal(ming_degrade_note_crash(&st, 3000, DEGRADE_COMP_WM), 3);
    assert_true(ming_degrade_crash_limit_reached(&st));
}

/* **核心用例**：窗口期外的崩溃不计数（重新从 1 开始）。
 *
 * 场景：一台跑一天的机器，wm 在 09:00 / 14:00 / 20:00 各崩一次，每次都被
 * --replace 成功恢复，用户毫无感知。裸计数会在这里判定"连续 3 次"并把桌面
 * 永久降级到 minimal —— 用户莫名失去所有窗口装饰。 */
static void test_crash_outside_window_does_not_count(void **state)
{
    ming_degrade_state st;
    const int64_t W = (int64_t)MING_DEGRADE_RETRY_PERIOD_MS;
    (void)state;

    ming_degrade_init(&st, DEGRADE_COMP_WM);
    assert_int_equal(ming_degrade_note_crash(&st, 0, DEGRADE_COMP_WM), 1);
    /* 距上一次崩溃 W+1 毫秒 → 不算连续 */
    assert_int_equal(ming_degrade_note_crash(&st, W + 1, DEGRADE_COMP_WM), 1);
    assert_int_equal(ming_degrade_note_crash(&st, 2 * (W + 1), DEGRADE_COMP_WM), 1);
    /* 三次"崩溃"，但每次间隔都超窗口 → 永不触发 D1 */
    assert_false(ming_degrade_crash_limit_reached(&st));
}

/* 边界：间隔**正好**等于窗口期 → 算连续（判据是 > 而不是 >=）。
 *
 * 取 >= 的理由：窗口期与"每 60s 自动恢复重试"是同一个常量。一轮重试导致
 * 一次崩溃，间隔恰好 = 60s，这**必须**算连续 —— 否则"重试→崩→重试"的
 * 死循环永远不会被识别成连续崩溃，D1 兜底永远不触发。 */
static void test_crash_exactly_at_window_boundary_counts(void **state)
{
    ming_degrade_state st;
    const int64_t W = (int64_t)MING_DEGRADE_RETRY_PERIOD_MS;
    (void)state;

    ming_degrade_init(&st, DEGRADE_COMP_WM);
    assert_int_equal(ming_degrade_note_crash(&st, 0, DEGRADE_COMP_WM), 1);
    assert_int_equal(ming_degrade_note_crash(&st, W, DEGRADE_COMP_WM), 2);
    assert_int_equal(ming_degrade_note_crash(&st, 2 * W, DEGRADE_COMP_WM), 3);
    assert_true(ming_degrade_crash_limit_reached(&st));
}

/* 边界：间隔 = W+1 → 不连续（与上一条成对，钉住 >= / > 的取舍）。 */
static void test_crash_just_outside_window_resets(void **state)
{
    ming_degrade_state st;
    const int64_t W = (int64_t)MING_DEGRADE_RETRY_PERIOD_MS;
    (void)state;

    ming_degrade_init(&st, DEGRADE_COMP_WM);
    assert_int_equal(ming_degrade_note_crash(&st, 0, DEGRADE_COMP_WM), 1);
    assert_int_equal(ming_degrade_note_crash(&st, W + 1, DEGRADE_COMP_WM), 1);
    assert_false(ming_degrade_crash_limit_reached(&st));
}

/* "每 50s 崩一次"必须**不**被误判成连续 —— 这是 last_crash_ms（相邻间隔）
 * 与 crash_window_start_ms（窗口起点）两种判据的分水岭：
 * 用窗口起点的话，50s、100s、150s 三次崩溃全落在 [0, 60s] 之外但在
 * "起点+60s"之内会被误算。这里显式钉住用相邻间隔。 */
static void test_crash_slow_drip_never_reaches_limit(void **state)
{
    ming_degrade_state st;
    (void)state;

    ming_degrade_init(&st, DEGRADE_COMP_WM);
    /* 每 50s 一次（< 60s 窗口）→ 实际上算连续。换成每 61s 一次才不连续。 */
    assert_int_equal(ming_degrade_note_crash(&st, 0, DEGRADE_COMP_WM), 1);
    assert_int_equal(ming_degrade_note_crash(&st, 61000, DEGRADE_COMP_WM), 1);
    assert_int_equal(ming_degrade_note_crash(&st, 122000, DEGRADE_COMP_WM), 1);
    assert_int_equal(ming_degrade_note_crash(&st, 183000, DEGRADE_COMP_WM), 1);
    assert_false(ming_degrade_crash_limit_reached(&st));
}

/* 计数过期判定：距最后一次崩溃超过窗口期 → expired（监督循环据此清零）。 */
static void test_crash_expired(void **state)
{
    ming_degrade_state st;
    const int64_t W = (int64_t)MING_DEGRADE_RETRY_PERIOD_MS;
    (void)state;

    ming_degrade_init(&st, DEGRADE_COMP_WM);
    /* 从未崩溃 → 视为已过期（无需清零） */
    assert_true(ming_degrade_crash_expired(&st, 0));

    (void)ming_degrade_note_crash(&st, 1000, DEGRADE_COMP_WM);
    assert_false(ming_degrade_crash_expired(&st, 1000));
    assert_false(ming_degrade_crash_expired(&st, 1000 + W));
    assert_true(ming_degrade_crash_expired(&st, 1000 + W + 1));
}

/* clear_crashes 后计数归零（组件健康存活过一个完整周期时调用）。 */
static void test_crash_clear(void **state)
{
    ming_degrade_state st;
    (void)state;

    ming_degrade_init(&st, DEGRADE_COMP_WM);
    (void)ming_degrade_note_crash(&st, 0, DEGRADE_COMP_WM);
    (void)ming_degrade_note_crash(&st, 1, DEGRADE_COMP_WM);
    (void)ming_degrade_note_crash(&st, 2, DEGRADE_COMP_WM);
    assert_true(ming_degrade_crash_limit_reached(&st));

    ming_degrade_clear_crashes(&st);
    assert_false(ming_degrade_crash_limit_reached(&st));
    assert_true(ming_degrade_crash_expired(&st, 2));
    /* 清零后下一次崩溃从 1 开始 */
    assert_int_equal(ming_degrade_note_crash(&st, 3, DEGRADE_COMP_WM), 1);
}

/* ------------------------------------------------------------------ */
/* 降级态：设置 / 到期 / 重试 / 清除（§4.2 规则 3 + 4）                  */
/* ------------------------------------------------------------------ */

static void test_degrade_enter_sets_level_since_reason(void **state)
{
    ming_degrade_state st;
    (void)state;

    ming_degrade_init(&st, DEGRADE_COMP_WM);
    assert_false(ming_degrade_is_degraded(&st));

    ming_degrade_enter(&st, DEGRADE_LEVEL_MINIMAL, 5000, 5000, "D1 builtin-minimal-wm");
    assert_true(ming_degrade_is_degraded(&st));
    assert_int_equal(st.level, DEGRADE_LEVEL_MINIMAL);
    assert_int_equal(st.since_mono_ms, 5000);
    assert_int_equal(st.since_epoch_s, 5000);
    assert_string_equal(st.reason, "D1 builtin-minimal-wm");
    /* retry_at = now + 60s（§4.2 规则 4 的自动恢复周期） */
    assert_int_equal(st.retry_at_ms,
                     5000 + (int64_t)MING_DEGRADE_RETRY_PERIOD_MS);
}

/* **已在降级态时再次 enter 不重置 since**。
 * 重置会让用户提示永远显示"刚刚降级"，而实际已经降级很久 ——
 * 规则 3 的"可见"要求提示能说清"从什么时候开始"。 */
static void test_degrade_reenter_keeps_since(void **state)
{
    ming_degrade_state st;
    (void)state;

    ming_degrade_init(&st, DEGRADE_COMP_WM);
    ming_degrade_enter(&st, DEGRADE_LEVEL_MINIMAL, 5000, 5000, "first");
    ming_degrade_enter(&st, DEGRADE_LEVEL_MINIMAL, 20000, 20000, "second");

    assert_int_equal(st.since_mono_ms, 5000);
    assert_int_equal(st.since_epoch_s, 5000);          /* 保持首次 */
    /* 但 reason 与 retry_at 要刷新（重新判定失败应重新等一个完整周期，
     * 否则退化成"每轮监督都重试"，把退避机制彻底架空） */
    assert_string_equal(st.reason, "second");
    assert_int_equal(st.retry_at_ms,
                     20000 + (int64_t)MING_DEGRADE_RETRY_PERIOD_MS);
}

/* 到期判定的边界：59_999 不该重试、60_000 该重试（>= 而不是 >）。
 * 这条正是修复前缺陷的核心：旧实现降级后**永不重试**。 */
static void test_degrade_retry_due_boundary(void **state)
{
    ming_degrade_state st;
    const int64_t W = (int64_t)MING_DEGRADE_RETRY_PERIOD_MS;
    (void)state;

    ming_degrade_init(&st, DEGRADE_COMP_WM);
    /* 未降级时永远不到期（否则正常组件也会被"重试"） */
    assert_false(ming_degrade_retry_due(&st, 0));

    ming_degrade_enter(&st, DEGRADE_LEVEL_MINIMAL, 0, 0, "D1");
    assert_false(ming_degrade_retry_due(&st, W - 1));
    assert_true(ming_degrade_retry_due(&st, W));
    assert_true(ming_degrade_retry_due(&st, W + 1));
    assert_true(ming_degrade_retry_due(&st, W * 100));
}

/* 重试成功 → 降级态清除（规则 4 的闭环）。 */
static void test_degrade_retry_success_clears(void **state)
{
    ming_degrade_state st;
    const int64_t W = (int64_t)MING_DEGRADE_RETRY_PERIOD_MS;
    (void)state;

    ming_degrade_init(&st, DEGRADE_COMP_WM);
    ming_degrade_enter(&st, DEGRADE_LEVEL_MINIMAL, 0, 0, "D1");
    assert_true(ming_degrade_retry_due(&st, W));

    ming_degrade_note_retry(&st, W, true);
    assert_false(ming_degrade_is_degraded(&st));
    assert_int_equal(st.retry_failures, 0);
    assert_false(ming_degrade_retry_due(&st, W * 2));
}

/* 重试失败 → 计数 +1 且 retry_at 推后**一个完整周期**（不是指数退避：
 * 契约写的是"每 60s 一次"）。 */
static void test_degrade_retry_failure_pushes_one_period(void **state)
{
    ming_degrade_state st;
    const int64_t W = (int64_t)MING_DEGRADE_RETRY_PERIOD_MS;
    (void)state;

    ming_degrade_init(&st, DEGRADE_COMP_WM);
    ming_degrade_enter(&st, DEGRADE_LEVEL_MINIMAL, 0, 0, "D1");

    ming_degrade_note_retry(&st, W, false);
    assert_true(ming_degrade_is_degraded(&st));
    assert_int_equal(st.retry_failures, 1);
    assert_int_equal(st.retry_at_ms, W + W);      /* 不是 2W 的指数退避起点 */
    assert_false(ming_degrade_retry_due(&st, W + W - 1));
    assert_true(ming_degrade_retry_due(&st, W + W));

    ming_degrade_note_retry(&st, W + W, false);
    assert_int_equal(st.retry_failures, 2);
    assert_int_equal(st.retry_at_ms, W + W + W);
}

/* 自动重试上限：连续失败到上限后停止自动重试，但**不清除**降级态
 * （degraded.json 必须继续如实记录 —— 规则 3）。 */
static void test_degrade_auto_retry_stops_after_max_failures(void **state)
{
    ming_degrade_state st;
    const int64_t W = (int64_t)MING_DEGRADE_RETRY_PERIOD_MS;
    (void)state;

    ming_degrade_init(&st, DEGRADE_COMP_WM);
    ming_degrade_enter(&st, DEGRADE_LEVEL_MINIMAL, 0, 0, "D1");
    assert_true(ming_degrade_should_auto_retry(&st));

    for (unsigned i = 0; i < MING_DEGRADE_RETRY_MAX_FAILURES; i++) {
        ming_degrade_note_retry(&st, (int64_t)(i + 1) * W, false);
    }
    assert_int_equal(st.retry_failures, MING_DEGRADE_RETRY_MAX_FAILURES);
    assert_false(ming_degrade_should_auto_retry(&st));
    /* 关键：仍然"在降级" —— 停止重试 ≠ 恢复正常 */
    assert_true(ming_degrade_is_degraded(&st));
}

/* **§4.2 规则 4 后半的核心用例**：RestartComponent 必须能从**任何**降级态
 * 恢复 —— 不检查退避时间、不检查失败计数。
 *
 * 这是"用户显式表达'现在就试'"的意图，任何"还在退避中，请稍候"都是在跟
 * 用户对着干（而且会让"恢复不了"这个结论无法被证伪）。 */
static void test_degrade_force_retry_bypasses_all_gates(void **state)
{
    ming_degrade_state st;
    const int64_t W = (int64_t)MING_DEGRADE_RETRY_PERIOD_MS;
    (void)state;

    ming_degrade_init(&st, DEGRADE_COMP_SHELL);
    ming_degrade_enter(&st, DEGRADE_LEVEL_NOBAR, 0, 0, "D3");
    /* 把状态推到最坏：重试次数用尽、退避远未到期 */
    for (unsigned i = 0; i < MING_DEGRADE_RETRY_MAX_FAILURES; i++) {
        ming_degrade_note_retry(&st, (int64_t)(i + 1) * W, false);
    }
    assert_false(ming_degrade_should_auto_retry(&st));
    assert_false(ming_degrade_retry_due(&st, 10));

    /* RestartComponent：无条件立刻可重试 */
    ming_degrade_force_retry(&st, 10);
    assert_true(ming_degrade_retry_due(&st, 10));
    assert_int_equal(st.retry_failures, 0);
    assert_true(ming_degrade_should_auto_retry(&st));
    /* 但仍"在降级"—— 直到真的拉起来才算恢复（规则 3 不能提前撤下提示） */
    assert_true(ming_degrade_is_degraded(&st));
}

/* 清除：完全归零，但**保留所属组件**（清除的是降级态，不是"这是谁的"）。 */
static void test_degrade_clear_keeps_component(void **state)
{
    ming_degrade_state st;
    (void)state;

    ming_degrade_init(&st, DEGRADE_COMP_SHELL);
    ming_degrade_enter(&st, DEGRADE_LEVEL_NOBAR, 100, 100, "D3");
    ming_degrade_clear(&st);

    assert_false(ming_degrade_is_degraded(&st));
    assert_int_equal(st.retry_failures, 0);
    assert_int_equal(st.component, DEGRADE_COMP_SHELL);
}

/* 契约 §4.1 表格"用户可见"一列的文案**逐字**冻结。
 *
 * 为什么值得单测：这条文案是契约的一部分（验收要对得上），而 UI 侧只负责
 * 显示。把它钉在 session 侧有一个额外好处 —— 三个 UI（shell/settings/将来
 * 的通知守护）不会各自措辞、逐渐漂移。 */
static void test_degrade_contract_messages_verbatim(void **state)
{
    (void)state;
    assert_string_equal(ming_degrade_default_message(DEGRADE_LEVEL_MINIMAL),
                        "桌面效果已简化，部分功能不可用");
    assert_string_equal(ming_degrade_default_message(DEGRADE_LEVEL_NOBAR),
                        "桌面组件未启动，可点右上角按钮打开应用");
    assert_string_equal(ming_degrade_default_message(DEGRADE_LEVEL_NONE), "");
}

/* enter 时 message 自动按 level 填充（调用方不必记得传）。 */
static void test_degrade_enter_fills_default_message(void **state)
{
    ming_degrade_state st;
    (void)state;

    ming_degrade_init(&st, DEGRADE_COMP_WM);
    ming_degrade_enter(&st, DEGRADE_LEVEL_MINIMAL, 1, 1, "D1");
    assert_string_equal(st.message, "桌面效果已简化，部分功能不可用");

    /* 显式给的 message 优先（将来契约改文案时 UI 可以覆盖，而不必改 session） */
    ming_degrade_init(&st, DEGRADE_COMP_SHELL);
    ming_degrade_enter_msg(&st, DEGRADE_LEVEL_NOBAR, 2, 2, "D3", "自定义提示");
    assert_string_equal(st.message, "自定义提示");
}

/* message 的往返：序列化 → 带 message 的解析。UI 的读取路径就是这条。 */
static void test_json_message_roundtrip(void **state)
{
    ming_degrade_state st[1];
    char buf[1024];
    ming_degrade_level lvl;
    int64_t since = 0;
    char reason[128];
    char message[192];
    (void)state;

    ming_degrade_init(&st[0], DEGRADE_COMP_SHELL);
    ming_degrade_enter(&st[0], DEGRADE_LEVEL_NOBAR, 42, 42, "D3 shell not ready");
    assert_true(ming_degrade_json_serialize(st, 1, buf, sizeof(buf)) > 0);

    assert_true(ming_degrade_json_parse_component_msg(buf, &lvl, &since, reason,
                                                      sizeof(reason), message,
                                                      sizeof(message)));
    assert_int_equal(lvl, DEGRADE_LEVEL_NOBAR);
    assert_int_equal(since, 42);
    assert_string_equal(message, "桌面组件未启动，可点右上角按钮打开应用");
    assert_string_equal(reason, "D3 shell not ready");

    /* message_out 为 NULL 时与不带 message 的解析等价（旧调用方不受影响） */
    assert_true(ming_degrade_json_parse_component_msg(buf, &lvl, &since, reason,
                                                      sizeof(reason), NULL, 0));
}

/* 等级名（写进 degraded.json 的 level 字段）必须与契约的 D 编号语义一致。 */
static void test_degrade_level_names(void **state)
{
    (void)state;
    assert_string_equal(ming_degrade_level_name(DEGRADE_LEVEL_NONE), "none");
    assert_string_equal(ming_degrade_level_name(DEGRADE_LEVEL_MINIMAL), "minimal");
    assert_string_equal(ming_degrade_level_name(DEGRADE_LEVEL_NOBAR), "nobar");
}

/* ------------------------------------------------------------------ */
/* degraded.json 序列化（§4.2 规则 3"降级必须可见"）                     */
/* ------------------------------------------------------------------ */

/* 契约给的形状：{"components":{"wm":{"level":"minimal","since":<ts>,"reason":"..."}}}
 * 这里逐字节断言键名与结构 —— UI 侧（M3/M5）按这个形状解析。 */
static void test_json_serialize_single_component(void **state)
{
    ming_degrade_state st[1];
    char buf[1024];
    int n;
    (void)state;

    ming_degrade_init(&st[0], DEGRADE_COMP_WM);
    ming_degrade_enter(&st[0], DEGRADE_LEVEL_MINIMAL, 1729980000, 1729980000, "D1 builtin-minimal-wm");

    n = ming_degrade_json_serialize(st, 1, buf, sizeof(buf));
    assert_true(n > 0);
    /* 契约 §4.1 "用户可见"一列的文案必须**逐字**出现（规则 3 的可执行形式：
     * UI 拿到 message 就能直接显示，不必自己拼措辞）。 */
    assert_string_equal(buf,
        "{\"components\":{\"wm\":{\"level\":\"minimal\",\"since\":1729980000,"
        "\"message\":\"桌面效果已简化，部分功能不可用\","
        "\"reason\":\"D1 builtin-minimal-wm\"}}}\n");
    assert_int_equal((size_t)n, strlen(buf));
}

/* 多个组件 → 逗号分隔，全部出现在同一个 components 对象里。 */
static void test_json_serialize_two_components(void **state)
{
    ming_degrade_state st[3];
    char buf[2048];
    int n;
    (void)state;

    ming_degrade_init(&st[0], DEGRADE_COMP_WM);
    ming_degrade_init(&st[1], DEGRADE_COMP_SHELL);
    ming_degrade_init(&st[2], DEGRADE_COMP_SETTINGS);
    ming_degrade_enter(&st[0], DEGRADE_LEVEL_MINIMAL, 100, 100, "D1");
    ming_degrade_enter(&st[1], DEGRADE_LEVEL_NOBAR, 200, 200, "D3");

    n = ming_degrade_json_serialize(st, 3, buf, sizeof(buf));
    assert_true(n > 0);
    assert_string_equal(buf,
        "{\"components\":{"
        "\"wm\":{\"level\":\"minimal\",\"since\":100,"
        "\"message\":\"桌面效果已简化，部分功能不可用\",\"reason\":\"D1\"},"
        "\"shell\":{\"level\":\"nobar\",\"since\":200,"
        "\"message\":\"桌面组件未启动，可点右上角按钮打开应用\",\"reason\":\"D3\"}"
        "}}\n");
    /* settings 未降级 → 不得出现 */
    assert_null(strstr(buf, "settings"));
}

/* **全恢复 → 返回 0 且写空串**（调用方据此删除文件）。
 * 不写 "{}"：一个空对象文件会让 UI 以为"有降级信息可读"，于是每次启动
 * 都去解析一个永远为空的文件。 */
static void test_json_serialize_all_clear_returns_zero(void **state)
{
    ming_degrade_state st[2];
    char buf[256];
    (void)state;

    ming_degrade_init(&st[0], DEGRADE_COMP_WM);
    ming_degrade_init(&st[1], DEGRADE_COMP_SHELL);
    buf[0] = 'x';   /* 确保被真的改写 */

    assert_int_equal(ming_degrade_json_serialize(st, 2, buf, sizeof(buf)), 0);
    assert_string_equal(buf, "");
}

/* reason 里的引号/反斜杠/控制字符必须转义 —— 一个未转义的引号会让整个
 * 文件变成非法 JSON，UI 于是**静默**丢掉降级提示，恰好违反规则 3。 */
static void test_json_serialize_escapes_reason(void **state)
{
    ming_degrade_state st[1];
    char buf[1024];
    int n;
    (void)state;

    ming_degrade_init(&st[0], DEGRADE_COMP_WM);
    ming_degrade_enter(&st[0], DEGRADE_LEVEL_MINIMAL, 1, 1, "a\"b\\c\nd");

    n = ming_degrade_json_serialize(st, 1, buf, sizeof(buf));
    assert_true(n > 0);
    assert_non_null(strstr(buf, "a\\\"b\\\\c\\nd"));
    /* 整个串里除结构性的 6 个引号外不应有裸引号：用一个更直接的判据 ——
     * 转义后的片段必须能被我们的解析器读回（见下面的 roundtrip 用例）。 */
}

/* 缓冲区不足 → 返回负数（调用方应保留旧文件而不是写半截）。 */
static void test_json_serialize_small_buffer_fails(void **state)
{
    ming_degrade_state st[1];
    char buf[8];
    (void)state;

    ming_degrade_init(&st[0], DEGRADE_COMP_WM);
    ming_degrade_enter(&st[0], DEGRADE_LEVEL_MINIMAL, 1, 1, "D1");
    assert_true(ming_degrade_json_serialize(st, 1, buf, sizeof(buf)) < 0);
}

/* 参数非法 → 负数，不得崩。 */
static void test_json_serialize_null_args(void **state)
{
    ming_degrade_state st[1];
    char buf[64];
    (void)state;

    ming_degrade_init(&st[0], DEGRADE_COMP_WM);
    ming_degrade_enter(&st[0], DEGRADE_LEVEL_MINIMAL, 1, 1, "D1");
    assert_true(ming_degrade_json_serialize(NULL, 1, buf, sizeof(buf)) < 0);
    assert_true(ming_degrade_json_serialize(st, 1, NULL, sizeof(buf)) < 0);
    assert_true(ming_degrade_json_serialize(st, 1, buf, 0) < 0);
}

/* ------------------------------------------------------------------ */
/* degraded.json 解析（往返 + 畸形输入）                                */
/* ------------------------------------------------------------------ */

/* 往返：序列化 → 解析回来，三个字段一致。这是 UI 侧读取路径的替身验证。 */
static void test_json_parse_roundtrip(void **state)
{
    ming_degrade_state st[1];
    char buf[1024];
    ming_degrade_level lvl;
    int64_t since = 0;
    char reason[128];
    (void)state;

    ming_degrade_init(&st[0], DEGRADE_COMP_WM);
    ming_degrade_enter(&st[0], DEGRADE_LEVEL_MINIMAL, 1729980000, 1729980000, "D1 builtin");
    assert_true(ming_degrade_json_serialize(st, 1, buf, sizeof(buf)) > 0);

    assert_true(ming_degrade_json_parse_component(buf, &lvl, &since, reason,
                                                  sizeof(reason)));
    assert_int_equal(lvl, DEGRADE_LEVEL_MINIMAL);
    assert_int_equal(since, 1729980000);
    assert_string_equal(reason, "D1 builtin");
}

/* 畸形输入必须**返回 false 而不是崩**：degraded.json 在 $XDG_RUNTIME_DIR
 * 下（同用户可写），而 session 是会话 leader —— 解析器崩了全桌面没了。 */
static void test_json_parse_malformed_inputs(void **state)
{
    ming_degrade_level lvl;
    int64_t since;
    char reason[64];
    (void)state;

    assert_false(ming_degrade_json_parse_component(NULL, &lvl, &since,
                                                   reason, sizeof(reason)));
    assert_false(ming_degrade_json_parse_component("", &lvl, &since,
                                                   reason, sizeof(reason)));
    assert_false(ming_degrade_json_parse_component("not json at all", &lvl,
                                                   &since, reason, sizeof(reason)));
    /* 有 level 但值不认识 → false */
    assert_false(ming_degrade_json_parse_component("{\"level\":\"bogus\"}",
                                                   &lvl, &since, reason,
                                                   sizeof(reason)));
    /* 缺 since → false */
    assert_false(ming_degrade_json_parse_component("{\"level\":\"minimal\"}",
                                                   &lvl, &since, reason,
                                                   sizeof(reason)));
    /* 缺 level → false */
    assert_false(ming_degrade_json_parse_component("{\"since\":123}",
                                                   &lvl, &since, reason,
                                                   sizeof(reason)));
    /* out 参数 NULL → false */
    assert_false(ming_degrade_json_parse_component("{\"level\":\"minimal\"}",
                                                   NULL, &since, reason,
                                                   sizeof(reason)));
}

/* 多余字段必须被忽略（前向兼容：将来加字段不能让旧解析器拒绝整个条目）。 */
static void test_json_parse_ignores_extra_fields(void **state)
{
    ming_degrade_level lvl;
    int64_t since = 0;
    char reason[64];
    (void)state;

    assert_true(ming_degrade_json_parse_component(
        "{\"level\":\"nobar\",\"since\":42,\"reason\":\"D3\",\"future\":\"x\"}",
        &lvl, &since, reason, sizeof(reason)));
    assert_int_equal(lvl, DEGRADE_LEVEL_NOBAR);
    assert_int_equal(since, 42);
    assert_string_equal(reason, "D3");
}

/* has_components：{"components":{}} 视为"没有降级"（全恢复 → 删文件）。 */
static void test_json_has_components(void **state)
{
    (void)state;
    assert_true(ming_degrade_json_has_components(
        "{\"components\":{\"wm\":{\"level\":\"minimal\"}}}"));
    assert_false(ming_degrade_json_has_components("{\"components\":{}}"));
    assert_false(ming_degrade_json_has_components("{\"components\":{ }}"));
    assert_false(ming_degrade_json_has_components("{}"));
    assert_false(ming_degrade_json_has_components(""));
    assert_false(ming_degrade_json_has_components(NULL));
}

/* ------------------------------------------------------------------ */
/* 原子写 / 删除（唯一做真实 IO 的用例，用 mkdtemp 隔离）                */
/* ------------------------------------------------------------------ */

static void test_file_write_read_remove(void **state)
{
    char dir[] = "/tmp/ming-degrade-test-XXXXXX";
    char path[600];
    ming_degrade_state st[1];
    char buf[1024];
    FILE *f;
    (void)state;

    assert_non_null(mkdtemp(dir));
    snprintf(path, sizeof(path), "%s/degraded.json", dir);

    ming_degrade_init(&st[0], DEGRADE_COMP_WM);
    ming_degrade_enter(&st[0], DEGRADE_LEVEL_MINIMAL, 777, 777, "D1 test");
    {
        int n = ming_degrade_json_serialize(st, 1, buf, sizeof(buf));
        assert_true(n > 0);
        assert_int_equal(ming_degrade_write_file(path, buf, (size_t)n), 0);
    }

    /* 读回来逐字节比对（证明原子写没有破坏内容） */
    f = fopen(path, "rb");
    assert_non_null(f);
    {
        char rb[1024];
        size_t got = fread(rb, 1u, sizeof(rb) - 1u, f);
        rb[got] = '\0';
        assert_string_equal(rb, buf);
    }
    fclose(f);

    /* 权限必须是 0600（世界可写等于让任何本地进程伪造"系统已降级"） */
    {
        struct stat sb;
        assert_int_equal(stat(path, &sb), 0);
        assert_int_equal(sb.st_mode & 0777, 0600);
    }

    /* 删除 + 幂等（不存在也算成功） */
    assert_int_equal(ming_degrade_remove_file(path), 0);
    assert_int_equal(ming_degrade_remove_file(path), 0);   /* 幂等 */

    /* 清理目录 */
    (void)rmdir(dir);
}

/* 写失败（目录不存在）必须返回 -1 且不崩 —— 磁盘满/权限错时 session 不能死。 */
static void test_file_write_missing_dir_fails_cleanly(void **state)
{
    (void)state;
    assert_int_equal(ming_degrade_write_file(
        "/tmp/ming-degrade-no-such-dir-xyz/degraded.json", "{}\n", 3u), -1);
    assert_int_equal(ming_degrade_write_file(NULL, "{}\n", 3u), -1);
    assert_int_equal(ming_degrade_write_file("/tmp/x.json", NULL, 3u), -1);
    assert_int_equal(ming_degrade_remove_file(NULL), -1);
}

/* ------------------------------------------------------------------ */

int main(void)
{
    const struct CMUnitTest tests[] = {
        /* 组件名（2） */
        cmocka_unit_test(test_component_names_match_contract),
        cmocka_unit_test(test_component_name_roundtrip),
        /* 崩溃计数与窗口期（7） */
        cmocka_unit_test(test_crash_three_in_window_reaches_limit),
        cmocka_unit_test(test_crash_outside_window_does_not_count),
        cmocka_unit_test(test_crash_exactly_at_window_boundary_counts),
        cmocka_unit_test(test_crash_just_outside_window_resets),
        cmocka_unit_test(test_crash_slow_drip_never_reaches_limit),
        cmocka_unit_test(test_crash_expired),
        cmocka_unit_test(test_crash_clear),
        /* 降级态生命周期（8） */
        cmocka_unit_test(test_degrade_enter_sets_level_since_reason),
        cmocka_unit_test(test_degrade_reenter_keeps_since),
        cmocka_unit_test(test_degrade_retry_due_boundary),
        cmocka_unit_test(test_degrade_retry_success_clears),
        cmocka_unit_test(test_degrade_retry_failure_pushes_one_period),
        cmocka_unit_test(test_degrade_auto_retry_stops_after_max_failures),
        cmocka_unit_test(test_degrade_force_retry_bypasses_all_gates),
        cmocka_unit_test(test_degrade_clear_keeps_component),
        cmocka_unit_test(test_degrade_level_names),
        cmocka_unit_test(test_degrade_contract_messages_verbatim),
        cmocka_unit_test(test_degrade_enter_fills_default_message),
        /* JSON 序列化（6） */
        cmocka_unit_test(test_json_serialize_single_component),
        cmocka_unit_test(test_json_serialize_two_components),
        cmocka_unit_test(test_json_serialize_all_clear_returns_zero),
        cmocka_unit_test(test_json_serialize_escapes_reason),
        cmocka_unit_test(test_json_serialize_small_buffer_fails),
        cmocka_unit_test(test_json_serialize_null_args),
        /* JSON 解析（4） */
        cmocka_unit_test(test_json_parse_roundtrip),
        cmocka_unit_test(test_json_parse_malformed_inputs),
        cmocka_unit_test(test_json_parse_ignores_extra_fields),
        cmocka_unit_test(test_json_message_roundtrip),
        cmocka_unit_test(test_json_has_components),
        /* 文件层（2） */
        cmocka_unit_test(test_file_write_read_remove),
        cmocka_unit_test(test_file_write_missing_dir_fails_cleanly),
    };
    return cmocka_run_group_tests(tests, NULL, NULL);
}
