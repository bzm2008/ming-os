/* 职责：cmocka 单测 —— showing-desktop.c 的 _NET_SHOWING_DESKTOP 状态机
 *       （不依赖 X server）。
 * 契约：docs/design/ming-desktop-ewmh-matrix.md §2.9（_NET_SHOWING_DESKTOP：
 *       类型/写者/边界/T-SUP-31~33）、§3.8（T-STA-25：期间不含 HIDDEN）、
 *       §4.0（窗口类型层级表）、§8.4（全屏 + 显示桌面 → Busy）；
 *       docs/design/ming-desktop-dbus-api.md §1.4（Shell1.ShowDesktop）。
 * 状态：修复"showing_desktop 只读不写"缺陷的验收用例
 * 负责人：ming-wm
 *
 * ── 这个文件为什么存在 ────────────────────────────────────────────────
 * 缺陷形态：`bool showing_desktop;` 声明了、读了、写进 root 属性了，但
 * **全仓没有一处写它**，也没有 `_NET_SHOWING_DESKTOP` 的 ClientMessage 分支。
 * 于是属性恒 0，shell 侧 ShowDesktop() 只能报 Unavailable。
 *
 * 与 strut 那次一样，这里要测的是**新加的那一层**（解析 + 选谁隐藏 + 顺序），
 * 而不是"结构体里有没有这个字段"。另外加了 E 组接线不变量（读 wm.c /
 * composite.c 的源码文本）：抓"纯逻辑对但根本没接上" —— 那正是本缺陷的形态。
 *
 * ── 为什么必须纯逻辑 ──────────────────────────────────────────────────
 * 真验证需要真 X server（真 ClientMessage、真 IsViewable 检查、真合成输出
 * 像素比对），gpuhome 停机时做不到。所以把"该不该隐藏/怎么解析/恢复顺序"
 * 抽成纯函数在这里覆盖；真 X 部分在交付说明里如实标注为未验证。
 */
#include <stdarg.h>
#include <stddef.h>
#include <setjmp.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include <cmocka.h>

#include "ming-wm.h"

/* wm.c / composite.c 的源码目录（E 组接线用例要读）。与 test-strut.c /
 * test-interact.c / test-minimal.c 同一机制：meson 注入，不绑死绝对路径。 */
#ifndef MING_WM_SRC_DIR
#define MING_WM_SRC_DIR "."
#endif

/* ===========================================================================
 * A. data.l[0] 解析（契约 §2.9：显式设置，不是取反）
 * =========================================================================== */

/* A1 `data.l[0] == 1` → 进入显示桌面。 */
static void test_parse_enter(void **state)
{
    (void)state;
    assert_int_equal(ming_showing_desktop_parse_request(1u), 1);
}

/* A2 `data.l[0] == 0` → 退出显示桌面。 */
static void test_parse_leave(void **state)
{
    (void)state;
    assert_int_equal(ming_showing_desktop_parse_request(0u), 0);
}

/* A3 其它值一律**忽略**（-1）。
 *
 * 为什么不做"非 0 即真"：客户端传 2 / 0xFFFFFFFF 更可能是版本错位或垃圾值，
 * 猜成"进入显示桌面"会让桌面突然变空。变异靶点：把解析改成
 * `data_l0 != 0 ? 1 : 0` → 本用例 FAIL。 */
static void test_parse_rejects_other_values(void **state)
{
    (void)state;
    assert_int_equal(ming_showing_desktop_parse_request(2u), -1);
    assert_int_equal(ming_showing_desktop_parse_request(3u), -1);
    assert_int_equal(ming_showing_desktop_parse_request(42u), -1);
    assert_int_equal(ming_showing_desktop_parse_request(0xFFFFFFFFu), -1);
}

/* ===========================================================================
 * B. 状态机：幂等 / 显式设置 / 全屏拒绝
 * =========================================================================== */

