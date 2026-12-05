#ifndef MING_WM_SETTINGS_STATE_H
#define MING_WM_SETTINGS_STATE_H

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

/* Clamp persisted workspace state to the active workspace range. */
uint32_t ming_last_active_clamp(uint32_t value, uint32_t workspace_count,
                                bool *was_clamped);
bool ming_last_active_should_save(uint32_t current, uint32_t restored);

/* Resolve the shared settings.json path. */
bool ming_settings_path(char *out, size_t cap, const char *xdg_config_home,
                        const char *home);
char *ming_settings_replace_last_active(const char *json, uint32_t value);
enum ming_settings_read_error {
    MING_SETTINGS_READ_OTHER = 0,
    MING_SETTINGS_READ_MISSING,
    MING_SETTINGS_READ_DENIED
};

enum ming_settings_read_error ming_settings_classify_read_errno(int error_number);

/* Atomically update last_active; returns false and reports errno on I/O failure. */
bool ming_settings_write_last_active(const char *path, uint32_t value,
                                     int *error_number);

#endif
