/* 职责：`session-read-aloud.c` 的纯逻辑单测（cmocka）。
 *
 *       覆盖契约 :271 `care.read_aloud` 的**全部** (设置值, orca 存在性) 组合，
 *       外加日志事件名与 warn 级别的映射：
 *
 *         · 设置 false + orca 在   → SKIP_DISABLED（**不看 orca**）
 *         · 设置 false + orca 不在 → SKIP_DISABLED（**不记 warn** ← 关键）
 *         · 设置 true  + orca 在   → RUN
 *         · 设置 true  + orca 不在 → NOT_INSTALLED（warn 级）
 *         · 非法的强转值           → 落到 SKIP_DISABLED，事件名不为 NULL
 *         · 三个事件名**互不相同**（否则日志里分不清跳过和缺装）
 *         · should_spawn 只在 RUN 时 true
 *
 *       **为什么"设置 false + orca 不在"这一条要单独测**：
 *       默认值的组合是"关闭 + 没装"，那是**绝大多数机器**的正常状态。
 *       如果它记 warn，日志里天天有一条假告警，真告警就没人看了 ——
 *       这是本项目反复踩过的"假失败"形态。
 *
 *       这些用例不依赖 X、不依赖 dbus、不依赖真 orca —— 真正"读屏能朗读"
 *       必须在装了 orca + AT-SPI 的机器上敲键验证（见交付说明的必须真机清单）。
 *
 * 契约：docs/design/ming-desktop-config-schema.md:271 / :278
 * 状态：M7 Beta 硬化（契约键 0 后端）
 * 负责人：ming-session（会话总管）
 */
#include <stdarg.h>
#include <stddef.h>
#include <setjmp.h>
#include <string.h>

#include <cmocka.h>

#include "session-read-aloud.h"

/* ------------------------------------------------------------------ */
/* 四象限：设置 × orca                                                 */
/* ------------------------------------------------------------------ */

static void test_disabled_present_skips(void **state)
{
    (void)state;
    /* 设置关：用户明确不要读屏。orca 装着也不该拉起。 */
    assert_int_equal(ming_read_aloud_decide(false, true),
                     MING_READ_ALOUD_SKIP_DISABLED);
}

static void test_disabled_absent_skips_without_warn(void **state)
{
    (void)state;
    /* ★ 默认状态（契约 :271 默认 false + 镜像里不装 orca）。
     * 必须是 SKIP_DISABLED 而不是 NOT_INSTALLED —— 否则天天一条假 warn。 */
    ming_read_aloud_action a = ming_read_aloud_decide(false, false);
    assert_int_equal(a, MING_READ_ALOUD_SKIP_DISABLED);
    assert_false(ming_read_aloud_is_warn(a));
}

static void test_enabled_present_runs(void **state)
{
    (void)state;
    assert_int_equal(ming_read_aloud_decide(true, true), MING_READ_ALOUD_RUN);
}

static void test_enabled_absent_is_not_installed(void **state)
{
    (void)state;
    /* 契约 :278 的会话侧等价：用户要读屏但没装 → 如实报，绝不假装成功。 */
    ming_read_aloud_action a = ming_read_aloud_decide(true, false);
    assert_int_equal(a, MING_READ_ALOUD_NOT_INSTALLED);
    assert_true(ming_read_aloud_is_warn(a));
}

/* ------------------------------------------------------------------ */
/* 事件名                                                              */
/* ------------------------------------------------------------------ */

static void test_event_names_are_distinct(void **state)
{
    (void)state;
    /* 三个事件名必须互不相同 —— 否则日志里"跳过"和"缺装"混成一条，
     * 排查时只能去翻 settings.json 才知道到底哪种。 */
    const char *a = ming_read_aloud_event(MING_READ_ALOUD_SKIP_DISABLED);
    const char *b = ming_read_aloud_event(MING_READ_ALOUD_NOT_INSTALLED);
    const char *c = ming_read_aloud_event(MING_READ_ALOUD_RUN);

    assert_non_null(a);
    assert_non_null(b);
    assert_non_null(c);
    assert_string_not_equal(a, b);
    assert_string_not_equal(a, c);
    assert_string_not_equal(b, c);
}

static void test_event_names_are_stable(void **state)
{
    (void)state;
    /* 事件名是**日志契约**：运维/脚本会 grep 它们做告警。
     * 钉死字面值，避免有人顺手改名把外部告警打哑。 */
    assert_string_equal(ming_read_aloud_event(MING_READ_ALOUD_SKIP_DISABLED),
                        "read-aloud-disabled");
    assert_string_equal(ming_read_aloud_event(MING_READ_ALOUD_NOT_INSTALLED),
                        "read-aloud-missing");
    assert_string_equal(ming_read_aloud_event(MING_READ_ALOUD_RUN),
                        "read-aloud");
}

static void test_event_never_null_on_garbage(void **state)
{
    (void)state;
    /* 非法值（比如从 D-Bus 转进来的脏数字）必须仍有事件名 ——
     * 记日志的路径上返回 NULL 会让 log_event 里的 printf 崩。 */
    ming_read_aloud_action bogus = (ming_read_aloud_action)99;
    assert_non_null(ming_read_aloud_event(bogus));
    assert_false(ming_read_aloud_is_warn(bogus));
    assert_false(ming_read_aloud_should_spawn(bogus));
}

/* ------------------------------------------------------------------ */
/* should_spawn                                                        */
/* ------------------------------------------------------------------ */

static void test_should_spawn_only_for_run(void **state)
{
    (void)state;
    assert_true(ming_read_aloud_should_spawn(MING_READ_ALOUD_RUN));
    assert_false(ming_read_aloud_should_spawn(MING_READ_ALOUD_SKIP_DISABLED));
    assert_false(ming_read_aloud_should_spawn(MING_READ_ALOUD_NOT_INSTALLED));
}

/* ------------------------------------------------------------------ */
/* 组件名常量与契约对齐                                                 */
/* ------------------------------------------------------------------ */

static void test_component_and_binary_names(void **state)
{
    (void)state;
    /* 组件名进 RestartComponent / 日志 / 降级台账；可执行名进 spawn。
     * 与契约 :271 的「依赖 orca」对齐 —— 改成别的名字就等于换了实现。 */
    assert_string_equal(MING_READ_ALOUD_COMPONENT, "read-aloud");
    assert_string_equal(MING_READ_ALOUD_BINARY, "orca");
}

/* ------------------------------------------------------------------ */

int main(void)
{
    const struct CMUnitTest tests[] = {
        cmocka_unit_test(test_disabled_present_skips),
        cmocka_unit_test(test_disabled_absent_skips_without_warn),
        cmocka_unit_test(test_enabled_present_runs),
        cmocka_unit_test(test_enabled_absent_is_not_installed),
        cmocka_unit_test(test_event_names_are_distinct),
        cmocka_unit_test(test_event_names_are_stable),
        cmocka_unit_test(test_event_never_null_on_garbage),
        cmocka_unit_test(test_should_spawn_only_for_run),
        cmocka_unit_test(test_component_and_binary_names),    };
    return cmocka_run_group_tests(tests, NULL, NULL);
}
