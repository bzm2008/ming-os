#ifndef _POSIX_C_SOURCE
#define _POSIX_C_SOURCE 200809L
#endif

#include "wm-settings-state.h"

#include <errno.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>

enum ming_settings_read_error ming_settings_classify_read_errno(int error_number)
{
    if (error_number == ENOENT) { return MING_SETTINGS_READ_MISSING; }
    if (error_number == EACCES) { return MING_SETTINGS_READ_DENIED; }
    return MING_SETTINGS_READ_OTHER;
}

bool ming_last_active_should_save(uint32_t current, uint32_t restored)
{
    return current != restored;
}

uint32_t ming_last_active_clamp(uint32_t value, uint32_t workspace_count,
                                bool *was_clamped)
{
    uint32_t result = value;
    bool clamped = false;

    if (workspace_count == 0u) {
        result = 0u;
        clamped = true;
    } else if (value >= workspace_count) {
        result = workspace_count - 1u;
        clamped = true;
    }
    if (was_clamped != NULL) {
        *was_clamped = clamped;
    }
    return result;
}

bool ming_settings_path(char *out, size_t cap, const char *xdg_config_home,
                        const char *home)
{
    const char *base = (xdg_config_home != NULL && xdg_config_home[0] != '\0')
                       ? xdg_config_home : home;
    int n;

    if (out == NULL || cap == 0u || base == NULL || base[0] == '\0') {
        return false;
    }
    if (xdg_config_home != NULL && xdg_config_home[0] != '\0') {
        n = snprintf(out, cap, "%s/ming/settings.json", base);
    } else {
        n = snprintf(out, cap, "%s/.config/ming/settings.json", base);
    }

    return n >= 0 && (size_t)n < cap;
}

static const char *skip_ws(const char *p)
{
    while (*p == ' ' || *p == '\t' || *p == '\n' || *p == '\r') { p++; }
    return p;
}

static const char *object_end(const char *open)
{
    const char *p = open;
    unsigned depth = 0u;
    bool in_string = false;
    bool escaped = false;

    for (; *p != '\0'; p++) {
        if (in_string) {
            if (escaped) { escaped = false; }
            else if (*p == '\\') { escaped = true; }
            else if (*p == '"') { in_string = false; }
            continue;
        }
        if (*p == '"') { in_string = true; }
        else if (*p == '{') { depth++; }
        else if (*p == '}' && --depth == 0u) { return p; }
    }
    return NULL;
}

bool ming_settings_write_last_active(const char *path, uint32_t value,
                                     int *error_number)
{
    FILE *f;
    char *text;
    char *updated;
    char tmp[1200];
    long size;
    size_t got;
    int n;
    int saved_errno = 0;
    struct stat st;
    mode_t mode = 0600;

    if (error_number != NULL) { *error_number = 0; }
    if (path == NULL || path[0] == '\0') {
        saved_errno = EINVAL;
        goto fail;
    }
    f = fopen(path, "rb");
    if (f == NULL) {
        saved_errno = errno;
        goto fail;
    }
    if (fseek(f, 0, SEEK_END) != 0 || (size = ftell(f)) < 0
        || size > 1024L * 1024L || fseek(f, 0, SEEK_SET) != 0) {
        saved_errno = errno != 0 ? errno : EINVAL;
        fclose(f);
        goto fail;
    }
    text = malloc((size_t)size + 1u);
    if (text == NULL) {
        saved_errno = ENOMEM;
        fclose(f);
        goto fail;
    }
    got = fread(text, 1u, (size_t)size, f);
    if (got != (size_t)size) {
        saved_errno = ferror(f) ? errno : EIO;
        free(text);
        fclose(f);
        goto fail;
    }
    text[got] = '\0';
    fclose(f);

    updated = ming_settings_replace_last_active(text, value);
    if (updated == NULL) {
        saved_errno = EINVAL;
        free(text);
        goto fail;
    }
    if (stat(path, &st) == 0) { mode = st.st_mode & 0777; }
    n = snprintf(tmp, sizeof(tmp), "%s.tmp.%ld", path, (long)getpid());
    if (n < 0 || (size_t)n >= sizeof(tmp)) {
        saved_errno = ENAMETOOLONG;
        free(updated);
        free(text);
        goto fail;
    }
    f = fopen(tmp, "wb");
    if (f == NULL) {
        saved_errno = errno;
        free(updated);
        free(text);
        goto fail;
    }
    if (fchmod(fileno(f), mode) != 0
        || fwrite(updated, 1u, strlen(updated), f) != strlen(updated)
        || fflush(f) != 0 || fsync(fileno(f)) != 0) {
        saved_errno = errno != 0 ? errno : EIO;
        fclose(f);
        unlink(tmp);
        free(updated);
        free(text);
        goto fail;
    }
    if (fclose(f) != 0) {
        saved_errno = errno;
        unlink(tmp);
        free(updated);
        free(text);
        goto fail;
    }
    if (rename(tmp, path) != 0) {
        saved_errno = errno;
        unlink(tmp);
        free(updated);
        free(text);
        goto fail;
    }
    free(updated);
    free(text);
    return true;

fail:
    if (error_number != NULL) { *error_number = saved_errno; }
    errno = saved_errno;
    return false;
}

