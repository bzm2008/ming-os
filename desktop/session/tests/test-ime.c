/* 职责：`session-ime.c` 的纯逻辑单测（cmocka）。
 *
 *       覆盖契约 §1.2 `input.im_module` 的**全部**取值与边界：
 *         · fcitx5 → 5 个变量，值都是 "fcitx"（**不是 fcitx5**）
 *         · ibus   → 5 个变量，值都是 "ibus"
 *         · none   → 0 个变量（且 apply 时要 unset 旧值）
 *         · XMODIFIERS 的值带 "@im=" 前缀（X11 既定格式）
 *         · NULL / "" / 全空白 → 回退 fcitx5，且**不算**"不可识别"
 *         · "FCITX5" / "Ibus"（大小写）→ 正确识别
 *         · "fcitx5 " / " fcitx 5"（空白）→ 正确识别
 *         · "garbage" / 超长串 → 回退 fcitx5 且报告 unrecognized
 *         · cap 不足 → 只写 cap 组、返回 cap、不越界
 *         · names/values 为 NULL 或 cap==0 → 返回 0
 *         · apply 真的把变量写进本进程环境（读回 getenv 验证）
 *         · apply 在 none 时把旧值清掉（getenv 返回 NULL）
 *
 *       这些用例不依赖 X、不依赖 dbus、不依赖真输入法 —— 真正"中文能打字"
 *       只有在装了 fcitx5 的机器上敲键才能验证（见交付说明的"必须真机"清单）。
 *
 * 契约：docs/design/ming-desktop-config-schema.md §1.2
 * 状态：de-ming-2650 P0（中文用户打不了字）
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

#include <cmocka.h>

#include "session-ime.h"

/* ---- A 组：归一化 ---------------------------------------------------- */

static void test_normalize_fcitx5(void **state)
{
    int un = -1;
    (void)state;
    assert_string_equal(ming_ime_module("fcitx5", &un), MING_IME_FCITX5);
    assert_int_equal(un, 0);
}

static void test_normalize_fcitx_alias(void **state)
{
    int un = -1;
    (void)state;
    /* 26.4.x 的 .xinputrc 里框架名写作 fcitx；两者都认。 */
    assert_string_equal(ming_ime_module("fcitx", &un), MING_IME_FCITX5);
    assert_int_equal(un, 0);
}

static void test_normalize_ibus(void **state)
{
    int un = -1;
    (void)state;
    assert_string_equal(ming_ime_module("ibus", &un), MING_IME_IBUS);
    assert_int_equal(un, 0);
}

static void test_normalize_none(void **state)
{
    int un = -1;
    (void)state;
    assert_string_equal(ming_ime_module("none", &un), MING_IME_NONE);
    assert_int_equal(un, 0);
}

static void test_normalize_case_insensitive(void **state)
{
    (void)state;
    assert_string_equal(ming_ime_module("FCITX5", NULL), MING_IME_FCITX5);
    assert_string_equal(ming_ime_module("Ibus", NULL), MING_IME_IBUS);
    assert_string_equal(ming_ime_module("NoNe", NULL), MING_IME_NONE);
}

static void test_normalize_whitespace(void **state)
{
    (void)state;
    assert_string_equal(ming_ime_module("  fcitx5  ", NULL), MING_IME_FCITX5);
    assert_string_equal(ming_ime_module(" ibus\t", NULL), MING_IME_IBUS);
    /* "fcitx 5" 这种写坏的形式也认（去空白后比较） */
    assert_string_equal(ming_ime_module("fcitx 5", NULL), MING_IME_FCITX5);
}

static void test_normalize_null_is_default_not_unrecognized(void **state)
{
    int un = -1;
    (void)state;
    /* 没配 ≠ 配错：NULL / 空串 / 全空白都不该报 unrecognized。 */
    assert_string_equal(ming_ime_module(NULL, &un), MING_IME_FCITX5);
    assert_int_equal(un, 0);

    un = -1;
    assert_string_equal(ming_ime_module("", &un), MING_IME_FCITX5);
    assert_int_equal(un, 0);

    un = -1;
    assert_string_equal(ming_ime_module("   ", &un), MING_IME_FCITX5);
    assert_int_equal(un, 0);
}

static void test_normalize_garbage_falls_back_and_reports(void **state)
{
    int un = -1;
    (void)state;
    assert_string_equal(ming_ime_module("garbage", &un), MING_IME_FCITX5);
    assert_int_equal(un, 1);

    un = -1;
    assert_string_equal(ming_ime_module("sogou", &un), MING_IME_FCITX5);
    assert_int_equal(un, 1);
}

