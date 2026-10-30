#ifndef MING_SESSION_INPUT_H
#define MING_SESSION_INPUT_H

#include <stddef.h>

/* Build a libinput acceleration-profile command without requiring an X server.
 * argv storage is caller-owned; returns argc, or -1 for invalid input. */
int ming_input_accel_argv(const char *profile, const char *device_id,
                          char *argv[], size_t cap);

/* Best-effort live application. Missing xinput/X devices are logged and are
 * deliberately non-fatal: a headless session must still start. */
int ming_input_apply_accel(const char *profile);

#endif
