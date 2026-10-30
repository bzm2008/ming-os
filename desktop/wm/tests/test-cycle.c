/* 职责：cmocka 单测 —— cycle.c 的窗口循环与工作区切换纯逻辑（不依赖 X server）。
 * 契约：docs/design/ming-desktop-config-schema.md
 *         `:490` window.cycle          <Alt>Tab        切换窗口      是
 *         `:491` window.cycle_reverse  <Alt><Shift>Tab 反向切换      是
 *         `:498` workspace.switch.1..9 <Super>1..9     切到工作区 N  是
 *         `:175` workspaces.count 默认 4；`:177` workspaces.wrap 默认 true
 * 状态：M7 —— 契约标为「是」级，实现前全仓 `MING_KEYSYM_TAB` 0 处、
 *       `switch_workspace` 0 处。**而顶栏一直在显示「工作区 1」**（panel.py 硬编码）。
 *
 * ── 为什么这些用例长这样 ─────────────────────────────────────────────
 * 这里防的是**三类**回归：
 *
 *   A/B/C/D 组 —— 下标算术本身。任何机器可跑（不碰 xcb）。
 *   E 组       —— **接线不变量**：读 wm.c 源码文本，断言 cycle.c 的函数
 *                真的被调用、Alt+Tab 与 Super+1..9 真的被 grab。
 *                没有这一组，把 wm.c 里那几行注释掉，A–D 组照样全绿 ——
 *                而"纯逻辑对但没接上"是本项目反复踩的坑。
 */
#include <stdarg.h>
#include <stddef.h>
#include <setjmp.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include <cmocka.h>

#include "cycle.h"

#ifndef MING_WM_SRC_DIR
#define MING_WM_SRC_DIR "."
#endif

static char *read_source(const char *name)
{
    char path[1024];
    FILE *f;
    long sz;
    char *buf;

    snprintf(path, sizeof(path), "%s/%s", MING_WM_SRC_DIR, name);
    f = fopen(path, "rb");
    if (f == NULL) {
        return NULL;
    }
    if (fseek(f, 0, SEEK_END) != 0) {
        fclose(f);
        return NULL;
    }
    sz = ftell(f);
    if (sz <= 0) {
        fclose(f);
        return NULL;
    }
    rewind(f);
    buf = (char *)malloc((size_t)sz + 1u);
    if (buf == NULL) {
        fclose(f);
        return NULL;
    }
    if (fread(buf, 1u, (size_t)sz, f) != (size_t)sz) {
        free(buf);
        fclose(f);
        return NULL;
    }
    buf[sz] = '\0';
    fclose(f);
    return buf;
}

/* ------------------------------------------------------------------ *
 * A 组：ming_cycle_step —— 环形步进
 * ------------------------------------------------------------------ */

static void test_step_forward_wraps(void **state)
{
    (void)state;
    assert_int_equal(ming_cycle_step(0, 3u, false), 1);
    assert_int_equal(ming_cycle_step(1, 3u, false), 2);
    assert_int_equal(ming_cycle_step(2, 3u, false), 0);   /* 末 → 首 */
}

static void test_step_reverse_wraps(void **state)
{
    (void)state;
    assert_int_equal(ming_cycle_step(2, 3u, true), 1);
    assert_int_equal(ming_cycle_step(1, 3u, true), 0);
    assert_int_equal(ming_cycle_step(0, 3u, true), 2);    /* 首 → 末 */
}

static void test_step_single_window_stays(void **state)
{
    (void)state;
    /* 只有一个窗口：前进和后退都必须回到 0，不能越界。 */
    assert_int_equal(ming_cycle_step(0, 1u, false), 0);
    assert_int_equal(ming_cycle_step(0, 1u, true), 0);
}

static void test_step_zero_n_is_safe(void **state)
{
    (void)state;
    /* n == 0（无窗口）不能除零、不能返回负数。 */
    assert_int_equal(ming_cycle_step(0, 0u, false), 0);
    assert_int_equal(ming_cycle_step(-1, 0u, true), 0);
}