static void test_normalize_overlong_is_unrecognized(void **state)
{
    int un = -1;
    char big[128];
    (void)state;
    memset(big, 'x', sizeof(big) - 1u);
    big[sizeof(big) - 1u] = '\0';
    assert_string_equal(ming_ime_module(big, &un), MING_IME_FCITX5);
    assert_int_equal(un, 1);
}

/* ---- B 组：环境变量表 ------------------------------------------------ */

static void test_env_fcitx5_values_are_fcitx(void **state)
{
    const char *names[MING_IME_ENV_CAP];
    const char *values[MING_IME_ENV_CAP];
    size_t n, i;
    (void)state;

    n = ming_ime_env(MING_IME_FCITX5, names, values, MING_IME_ENV_CAP);
    assert_int_equal(n, 5u);

    /* 契约/legacy 约定：框架叫 fcitx5，变量值是 fcitx。 */
    for (i = 0u; i < n; i++) {
        if (strcmp(names[i], "XMODIFIERS") == 0) {
            assert_string_equal(values[i], "@im=fcitx");
        } else {
            assert_string_equal(values[i], "fcitx");
        }
    }
    /* 五个变量名逐个钉死（顺序即导出顺序） */
    assert_string_equal(names[0], "GTK_IM_MODULE");
    assert_string_equal(names[1], "QT_IM_MODULE");
    assert_string_equal(names[2], "XMODIFIERS");
    assert_string_equal(names[3], "SDL_IM_MODULE");
    assert_string_equal(names[4], "GLFW_IM_MODULE");
}

static void test_env_ibus_values_are_ibus(void **state)
{
    const char *names[MING_IME_ENV_CAP];
    const char *values[MING_IME_ENV_CAP];
    size_t n, i;
    (void)state;

    n = ming_ime_env(MING_IME_IBUS, names, values, MING_IME_ENV_CAP);
    assert_int_equal(n, 5u);
    for (i = 0u; i < n; i++) {
        if (strcmp(names[i], "XMODIFIERS") == 0) {
            assert_string_equal(values[i], "@im=ibus");
        } else {
            assert_string_equal(values[i], "ibus");
        }
    }
}

static void test_env_none_exports_nothing(void **state)
{
    const char *names[MING_IME_ENV_CAP];
    const char *values[MING_IME_ENV_CAP];
    (void)state;
    assert_int_equal(ming_ime_env(MING_IME_NONE, names, values,
                                  MING_IME_ENV_CAP), 0u);
}

static void test_env_accepts_raw_value(void **state)
{
    const char *names[MING_IME_ENV_CAP];
    const char *values[MING_IME_ENV_CAP];
    (void)state;
    /* 直接传 settings 里的原始值也应工作（内部再归一化） */
    assert_int_equal(ming_ime_env("IBUS", names, values, MING_IME_ENV_CAP), 5u);
    assert_string_equal(values[0], "ibus");
}

static void test_env_capacity_not_exceeded(void **state)
{
    const char *names[MING_IME_ENV_CAP];
    const char *values[MING_IME_ENV_CAP];
    (void)state;

    /* cap=2：只写前 2 组，返回 2，第 3 组保持哨兵值（证明没越界） */
    names[2] = "SENTINEL";
    values[2] = "SENTINEL";
    assert_int_equal(ming_ime_env(MING_IME_FCITX5, names, values, 2u), 2u);
    assert_string_equal(names[0], "GTK_IM_MODULE");
    assert_string_equal(names[1], "QT_IM_MODULE");
    assert_string_equal(names[2], "SENTINEL");
    assert_string_equal(values[2], "SENTINEL");

    assert_int_equal(ming_ime_env(MING_IME_FCITX5, names, values, 1u), 1u);
    assert_int_equal(ming_ime_env(MING_IME_FCITX5, names, values, 0u), 0u);
}

static void test_env_null_args_safe(void **state)
{
    const char *names[MING_IME_ENV_CAP];
    const char *values[MING_IME_ENV_CAP];
    (void)state;
    assert_int_equal(ming_ime_env(MING_IME_FCITX5, NULL, values,
                                  MING_IME_ENV_CAP), 0u);
    assert_int_equal(ming_ime_env(MING_IME_FCITX5, names, NULL,
                                  MING_IME_ENV_CAP), 0u);
}

/* ---- C 组：真正写进进程环境 ------------------------------------------ */