/* B1 进入：0 → 1 需要动作。 */
static void test_transition_enter(void **state)
{
    bool on = false;
    (void)state;

    assert_true(ming_showing_desktop_transition(false, 1, false, &on));
    assert_true(on);
}

/* B2 退出：1 → 0 需要动作。 */
static void test_transition_leave(void **state)
{
    bool on = true;
    (void)state;

    assert_true(ming_showing_desktop_transition(true, 0, false, &on));
    assert_false(on);
}

/* B3 幂等：重复设置同一状态**不**产生动作（契约 §2.9"重复 ShowDesktop
 * 不叠加状态"、dbus-api §1.4 的 I-1）。
 *
 * 变异靶点：把 transition 改成"总是取反"（忽略 request）→ B3 与 B4 同时 FAIL。 */
static void test_transition_idempotent_enter(void **state)
{
    bool on = false;
    (void)state;

    /* 已经是"显示桌面"，再要求进入 → 不动，且状态保持为真。 */
    on = true;
    assert_false(ming_showing_desktop_transition(true, 1, false, &on));
    assert_true(on);
}

/* B4 幂等：已经是普通状态，再要求退出 → 不动。 */
static void test_transition_idempotent_leave(void **state)
{
    bool on = true;
    (void)state;

    on = false;
    assert_false(ming_showing_desktop_transition(false, 0, false, &on));
    assert_false(on);
}

/* B5 全屏窗口存在时**拒绝**进入（契约 §2.9 第 234 行 + T-SUP-33：
 * 属性必须保持 0）。理由：全屏（视频/演示）用户意图强，静默打断不可接受。 */
static void test_transition_fullscreen_refuses_enter(void **state)
{
    bool on = true;         /* 预置一个"被改坏"的值，验证它没被写 */
    (void)state;

    assert_false(ming_showing_desktop_transition(false, 1, true, &on));
    assert_false(on);       /* 状态保持 false（= 属性保持 0） */
}

/* B6 全屏**不**阻止退出 —— 否则"显示桌面期间某窗口变全屏"会把用户卡住。 */
static void test_transition_fullscreen_allows_leave(void **state)
{
    bool on = false;
    (void)state;

    assert_true(ming_showing_desktop_transition(true, 0, true, &on));
    assert_false(on);
}

/* B7 畸形请求值即使"恰好等于当前状态"也不产生动作（先判合法性再判幂等）。 */
static void test_transition_rejects_malformed(void **state)
{
    bool on = true;
    (void)state;

    on = false;
    assert_false(ming_showing_desktop_transition(false, -1, false, &on));
    assert_false(on);
    on = true;
    assert_false(ming_showing_desktop_transition(true, -1, false, &on));
    assert_true(on);
}

/* ===========================================================================
 * C. 哪些窗口该被隐藏（dock / 桌面 / 全屏 / 未 mapped 都不藏）
 * =========================================================================== */

/* C1 dock 与 desktop 窗口**不受**显示桌面影响（契约 §2.9 第 226 行
 * "只留桌面与 dock"）。
 *
 * 这是本文件最重要的一条：dock 是用户唯一的应用入口，藏了就等于桌面死机
 * （D3 降级矩阵里的残留风险）。变异靶点：让 type_exempt 恒返回 false →
 * 本用例 FAIL。 */
static void test_type_exempt_dock_and_desktop(void **state)
{
    (void)state;
    assert_true(ming_showing_desktop_type_exempt("_NET_WM_WINDOW_TYPE_DOCK"));
    assert_true(ming_showing_desktop_type_exempt("_NET_WM_WINDOW_TYPE_DESKTOP"));
}

/* C2 普通窗口**不**豁免（NORMAL / DIALOG / UTILITY / TOOLBAR / 未设置）。
 * 未设置按 EWMH 规定视作 NORMAL。 */
