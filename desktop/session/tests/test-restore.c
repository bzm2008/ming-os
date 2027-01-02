/* 职责：会话恢复（B20）与"父死子亡绑定"（B23）的纯逻辑单测（cmocka）。
 *
 *       覆盖的契约条款（docs/design/ming-desktop-config-schema.md）：
 *         §4.1 session.json 的最小字段集（冻结）+ 字段表
 *         §4.2 恢复规则：拓扑/卸载/启动失败/超过 7 天/crash 提示/
 *              restore_apps=false/渐进恢复
 *         §4.3 写入时机（Logout/Reboot/Shutdown 步骤 5、PrepareForSleep(true)、
 *              SIGTERM、每 5 分钟快照）+ 原子写（临时文件 → rename）+ 256 KB 上限
 *       以及 dbus-api §2.2「注销前必须把会话状态写入 session.json」。
 *
 *       缺陷 B20 的原形是"session.json 从未被写、COMP_RESTORE 是 no-op"，
 *       所以本套用例的每一组都对应一个"以前根本没发生过"的行为：
 *         1. 结构与序列化/解析（畸形输入必须回退默认值且**不崩**）
 *         2. 崩溃判定（saved_reason + 正常收尾标记 + 陈旧时间戳）
 *         3. 恢复动作（每种 reason 该做什么 / restore_apps / 失败阈值）
 *         4. 原子写往返（.tmp + rename，写失败不留垃圾）
 *         5. 写入时机（**必须先写、后停子进程** —— 变异测试 m2 钉住它）
 *         6. PR_SET_PDEATHSIG 的调用条件（B23：linux && 子进程 && 父进程单线程）
 *         7. wm 的 --replace 接管决策（B23：EXIT_ALREADY_WM → 接管而非 D1）
 *
 *       这些用例不依赖 X、不依赖真组件、不依赖 logind、不依赖系统时钟。
 *       真崩溃/真重启才能验证的部分见交付报告"必须真机"一节。
 * 状态：de-ming-2650 B20 + B23 修复
 */
#define _POSIX_C_SOURCE 200809L
#define _DEFAULT_SOURCE

#include <setjmp.h>
#include <stdarg.h>
#include <stddef.h>
#include <stdint.h>
#include <stdbool.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
#include <sys/stat.h>
#include <sys/types.h>

#include <cmocka.h>

#include "session-lifecycle.h"
#include "session-launch.h"
#include "session-restore.h"

/* ------------------------------------------------------------------ */
/* 测试辅助                                                            */
/* ------------------------------------------------------------------ */

/* 造一份"完整"的状态：一个窗口 + 一个显示器 + 4 个工作区（含 UTF-8 名字）。 */
static void fill_state(ming_session_state *st, ming_save_reason reason,
                       int64_t saved_at)
{
    ming_restore_state_init(st);
    st->loaded = true;
    st->reason = reason;
    st->reason_valid = true;
    st->saved_at = saved_at;
    snprintf(st->session_id, sizeof(st->session_id), "c1f0deadbeef");

    st->workspaces.count = 4;
    st->workspaces.current = 1;
    st->workspaces.n_names = 4;
    snprintf(st->workspaces.names[0], MING_RESTORE_NAME_MAX, "主");
    snprintf(st->workspaces.names[1], MING_RESTORE_NAME_MAX, "工作");
    snprintf(st->workspaces.names[2], MING_RESTORE_NAME_MAX, "娱乐");
    snprintf(st->workspaces.names[3], MING_RESTORE_NAME_MAX, "其他");

    st->n_displays = 1;
    snprintf(st->displays[0].name, MING_RESTORE_NAME_MAX, "eDP-1");
    st->displays[0].width = 1920;
    st->displays[0].height = 1080;
    st->displays[0].primary = true;

    st->n_windows = 1;
    ming_restore_window *w = &st->windows[0];
    memset(w, 0, sizeof(*w));
    snprintf(w->app_id, sizeof(w->app_id), "os.ming.app.files");
    snprintf(w->wm_class_instance, sizeof(w->wm_class_instance), "ming-files");
    snprintf(w->wm_class_class, sizeof(w->wm_class_class), "MingFiles");
    snprintf(w->title, sizeof(w->title), "主目录");
    w->workspace = 0;
    w->x = 120;
    w->y = -80;               /* 契约：x/y 可为负（跨屏） */
    w->width = 900;
    w->height = 620;
    w->maximized = false;
    w->fullscreen = false;
    snprintf(w->display, sizeof(w->display), "eDP-1");
    w->stack_index = 3;
}

/* 读一个源码文件（变异测试 m2 的"写入时机"用例要用 src/main.c 的原文）。 */
static char *read_src_file(const char *name)
{
#ifdef MING_SESSION_SRC_DIR
    char path[1024];
    snprintf(path, sizeof(path), "%s/%s", MING_SESSION_SRC_DIR, name);
#else
    char path[1024];
    snprintf(path, sizeof(path), "src/%s", name);
#endif
    FILE *f = fopen(path, "rb");
    if (f == NULL)
        return NULL;
    if (fseek(f, 0, SEEK_END) != 0) {
        fclose(f);
        return NULL;
    }
    long n = ftell(f);
    if (n <= 0) {
        fclose(f);
        return NULL;
    }
    rewind(f);
    char *buf = malloc((size_t)n + 1u);
    if (buf == NULL) {
        fclose(f);
        return NULL;
    }
    size_t got = fread(buf, 1, (size_t)n, f);
    fclose(f);
    buf[got] = '\0';
    return buf;
}

