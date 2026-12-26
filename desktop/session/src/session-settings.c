#include "session-settings.h"

#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static const char *find_value(const char *text, const char *key)
{
    char needle[160];
    int n;
    if (text == NULL || key == NULL)
        return NULL;
    n = snprintf(needle, sizeof(needle), "\"%s\"", key);
    if (n < 0 || (size_t)n >= sizeof(needle))
        return NULL;
    const char *p = text;
    while ((p = strstr(p, needle)) != NULL) {
        p += n;
        while (*p == ' ' || *p == '\t' || *p == '\r' || *p == '\n')
            p++;
        if (*p++ == ':') {
            while (*p == ' ' || *p == '\t' || *p == '\r' || *p == '\n')
                p++;
            return p;
        }
    }
    /* Standard settings.json stores sections as nested objects.  A final
     * segment lookup is sufficient here because schema keys are unique. */
    const char *dot = strrchr(key, '.');
    if (dot != NULL) {
        snprintf(needle, sizeof(needle), "\"%s\"", dot + 1);
        n = (int)strlen(needle);
        p = text;
        while ((p = strstr(p, needle)) != NULL) {
            p += n;
            while (*p == ' ' || *p == '\t' || *p == '\r' || *p == '\n')
                p++;
            if (*p++ == ':') {
                while (*p == ' ' || *p == '\t' || *p == '\r' || *p == '\n')
                    p++;
                return p;
            }
        }
    }
    return NULL;
}

static bool read_bool(const char *text, const char *key, bool *out)
{
    const char *p = find_value(text, key);
    if (p == NULL || out == NULL)
        return false;
    if (strncmp(p, "true", 4) == 0) {
        *out = true;
        return true;
    }
    if (strncmp(p, "false", 5) == 0) {
        *out = false;
        return true;
    }
    return false;
}

static bool read_uint(const char *text, const char *key, unsigned *out)
{
    const char *p = find_value(text, key);
    char *end = NULL;
    unsigned long value;
    if (p == NULL || out == NULL || *p < '0' || *p > '9')
        return false;
    value = strtoul(p, &end, 10);
    if (end == p || value > 1000000UL)
        return false;
    *out = (unsigned)value;
    return true;
}

static bool read_string(const char *text, const char *key, char *out, size_t cap)
{
    const char *p = find_value(text, key);
    size_t n = 0;
    if (p == NULL || out == NULL || cap == 0 || *p != '\"')
        return false;
    p++;
    while (p[n] != '\0' && p[n] != '\"') {
        if (p[n] == '\\' && p[n + 1] != '\0')
            n++;
        n++;
    }
    if (p[n] != '\"')
        return false;
    if (n >= cap)
        n = cap - 1;
    memcpy(out, p, n);
    out[n] = '\0';
    return true;
}

void ming_session_settings_default(ming_session_settings *out)
{
    if (out == NULL)
        return;
    memset(out, 0, sizeof(*out));
    snprintf(out->keymap, sizeof(out->keymap), "us");
    snprintf(out->keymap_toggle, sizeof(out->keymap_toggle), "grp:alt_shift_toggle");
    snprintf(out->accel_profile, sizeof(out->accel_profile), "adaptive");
    out->repeat_delay = 500;
    out->repeat_rate = 25;
    out->tap_to_click = true;
    out->slow_keys = false;
    out->software_ui = false;
    out->lock_on_screen_off = true;
    out->lock_on_resume = true;
    out->confirm_logout = true;
    out->confirm_shutdown = true;
    out->screen_lock_on_close = true;
    out->clear_history_on_logout = false;
}

void ming_session_settings_load_json(const char *text, ming_session_settings *out)
{
    unsigned value;
    bool flag;
    if (out == NULL)
        return;
    ming_session_settings_default(out);
    if (text == NULL)
        return;
    (void)read_string(text, "input.keymap", out->keymap, sizeof(out->keymap));
    (void)read_string(text, "input.keymap_toggle", out->keymap_toggle,
                      sizeof(out->keymap_toggle));
    char profile[16];
    if (read_string(text, "input.accel_profile", profile, sizeof(profile)) &&
        (strcmp(profile, "adaptive") == 0 || strcmp(profile, "flat") == 0))
        snprintf(out->accel_profile, sizeof(out->accel_profile), "%s", profile);
    if (read_uint(text, "input.repeat_delay", &value)) {
        if (value < 100) value = 100;
        if (value > 2000) value = 2000;
        out->repeat_delay = value;
    }
    if (read_uint(text, "input.repeat_rate", &value)) {
        if (value < 5) value = 5;
        if (value > 100) value = 100;
        out->repeat_rate = value;
    }
#define READ_FLAG(key, field) do { if (read_bool(text, key, &flag)) out->field = flag; } while (0)
    READ_FLAG("input.tap_to_click", tap_to_click);
    READ_FLAG("care.slow_keys", slow_keys);
    READ_FLAG("appearance.software_ui", software_ui);
    READ_FLAG("session.lock_on_screen_off", lock_on_screen_off);
    READ_FLAG("session.lock_on_resume", lock_on_resume);
    READ_FLAG("session.confirm_logout", confirm_logout);
    READ_FLAG("session.confirm_shutdown", confirm_shutdown);
    READ_FLAG("privacy.screen_lock_on_close", screen_lock_on_close);
    READ_FLAG("privacy.clear_history_on_logout", clear_history_on_logout);
#undef READ_FLAG
    /* confirm_shutdown is a safety default: invalid callers cannot disable it
     * merely by omitting the key; a valid explicit false remains supported. */
}

static bool boot_option(const char *cmdline, const char *value)
{
    const size_t n = strlen(value);
    for (const char *p = cmdline; p && *p; ) {
        p += strspn(p, " \t\r\n");
        size_t size = strcspn(p, " \t\r\n");
        if (size == n && memcmp(p, value, n) == 0)
            return true;
        p += size;
    }
    return false;
}

const char *ming_session_ui_mode(const char *cmdline, const char *configured,
                                 bool user_choice, bool render_node)
{
    if (configured && *configured)
        return "environment";
    if (boot_option(cmdline, "ming.graphics=compat") || boot_option(cmdline, "nomodeset"))
        return "boot";
    if (user_choice)
        return "user";
    return render_node ? "automatic" : "no-render-node";
}