static void test_type_not_exempt_normal(void **state)
{
    (void)state;
    assert_false(ming_showing_desktop_type_exempt("_NET_WM_WINDOW_TYPE_NORMAL"));
    assert_false(ming_showing_desktop_type_exempt("_NET_WM_WINDOW_TYPE_DIALOG"));
    assert_false(ming_showing_desktop_type_exempt("_NET_WM_WINDOW_TYPE_UTILITY"));
    assert_false(ming_showing_desktop_type_exempt("_NET_WM_WINDOW_TYPE_TOOLBAR"));
    assert_false(ming_showing_desktop_type_exempt(NULL));
}

/* C3 should_hide 四个条件的真值表。 */
static void test_should_hide_truth_table(void **state)
{
    (void)state;
    /* 普通、在任务栏、非全屏、已映射 → 藏 */
    assert_true(ming_showing_desktop_should_hide(false, false, false, true));
    /* 豁免（dock/桌面）→ 不藏 */
    assert_false(ming_showing_desktop_should_hide(true, false, false, true));
    /* SKIP_TASKBAR（面板/托盘/装饰）→ 不藏 */
    assert_false(ming_showing_desktop_should_hide(false, true, false, true));
    /* 全屏 → 不藏 */
    assert_false(ming_showing_desktop_should_hide(false, false, true, true));
    /* 本来就没映射 → 不藏（也不记进名单） */
    assert_false(ming_showing_desktop_should_hide(false, false, false, false));
}

/* C4 典型桌面：1 个 dock + 1 个桌面 + 3 个普通窗口 → 只藏 3 个普通窗口，
 * 且 dock/桌面**不在**结果里（按下标断言，避免"数量对但选错"）。 */
static void test_select_hides_only_normal(void **state)
{
    /* 下标：0=dock(豁免) 1=desktop(豁免) 2/3/4=普通 */
    const bool exempt[5]      = { true,  true,  false, false, false };
    const bool skip_taskbar[5] = { false, false, false, false, false };
    const bool fullscreen[5]  = { false, false, false, false, false };
    const bool mapped[5]      = { true,  true,  true,  true,  true };
    size_t out[5] = { 99u, 99u, 99u, 99u, 99u };
    size_t n;
    (void)state;

    n = ming_showing_desktop_select_hidden(exempt, skip_taskbar, fullscreen,
                                           mapped, 5u, out, 5u);
    assert_int_equal((int)n, 3);
    assert_int_equal((int)out[0], 2);
    assert_int_equal((int)out[1], 3);
    assert_int_equal((int)out[2], 4);
}

/* C5 空窗口列表 → 0 项（不能崩、不能返回垃圾）。 */
static void test_select_empty(void **state)
{
    size_t out[4] = { 0u, 0u, 0u, 0u };
    (void)state;

    assert_int_equal((int)ming_showing_desktop_select_hidden(NULL, NULL, NULL,
                                                             NULL, 0u, out, 4u), 0);
    {
        const bool none[1] = { false };
        assert_int_equal((int)ming_showing_desktop_select_hidden(none, none, none,
                                                                 none, 0u, out, 4u), 0);
    }
}

/* C6 全部豁免（只有 dock + 桌面）→ 隐藏 0 个，但状态仍可进入
 * （桌面变空是合法结果：用户确实没开窗口）。 */
static void test_select_all_exempt(void **state)
{
    const bool exempt[2]      = { true, true };
    const bool skip_taskbar[2] = { false, false };
    const bool fullscreen[2]  = { false, false };
    const bool mapped[2]      = { true, true };
    size_t out[2] = { 99u, 99u };
    (void)state;

    assert_int_equal((int)ming_showing_desktop_select_hidden(exempt, skip_taskbar,
                                                             fullscreen, mapped,
                                                             2u, out, 2u), 0);
    assert_int_equal((int)out[0], 99);      /* 未被写 */
}