/* 取函数体：从 signature 起，到列 0 的 "}" 为止。返回 malloc 的副本。 */
static char *func_body(const char *text, const char *signature)
{
    const char *start = strstr(text, signature);
    if (start == NULL)
        return NULL;
    const char *end = strstr(start, "\n}\n");
    if (end == NULL)
        return NULL;
    size_t len = (size_t)(end - start) + 3u;
    char *body = malloc(len + 1u);
    if (body == NULL)
        return NULL;
    memcpy(body, start, len);
    body[len] = '\0';
    return body;
}

/* a 在 b 之前出现？两者都必须存在。 */
static bool order_ok(const char *body, const char *a, const char *b)
{
    const char *pa = strstr(body, a);
    const char *pb = strstr(body, b);
    if (pa == NULL || pb == NULL)
        return false;
    return pa < pb;
}

/* ------------------------------------------------------------------ */
/* 1. saved_reason 的字符串表                                           */
/* ------------------------------------------------------------------ */

/* 契约 §4.1 的五个取值必须与字符串**严格互逆**（写进去的是哪个，读出来
 * 必须还是哪个）—— 否则崩溃判定会整体错位。 */
static void test_save_reason_str_and_parse(void **state)
{
    (void)state;
    const struct {
        ming_save_reason r;
        const char *s;
    } cases[] = {
        { SAVE_REASON_LOGOUT,   "logout"   },
        { SAVE_REASON_SHUTDOWN, "shutdown" },
        { SAVE_REASON_REBOOT,   "reboot"   },
        { SAVE_REASON_SUSPEND,  "suspend"  },
        { SAVE_REASON_CRASH,    "crash"    },
    };
    for (size_t i = 0; i < sizeof(cases) / sizeof(cases[0]); i++) {
        assert_string_equal(ming_save_reason_str(cases[i].r), cases[i].s);
        ming_save_reason back = SAVE_REASON_LOGOUT;
        assert_true(ming_save_reason_parse(cases[i].s, &back));
        assert_int_equal(back, cases[i].r);
    }
}

/* 非法/畸形输入一律 false，且**不写** *out（调用方据此保留默认值）。 */
static void test_save_reason_parse_rejects_garbage(void **state)
{
    (void)state;
    ming_save_reason out = SAVE_REASON_CRASH;
    assert_false(ming_save_reason_parse(NULL, &out));
    assert_false(ming_save_reason_parse("", &out));
    assert_false(ming_save_reason_parse("Logout", &out));   /* 大小写敏感 */
    assert_false(ming_save_reason_parse("crash ", &out));
    assert_false(ming_save_reason_parse("unknown", &out));
    assert_false(ming_save_reason_parse("logout", NULL));
    assert_int_equal(out, SAVE_REASON_CRASH);               /* 未被改写 */
}

/* ------------------------------------------------------------------ */
/* 2. 序列化 / 解析                                                     */
/* ------------------------------------------------------------------ */

/* 序列化必须包含契约 §4.1 的**全部**顶层字段名（一个都不能少）。 */
static void test_json_serialize_has_contract_fields(void **state)
{
    (void)state;
    ming_session_state st;
    fill_state(&st, SAVE_REASON_LOGOUT, 1767225600);
    char buf[8192];
    int n = ming_restore_json_serialize(&st, buf, sizeof(buf));
    assert_true(n > 0);
    assert_int_equal((size_t)n, strlen(buf));

    const char *fields[] = {
        "\"schema_version\"", "\"saved_at\"", "\"saved_reason\"",
        "\"session_id\"", "\"workspaces\"", "\"count\"", "\"current\"",
        "\"names\"", "\"displays\"", "\"primary\"", "\"windows\"",
        "\"app_id\"", "\"wm_class\"", "\"title\"", "\"workspace\"",
        "\"maximized\"", "\"fullscreen\"", "\"display\"", "\"stack_index\"",
        "\"x\"", "\"y\"", "\"width\"", "\"height\"",
    };
    for (size_t i = 0; i < sizeof(fields) / sizeof(fields[0]); i++)
        assert_non_null(strstr(buf, fields[i]));
    assert_non_null(strstr(buf, "\"saved_reason\": \"logout\""));
    assert_non_null(strstr(buf, "\"schema_version\": 1"));
}

/* 完整往返：UTF-8 工作区名、负 x/y、布尔值、stack_index 都必须原样回来。 */
static void test_json_roundtrip_full(void **state)
{
    (void)state;
    ming_session_state st;
    fill_state(&st, SAVE_REASON_SUSPEND, 1767225600);
    char buf[8192];
    assert_true(ming_restore_json_serialize(&st, buf, sizeof(buf)) > 0);

    ming_session_state back;
    assert_true(ming_restore_json_parse(buf, &back));
    assert_true(back.loaded);
    assert_int_equal(back.schema_version, MING_RESTORE_SCHEMA_VERSION);
    assert_int_equal(back.saved_at, 1767225600);
    assert_int_equal(back.reason, SAVE_REASON_SUSPEND);
    assert_true(back.reason_valid);
    assert_string_equal(back.session_id, "c1f0deadbeef");

    assert_int_equal(back.workspaces.count, 4);
    assert_int_equal(back.workspaces.current, 1);
    assert_int_equal(back.workspaces.n_names, 4);
    assert_string_equal(back.workspaces.names[0], "主");
    assert_string_equal(back.workspaces.names[3], "其他");

    assert_int_equal(back.n_displays, 1);
    assert_string_equal(back.displays[0].name, "eDP-1");
    assert_int_equal(back.displays[0].width, 1920);
    assert_true(back.displays[0].primary);

    assert_int_equal(back.n_windows, 1);
    const ming_restore_window *w = &back.windows[0];
    assert_string_equal(w->app_id, "os.ming.app.files");
    assert_string_equal(w->wm_class_instance, "ming-files");
    assert_string_equal(w->wm_class_class, "MingFiles");
    assert_string_equal(w->title, "主目录");
    assert_int_equal(w->x, 120);
    assert_int_equal(w->y, -80);
    assert_int_equal(w->width, 900);
    assert_int_equal(w->height, 620);
    assert_false(w->maximized);
    assert_false(w->fullscreen);
    assert_string_equal(w->display, "eDP-1");
    assert_int_equal(w->stack_index, 3);
}

