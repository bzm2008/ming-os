/* 职责：cmocka 单测 —— superkey.c 的「裸 <Super> 松开」手势状态机（不依赖 X server）。
 * 契约：docs/design/ming-desktop-config-schema.md
 *         `:467` launcher.toggle  <Super>  打开/关闭启动器  是
 * 状态：M7 —— 契约标为「是」级，实现前 `k_wmkeys[MING_WMKEY_LAUNCHER_TOGGLE]`
 *       是**故意留空**的：裸 Super 不能用"抓到就分派"，
 *       否则每按一次 Super+D 都会先弹一次启动器。
 *
 * ── 这里防的三类回归 ─────────────────────────────────────────────────
 *   A 组 —— 正常轻点/长按/组合键前缀的基本语义。
 *   B 组 —— **边界**：自动重复、时钟倒退、重复 release、IDLE 时 release。
 *          这些都是"用户不会理解、但真机上会发生"的情况。
 *   C 组 —— **接线不变量**：读 wm.c 源码文本，断言
 *           ① 有 XCB_KEY_RELEASE 分支（没有它，这个手势永远不可能触发）
 *           ② 裸 Super 的 keycode 被记录并 grab 了
 *           ③ handle_key_press 里 Super 走的是"记录并 return"而不是普通分派
 *           ④ 别的键按下时会把状态弄脏
 *           **没有 C 组，把 wm.c 里那些调用注释掉，A/B 组照样全绿** ——
 *           而"纯逻辑对但没接上"是本项目反复踩的坑（今晚已 8 次）。
 */
#include <stdarg.h>
#include <stddef.h>
#include <setjmp.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include <cmocka.h>

#include "superkey.h"

#ifndef MING_WM_SRC_DIR
#define MING_WM_SRC_DIR "."
#endif

/* ------------------------------------------------------------------ */
/* A 组：基本语义                                                       */
/* ------------------------------------------------------------------ */

/* 初始就是 IDLE，且各计数为 0。 */
static void test_reset_yields_idle(void **state)
{
    ming_superkey_t sk;
    (void)state;

    memset(&sk, 0xff, sizeof(sk));   /* 故意填脏，证明 reset 真的全清 */
    ming_superkey_reset(&sk);

    assert_int_equal(sk.state, MING_SUPERKEY_IDLE);
    assert_int_equal(sk.down_at_ms, 0u);
    assert_int_equal(sk.tap_count, 0u);
    assert_int_equal(sk.reject_slow, 0u);
    assert_int_equal(sk.reject_dirty, 0u);
    assert_false(ming_superkey_is_down(&sk));
}

/* 轻点（按下 100ms 后松开）→ 触发。 */
static void test_tap_fires(void **state)
{
    ming_superkey_t sk;
    (void)state;

    ming_superkey_reset(&sk);
    ming_superkey_press_super(&sk, 1000u);
    assert_int_equal(sk.state, MING_SUPERKEY_DOWN_CLEAN);
    assert_true(ming_superkey_is_down(&sk));

    assert_true(ming_superkey_release_super(&sk, 1100u, MING_SUPERKEY_TAP_MS));
    assert_int_equal(sk.state, MING_SUPERKEY_IDLE);
    assert_int_equal(sk.tap_count, 1u);
}

/* 长按（按住 600ms）→ **不**触发。 */
static void test_long_press_does_not_fire(void **state)
{
    ming_superkey_t sk;
    (void)state;

    ming_superkey_reset(&sk);
    ming_superkey_press_super(&sk, 1000u);

    assert_false(ming_superkey_release_super(&sk, 1600u, MING_SUPERKEY_TAP_MS));
    assert_int_equal(sk.state, MING_SUPERKEY_IDLE);
    assert_int_equal(sk.tap_count, 0u);
    assert_int_equal(sk.reject_slow, 1u);
}

/* **最关键的一条**：Super 按下后按了别的键 → 松开时不触发。
 * 这正是原缺陷（"每次 Super+D 都先弹启动器"）的回归防线。 */