static void test_step_clamps_dirty_cur(void **state)
{
    (void)state;
    /* 调用方可能传 -1（无当前窗口）或超界值 —— 不许产生非法下标。 */
    assert_true(ming_cycle_step(-1, 4u, false) >= 0);
    assert_true(ming_cycle_step(-1, 4u, false) < 4);
    assert_true(ming_cycle_step(99, 4u, false) >= 0);
    assert_true(ming_cycle_step(99, 4u, false) < 4);
}

/* ------------------------------------------------------------------ *
 * B 组：ming_cycle_pick —— 跳过不合格窗口
 * ------------------------------------------------------------------ */

static void test_pick_all_eligible(void **state)
{
    bool ok[3] = { true, true, true };
    (void)state;
    assert_int_equal(ming_cycle_pick(ok, 3u, 0, false), 1);
    assert_int_equal(ming_cycle_pick(ok, 3u, 2, false), 0);
    assert_int_equal(ming_cycle_pick(ok, 3u, 1, true), 0);
}

static void test_pick_skips_ineligible(void **state)
{
    /* 0 合格，1 不合格，2 合格 —— 从 0 前进应跳过 1 到 2。 */
    bool ok[3] = { true, false, true };
    (void)state;
    assert_int_equal(ming_cycle_pick(ok, 3u, 0, false), 2);
    assert_int_equal(ming_cycle_pick(ok, 3u, 2, false), 0);
}

static void test_pick_none_eligible_returns_n(void **state)
{
    bool ok[3] = { false, false, false };
    (void)state;
    /* 返回 n 表示"没有可切的目标" —— 调用方据此什么都不做，而不是乱切。 */
    assert_int_equal(ming_cycle_pick(ok, 3u, 0, false), 3u);
    assert_int_equal(ming_cycle_pick(ok, 3u, 1, true), 3u);
}

static void test_pick_only_self_eligible_returns_self(void **state)
{
    /* ★ 真实边界：3 个窗口只有当前这个合格（其余都在别的工作区）。
     * 从 0 前进走一圈回到 0 —— 这是正确的"只有自己可切"，
     * 而不是"按了没反应"（返回值仍是合法下标，调用方聚焦自己 = 无变化）。 */
    bool ok[3] = { true, false, false };
    (void)state;
    assert_int_equal(ming_cycle_pick(ok, 3u, 0, false), 0);
    assert_int_equal(ming_cycle_pick(ok, 3u, 0, true), 0);
}

static void test_pick_from_none_forward_starts_at_zero(void **state)
{
    bool ok[3] = { true, true, true };
    (void)state;
    /* from == -1（无当前窗口）：正向从 0 开始，反向从 n-1 开始。
     * 这两种情况下 `ming_cycle_step` 的钳位会把 -1 变成 0，方向会错，
     * 所以函数里单独处理了。 */
    assert_int_equal(ming_cycle_pick(ok, 3u, -1, false), 0);
    assert_int_equal(ming_cycle_pick(ok, 3u, -1, true), 2);
}

static void test_pick_null_or_empty(void **state)
{
    bool ok[1] = { true };
    (void)state;
    assert_int_equal(ming_cycle_pick(NULL, 3u, 0, false), 3u);
    assert_int_equal(ming_cycle_pick(ok, 0u, 0, false), 0u);
}

static void test_pick_two_windows_alternates(void **state)
{
    /* ★ 最常见场景：两个窗口来回切。若从自己开始找，会"按了没反应"。 */
    bool ok[2] = { true, true };
    (void)state;
    assert_int_equal(ming_cycle_pick(ok, 2u, 0, false), 1);
    assert_int_equal(ming_cycle_pick(ok, 2u, 1, false), 0);
}

/* ------------------------------------------------------------------ *
 * C 组：ming_workspace_for_key —— Super+1..9 → 工作区下标
 * ------------------------------------------------------------------ */

static void test_ws_key_basic(void **state)
{
    (void)state;
    /* 契约 `:498` Super+1 → 第 0 个工作区。 */
    assert_int_equal(ming_workspace_for_key(1, 4u, true), 0u);
    assert_int_equal(ming_workspace_for_key(2, 4u, true), 1u);
    assert_int_equal(ming_workspace_for_key(4, 4u, true), 3u);
}

