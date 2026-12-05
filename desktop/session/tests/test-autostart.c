/* 职责：XDG Autostart 纯逻辑层单测（cmocka）。覆盖：
 *       - [Desktop Entry] 组解析（键/组/注释/转义/其它组）
 *       - Exec 字段码（%f %F %u %U 丢弃、%% → %、未知 %x 丢弃并记录）
 *       - Exec 分词（引号、反斜杠）
 *       - Hidden / X-GNOME-Autostart-enabled=false 的跳过
 *       - OnlyShowIn / NotShowIn 按 XDG_CURRENT_DESKTOP=Ming 判断
 *       - TryExec 缺失时跳过
 *       - X-GNOME-Autostart-Delay 解析
 *       这些用例不读文件、不 fork、不依赖 X。
 * 契约：https://specifications.freedesktop.org/autostart-spec/
 * 状态：26.5.0 新增（startup_apps 从空壳改为真实现）
 */
#include <setjmp.h>
#include <stdarg.h>
#include <stddef.h>
#include <string.h>

#include <cmocka.h>

#include "session-autostart.h"

/* TryExec 的替身：只有 /bin/true 与 /usr/bin/true 视为存在。 */
static bool fake_tryexec(const char *path, void *user)
{
    (void)user;
    return path != NULL
           && (strcmp(path, "/bin/true") == 0
               || strcmp(path, "/usr/bin/true") == 0);
}

static void ctx_init(ming_autostart_ctx *ctx)
{
    ctx->desktop = MING_AUTOSTART_DESKTOP;
    ctx->tryexec = fake_tryexec;
    ctx->user = NULL;
}

/* ------------------------------------------------------------------ */
/* 1. 基本解析                                                         */
/* ------------------------------------------------------------------ */

static void test_parse_basic_entry(void **state)
{
    (void)state;
    const char *text =
        "# 注释行\n"
        "[Desktop Entry]\n"
        "Type=Application\n"
        "Name=Input Method\n"
        "Exec=fcitx5 -d\n"
        "TryExec=/bin/true\n"
        "X-GNOME-Autostart-Delay=3\n"
        "\n"
        "[Desktop Action new]\n"
        "Exec=ignored\n";

    ming_autostart_entry e;
    assert_true(ming_autostart_parse(text, &e));
    assert_string_equal(e.type, "Application");
    assert_string_equal(e.exec, "fcitx5 -d");
    assert_string_equal(e.try_exec, "/bin/true");
    assert_true(e.has_exec);
    assert_false(e.hidden);
    assert_true(e.enabled);         /* 缺省 true */
    assert_int_equal(e.delay_s, 3); /* 其它组里的 Exec 不覆盖 */

    ming_autostart_ctx ctx;
    ctx_init(&ctx);
    const char *reason = "x";
    assert_int_equal(ming_autostart_decide(&e, &ctx, &reason),
                     MING_AUTOSTART_ACTION_SPAWN);
    assert_null(reason);
}

static void test_parse_without_desktop_entry_group(void **state)
{
    (void)state;
    ming_autostart_entry e;
    assert_false(ming_autostart_parse("[Desktop Action x]\nExec=/bin/true\n", &e));
    assert_false(ming_autostart_parse(NULL, &e));
    assert_false(ming_autostart_parse("", &e));
}

/* ------------------------------------------------------------------ */
/* 2. Exec 字段码与分词                                                */
/* ------------------------------------------------------------------ */

static void test_exec_field_codes(void **state)
{
    (void)state;
    char buf[MING_AUTOSTART_EXEC_MAX];
    char *argv[MING_AUTOSTART_MAX_ARGS + 1];
    char diag[64] = "";

    /* %f %F %u %U 丢弃；%% 变字面 %。 */
    int argc = ming_autostart_build_argv("/bin/echo a %f %F %u %U b %%c",
                                         buf, sizeof(buf), argv,
                                         MING_AUTOSTART_MAX_ARGS + 1,
                                         diag, sizeof(diag));
    assert_int_equal(argc, 4);
    assert_string_equal(argv[0], "/bin/echo");
    assert_string_equal(argv[1], "a");
    assert_string_equal(argv[2], "b");
    assert_string_equal(argv[3], "%c");
    assert_null(argv[4]);
    assert_string_equal(diag, "");   /* f/F/u/U 是已知码，不算"未知" */

    /* 未知 %x：丢弃并记录到 diag。 */
    diag[0] = '\0';
    argc = ming_autostart_build_argv("prog %i --flag %c", buf, sizeof(buf), argv,
                                     MING_AUTOSTART_MAX_ARGS + 1, diag,
                                     sizeof(diag));
    assert_int_equal(argc, 2);
    assert_string_equal(argv[1], "--flag");
    assert_string_equal(diag, "field-codes-dropped=ic");

    /* 空 Exec / NULL → -1。 */
    assert_int_equal(ming_autostart_build_argv("", buf, sizeof(buf), argv, 8,
                                               diag, sizeof(diag)), -1);
    assert_int_equal(ming_autostart_build_argv(NULL, buf, sizeof(buf), argv, 8,
                                               diag, sizeof(diag)), -1);
}

