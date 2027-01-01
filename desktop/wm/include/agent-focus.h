#ifndef MING_AGENT_FOCUS_H
#define MING_AGENT_FOCUS_H

#include "ming-wm.h"
#include <sys/types.h>

/* Real user clicks only. This is never authority for unattended activation. */
bool ming_click_focus_unowned(xcb_connection_t *c, xcb_window_t root);

/* These functions decide only initial foreground placement, never credentials
 * or authorization. Surface metadata is not a source of process identity. */
bool ming_verified_agent_pid(pid_t pid);
bool ming_verified_agent_window(xcb_connection_t *c, const ming_atoms_t *atoms,
                                xcb_window_t win);
bool ming_agent_focus_safe(xcb_connection_t *c, xcb_window_t root,
                           xcb_window_t previous, xcb_window_t win);

#endif