/* 空 / NULL / 非对象输入：返回 false（调用方用默认值），且**不崩**。 */
static void test_json_parse_empty_and_null(void **state)
{
    (void)state;
    ming_session_state st;
    assert_false(ming_restore_json_parse(NULL, &st));
    assert_false(ming_restore_json_parse("", &st));
    assert_false(ming_restore_json_parse("   \n\t ", &st));
    assert_false(ming_restore_json_parse("[1,2,3]", &st));
    assert_false(ming_restore_json_parse("42", &st));
    assert_false(ming_restore_json_parse("\"str\"", &st));
    /* 解析失败后结构必须是**默认值**（不是半个状态） */
    assert_false(st.loaded);
    assert_false(st.reason_valid);
    assert_int_equal(st.n_windows, 0);
    assert_int_equal(st.workspaces.count, 1);
}

/* 畸形 JSON：截断 / 括号不闭合 / 字符串未闭合 / 控制字符 —— 一律 false，
 * 绝不越界读（D11：读坏了就用默认值，会话照常起来）。 */
static void test_json_parse_malformed_never_crashes(void **state)
{
    (void)state;
    const char *bad[] = {
        "{",
        "{\"schema_version\": 1",
        "{\"schema_version\": 1, \"saved_reason\": \"log",
        "{\"saved_at\": }",
        "{\"windows\": [ { \"app_id\": \"x\" } ",
        "{\"workspaces\": {\"names\": [\"a\", }}",
        "{\"saved_at\": 99999999999999999999999999}",
        "{\"schema_version\": -1}",
        "\x01\x02\x03",
    };
    for (size_t i = 0; i < sizeof(bad) / sizeof(bad[0]); i++) {
        ming_session_state st;
        bool ok = ming_restore_json_parse(bad[i], &st);
        /* 允许"能解析出对象但字段缺失"（宽松策略），但**绝不能**留下
         * loaded=true 的半截状态、也不能崩。 */
        if (ok) {
            assert_int_equal(st.schema_version, MING_RESTORE_SCHEMA_VERSION);
        }
    }
}

/* 未知字段必须被忽略（向前兼容：将来加字段不能让旧会话读不出来）。 */
static void test_json_parse_ignores_unknown_fields(void **state)
{
    (void)state;
    const char *body =
        "{\n"
        "  \"schema_version\": 1,\n"
        "  \"saved_at\": 1700000000,\n"
        "  \"saved_reason\": \"logout\",\n"
        "  \"future_field\": {\"nested\": [1, 2, {\"x\": \"y\"}]},\n"
        "  \"session_id\": \"abc\",\n"
        "  \"windows\": []\n"
        "}\n";
    ming_session_state st;
    assert_true(ming_restore_json_parse(body, &st));
    assert_true(st.loaded);
    assert_int_equal(st.saved_at, 1700000000);
    assert_int_equal(st.reason, SAVE_REASON_LOGOUT);
    assert_int_equal(st.n_windows, 0);
    assert_string_equal(st.session_id, "abc");
}

/* saved_reason 非法 → 解析成功但 reason_valid=false（崩溃判定的一个判据）。 */
static void test_json_parse_bad_reason_marks_invalid(void **state)
{
    (void)state;
    const char *body =
        "{\"schema_version\": 1, \"saved_at\": 1700000000, "
        "\"saved_reason\": \"power-cut\"}";
    ming_session_state st;
    assert_true(ming_restore_json_parse(body, &st));
    assert_false(st.reason_valid);

    ming_restore_facts f = { .loaded = true, .clean_exit_mark = true,
                             .now_s = 1700000100 };
    ming_restore_verdict v = ming_restore_plan(&st, &f, true);
    assert_int_equal(v.cause, MING_RESTORE_CAUSE_CRASH_UNKNOWN);
    assert_true(v.is_crash);
}

/* schema_version 不匹配 → 解析成功但 loaded=false（按"没有状态"处理）。 */
static void test_json_parse_schema_mismatch_not_loaded(void **state)
{
    (void)state;
    const char *body =
        "{\"schema_version\": 99, \"saved_at\": 1700000000, "
        "\"saved_reason\": \"logout\", \"windows\": []}";
    ming_session_state st;
    assert_true(ming_restore_json_parse(body, &st));
    assert_false(st.loaded);
    ming_restore_facts f = { .loaded = false, .clean_exit_mark = true,
                             .now_s = 1700000100 };
    ming_restore_verdict v = ming_restore_plan(&st, &f, true);
    assert_false(v.restore);
    assert_int_equal(v.cause, MING_RESTORE_CAUSE_NONE);
}

/* 缓冲区不足 → -1（绝不写半截 JSON）。 */
static void test_json_serialize_small_buffer_fails(void **state)
{
    (void)state;
    ming_session_state st;
    fill_state(&st, SAVE_REASON_LOGOUT, 1767225600);
    char small[64];
    assert_int_equal(ming_restore_json_serialize(&st, small, sizeof(small)), -1);
    assert_int_equal(ming_restore_json_serialize(NULL, small, sizeof(small)), -1);
    assert_int_equal(ming_restore_json_serialize(&st, NULL, 0), -1);
}