static void test_apply_sets_env_for_fcitx5(void **state)
{
    int unset_n = -1, failed = -1;
    (void)state;

    unsetenv("GTK_IM_MODULE");
    unsetenv("QT_IM_MODULE");
    unsetenv("XMODIFIERS");
    unsetenv("SDL_IM_MODULE");
    unsetenv("GLFW_IM_MODULE");

    assert_int_equal(ming_ime_apply("fcitx5", &unset_n, &failed), 5);
    assert_int_equal(failed, 0);
    assert_int_equal(unset_n, 0);

    assert_string_equal(getenv("GTK_IM_MODULE"), "fcitx");
    assert_string_equal(getenv("QT_IM_MODULE"), "fcitx");
    assert_string_equal(getenv("XMODIFIERS"), "@im=fcitx");
    assert_string_equal(getenv("SDL_IM_MODULE"), "fcitx");
    assert_string_equal(getenv("GLFW_IM_MODULE"), "fcitx");
}

static void test_apply_sets_env_for_ibus(void **state)
{
    int failed = -1;
    (void)state;
    assert_int_equal(ming_ime_apply("ibus", NULL, &failed), 5);
    assert_int_equal(failed, 0);
    assert_string_equal(getenv("GTK_IM_MODULE"), "ibus");
    assert_string_equal(getenv("XMODIFIERS"), "@im=ibus");
}

static void test_apply_none_unsets_existing(void **state)
{
    int unset_n = -1, failed = -1;
    (void)state;

    /* 先设成 fcitx5，再切 none —— 变量必须**消失**，不是变成空串。 */
    assert_int_equal(ming_ime_apply("fcitx5", NULL, NULL), 5);
    assert_non_null(getenv("GTK_IM_MODULE"));

    assert_int_equal(ming_ime_apply("none", &unset_n, &failed), 0);
    assert_int_equal(failed, 0);
    assert_int_equal(unset_n, 5);

    assert_null(getenv("GTK_IM_MODULE"));
    assert_null(getenv("QT_IM_MODULE"));
    assert_null(getenv("XMODIFIERS"));
    assert_null(getenv("SDL_IM_MODULE"));
    assert_null(getenv("GLFW_IM_MODULE"));
}

static void test_apply_overwrites_stale_value(void **state)
{
    int failed = -1;
    (void)state;
    /* 会话可能从父进程继承了旧值：apply 必须覆盖，不能"已存在就跳过"。 */
    setenv("GTK_IM_MODULE", "ibus", 1);
    assert_int_equal(ming_ime_apply("fcitx5", NULL, &failed), 5);
    assert_int_equal(failed, 0);
    assert_string_equal(getenv("GTK_IM_MODULE"), "fcitx");
}

static void test_apply_garbage_falls_back_to_fcitx5(void **state)
{
    (void)state;
    assert_int_equal(ming_ime_apply("garbage", NULL, NULL), 5);
    assert_string_equal(getenv("GTK_IM_MODULE"), "fcitx");
}

int main(void)
{
    const struct CMUnitTest tests[] = {
        /* A：归一化 */
        cmocka_unit_test(test_normalize_fcitx5),
        cmocka_unit_test(test_normalize_fcitx_alias),
        cmocka_unit_test(test_normalize_ibus),
        cmocka_unit_test(test_normalize_none),
        cmocka_unit_test(test_normalize_case_insensitive),
        cmocka_unit_test(test_normalize_whitespace),
        cmocka_unit_test(test_normalize_null_is_default_not_unrecognized),
        cmocka_unit_test(test_normalize_garbage_falls_back_and_reports),
        cmocka_unit_test(test_normalize_overlong_is_unrecognized),
        /* B：环境变量表 */
        cmocka_unit_test(test_env_fcitx5_values_are_fcitx),
        cmocka_unit_test(test_env_ibus_values_are_ibus),
        cmocka_unit_test(test_env_none_exports_nothing),
        cmocka_unit_test(test_env_accepts_raw_value),
        cmocka_unit_test(test_env_capacity_not_exceeded),
        cmocka_unit_test(test_env_null_args_safe),
        /* C：真正写进进程环境 */
        cmocka_unit_test(test_apply_sets_env_for_fcitx5),
        cmocka_unit_test(test_apply_sets_env_for_ibus),
        cmocka_unit_test(test_apply_none_unsets_existing),
        cmocka_unit_test(test_apply_overwrites_stale_value),
        cmocka_unit_test(test_apply_garbage_falls_back_to_fcitx5),
    };
    return cmocka_run_group_tests(tests, NULL, NULL);
}
