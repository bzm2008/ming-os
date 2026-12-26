#include "../src/session-settings.h"
#include <assert.h>
#include <stdio.h>
#include <string.h>

int main(void)
{
    ming_session_settings s;
    ming_session_settings_default(&s);
    assert(strcmp(s.keymap, "us") == 0);
    assert(s.repeat_delay == 500 && s.repeat_rate == 25);
    assert(s.tap_to_click && s.lock_on_screen_off && s.lock_on_resume);
    assert(s.confirm_logout && s.confirm_shutdown && s.screen_lock_on_close);

    ming_session_settings_load_json(
        "{\"input\":{\"keymap\":\"de\",\"keymap_toggle\":\"grp:ctrl_shift_toggle\","
        "\"repeat_delay\":50,\"repeat_rate\":200,\"tap_to_click\":false},"
        "\"care\":{\"slow_keys\":true},\"session\":{\"lock_on_screen_off\":false,"
        "\"lock_on_resume\":false,\"confirm_logout\":false,\"confirm_shutdown\":false},"
        "\"privacy\":{\"screen_lock_on_close\":false,\"clear_history_on_logout\":true}}",
        &s);
    assert(strcmp(s.keymap, "de") == 0);
    assert(strcmp(s.keymap_toggle, "grp:ctrl_shift_toggle") == 0);
    assert(s.repeat_delay == 100 && s.repeat_rate == 100);
    assert(!s.tap_to_click && s.slow_keys);
    assert(!s.lock_on_screen_off && !s.lock_on_resume);
    assert(!s.confirm_logout && !s.confirm_shutdown);
    assert(!s.screen_lock_on_close && s.clear_history_on_logout);

    ming_session_settings_load_json("{\"input\":{\"repeat_delay\":\"bad\"}}", &s);
    assert(s.repeat_delay == 500);
    assert(!s.software_ui);
    ming_session_settings_load_json("{\"appearance\":{\"software_ui\":true}}", &s);
    assert(s.software_ui);
    ming_session_settings_load_json("{\"appearance\":{\"software_ui\":\"true\"}}", &s);
    assert(!s.software_ui);
    assert(!strcmp(ming_session_ui_mode(NULL,NULL,false,false), "no-render-node"));
    assert(!strcmp(ming_session_ui_mode("xnomodeset ming.graphics=compat2  ",NULL,false,true), "automatic"));
    assert(!strcmp(ming_session_ui_mode("quiet nomodeset\n",NULL,true,true), "boot"));
    assert(!strcmp(ming_session_ui_mode("ming.graphics=compat quiet",NULL,false,true), "boot"));
    assert(!strcmp(ming_session_ui_mode("quiet",NULL,true,true), "user"));
    assert(!strcmp(ming_session_ui_mode("quiet","gl",true,false), "environment"));
    puts("session-settings: PASS");
    return 0;
}