static void test_ws_key_out_of_key_range(void **state)
{
    (void)state;
    /* 只有 1..9 九个键（契约 `:498`）。0 和 10 无动作。 */
    assert_int_equal(ming_workspace_for_key(0, 4u, true), UINT32_MAX);
    assert_int_equal(ming_workspace_for_key(10, 4u, true), UINT32_MAX);
}

static void test_ws_key_beyond_count_no_wrap(void **state)
{
    (void)state;
    /* wrap=false 且 num > ndesktops → 无动作，**不钳到最后一个**。
     * 钳位会让 Super+9 在 4 个工作区时跳到第 4 个 —— "看起来成功但做错事"。 */
    assert_int_equal(ming_workspace_for_key(9, 4u, false), UINT32_MAX);
    assert_int_equal(ming_workspace_for_key(5, 4u, false), UINT32_MAX);
    /* 范围内仍正常。 */
    assert_int_equal(ming_workspace_for_key(4, 4u, false), 3u);
}

static void test_ws_key_beyond_count_wraps(void **state)
{
    (void)state;
    /* wrap=true（契约 `:177` 默认）：9 键对 N 个工作区环绕。 */
    assert_int_equal(ming_workspace_for_key(5, 4u, true), 0u);
    assert_int_equal(ming_workspace_for_key(9, 4u, true), 0u);
    assert_int_equal(ming_workspace_for_key(6, 4u, true), 1u);
}

static void test_ws_key_single_desktop(void **state)
{
    (void)state;
    /* ndesktops == 1：Super+1 到第 0 个；Super+2 不 wrap 时无动作、wrap 时回 0。 */
    assert_int_equal(ming_workspace_for_key(1, 1u, true), 0u);
    assert_int_equal(ming_workspace_for_key(2, 1u, false), UINT32_MAX);
    assert_int_equal(ming_workspace_for_key(2, 1u, true), 0u);
}

static void test_ws_key_zero_desktops(void **state)
{
    (void)state;
    /* 脏值保护：0 个工作区不能产生下标（也不能除零）。 */
    assert_int_equal(ming_workspace_for_key(1, 0u, true), UINT32_MAX);
}

static void test_ws_key_nine_desktops(void **state)
{
    (void)state;
    /* 契约上限 `:175` 是 9。 */
    assert_int_equal(ming_workspace_for_key(9, 9u, true), 8u);
}

static void test_workspace_neighbor_wrap_boundaries(void **state)
{
    (void)state;
    assert_int_equal(ming_workspace_neighbor(3u, 4u, true, true), 0u);
    assert_int_equal(ming_workspace_neighbor(0u, 4u, false, true), 3u);
    assert_int_equal(ming_workspace_neighbor(3u, 4u, true, false), UINT32_MAX);
    assert_int_equal(ming_workspace_neighbor(0u, 4u, false, false), UINT32_MAX);
    assert_int_equal(ming_workspace_neighbor(1u, 4u, true, false), 2u);
    assert_int_equal(ming_workspace_neighbor(1u, 4u, false, false), 0u);
}

/* ------------------------------------------------------------------ *
 * D 组：ming_workspace_should_show —— 窗口该不该在当前工作区显示
 * ------------------------------------------------------------------ */

static void test_ws_show_same_desktop(void **state)
{
    (void)state;
    assert_true(ming_workspace_should_show(2u, 2u, false));
}

static void test_ws_show_other_desktop(void **state)
{
    (void)state;
    assert_false(ming_workspace_should_show(1u, 2u, false));
}

static void test_ws_show_sticky_always(void **state)
{
    (void)state;
    /* sticky（`_NET_WM_DESKTOP == 0xFFFFFFFF`）在所有工作区都显示。 */
    assert_true(ming_workspace_should_show(0u, 3u, true));
    assert_true(ming_workspace_should_show(0xFFFFFFFFu, 3u, false));
}

static void test_ws_show_dirty_current_hides(void **state)
{
    (void)state;
    /* current 越界时宁可少显示一个，也不要把所有窗口放出来。 */
    assert_false(ming_workspace_should_show(0u, 99u, false));
}