static void test_combo_prefix_does_not_fire(void **state)
{
    ming_superkey_t sk;
    (void)state;

    ming_superkey_reset(&sk);
    ming_superkey_press_super(&sk, 1000u);

    /* 用户按了 D（此时 Super 还按着） */
    assert_true(ming_superkey_press_other(&sk));
    assert_int_equal(sk.state, MING_SUPERKEY_DOWN_DIRTY);

    /* 即使 100ms 内就松开，也**不能**弹启动器 */
    assert_false(ming_superkey_release_super(&sk, 1100u, MING_SUPERKEY_TAP_MS));
    assert_int_equal(sk.tap_count, 0u);
    assert_int_equal(sk.reject_dirty, 1u);
}

/* 没有 Super 按着时按别的键 → 状态不变（返回 false）。 */
static void test_other_key_without_super_is_noop(void **state)
{
    ming_superkey_t sk;
    (void)state;

    ming_superkey_reset(&sk);
    assert_false(ming_superkey_press_other(&sk));
    assert_int_equal(sk.state, MING_SUPERKEY_IDLE);
}

/* 连按两次轻点 → 两次都触发（toggle 两次 = 开又关）。 */
static void test_two_taps_fire_twice(void **state)
{
    ming_superkey_t sk;
    (void)state;

    ming_superkey_reset(&sk);
    ming_superkey_press_super(&sk, 1000u);
    assert_true(ming_superkey_release_super(&sk, 1050u, MING_SUPERKEY_TAP_MS));
    ming_superkey_press_super(&sk, 2000u);
    assert_true(ming_superkey_release_super(&sk, 2050u, MING_SUPERKEY_TAP_MS));

    assert_int_equal(sk.tap_count, 2u);
}

/* ------------------------------------------------------------------ */
/* B 组：边界 —— 真机上会发生、但用户不会理解的情况                      */
/* ------------------------------------------------------------------ */

/* **键盘自动重复**：按住时连续来 KeyPress，每次都不能重置计时器。
 * 否则"长按"永远超不过阈值，保护形同虚设。 */
static void test_autorepeat_does_not_reset_timer(void **state)
{
    ming_superkey_t sk;
    (void)state;

    ming_superkey_reset(&sk);
    ming_superkey_press_super(&sk, 1000u);
    /* 按住不放，自动重复连发（X 的重复速率常见 30ms） */
    ming_superkey_press_super(&sk, 1030u);
    ming_superkey_press_super(&sk, 1060u);
    ming_superkey_press_super(&sk, 1090u);
    assert_int_equal(sk.down_at_ms, 1000u);   /* ★ 没被重置 */

    /* 松手时距**最初**按下已 600ms → 必须判成长按 */
    assert_false(ming_superkey_release_super(&sk, 1600u, MING_SUPERKEY_TAP_MS));
    assert_int_equal(sk.reject_slow, 1u);
}

/* 自动重复不能把已经脏的状态洗白。 */
static void test_autorepeat_does_not_clean_dirty_state(void **state)
{
    ming_superkey_t sk;
    (void)state;

    ming_superkey_reset(&sk);
    ming_superkey_press_super(&sk, 1000u);
    (void)ming_superkey_press_other(&sk);          /* 脏了 */
    ming_superkey_press_super(&sk, 1030u);         /* 自动重复 */

    assert_int_equal(sk.state, MING_SUPERKEY_DOWN_DIRTY);
}

/* **时钟倒退**：差值当 0 处理 → 判成极快轻点（触发），**不是**天文数字。
 * 若实现写成 `now - down` 无符号下溢，这里会得到一个巨大的 held，
 * 轻点被误判成长按 —— 功能看起来"完全没实现"。 */
static void test_clock_going_backwards_fires_not_overflows(void **state)
{
    ming_superkey_t sk;
    (void)state;

    ming_superkey_reset(&sk);
    ming_superkey_press_super(&sk, 5000u);
    /* 单调时钟理论上不倒退；这里是防御性断言 */
    assert_true(ming_superkey_release_super(&sk, 4000u, MING_SUPERKEY_TAP_MS));
    assert_int_equal(sk.tap_count, 1u);
}

/* IDLE 时收到 release（启动前就按着 Super / 按下事件被别的客户端吃掉）
 * → 不触发、也不计入任何统计。 */
