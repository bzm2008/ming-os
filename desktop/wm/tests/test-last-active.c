#include <stdarg.h>
#include <stddef.h>
#include <errno.h>
#include <setjmp.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include <cmocka.h>

#include "wm-settings-state.h"

#ifndef MING_WM_SRC_DIR
#define MING_WM_SRC_DIR "."
#endif

static void test_clamp_last_active(void **state)
{
    bool clamped = false;
    (void)state;
    assert_int_equal(ming_last_active_clamp(2u, 4u, &clamped), 2u);
    assert_false(clamped);
    assert_int_equal(ming_last_active_clamp(8u, 4u, &clamped), 3u);
    assert_true(clamped);
    assert_int_equal(ming_last_active_clamp(2u, 0u, &clamped), 0u);
    assert_true(clamped);
}

static void test_shared_settings_path(void **state)
{
    char path[256];
    (void)state;
    assert_true(ming_settings_path(path, sizeof(path), "/tmp/config", "/home/u"));
    assert_string_equal(path, "/tmp/config/ming/settings.json");
    assert_true(ming_settings_path(path, sizeof(path), NULL, "/home/u"));
    assert_string_equal(path, "/home/u/.config/ming/settings.json");
    assert_false(ming_settings_path(path, sizeof(path), NULL, NULL));
}

static void test_replace_last_active_preserves_settings(void **state)
{
    char *out;
    (void)state;
    out = ming_settings_replace_last_active("{\"workspaces\":{\"count\":4,\"last_active\":1},\"appearance\":{}}", 3u);
    assert_non_null(out);
    assert_non_null(strstr(out, "\"count\":4"));
    assert_non_null(strstr(out, "\"last_active\":3"));
    assert_non_null(strstr(out, "\"appearance\":{}"));
    free(out);
    out = ming_settings_replace_last_active("{\"workspaces\":{\"count\":4}}", 2u);
    assert_non_null(out);
    assert_non_null(strstr(out, "\"last_active\": 2"));
    free(out);
    out = ming_settings_replace_last_active("{\"other\":{\"last_active\":5}}", 1u);
    assert_null(out);
}

static void test_read_errno_classification(void **state)
{
    (void)state;
    assert_int_equal(ming_settings_classify_read_errno(ENOENT), MING_SETTINGS_READ_MISSING);
    assert_int_equal(ming_settings_classify_read_errno(EACCES), MING_SETTINGS_READ_DENIED);
    assert_int_equal(ming_settings_classify_read_errno(EIO), MING_SETTINGS_READ_OTHER);
}

static char *read_source(const char *name)
{
    char path[512];
    FILE *f;
    long size;
    char *text;
    (void)snprintf(path, sizeof(path), "%s/%s", MING_WM_SRC_DIR, name);
    f = fopen(path, "rb");
    assert_non_null(f);
    assert_int_equal(fseek(f, 0, SEEK_END), 0);
    size = ftell(f);
    assert_true(size > 0);
    rewind(f);
    text = malloc((size_t)size + 1u);
    assert_non_null(text);
    assert_int_equal(fread(text, 1u, (size_t)size, f), (size_t)size);
    text[size] = '\0';
    fclose(f);
    return text;
}

static void test_wm_wiring_reads_and_writes(void **state)
{
    char *src = read_source("wm.c");
    (void)state;
    assert_non_null(strstr(src, "wm_settings_load(&wm)"));
    assert_non_null(strstr(src, "workspaces.last_active"));
    assert_non_null(strstr(src, "wm_settings_save_last_active(&wm)"));
    assert_non_null(strstr(src, "rename(tmp, wm->settings_path)"));
    free(src);
}

int main(void)
{
    const struct CMUnitTest tests[] = {
        cmocka_unit_test(test_clamp_last_active),
        cmocka_unit_test(test_read_errno_classification),
        cmocka_unit_test(test_shared_settings_path),
        cmocka_unit_test(test_replace_last_active_preserves_settings),
        cmocka_unit_test(test_wm_wiring_reads_and_writes),
    };
    return cmocka_run_group_tests(tests, NULL, NULL);
}