static void test_exec_quoting(void **state)
{
    (void)state;
    char buf[MING_AUTOSTART_EXEC_MAX];
    char *argv[MING_AUTOSTART_MAX_ARGS + 1];
    int argc = ming_autostart_build_argv(
        "sh -c \"echo hello world\" --x=\\\"y\\\"",
        buf, sizeof(buf), argv, MING_AUTOSTART_MAX_ARGS + 1, NULL, 0);
    assert_int_equal(argc, 4);
    assert_string_equal(argv[0], "sh");
    assert_string_equal(argv[1], "-c");
    assert_string_equal(argv[2], "echo hello world");
    assert_string_equal(argv[3], "--x=\"y\"");
}

/* ------------------------------------------------------------------ */
/* 3. Hidden / GNOME enabled                                          */
/* ------------------------------------------------------------------ */

static void test_hidden_skips(void **state)
{
    (void)state;
    ming_autostart_entry e;
    assert_true(ming_autostart_parse("[Desktop Entry]\nType=Application\n"
                                     "Exec=/bin/true\nHidden=true\n", &e));
    ming_autostart_ctx ctx;
    ctx_init(&ctx);
    const char *reason = NULL;
    assert_int_equal(ming_autostart_decide(&e, &ctx, &reason),
                     MING_AUTOSTART_ACTION_SKIP);
    assert_string_equal(reason, "Hidden=true");

    /* Hidden=false 不跳过。 */
    assert_true(ming_autostart_parse("[Desktop Entry]\nType=Application\n"
                                     "Exec=/bin/true\nHidden=false\n", &e));
    assert_int_equal(ming_autostart_decide(&e, &ctx, &reason),
                     MING_AUTOSTART_ACTION_SPAWN);
}

static void test_gnome_enabled_false_skips(void **state)
{
    (void)state;
    ming_autostart_entry e;
    assert_true(ming_autostart_parse("[Desktop Entry]\nType=Application\n"
                                     "Exec=/bin/true\n"
                                     "X-GNOME-Autostart-enabled=false\n", &e));
    assert_false(e.enabled);
    ming_autostart_ctx ctx;
    ctx_init(&ctx);
    const char *reason = NULL;
    assert_int_equal(ming_autostart_decide(&e, &ctx, &reason),
                     MING_AUTOSTART_ACTION_SKIP);
    assert_string_equal(reason, "X-GNOME-Autostart-enabled=false");

    /* 显式 true 不跳过。 */
    assert_true(ming_autostart_parse("[Desktop Entry]\nType=Application\n"
                                     "Exec=/bin/true\n"
                                     "X-GNOME-Autostart-enabled=true\n", &e));
    assert_int_equal(ming_autostart_decide(&e, &ctx, &reason),
                     MING_AUTOSTART_ACTION_SPAWN);
}

/* ------------------------------------------------------------------ */
/* 4. OnlyShowIn / NotShowIn                                          */
/* ------------------------------------------------------------------ */

static void test_only_show_in(void **state)
{
    (void)state;
    ming_autostart_ctx ctx;
    ctx_init(&ctx);   /* XDG_CURRENT_DESKTOP=Ming */
    ming_autostart_entry e;
    const char *reason = NULL;

    /* OnlyShowIn=GNOME; → 不含 Ming → 跳过。 */
    assert_true(ming_autostart_parse("[Desktop Entry]\nType=Application\n"
                                     "Exec=/bin/true\nOnlyShowIn=GNOME;\n", &e));
    assert_int_equal(ming_autostart_decide(&e, &ctx, &reason),
                     MING_AUTOSTART_ACTION_SKIP);
    assert_string_equal(reason, "OnlyShowIn");

    /* OnlyShowIn=Ming; → 起。 */
    assert_true(ming_autostart_parse("[Desktop Entry]\nType=Application\n"
                                     "Exec=/bin/true\nOnlyShowIn=Ming;\n", &e));
    assert_int_equal(ming_autostart_decide(&e, &ctx, &reason),
                     MING_AUTOSTART_ACTION_SPAWN);

    /* 列表里 Ming 不是唯一项也认。 */
    assert_true(ming_autostart_parse("[Desktop Entry]\nType=Application\n"
                                     "Exec=/bin/true\nOnlyShowIn=KDE;Ming;XFCE;\n",
                                     &e));
    assert_int_equal(ming_autostart_decide(&e, &ctx, &reason),
                     MING_AUTOSTART_ACTION_SPAWN);
}