static void test_release_without_press_is_ignored(void **state)
{
    ming_superkey_t sk;
    (void)state;

    ming_superkey_reset(&sk);
    assert_false(ming_superkey_release_super(&sk, 1000u, MING_SUPERKEY_TAP_MS));
    assert_int_equal(sk.state, MING_SUPERKEY_IDLE);
    assert_int_equal(sk.tap_count, 0u);
    assert_int_equal(sk.reject_slow, 0u);
    assert_int_equal(sk.reject_dirty, 0u);
}

/* 边界：恰好等于阈值 → **不**触发（`< tap_ms` 而非 `<=`）。
 * 写 `<=` 的话阈值实际变成 401ms，与文档不符。 */
static void test_exactly_threshold_does_not_fire(void **state)
{
    ming_superkey_t sk;
    (void)state;

    ming_superkey_reset(&sk);
    ming_superkey_press_super(&sk, 1000u);
    assert_false(ming_superkey_release_super(
        &sk, 1000u + MING_SUPERKEY_TAP_MS, MING_SUPERKEY_TAP_MS));
    assert_int_equal(sk.reject_slow, 1u);
}

/* 边界：阈值差 1ms → 触发。 */
static void test_one_ms_under_threshold_fires(void **state)
{
    ming_superkey_t sk;
    (void)state;

    ming_superkey_reset(&sk);
    ming_superkey_press_super(&sk, 1000u);
    assert_true(ming_superkey_release_super(
        &sk, 1000u + MING_SUPERKEY_TAP_MS - 1u, MING_SUPERKEY_TAP_MS));
    assert_int_equal(sk.tap_count, 1u);
}

/* 一次触发后状态完全归零，可以立刻再来一次。 */
static void test_state_cleared_after_release(void **state)
{
    ming_superkey_t sk;
    (void)state;

    ming_superkey_reset(&sk);
    ming_superkey_press_super(&sk, 1000u);
    (void)ming_superkey_release_super(&sk, 1050u, MING_SUPERKEY_TAP_MS);

    assert_int_equal(sk.state, MING_SUPERKEY_IDLE);
    assert_int_equal(sk.down_at_ms, 0u);
    assert_false(ming_superkey_is_down(&sk));
}

/* NULL 安全：所有入口都要能接 NULL 而不崩（键盘层异常路径会用到）。 */
static void test_null_safety(void **state)
{
    (void)state;

    ming_superkey_reset(NULL);
    ming_superkey_press_super(NULL, 1000u);
    assert_false(ming_superkey_press_other(NULL));
    assert_false(ming_superkey_release_super(NULL, 1000u, 400u));
    assert_false(ming_superkey_is_down(NULL));
}

/* 状态名映射完整（日志与测试都用它，写错会让人误判）。 */
static void test_state_names(void **state)
{
    (void)state;

    assert_string_equal(ming_superkey_state_name(MING_SUPERKEY_IDLE), "idle");
    assert_string_equal(ming_superkey_state_name(MING_SUPERKEY_DOWN_CLEAN),
                        "down-clean");
    assert_string_equal(ming_superkey_state_name(MING_SUPERKEY_DOWN_DIRTY),
                        "down-dirty");
    assert_string_equal(ming_superkey_state_name((ming_superkey_state_t)99),
                        "unknown");
}

/* ------------------------------------------------------------------ */
/* C 组：接线不变量 —— 读 wm.c 源码，断言真的接上了                      */
/* ------------------------------------------------------------------ */

static char *read_src(const char *name)
{
    char path[1024];
    FILE *f;
    long n;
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
    n = ftell(f);
    if (n < 0) {
        fclose(f);
        return NULL;
    }
    rewind(f);
    buf = (char *)malloc((size_t)n + 1u);
    if (buf == NULL) {
        fclose(f);
        return NULL;
    }
    if (fread(buf, 1u, (size_t)n, f) != (size_t)n) {
        free(buf);
        fclose(f);
        return NULL;
    }
    buf[n] = '\0';
    fclose(f);
    return buf;
}