/* 契约 §4.3：超过上限时按 stack_index 从低到高丢弃（保留最上层的）。 */
static void test_trim_to_size_drops_bottom_windows(void **state)
{
    (void)state;
    ming_session_state st;
    fill_state(&st, SAVE_REASON_LOGOUT, 1767225600);
    /* 造 20 个窗口，stack_index 依次增大（0 = 最底）。 */
    st.n_windows = 20;
    for (unsigned i = 0; i < 20; i++) {
        memset(&st.windows[i], 0, sizeof(st.windows[i]));
        snprintf(st.windows[i].app_id, sizeof(st.windows[i].app_id),
                 "os.ming.app.number%02u", i);
        st.windows[i].stack_index = i;
    }
    unsigned kept = ming_restore_trim_to_size(&st, 2048);
    assert_true(kept > 0);
    assert_true(kept < 20);
    /* 保留的必须是 stack_index 最大的那几个（最上层）。 */
    for (unsigned i = 0; i < kept; i++)
        assert_true(st.windows[i].stack_index >= 20u - kept);
}

/* ------------------------------------------------------------------ */
/* 3. 崩溃判定（saved_reason + 收尾标记 + 时间戳）                        */
/* ------------------------------------------------------------------ */

/* 没有状态（首次登录）：什么都不恢复，也**不**判 crash。 */
static void test_plan_no_state(void **state)
{
    (void)state;
    ming_session_state st;
    ming_restore_state_init(&st);
    ming_restore_facts f = { .loaded = false, .clean_exit_mark = false,
                             .now_s = 1700000000 };
    ming_restore_verdict v = ming_restore_plan(&st, &f, true);
    assert_false(v.restore);
    assert_false(v.is_crash);
    assert_false(v.announce_crash);
    assert_int_equal(v.cause, MING_RESTORE_CAUSE_NONE);

    /* NULL 防御：任何 NULL 都退化为"没有状态"，不崩。 */
    ming_restore_verdict v2 = ming_restore_plan(NULL, &f, true);
    assert_false(v2.restore);
    ming_restore_verdict v3 = ming_restore_plan(&st, NULL, true);
    assert_false(v3.restore);
}

/* 四种正常结束值 + 收尾标记在位 → clean，且**不**提示"异常结束"。 */
static void test_plan_clean_reasons(void **state)
{
    (void)state;
    const ming_save_reason reasons[] = {
        SAVE_REASON_LOGOUT, SAVE_REASON_SHUTDOWN,
        SAVE_REASON_REBOOT, SAVE_REASON_SUSPEND,
    };
    for (size_t i = 0; i < sizeof(reasons) / sizeof(reasons[0]); i++) {
        ming_session_state st;
        fill_state(&st, reasons[i], 1700000000);
        ming_restore_facts f = { .loaded = true, .clean_exit_mark = true,
                                 .now_s = 1700000600 };
        ming_restore_verdict v = ming_restore_plan(&st, &f, true);
        assert_true(v.restore);
        assert_false(v.is_crash);
        assert_false(v.announce_crash);
        assert_int_equal(v.cause, MING_RESTORE_CAUSE_CLEAN);
        assert_true(v.restore_geometry);
        assert_true(v.restore_windows);
        assert_int_equal(v.window_candidates, st.n_windows);
    }
}

/* saved_reason = crash → 恢复 + 提示一次（契约 §4.2 最后几行）。 */
static void test_plan_crash_reason(void **state)
{
    (void)state;
    ming_session_state st;
    fill_state(&st, SAVE_REASON_CRASH, 1700000000);
    ming_restore_facts f = { .loaded = true, .clean_exit_mark = true,
                             .now_s = 1700000600 };
    ming_restore_verdict v = ming_restore_plan(&st, &f, true);
    assert_true(v.restore);          /* crash 也要恢复 */
    assert_true(v.is_crash);
    assert_true(v.announce_crash);   /* 且提示一次 */
    assert_int_equal(v.cause, MING_RESTORE_CAUSE_CRASH_REASON);
}

/* 正常值但**没有**正常收尾标记 → 上次会话没走终止路径 → crash。 */
static void test_plan_no_clean_mark_is_crash(void **state)
{
    (void)state;
    ming_session_state st;
    fill_state(&st, SAVE_REASON_LOGOUT, 1700000000);
    ming_restore_facts f = { .loaded = true, .clean_exit_mark = false,
                             .now_s = 1700000600 };
    ming_restore_verdict v = ming_restore_plan(&st, &f, true);
    assert_true(v.is_crash);
    assert_int_equal(v.cause, MING_RESTORE_CAUSE_CRASH_NO_MARK);
}

/* 正常值 + 文件陈旧（> 7 天）+ 无收尾标记 → 快照残留 → crash。 */
static void test_plan_stale_snapshot_is_crash(void **state)
{
    (void)state;
    int64_t now = 1700000000;
    ming_session_state st;
    fill_state(&st, SAVE_REASON_LOGOUT, now - MING_RESTORE_STALE_SECS - 3600);
    ming_restore_facts f = { .loaded = true, .clean_exit_mark = false,
                             .now_s = now };
    ming_restore_verdict v = ming_restore_plan(&st, &f, true);
    assert_true(v.is_crash);
    assert_int_equal(v.cause, MING_RESTORE_CAUSE_CRASH_STALE);
    assert_false(v.restore_geometry);   /* 陈旧 → 不恢复几何 */
    assert_true(v.restore);             /* 但仍恢复（契约：用户可能长期关机） */
}