static void test_not_show_in(void **state)
{
    (void)state;
    ming_autostart_ctx ctx;
    ctx_init(&ctx);
    ming_autostart_entry e;
    const char *reason = NULL;

    /* NotShowIn=Ming; → 跳过。 */
    assert_true(ming_autostart_parse("[Desktop Entry]\nType=Application\n"
                                     "Exec=/bin/true\nNotShowIn=Ming;\n", &e));
    assert_int_equal(ming_autostart_decide(&e, &ctx, &reason),
                     MING_AUTOSTART_ACTION_SKIP);
    assert_string_equal(reason, "NotShowIn");

    /* NotShowIn=GNOME; → 起。 */
    assert_true(ming_autostart_parse("[Desktop Entry]\nType=Application\n"
                                     "Exec=/bin/true\nNotShowIn=GNOME;\n", &e));
    assert_int_equal(ming_autostart_decide(&e, &ctx, &reason),
                     MING_AUTOSTART_ACTION_SPAWN);

    /* 列表工具本身的边界。 */
    assert_true(ming_autostart_list_contains("KDE;Ming;", "Ming"));
    assert_false(ming_autostart_list_contains("KDE;", "Ming"));
    assert_false(ming_autostart_list_contains("", "Ming"));
    assert_false(ming_autostart_list_contains("Min", "Ming"));
    assert_false(ming_autostart_list_contains(NULL, "Ming"));
}

/* ------------------------------------------------------------------ */
/* 5. TryExec / Type / Exec 必填                                       */
/* ------------------------------------------------------------------ */

static void test_tryexec_missing_skips(void **state)
{
    (void)state;
    ming_autostart_ctx ctx;
    ctx_init(&ctx);
    ming_autostart_entry e;
    const char *reason = NULL;

    assert_true(ming_autostart_parse("[Desktop Entry]\nType=Application\n"
                                     "Exec=/bin/true\n"
                                     "TryExec=/nonexistent/binary\n", &e));
    assert_int_equal(ming_autostart_decide(&e, &ctx, &reason),
                     MING_AUTOSTART_ACTION_SKIP);
    assert_string_equal(reason, "TryExec");

    /* TryExec 存在 → 起。 */
    assert_true(ming_autostart_parse("[Desktop Entry]\nType=Application\n"
                                     "Exec=/bin/true\nTryExec=/bin/true\n", &e));
    assert_int_equal(ming_autostart_decide(&e, &ctx, &reason),
                     MING_AUTOSTART_ACTION_SPAWN);
}

static void test_type_and_exec_required(void **state)
{
    (void)state;
    ming_autostart_ctx ctx;
    ctx_init(&ctx);
    ming_autostart_entry e;
    const char *reason = NULL;

    /* Type 不是 Application → 跳过。 */
    assert_true(ming_autostart_parse("[Desktop Entry]\nType=Link\n"
                                     "Exec=/bin/true\n", &e));
    assert_int_equal(ming_autostart_decide(&e, &ctx, &reason),
                     MING_AUTOSTART_ACTION_SKIP);
    assert_string_equal(reason, "Type");

    /* 没有 Exec（必填）→ 跳过。 */
    assert_true(ming_autostart_parse("[Desktop Entry]\nType=Application\n"
                                     "Name=no exec here\n", &e));
    assert_int_equal(ming_autostart_decide(&e, &ctx, &reason),
                     MING_AUTOSTART_ACTION_SKIP);
    assert_string_equal(reason, "no-Exec");

    /* Type 缺省按 Application 处理（spec 允许）。 */
    assert_true(ming_autostart_parse("[Desktop Entry]\nExec=/bin/true\n", &e));
    assert_int_equal(ming_autostart_decide(&e, &ctx, &reason),
                     MING_AUTOSTART_ACTION_SPAWN);
}

int main(void)
{
    const struct CMUnitTest tests[] = {
        cmocka_unit_test(test_parse_basic_entry),
        cmocka_unit_test(test_parse_without_desktop_entry_group),
        cmocka_unit_test(test_exec_field_codes),
        cmocka_unit_test(test_exec_quoting),
        cmocka_unit_test(test_hidden_skips),
        cmocka_unit_test(test_gnome_enabled_false_skips),
        cmocka_unit_test(test_only_show_in),
        cmocka_unit_test(test_not_show_in),
        cmocka_unit_test(test_tryexec_missing_skips),
        cmocka_unit_test(test_type_and_exec_required),
    };
    return cmocka_run_group_tests(tests, NULL, NULL);
}