/* C7 "显示桌面期间新 map 的窗口也要被隐藏" —— 用同一套判定，
 * 只把"未 mapped"换成"刚 mapped"，结果必须仍被选中。
 * 否则用户点一下通知就露出一个窗口（契约隐含要求）。 */
static void test_new_window_during_showing_is_hidden(void **state)
{
    /* 一个普通窗口，进入显示桌面后才 map：mapped 已为 true，其余同 C4 */
    const bool exempt[1]      = { false };
    const bool skip_taskbar[1] = { false };
    const bool fullscreen[1]  = { false };
    const bool mapped[1]      = { true };
    size_t out[1] = { 99u };
    (void)state;

    assert_int_equal((int)ming_showing_desktop_select_hidden(exempt, skip_taskbar,
                                                             fullscreen, mapped,
                                                             1u, out, 1u), 1);
    assert_int_equal((int)out[0], 0);
}

/* ===========================================================================
 * D. 隐藏名单与恢复顺序
 * =========================================================================== */

/* D1 名单按加入顺序保存；恢复顺序**与隐藏顺序一致**（契约 §2.9 最后一条
 * "退出时必须恢复进入前的叠放顺序"）。
 *
 * 变异靶点：把 restore_order 改成逆序输出 → 本用例 FAIL。 */
static void test_restore_order_matches_hide_order(void **state)
{
    ming_showing_desktop_set_t set;
    xcb_window_t out[4];
    size_t n;
    (void)state;

    ming_showing_desktop_set_reset(&set);
    assert_true(ming_showing_desktop_set_add(&set, 0xA001u));
    assert_true(ming_showing_desktop_set_add(&set, 0xA002u));
    assert_true(ming_showing_desktop_set_add(&set, 0xA003u));

    n = ming_showing_desktop_restore_order(&set, out, 4u);
    assert_int_equal((int)n, 3);
    assert_int_equal((int)out[0], 0xA001);
    assert_int_equal((int)out[1], 0xA002);
    assert_int_equal((int)out[2], 0xA003);
}

/* D2 重复加入同一个窗口不产生重复项（多事件路径都会想隐藏它）。 */
static void test_set_add_dedupes(void **state)
{
    ming_showing_desktop_set_t set;
    (void)state;

    ming_showing_desktop_set_reset(&set);
    assert_true(ming_showing_desktop_set_add(&set, 0xB001u));
    assert_false(ming_showing_desktop_set_add(&set, 0xB001u));
    assert_int_equal((int)set.count, 1);
}

/* D3 移除保序：删中间一项后，剩下的相对顺序不变（恢复顺序依赖它）。 */
static void test_set_remove_keeps_order(void **state)
{
    ming_showing_desktop_set_t set;
    xcb_window_t out[4];
    size_t n;
    (void)state;

    ming_showing_desktop_set_reset(&set);
    assert_true(ming_showing_desktop_set_add(&set, 0xC001u));
    assert_true(ming_showing_desktop_set_add(&set, 0xC002u));
    assert_true(ming_showing_desktop_set_add(&set, 0xC003u));

    assert_true(ming_showing_desktop_set_remove(&set, 0xC002u));
    assert_false(ming_showing_desktop_set_remove(&set, 0xC002u));

    n = ming_showing_desktop_restore_order(&set, out, 4u);
    assert_int_equal((int)n, 2);
    assert_int_equal((int)out[0], 0xC001);
    assert_int_equal((int)out[1], 0xC003);
}

/* D4 contains / 容量上限：满了以后**不**覆盖已有项（丢掉早先记录会让退出
 * 恢复漏窗口）。 */