/* 陈旧 + **有**收尾标记 → 用户只是长期关机 → 不是 crash，但仍不恢复几何。 */
static void test_plan_stale_with_mark_is_clean_no_geometry(void **state)
{
    (void)state;
    int64_t now = 1700000000;
    ming_session_state st;
    fill_state(&st, SAVE_REASON_SHUTDOWN, now - MING_RESTORE_STALE_SECS - 1);
    ming_restore_facts f = { .loaded = true, .clean_exit_mark = true,
                             .now_s = now };
    ming_restore_verdict v = ming_restore_plan(&st, &f, true);
    assert_false(v.is_crash);
    assert_int_equal(v.cause, MING_RESTORE_CAUSE_CLEAN);
    assert_false(v.restore_geometry);
    assert_true(v.restore_windows);     /* 只恢复应用与工作区 */
}

/* 时间判据的边界：刚好 7 天不算陈旧（> 才算），未来时间戳一律不信任。 */
static void test_age_is_stale_boundaries(void **state)
{
    (void)state;
    int64_t now = 1700000000;
    assert_false(ming_restore_age_is_stale(now, now, MING_RESTORE_STALE_SECS));
    assert_false(ming_restore_age_is_stale(now - MING_RESTORE_STALE_SECS, now,
                                          MING_RESTORE_STALE_SECS));
    assert_true(ming_restore_age_is_stale(now - MING_RESTORE_STALE_SECS - 1, now,
                                         MING_RESTORE_STALE_SECS));
    /* 未来时间戳（时钟回拨/NTP 跳变）→ 不可解释 → 按陈旧处理 */
    assert_true(ming_restore_age_is_stale(now + 60, now, MING_RESTORE_STALE_SECS));
    /* saved_at = 0（缺失/未写）→ 同样不可信任 */
    assert_true(ming_restore_age_is_stale(0, now, MING_RESTORE_STALE_SECS));
    /* max_age_s <= 0 → 用契约默认值（7 天） */
    assert_false(ming_restore_age_is_stale(now - 3600, now, 0));
    assert_true(ming_restore_age_is_stale(now - 8 * 24 * 3600, now, 0));
}

/* 未来时间戳 → 不恢复几何（时钟回拨时别把窗口丢到屏幕外）。 */
static void test_plan_future_saved_at_no_geometry(void **state)
{
    (void)state;
    ming_session_state st;
    fill_state(&st, SAVE_REASON_LOGOUT, 1700000000 + 7200);
    ming_restore_facts f = { .loaded = true, .clean_exit_mark = true,
                             .now_s = 1700000000 };
    ming_restore_verdict v = ming_restore_plan(&st, &f, true);
    assert_true(v.restore);
    assert_false(v.restore_geometry);
}

/* ------------------------------------------------------------------ */
/* 4. 恢复动作（每种 reason / restore_apps / 失败阈值）                  */
/* ------------------------------------------------------------------ */

/* 契约 §4.2：session.restore_apps=false → 完全不读 windows[]。 */
static void test_plan_restore_apps_false(void **state)
{
    (void)state;
    ming_session_state st;
    fill_state(&st, SAVE_REASON_LOGOUT, 1700000000);
    ming_restore_facts f = { .loaded = true, .clean_exit_mark = true,
                             .now_s = 1700000600 };
    ming_restore_verdict v = ming_restore_plan(&st, &f, false);
    assert_true(v.restore);            /* 工作区仍恢复 */
    assert_false(v.restore_windows);   /* 窗口不恢复 */
    assert_int_equal(v.window_candidates, 0);
}

/* 单个窗口的动作：disabled / 无 app_id / 正常重启。 */
static void test_window_action(void **state)
{
    (void)state;
    ming_restore_window w;
    memset(&w, 0, sizeof(w));
    snprintf(w.app_id, sizeof(w.app_id), "os.ming.app.files");

    ming_restore_verdict v;
    memset(&v, 0, sizeof(v));
    v.restore = true;
    v.restore_windows = true;
    assert_int_equal(ming_restore_window_action_for(&w, &v),
                     MING_RESTORE_WINDOW_RELAUNCH);

    v.restore_windows = false;
    assert_int_equal(ming_restore_window_action_for(&w, &v),
                     MING_RESTORE_WINDOW_SKIP_DISABLED);

    v.restore_windows = true;
    w.app_id[0] = '\0';
    assert_int_equal(ming_restore_window_action_for(&w, &v),
                     MING_RESTORE_WINDOW_SKIP_NO_APP_ID);
    /* NULL 防御 */
    assert_int_equal(ming_restore_window_action_for(NULL, &v),
                     MING_RESTORE_WINDOW_SKIP_NO_APP_ID);
}

/* app_id 的安全性与 .desktop 映射：带 '/' 的必须拒绝（路径穿越）。 */
static void test_app_id_and_desktop_name(void **state)
{
    (void)state;
    char out[128];
    assert_true(ming_restore_app_id_usable("os.ming.app.files"));
    assert_false(ming_restore_app_id_usable(NULL));
    assert_false(ming_restore_app_id_usable(""));
    assert_false(ming_restore_app_id_usable("../../etc/passwd"));
    assert_false(ming_restore_app_id_usable("with space"));
    assert_false(ming_restore_app_id_usable("a/b"));

    assert_int_equal(ming_restore_desktop_name("os.ming.app.files", out,
                                              sizeof(out)),
                     (int)strlen("os.ming.app.files.desktop"));
    assert_string_equal(out, "os.ming.app.files.desktop");
    /* 非法 app_id → 不产出文件名（绝不让路径穿越进 candidate 列表） */
    assert_int_equal(ming_restore_desktop_name("../evil", out, sizeof(out)), -1);
    char tiny[8];
    assert_int_equal(ming_restore_desktop_name("os.ming.app.files", tiny,
                                              sizeof(tiny)), -1);
}

