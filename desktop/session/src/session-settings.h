#ifndef MING_SESSION_SETTINGS_H
#define MING_SESSION_SETTINGS_H

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

/* Session-owned projection of settings.json. Missing/invalid values use the
 * schema defaults; callers never need to guess about a partially-written file. */
typedef struct {
    char keymap[64];
    char keymap_toggle[128];
    char accel_profile[16];
    unsigned repeat_delay;
    unsigned repeat_rate;
    bool tap_to_click;
    bool slow_keys;
    bool software_ui;
    bool lock_on_screen_off;
    bool lock_on_resume;
    bool confirm_logout;
    bool confirm_shutdown;
    bool screen_lock_on_close;
    bool clear_history_on_logout;
} ming_session_settings;

void ming_session_settings_default(ming_session_settings *out);
void ming_session_settings_load_json(const char *text, ming_session_settings *out);

/* The renderer choice is independent of video decoding and window compositing. */
const char *ming_session_ui_mode(const char *cmdline, const char *configured,
                                 bool user_choice, bool render_node);

#endif