static void test_set_capacity_does_not_evict(void **state)
{
    ming_showing_desktop_set_t set;
    size_t i;
    (void)state;

    ming_showing_desktop_set_reset(&set);
    for (i = 0u; i < MING_SHOWING_DESKTOP_MAX_HIDDEN; i++) {
        assert_true(ming_showing_desktop_set_add(&set, (xcb_window_t)(0x1000u + i)));
    }
    assert_int_equal((int)set.count, MING_SHOWING_DESKTOP_MAX_HIDDEN);
    /* 再加一个：拒绝，且第一项仍在原位 */
    assert_false(ming_showing_desktop_set_add(&set, 0xDEADu));
    assert_int_equal((int)set.count, MING_SHOWING_DESKTOP_MAX_HIDDEN);
    assert_int_equal((int)set.wins[0], 0x1000);
    assert_true(ming_showing_desktop_set_contains(&set, 0x1000u));
    assert_false(ming_showing_desktop_set_contains(&set, 0xDEADu));
}

/* D5 空名单的恢复顺序 → 0（退出时没有窗口要恢复，不能崩）。 */
static void test_restore_order_empty(void **state)
{
    ming_showing_desktop_set_t set;
    xcb_window_t out[2] = { 0u, 0u };
    (void)state;

    ming_showing_desktop_set_reset(&set);
    assert_int_equal((int)ming_showing_desktop_restore_order(&set, out, 2u), 0);
}

/* ===========================================================================
 * E. 接线不变量（读源码文本）—— 抓"纯逻辑对但根本没接上"
 * =========================================================================== */

static char *read_source(const char *rel)
{
    char path[1024];
    FILE *fp;
    long len;
    char *buf;

    snprintf(path, sizeof(path), "%s/%s", MING_WM_SRC_DIR, rel);
    fp = fopen(path, "rb");
    if (fp == NULL) {
        return NULL;
    }
    if (fseek(fp, 0, SEEK_END) != 0) { fclose(fp); return NULL; }
    len = ftell(fp);
    if (len <= 0) { fclose(fp); return NULL; }
    rewind(fp);
    buf = malloc((size_t)len + 1u);
    if (buf == NULL) { fclose(fp); return NULL; }
    if (fread(buf, 1u, (size_t)len, fp) != (size_t)len) {
        free(buf);
        fclose(fp);
        return NULL;
    }
    buf[len] = '\0';
    fclose(fp);
    return buf;
}

/* 剥注释：本仓注释风格是"把旧代码原样引在注释里做解释"（本文件自己就引了
 * `wm.c:127 bool showing_desktop;`）。不剥注释，接线断言会把注释里的旧代码
 * 当成"还在生效"，变异测试立刻变成自欺。 */
static char *strip_comments(char *src)
{
    char *out = malloc(strlen(src) + 1u);
    size_t i = 0u, o = 0u;

    if (out == NULL) {
        return NULL;
    }
    while (src[i] != '\0') {
        if (src[i] == '/' && src[i + 1u] == '*') {
            i += 2u;
            while (src[i] != '\0' && !(src[i] == '*' && src[i + 1u] == '/')) {
                if (src[i] == '\n') {
                    out[o++] = '\n';
                }
                i++;
            }
            if (src[i] != '\0') {
                i += 2u;
            }
            out[o++] = ' ';
            continue;
        }
        if (src[i] == '/' && src[i + 1u] == '/') {
            while (src[i] != '\0' && src[i] != '\n') {
                i++;
            }
            out[o++] = ' ';
            continue;
        }
        out[o++] = src[i++];
    }
    out[o] = '\0';
    return out;
}

static char *read_code_only(const char *rel)
{
    char *raw = read_source(rel);
    char *code;

    if (raw == NULL) {
        return NULL;
    }
    code = strip_comments(raw);
    free(raw);
    return code;
}

static void assert_source_has(const char *rel, const char *needle)
{
    char *code = read_code_only(rel);
    assert_non_null(code);
    if (strstr(code, needle) == NULL) {
        print_message("[wiring] 未在 %s 的生效代码里找到: %s\n", rel, needle);
        free(code);
        fail();
    }
    free(code);
}

/* E1 **原缺陷的形态本身**：`showing_desktop` 必须真的被赋值。
 * 修复前它只有声明与读取，没有一处写。变异靶点：删掉所有赋值 → FAIL。 */