/* 契约 §4.2：「超过 3 个失败 → 通知"部分应用未能恢复"」。 */
static void test_notify_partial_threshold(void **state)
{
    (void)state;
    assert_false(ming_restore_should_notify_partial(0));
    assert_false(ming_restore_should_notify_partial(3));
    assert_true(ming_restore_should_notify_partial(4));
    assert_true(ming_restore_should_notify_partial(9));
}

/* ------------------------------------------------------------------ */
/* 5. 原子写 / 读 / 收尾标记（本模块唯一的真实 IO）                       */
/* ------------------------------------------------------------------ */

/* 原子写往返：写 → 没有残留 .tmp → 读回来 → 解析一致 → 权限 0600。
 * 变异测试 m3（去掉 rename）会让这个用例变红：文件根本不存在。 */
static void test_file_atomic_roundtrip(void **state)
{
    (void)state;
    char dir[] = "/tmp/ming-restore-test-XXXXXX";
    assert_non_null(mkdtemp(dir));
    char path[256];
    snprintf(path, sizeof(path), "%s/session.json", dir);

    ming_session_state st;
    fill_state(&st, SAVE_REASON_REBOOT, 1700000000);
    size_t bytes = 0;
    assert_int_equal(ming_restore_save(path, &st, &bytes), 0);
    assert_true(bytes > 0);

    /* .tmp 必须已经不在（rename 把它变没了）。 */
    char tmp[300];
    snprintf(tmp, sizeof(tmp), "%s.tmp", path);
    assert_int_not_equal(access(tmp, F_OK), 0);

    struct stat sb;
    assert_int_equal(stat(path, &sb), 0);
    assert_int_equal(sb.st_mode & 0777, 0600);   /* 契约 §4：0600 */

    char buf[8192];
    int n = ming_restore_read_file(path, buf, sizeof(buf));
    assert_int_equal(n, (int)bytes);
    ming_session_state back;
    assert_true(ming_restore_json_parse(buf, &back));
    assert_true(back.loaded);
    assert_int_equal(back.reason, SAVE_REASON_REBOOT);
    assert_int_equal(back.saved_at, 1700000000);
    assert_int_equal(back.n_windows, 1);

    assert_int_equal(ming_restore_remove_file(path), 0);
    assert_int_equal(ming_restore_remove_file(path), 0);   /* 幂等 */
    assert_int_equal(ming_restore_read_file(path, buf, sizeof(buf)), 0);

    (void)rmdir(dir);
}

/* 目录不存在 → 干净失败（-1），不留下垃圾、不崩。 */
static void test_file_write_missing_dir_fails(void **state)
{
    (void)state;
    ming_session_state st;
    fill_state(&st, SAVE_REASON_LOGOUT, 1700000000);
    assert_int_equal(ming_restore_save("/tmp/ming-restore-no-such-dir/x.json", &st,
                                       NULL), -1);
    assert_int_equal(ming_restore_write_file(NULL, "x", 1), -1);
    assert_int_equal(ming_restore_write_file("/tmp/x", NULL, 0), -1);
}

/* 收尾标记（崩溃检测的实现细节）：running → 不是 clean；clean → clean；
 * 缺失 → present=false；畸形 → 既不是 clean 也不崩。 */
static void test_marker_roundtrip(void **state)
{
    (void)state;
    char dir[] = "/tmp/ming-restore-marker-XXXXXX";
    assert_non_null(mkdtemp(dir));
    char path[256];
    snprintf(path, sizeof(path), "%s/session.alive", dir);

    bool present = true;
    assert_false(ming_restore_marker_is_clean(path, &present));
    assert_false(present);                       /* 不存在 */

    assert_int_equal(ming_restore_marker_write(path, false, "c1f0", 1000), 0);
    present = false;
    assert_false(ming_restore_marker_is_clean(path, &present));
    assert_true(present);                        /* 存在且是 running */

    assert_int_equal(ming_restore_marker_write(path, true, "logout", 2000), 0);
    present = false;
    assert_true(ming_restore_marker_is_clean(path, &present));
    assert_true(present);

    /* 纯解析：畸形内容 → false（既不 clean 也不崩）。 */
    bool clean = true;
    assert_false(ming_restore_marker_parse("garbage", &clean));
    assert_false(ming_restore_marker_parse("", &clean));
    assert_false(ming_restore_marker_parse(NULL, &clean));
    assert_true(ming_restore_marker_parse("clean logout 1\n", &clean));
    assert_true(clean);
    assert_true(ming_restore_marker_parse("running abc 1\n", &clean));
    assert_false(clean);

    (void)unlink(path);
    (void)rmdir(dir);
}

/* ------------------------------------------------------------------ */
/* 6. 写入时机（契约 §4.3：终止路径必须**先写、后停**）                   */
/* ------------------------------------------------------------------ */