/* ------------------------------------------------------------------ *
 * E 组：接线不变量 —— 纯逻辑对但没接上，是本项目反复踩的坑
 * ------------------------------------------------------------------ */

/* Alt+Tab / Shift+Alt+Tab / Super+1..9 必须真的被 grab，且用对了修饰键。
 * 只看 `k_wmkeys` 表里有没有对应项 —— 没有就是"契约写了、代码没有"。 */
static void test_wiring_alt_tab_keys_registered(void **state)
{
    char *src = read_source("wm.c");
    (void)state;
    assert_non_null(src);
    /* keysym：Tab = 0xff09，数字 1..9 = 0x31..0x39。 */
    assert_non_null(strstr(src, "MING_KEYSYM_TAB"));
    assert_non_null(strstr(src, "0xff09"));
    /* 两个动作必须都在快捷键表里（契约 `:490`/`:491`）。 */
    assert_non_null(strstr(src, "window.cycle\""));
    assert_non_null(strstr(src, "window.cycle_reverse\""));
    free(src);
}

static void test_wiring_workspace_keys_registered(void **state)
{
    char *src = read_source("wm.c");
    (void)state;
    assert_non_null(src);
    /* 契约 `:498` 的 action_id 前缀。 */
    assert_non_null(strstr(src, "workspace.switch."));
    free(src);
}

/* ★ 关键：grab 时**不能**一律用 Super。
 * 原来这段代码写死 `MING_KEY_SUPER | variant[v]`，加 Alt+Tab 时若不改成
 * 逐项修饰键，Alt+Tab 会被 grab 成 Super+Tab —— 用户按 Alt+Tab 毫无反应，
 * 而日志会说 "grab 成功"。这是"假成功"的典型形态。 */
static void test_wiring_grab_uses_per_key_modifier(void **state)
{
    char *src = read_source("wm.c");
    (void)state;
    assert_non_null(src);
    /* 表项必须带自己的修饰键字段。 */
    assert_non_null(strstr(src, "MING_KEY_ALT"));
    /* grab 处必须用表项的 mod，而不是写死 Super。 */
    assert_non_null(strstr(src, "k_wmkeys[i].mod"));
    free(src);
}

/* handle_key_press 里必须真的调 cycle 与 workspace 的执行函数 ——
 * 表里有、grab 了、但 KeyPress 分派没接，等于没做。 */
static void test_wiring_keypress_dispatches(void **state)
{
    char *src = read_source("wm.c");
    (void)state;
    assert_non_null(src);
    assert_non_null(strstr(src, "cycle_windows("));
    assert_non_null(strstr(src, "switch_workspace("));
    free(src);
}

/* 切换工作区必须真的动窗口可见性 —— 只改 _NET_CURRENT_DESKTOP 属性
 * 而窗口不藏起来，用户会看到"切了工作区但窗口全在"。
 * 允许两种实现（unmap 或合成器跳过绘制），但**必须有一种真的接上**。 */
static void test_wiring_workspace_toggles_visibility(void **state)
{
    char *src = read_source("wm.c");
    (void)state;
    assert_non_null(src);
    {
        const char *unmap = strstr(src, "xcb_unmap_window");
        const char *hidden = strstr(src, "composite_set_workspace_hidden");
        assert_true(unmap != NULL || hidden != NULL);
    }
    free(src);
}

/* publish_desktop_props 必须在切换后被调用，否则 `_NET_CURRENT_DESKTOP`
 * 不更新 —— 顶栏、任务栏、外部工具全都不跟着变。 */
static void test_wiring_publish_after_switch(void **state)
{
    char *src = read_source("wm.c");
    const char *fn;
    (void)state;
    assert_non_null(src);
    fn = strstr(src, "static void switch_workspace(");
    assert_non_null(fn);
    fn = strstr(fn, "publish_desktop_props");
    assert_non_null(fn);
    free(src);
}