char *ming_settings_replace_last_active(const char *json, uint32_t value)
{
    static const char section[] = "\"workspaces\"";
    static const char field[] = "\"last_active\"";
    const char *section_key;
    const char *colon;
    const char *open;
    const char *close;
    const char *key;
    const char *value_start;
    const char *value_end;
    char number[16];
    int number_len;
    size_t json_len;
    size_t prefix_len;
    size_t suffix_len;
    char *out;

    if (json == NULL) { return NULL; }
    section_key = strstr(json, section);
    colon = section_key == NULL ? NULL : strchr(section_key + sizeof(section) - 1u, ':');
    open = colon == NULL ? NULL : skip_ws(colon + 1);
    if (open == NULL || *open != '{') { return NULL; }
    close = object_end(open);
    if (close == NULL) { return NULL; }
    key = strstr(open + 1, field);
    if (key != NULL && key < close) {
        colon = strchr(key + sizeof(field) - 1u, ':');
        value_start = colon == NULL || colon >= close ? NULL : skip_ws(colon + 1);
        value_end = value_start;
        if (value_start == NULL || *value_start < '0' || *value_start > '9') { return NULL; }
        while (value_end < close && *value_end >= '0' && *value_end <= '9') { value_end++; }
    } else {
        value_start = close;
        value_end = close;
    }
    number_len = snprintf(number, sizeof(number), "%u", value);
    if (number_len < 0 || (size_t)number_len >= sizeof(number)) { return NULL; }
    json_len = strlen(json);
    prefix_len = (size_t)(value_start - json);
    suffix_len = json_len - (size_t)(value_end - json);
    if (key == NULL || key >= close) {
        const char *p = skip_ws(open + 1);
        const bool has_members = p < close && *p != '}';
        const char *insert_text = has_members ? ", \"last_active\": " : "\"last_active\": ";
        const size_t insert_len = strlen(insert_text);
        out = malloc(json_len + insert_len + (size_t)number_len + 1u);
        if (out == NULL) { return NULL; }
        memcpy(out, json, prefix_len);
        memcpy(out + prefix_len, insert_text, insert_len);
        memcpy(out + prefix_len + insert_len, number, (size_t)number_len);
        memcpy(out + prefix_len + insert_len + (size_t)number_len, close, suffix_len + 1u);
        return out;
    }
    out = malloc(prefix_len + (size_t)number_len + suffix_len + 1u);
    if (out == NULL) { return NULL; }
    memcpy(out, json, prefix_len);
    memcpy(out + prefix_len, number, (size_t)number_len);
    memcpy(out + prefix_len + (size_t)number_len, value_end, suffix_len + 1u);
    return out;
}