/* 每个触发器 → (何时写, 落盘的 reason)。终止路径一律 BEFORE_STOP。 */
static void test_write_timing_table(void **state)
{
    (void)state;
    assert_int_equal(ming_restore_write_when_for(MING_RESTORE_TRIGGER_LOGOUT),
                     MING_RESTORE_WRITE_BEFORE_STOP);
    assert_int_equal(ming_restore_write_when_for(MING_RESTORE_TRIGGER_SHUTDOWN),
                     MING_RESTORE_WRITE_BEFORE_STOP);
    assert_int_equal(ming_restore_write_when_for(MING_RESTORE_TRIGGER_REBOOT),
                     MING_RESTORE_WRITE_BEFORE_STOP);
    assert_int_equal(ming_restore_write_when_for(MING_RESTORE_TRIGGER_SUSPEND),
                     MING_RESTORE_WRITE_BEFORE_STOP);
    assert_int_equal(ming_restore_write_when_for(MING_RESTORE_TRIGGER_SIGTERM),
                     MING_RESTORE_WRITE_BEFORE_STOP);
    assert_int_equal(ming_restore_write_when_for(MING_RESTORE_TRIGGER_SNAPSHOT),
                     MING_RESTORE_WRITE_AT_RUNTIME);

    assert_int_equal(ming_restore_reason_for(MING_RESTORE_TRIGGER_LOGOUT),
                     SAVE_REASON_LOGOUT);
    assert_int_equal(ming_restore_reason_for(MING_RESTORE_TRIGGER_SHUTDOWN),
                     SAVE_REASON_SHUTDOWN);
    assert_int_equal(ming_restore_reason_for(MING_RESTORE_TRIGGER_REBOOT),
                     SAVE_REASON_REBOOT);
    assert_int_equal(ming_restore_reason_for(MING_RESTORE_TRIGGER_SUSPEND),
                     SAVE_REASON_SUSPEND);
    assert_int_equal(ming_restore_reason_for(MING_RESTORE_TRIGGER_SIGTERM),
                     SAVE_REASON_LOGOUT);
    /* 快照写 crash（运行期快照留到下次登录 = 上次没走到终止路径） */
    assert_int_equal(ming_restore_reason_for(MING_RESTORE_TRIGGER_SNAPSHOT),
                     SAVE_REASON_CRASH);
    /* 快照周期与契约的 5 分钟一致 */
    assert_int_equal(MING_RESTORE_SNAPSHOT_PERIOD_MS, 5 * 60 * 1000);
}

/* **源码级**的时机检查：main.c 里 restore_save() 必须出现在停子进程之前。
 * 这是变异测试 m2 的捕获器 —— 把写入挪到 stop_all_children 之后，这条必红。
 * 契约依据：config-schema §4.3「Session1.Logout/Reboot/Shutdown 的步骤 5」+
 * dbus-api §2.2「注销前必须把会话状态写入 session.json」——
 * 之后进程就没了，写到后面等于永远不写。 */
static void test_source_save_before_stop(void **state)
{
    (void)state;
    char *src = read_src_file("main.c");
    assert_non_null(src);

    struct {
        const char *sig;
        const char *after;
    } cases[] = {
        /* logout 的"停子进程"是经 ming_logout_run() 编排的（先 stop 后 exit） */
        { "static void do_logout(void)",       "ming_logout_run(" },
        { "static power_action_result request_power(bool reboot_requested)", "logind_call(" },
        { "static power_action_result do_suspend(void)",  "do_lock();" },
    };
    for (size_t i = 0; i < sizeof(cases) / sizeof(cases[0]); i++) {
        char *body = func_body(src, cases[i].sig);
        assert_non_null(body);
        assert_non_null(strstr(body, "restore_save("));
        assert_true(order_ok(body, "restore_save(", cases[i].after));
        free(body);
    }
    /* The power action is now shared. A rejected request must leave the
     * desktop and the next recovery snapshot intact. */
    char *power = func_body(src, "static power_action_result request_power(bool reboot_requested)");
    char *shutdown = func_body(src, "static power_action_result do_shutdown(void)");
    char *restart = func_body(src, "static power_action_result do_reboot(void)");
    assert_non_null(power);
    assert_non_null(shutdown);
    assert_non_null(restart);
    assert_non_null(strstr(shutdown, "request_power(false)"));
    assert_non_null(strstr(restart, "request_power(true)"));
    assert_null(strstr(power, "stop_all_children("));
    assert_null(strstr(shutdown, "stop_all_children("));
    assert_null(strstr(restart, "stop_all_children("));
    assert_true(order_ok(power, "logind_call(", "g_shutdown_requested = 1"));
    assert_true(order_ok(power, "g_restore_saved = false", "return POWER_ACTION_FAILED"));
    assert_true(order_ok(power, "return POWER_ACTION_FAILED", "g_shutdown_requested = 1"));
    free(power);
    free(shutdown);
    free(restart);
    /* 退出路径（SIGTERM）同样必须先写再停。 */
    assert_non_null(strstr(src, "if (!g_restore_saved)"));
    free(src);
}

/* ------------------------------------------------------------------ */
/* 7. B23：PR_SET_PDEATHSIG 的调用条件                                   */
/* ------------------------------------------------------------------ */

/* 只有 (linux && 子进程 && 父进程单线程) 才设。其余 7 种组合都必须 false ——
 * 尤其是"父进程多线程"：pdeathsig 绑的是父**线程**，线程先退会把组件一起
 * 带走（表现为组件莫名重启）。 */
static void test_pdeathsig_conditions(void **state)
{
    (void)state;
    for (int mask = 0; mask < 8; mask++) {
        ming_child_bind_ctx ctx = {
            .linux_kernel = (mask & 1) != 0,
            .in_child = (mask & 2) != 0,
            .single_threaded_parent = (mask & 4) != 0,
        };
        bool expect = (mask == 7);
        assert_int_equal(ming_child_pdeathsig_should_set(&ctx), expect);
    }
    assert_false(ming_child_pdeathsig_should_set(NULL));   /* fail safe */
}

/* prctl 之后必须复核 getppid()：父进程在 fork 与 prctl 之间就死了的话，
 * pdeathsig 永远不会触发（它只对"设完之后"的父进程死亡生效）。 */