static void test_wiring_workspace_settings_are_consumed(void **state)
{
    char *src = read_source("wm.c");
    (void)state;
    assert_non_null(src);
    assert_non_null(strstr(src, "wm_settings_load(&wm)"));
    assert_non_null(strstr(src, "composite_config_uint_value(text, \"workspaces.count\""));
    assert_non_null(strstr(src, "wm->workspace_wrap = true"));
    assert_non_null(strstr(src, "composite_config_bool_value(text, \"workspaces.wrap\", true)"));
    assert_non_null(strstr(src, "ming_workspace_neighbor(cur, n,"));
    assert_non_null(strstr(src, "wm->workspace_wrap"));
    free(src);
}

/* 契约 `:176` 的默认名**顺序**必须逐字一致。
 * 曾经是 `"主","娱乐","工作","其他"`（后两个反了）—— 而顶栏按
 * `_NET_CURRENT_DESKTOP` 索引取名字，于是切到第 2 个工作区顶栏显示「娱乐」，
 * 契约说那里该叫「工作」。用户看不出这是 bug，只觉得"名字怪怪的"。 */
static void test_wiring_desktop_names_order_matches_contract(void **state)
{
    char *src = read_source("wm.c");
    const char *p;
    (void)state;
    assert_non_null(src);
    p = strstr(src, "defaults[MING_DEFAULT_DESKTOPS]");
    assert_non_null(p);
    /* 在数组初始化里，「主」必须在「工作」之前，「工作」必须在「娱乐」之前。 */
    {
        const char *a = strstr(p, "\"主\"");
        const char *b = strstr(p, "\"工作\"");
        const char *c = strstr(p, "\"娱乐\"");
        const char *d = strstr(p, "\"其他\"");
        assert_non_null(a);
        assert_non_null(b);
        assert_non_null(c);
        assert_non_null(d);
        assert_true(a < b);
        assert_true(b < c);
        assert_true(c < d);
    }
    free(src);
}

int main(void)
{
    const struct CMUnitTest tests[] = {
        /* A：环形步进 */
        cmocka_unit_test(test_step_forward_wraps),
        cmocka_unit_test(test_step_reverse_wraps),
        cmocka_unit_test(test_step_single_window_stays),
        cmocka_unit_test(test_step_zero_n_is_safe),
        cmocka_unit_test(test_step_clamps_dirty_cur),
        /* B：跳过不合格 / 环绕边界 */
        cmocka_unit_test(test_pick_all_eligible),
        cmocka_unit_test(test_pick_skips_ineligible),
        cmocka_unit_test(test_pick_none_eligible_returns_n),
        cmocka_unit_test(test_pick_only_self_eligible_returns_self),
        cmocka_unit_test(test_pick_from_none_forward_starts_at_zero),
        cmocka_unit_test(test_pick_null_or_empty),
        cmocka_unit_test(test_pick_two_windows_alternates),
        /* C：Super+1..9 */
        cmocka_unit_test(test_ws_key_basic),
        cmocka_unit_test(test_ws_key_out_of_key_range),
        cmocka_unit_test(test_ws_key_beyond_count_no_wrap),
        cmocka_unit_test(test_ws_key_beyond_count_wraps),
        cmocka_unit_test(test_ws_key_single_desktop),
        cmocka_unit_test(test_ws_key_zero_desktops),
        cmocka_unit_test(test_ws_key_nine_desktops),
        cmocka_unit_test(test_workspace_neighbor_wrap_boundaries),
        /* D：可见性判定 */
        cmocka_unit_test(test_ws_show_same_desktop),
        cmocka_unit_test(test_ws_show_other_desktop),
        cmocka_unit_test(test_ws_show_sticky_always),
        cmocka_unit_test(test_ws_show_dirty_current_hides),
        /* E：接线不变量 */
        cmocka_unit_test(test_wiring_alt_tab_keys_registered),
        cmocka_unit_test(test_wiring_workspace_keys_registered),
        cmocka_unit_test(test_wiring_grab_uses_per_key_modifier),
        cmocka_unit_test(test_wiring_keypress_dispatches),
        cmocka_unit_test(test_wiring_workspace_toggles_visibility),
        cmocka_unit_test(test_wiring_publish_after_switch),
        cmocka_unit_test(test_wiring_workspace_settings_are_consumed),
        cmocka_unit_test(test_wiring_desktop_names_order_matches_contract),
    };
    return cmocka_run_group_tests(tests, NULL, NULL);
}
