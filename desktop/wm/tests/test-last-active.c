#define _POSIX_C_SOURCE 200809L
#include <stdarg.h>
#include <stddef.h>
#include <errno.h>
#include <setjmp.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>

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

static void test_last_active_file_write_behavior(void **state)
{
    char dir[] = "/tmp/ming-last-active-XXXXXX";
    char path[256];
    FILE *f;
    char buf[512];
    size_t n;
    int err = 0;
    (void)state;
    assert_non_null(mkdtemp(dir));
    (void)snprintf(path, sizeof(path), "%s/settings.json", dir);
    f = fopen(path, "wb");
    assert_non_null(f);
    assert_true(fputs("{\"workspaces\":{\"count\":4,\"last_active\":1},\"appearance\":{\"theme\":\"dark\"}}", f) >= 0);
    assert_int_equal(fclose(f), 0);
    assert_true(ming_settings_write_last_active(path, 2u, &err));
    f = fopen(path, "rb");
    assert_non_null(f);
    n = fread(buf, 1u, sizeof(buf) - 1u, f);
    fclose(f);
    buf[n] = '\0';
    assert_non_null(strstr(buf, "\"last_active\":2"));
    assert_non_null(strstr(buf, "\"theme\":\"dark\""));
    assert_true(ming_last_active_should_save(2u, 1u));
    assert_false(ming_last_active_should_save(1u, 1u));
    assert_false(ming_settings_write_last_active("/no/such/settings.json", 2u, &err));
    assert_int_equal(err, ENOENT);
    assert_int_equal(unlink(path), 0);
    assert_int_equal(rmdir(dir), 0);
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

static void test_wm_wiring_smoke(void **state)
{
    char *src = read_source("wm.c");
    (void)state;
    assert_non_null(strstr(src, "wm_settings_load(&wm)"));
    assert_non_null(strstr(src, "wm_settings_save_last_active(&wm)"));
    free(src);
}

int main(void)
{
    const struct CMUnitTest tests[] = {
        cmocka_unit_test(test_clamp_last_active),
        cmocka_unit_test(test_read_errno_classification),
        cmocka_unit_test(test_shared_settings_path),
        cmocka_unit_test(test_replace_last_active_preserves_settings),
        cmocka_unit_test(test_last_active_file_write_behavior),
        cmocka_unit_test(test_wm_wiring_smoke),
    };
    return cmocka_run_group_tests(tests, NULL, NULL);
}
