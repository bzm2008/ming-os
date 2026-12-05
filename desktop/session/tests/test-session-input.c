#include "../src/session-input.h"
#include "../src/session-settings.h"
#include <assert.h>
#include <stdio.h>
#include <string.h>

int main(void)
{
    char *argv[8];
    ming_session_settings s;
    assert(ming_input_accel_argv("adaptive", "12", argv, 8) == 6);
    assert(strcmp(argv[2], "12") == 0 && strcmp(argv[4], "1") == 0 && strcmp(argv[5], "0") == 0);
    assert(ming_input_accel_argv("flat", "12", argv, 8) == 6);
    assert(strcmp(argv[4], "0") == 0 && strcmp(argv[5], "1") == 0);
    assert(ming_input_accel_argv("bogus", "12", argv, 8) < 0);
    ming_session_settings_load_json("{\"input\":{\"accel_profile\":\"flat\"}}", &s);
    assert(strcmp(s.accel_profile, "flat") == 0);
    ming_session_settings_load_json("{\"input\":{\"accel_profile\":\"bogus\"}}", &s);
    assert(strcmp(s.accel_profile, "adaptive") == 0);
    puts("session-input: PASS");
    return 0;
}