static void test_wiring_state_is_written(void **state)
{
    (void)state;
    assert_source_has("wm.c", "wm->showing_desktop = ");
}

/* E2 `_NET_SHOWING_DESKTOP` 必须有 ClientMessage 分支（原缺陷：完全没有）。 */
static void test_wiring_client_message_branch(void **state)
{
    (void)state;
    assert_source_has("wm.c", "MING_ATOM_NET_SHOWING_DESKTOP");
}

/* E3 解析与状态机必须真的被调用（不能"写了纯函数没人用"）。 */
static void test_wiring_calls_pure_logic(void **state)
{
    (void)state;
    assert_source_has("wm.c", "ming_showing_desktop_parse_request(");
    assert_source_has("wm.c", "ming_showing_desktop_transition(");
    assert_source_has("wm.c", "ming_showing_desktop_select_hidden(");
    assert_source_has("wm.c", "ming_showing_desktop_set_add(");
}

/* E4 属性重发：切换后必须重发 root 属性（复用 publish_desktop_props）。 */
static void test_wiring_republishes_property(void **state)
{
    (void)state;
    assert_source_has("wm.c", "publish_desktop_props(wm)");
}

/* E5 合成器必须真的跳过被标记的窗口 —— 这是"效果"的唯一落地点。
 * 只写 marker 不跳过绘制 = 用户按了还是没反应（等于没修）。 */
static void test_wiring_composite_skips_hidden(void **state)
{
    (void)state;
    assert_source_has("composite.c", "showing_desktop_hidden");
}

/* E6 map 时必须自动隐藏（否则用户点一下通知就露出窗口）。 */
static void test_wiring_map_autohides(void **state)
{
    (void)state;
    assert_source_has("wm.c", "showing_desktop_mark_new(");
}

int main(void)
{
    const struct CMUnitTest tests[] = {
        /* A 解析 */
        cmocka_unit_test(test_parse_enter),
        cmocka_unit_test(test_parse_leave),
        cmocka_unit_test(test_parse_rejects_other_values),
        /* B 状态机 */
        cmocka_unit_test(test_transition_enter),
        cmocka_unit_test(test_transition_leave),
        cmocka_unit_test(test_transition_idempotent_enter),
        cmocka_unit_test(test_transition_idempotent_leave),
        cmocka_unit_test(test_transition_fullscreen_refuses_enter),
        cmocka_unit_test(test_transition_fullscreen_allows_leave),
        cmocka_unit_test(test_transition_rejects_malformed),
        /* C 谁被隐藏 */
        cmocka_unit_test(test_type_exempt_dock_and_desktop),
        cmocka_unit_test(test_type_not_exempt_normal),
        cmocka_unit_test(test_should_hide_truth_table),
        cmocka_unit_test(test_select_hides_only_normal),
        cmocka_unit_test(test_select_empty),
        cmocka_unit_test(test_select_all_exempt),
        cmocka_unit_test(test_new_window_during_showing_is_hidden),
        /* D 名单与恢复顺序 */
        cmocka_unit_test(test_restore_order_matches_hide_order),
        cmocka_unit_test(test_set_add_dedupes),
        cmocka_unit_test(test_set_remove_keeps_order),
        cmocka_unit_test(test_set_capacity_does_not_evict),
        cmocka_unit_test(test_restore_order_empty),
        /* E 接线 */
        cmocka_unit_test(test_wiring_state_is_written),
        cmocka_unit_test(test_wiring_client_message_branch),
        cmocka_unit_test(test_wiring_calls_pure_logic),
        cmocka_unit_test(test_wiring_republishes_property),
        cmocka_unit_test(test_wiring_composite_skips_hidden),
        cmocka_unit_test(test_wiring_map_autohides),
    };

    return cmocka_run_group_tests(tests, NULL, NULL);
}