/* ① 主循环必须有 XCB_KEY_RELEASE 分支 —— 没有它，这个手势永远不可能触发。 */
static void test_wiring_key_release_handled(void **state)
{
    char *src = read_src("wm.c");
    (void)state;

    assert_non_null(src);
    assert_non_null(strstr(src, "case XCB_KEY_RELEASE:"));
    assert_non_null(strstr(src, "handle_key_release("));
    free(src);
}

/* ② 裸 Super 的 keycode 必须被记录并 grab（左右两个键符）。 */
static void test_wiring_bare_super_grabbed(void **state)
{
    char *src = read_src("wm.c");
    (void)state;

    assert_non_null(src);
    assert_non_null(strstr(src, "MING_KEYSYM_SUPER_L"));
    assert_non_null(strstr(src, "MING_KEYSYM_SUPER_R"));
    assert_non_null(strstr(src, "g_super_keycode"));
    free(src);
}

/* ③ handle_key_press 里 Super 走的是"喂状态机并 return"，不是普通分派。 */
static void test_wiring_super_press_feeds_state_machine(void **state)
{
    char *src = read_src("wm.c");
    (void)state;

    assert_non_null(src);
    assert_non_null(strstr(src, "ming_superkey_press_super("));
    assert_non_null(strstr(src, "superkey_is_super_keycode("));
    free(src);
}

/* ④ 按别的键时必须把状态弄脏（否则 Super+D 仍会弹启动器）。 */
static void test_wiring_other_key_marks_dirty(void **state)
{
    char *src = read_src("wm.c");
    (void)state;

    assert_non_null(src);
    assert_non_null(strstr(src, "ming_superkey_press_other("));
    free(src);
}

/* ⑤ 触发后必须真的把 launcher.toggle 递出去（不是只计数）。 */
static void test_wiring_release_dispatches_launcher_toggle(void **state)
{
    char *src = read_src("wm.c");
    (void)state;

    assert_non_null(src);
    assert_non_null(strstr(src, "MING_WMKEY_LAUNCHER_TOGGLE"));
    /* 必须有"release 触发 → dispatch LAUNCHER_TOGGLE"的那一段 */
    assert_non_null(strstr(src, "ming_superkey_release_super("));
    free(src);
}

/* ⑥ 阈值用常量而不是魔法数字散落各处。 */
static void test_wiring_uses_named_threshold(void **state)
{
    char *src = read_src("wm.c");
    (void)state;

    assert_non_null(src);
    assert_non_null(strstr(src, "MING_SUPERKEY_TAP_MS"));
    free(src);
}

int main(void)
{
    const struct CMUnitTest tests[] = {
        /* A 组：基本语义 */
        cmocka_unit_test(test_reset_yields_idle),
        cmocka_unit_test(test_tap_fires),
        cmocka_unit_test(test_long_press_does_not_fire),
        cmocka_unit_test(test_combo_prefix_does_not_fire),
        cmocka_unit_test(test_other_key_without_super_is_noop),
        cmocka_unit_test(test_two_taps_fire_twice),
        /* B 组：边界 */
        cmocka_unit_test(test_autorepeat_does_not_reset_timer),
        cmocka_unit_test(test_autorepeat_does_not_clean_dirty_state),
        cmocka_unit_test(test_clock_going_backwards_fires_not_overflows),
        cmocka_unit_test(test_release_without_press_is_ignored),
        cmocka_unit_test(test_exactly_threshold_does_not_fire),
        cmocka_unit_test(test_one_ms_under_threshold_fires),
        cmocka_unit_test(test_state_cleared_after_release),
        cmocka_unit_test(test_null_safety),
        cmocka_unit_test(test_state_names),
        /* C 组：接线不变量 */
        cmocka_unit_test(test_wiring_key_release_handled),
        cmocka_unit_test(test_wiring_bare_super_grabbed),
        cmocka_unit_test(test_wiring_super_press_feeds_state_machine),
        cmocka_unit_test(test_wiring_other_key_marks_dirty),
        cmocka_unit_test(test_wiring_release_dispatches_launcher_toggle),
        cmocka_unit_test(test_wiring_uses_named_threshold),
    };
    return cmocka_run_group_tests(tests, NULL, NULL);
}