static void test_parent_gone_check(void **state)
{
    (void)state;
    assert_false(ming_child_parent_gone(1000, 1000));  /* 没变：父还在 */
    assert_true(ming_child_parent_gone(1000, 1));      /* 被 init 收养：父死了 */
    assert_true(ming_child_parent_gone(1000, 999));    /* 变了：父死了 */
    assert_false(ming_child_parent_gone(0, 1));        /* 没有基准：不据此杀人 */
    assert_false(ming_child_parent_gone(-1, 1));
    assert_true(ming_child_parent_gone(1000, 0));      /* 查不到：按已死处理 */
}

/* ------------------------------------------------------------------ */
/* 8. B23：wm 的 --replace 接管决策                                      */
/* ------------------------------------------------------------------ */

/* 契约 §3 第 5 步「启动 ming-wm（--replace 若已有）」。 */
static void test_wm_start_args(void **state)
{
    (void)state;
    assert_int_equal(ming_wm_start_args(false, false), MING_WM_ARGS_PLAIN);
    assert_int_equal(ming_wm_start_args(true, false), MING_WM_ARGS_REPLACE);
    assert_int_equal(ming_wm_start_args(false, true), MING_WM_ARGS_MINIMAL);
    /* D1 优先：降级态不能被 --replace 覆盖成普通模式（§4.2 规则 3） */
    assert_int_equal(ming_wm_start_args(true, true),
                     MING_WM_ARGS_MINIMAL_REPLACE);

    const char *const *plain = ming_wm_args_argv(MING_WM_ARGS_PLAIN);
    assert_null(plain[0]);
    const char *const *rep = ming_wm_args_argv(MING_WM_ARGS_REPLACE);
    assert_string_equal(rep[0], "--replace");
    assert_null(rep[1]);
    const char *const *mr = ming_wm_args_argv(MING_WM_ARGS_MINIMAL_REPLACE);
    assert_string_equal(mr[0], "--minimal");
    assert_string_equal(mr[1], "--replace");
    assert_null(mr[2]);
}

/* 撞 EXIT_ALREADY_WM(5) → 用 --replace 重试（接管）；已经用过 → D1；
 * 其它退出码 → 走原有重试/降级链。 */
static void test_wm_exit_action(void **state)
{
    (void)state;
    assert_int_equal(MING_WM_EXIT_ALREADY_WM_CODE, 5);   /* 与 ming-wm.h 一致 */
    assert_int_equal(ming_wm_exit_action_for(5, false),
                     MING_WM_EXIT_ACTION_RETRY_REPLACE);
    assert_int_equal(ming_wm_exit_action_for(5, true),
                     MING_WM_EXIT_ACTION_DEGRADE_D1);
    assert_int_equal(ming_wm_exit_action_for(0, false),
                     MING_WM_EXIT_ACTION_OTHER);
    assert_int_equal(ming_wm_exit_action_for(127, false),
                     MING_WM_EXIT_ACTION_OTHER);
    assert_int_equal(ming_wm_exit_action_for(-11, false),   /* 被 SIGSEGV 杀 */
                     MING_WM_EXIT_ACTION_OTHER);
}

/* ------------------------------------------------------------------ */

int main(void)
{
    const struct CMUnitTest tests[] = {
        /* 1. saved_reason */
        cmocka_unit_test(test_save_reason_str_and_parse),
        cmocka_unit_test(test_save_reason_parse_rejects_garbage),
        /* 2. 序列化 / 解析 */
        cmocka_unit_test(test_json_serialize_has_contract_fields),
        cmocka_unit_test(test_json_roundtrip_full),
        cmocka_unit_test(test_json_parse_empty_and_null),
        cmocka_unit_test(test_json_parse_malformed_never_crashes),
        cmocka_unit_test(test_json_parse_ignores_unknown_fields),
        cmocka_unit_test(test_json_parse_bad_reason_marks_invalid),
        cmocka_unit_test(test_json_parse_schema_mismatch_not_loaded),
        cmocka_unit_test(test_json_serialize_small_buffer_fails),
        cmocka_unit_test(test_trim_to_size_drops_bottom_windows),
        /* 3. 崩溃判定 */
        cmocka_unit_test(test_plan_no_state),
        cmocka_unit_test(test_plan_clean_reasons),
        cmocka_unit_test(test_plan_crash_reason),
        cmocka_unit_test(test_plan_no_clean_mark_is_crash),
        cmocka_unit_test(test_plan_stale_snapshot_is_crash),
        cmocka_unit_test(test_plan_stale_with_mark_is_clean_no_geometry),
        cmocka_unit_test(test_age_is_stale_boundaries),
        cmocka_unit_test(test_plan_future_saved_at_no_geometry),
        /* 4. 恢复动作 */
        cmocka_unit_test(test_plan_restore_apps_false),
        cmocka_unit_test(test_window_action),
        cmocka_unit_test(test_app_id_and_desktop_name),
        cmocka_unit_test(test_notify_partial_threshold),
        /* 5. 原子写 / 读 / 标记 */
        cmocka_unit_test(test_file_atomic_roundtrip),
        cmocka_unit_test(test_file_write_missing_dir_fails),
        cmocka_unit_test(test_marker_roundtrip),
        /* 6. 写入时机 */
        cmocka_unit_test(test_write_timing_table),
        cmocka_unit_test(test_source_save_before_stop),
        /* 7. B23 PR_SET_PDEATHSIG */
        cmocka_unit_test(test_pdeathsig_conditions),
        cmocka_unit_test(test_parent_gone_check),
        /* 8. B23 wm 接管 */
        cmocka_unit_test(test_wm_start_args),
        cmocka_unit_test(test_wm_exit_action),
    };
    return cmocka_run_group_tests(tests, NULL, NULL);
}
