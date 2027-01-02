#define _POSIX_C_SOURCE 200809L
#include "agent-focus.h"

#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/un.h>

#ifdef MING_HAVE_XCB_RES
#include <xcb/res.h>

static bool local_peer(xcb_connection_t *c, struct sockaddr_un *peer, socklen_t *size)
{
    return c && !xcb_connection_has_error(c) &&
        getpeername(xcb_get_file_descriptor(c), (struct sockaddr *)peer, size) == 0 &&
        peer->sun_family == AF_UNIX && *size > sizeof(peer->sun_family) && *size <= sizeof(*peer);
}

static pid_t server_pid(xcb_connection_t *c, xcb_window_t win)
{
    struct sockaddr_un peer;
    socklen_t size = sizeof(peer);
    if (win == XCB_NONE || !local_peer(c, &peer, &size)) { return -1; }
    const xcb_query_extension_reply_t *extension = xcb_get_extension_data(c, &xcb_res_id);
    if (!extension || !extension->present) { return -1; }
    xcb_res_query_version_reply_t *version = xcb_res_query_version_reply(
        c, xcb_res_query_version(c, 1, 2), NULL);
    bool supported = version && version->server_major == 1 && version->server_minor >= 2;
    free(version);
    if (!supported) { return -1; }

    xcb_res_client_id_spec_t spec = { win, XCB_RES_CLIENT_ID_MASK_LOCAL_CLIENT_PID };
    xcb_res_query_client_ids_reply_t *ids = xcb_res_query_client_ids_reply(
        c, xcb_res_query_client_ids(c, 1, &spec), NULL);
    pid_t pid = -1;
    if (ids && ids->num_ids == 1) {
        xcb_res_client_id_value_iterator_t it = xcb_res_query_client_ids_ids_iterator(ids);
        if (it.rem == 1 && it.data->spec.mask == XCB_RES_CLIENT_ID_MASK_LOCAL_CLIENT_PID &&
            xcb_res_client_id_value_value_length(it.data) == 1) {
            uint32_t value = *xcb_res_client_id_value_value(it.data);
            if (value > 1 && value <= INT32_MAX) { pid = (pid_t)value; }
        }
    }
    free(ids);
    return pid;
}
#endif

bool ming_verified_agent_window(xcb_connection_t *c, const ming_atoms_t *atoms, xcb_window_t win)
{
#ifdef MING_HAVE_XCB_RES
    /* A claimed PID only rejects mismatches. The server owns the XID→local
     * peer association. Do not rely on the title, class or a process search. */
    xcb_get_property_reply_t *claim = xcb_get_property_reply(c,
        xcb_get_property(c, 0, win, atoms->v[MING_ATOM_NET_WM_PID], XCB_ATOM_CARDINAL,
                         0, 1), NULL);
    uint32_t declared = 0;
    if (claim && claim->format == 32 && !claim->bytes_after &&
        xcb_get_property_value_length(claim) == 4) {
        memcpy(&declared, xcb_get_property_value(claim), sizeof(declared));
    }
    free(claim);
    if (declared <= 1 || declared > INT32_MAX) { return false; }
    pid_t pid = server_pid(c, win);
    if (pid != (pid_t)declared || !ming_verified_agent_pid(pid)) { return false; }

    xcb_get_property_reply_t *type = xcb_get_property_reply(c,
        xcb_get_property(c, 0, win, atoms->v[MING_ATOM_NET_WM_WINDOW_TYPE],
                         XCB_ATOM_ATOM, 0, 1), NULL);
    xcb_atom_t hint = XCB_NONE;
    if (type && type->format == 32 && xcb_get_property_value_length(type) == 4) {
        memcpy(&hint, xcb_get_property_value(type), sizeof(hint));
    }
    free(type);
    return hint == atoms->v[MING_ATOM_NET_WM_WINDOW_TYPE_DIALOG] ||
           hint == atoms->v[MING_ATOM_NET_WM_WINDOW_TYPE_NORMAL];
#else
    (void)c; (void)atoms; (void)win;
    return false;
#endif
}

#ifdef MING_HAVE_XCB_RES
/* Never override another client's grab, including a grab on our own WM
 * connection. X11 has no read-only grab query. Use an independent local
 * connection and enqueue grab/release together, with key processing frozen
 * until release. No key events are inspected or forwarded by the probe. */
static bool keyboard_available(xcb_connection_t *c, xcb_window_t root)
{
    struct sockaddr_un original = {0}, other = {0};
    socklen_t a = sizeof(original), b = sizeof(other);
    if (!local_peer(c, &original, &a)) { return false; }
    xcb_connection_t *probe = xcb_connect(NULL, NULL);
    bool available = false;
    if (local_peer(probe, &other, &b) && a == b && memcmp(&original, &other, a) == 0) {
        xcb_grab_keyboard_cookie_t ck = xcb_grab_keyboard(probe, 0, root, XCB_CURRENT_TIME,
            XCB_GRAB_MODE_ASYNC, XCB_GRAB_MODE_SYNC);
        xcb_ungrab_keyboard(probe, XCB_CURRENT_TIME);
        xcb_grab_keyboard_reply_t *reply = xcb_grab_keyboard_reply(probe, ck, NULL);
        available = reply && reply->status == XCB_GRAB_STATUS_SUCCESS;
        free(reply);
    }
    if (probe) { xcb_disconnect(probe); }
    return available;
}
#endif

/* A locally active client can need WM assistance after its last input
 * window disappeared. Never redirect a live child, lock, menu or grab.
 * The separate agent check below must continue rejecting None. */
bool ming_click_focus_unowned(xcb_connection_t *c, xcb_window_t root)
{
#ifdef MING_HAVE_XCB_RES
    xcb_get_input_focus_reply_t *reply = xcb_get_input_focus_reply(
        c, xcb_get_input_focus(c), NULL);
    /* PointerRoot routes keys to the window under the pointer. Replacing it
     * with a Qt parent steals that routing from its next modal / popup. */
    bool vacant = reply && reply->focus == XCB_NONE;
    free(reply);
    return vacant && keyboard_available(c, root);
#else
    (void)c; (void)root;
    return false;
#endif
}

bool ming_agent_focus_safe(xcb_connection_t *c, xcb_window_t root,
                           xcb_window_t previous, xcb_window_t win)
{
#ifdef MING_HAVE_XCB_RES
    xcb_get_window_attributes_reply_t *attr = xcb_get_window_attributes_reply(c,
        xcb_get_window_attributes(c, win), NULL);
    bool viewable = attr && !attr->override_redirect && attr->_class == XCB_WINDOW_CLASS_INPUT_OUTPUT &&
                    attr->map_state == XCB_MAP_STATE_VIEWABLE;
    free(attr);
    if (!viewable || !keyboard_available(c, root)) { return false; }

    /* A lock, menu or other input owner outside the active client tree
     * takes precedence. GTK can place focus on a child of its top level. */
    xcb_get_input_focus_reply_t *reply = xcb_get_input_focus_reply(c, xcb_get_input_focus(c), NULL);
    if (!reply) { return false; }
    xcb_window_t current = reply->focus;
    free(reply);
    /* An empty LightDM session may focus the actual root XID instead of
     * PointerRoot. Only accept either while the WM still has no active
     * client. None means input was explicitly disabled and must stay so. */
    if (current == XCB_NONE) { return false; }
    if (current == root || current == XCB_INPUT_FOCUS_POINTER_ROOT) {
        return previous == XCB_NONE;
    }
    for (unsigned depth = 0; depth < 12 && current != root && current != XCB_NONE; ++depth) {
        if (current == previous || current == win) { return true; }
        xcb_query_tree_reply_t *tree = xcb_query_tree_reply(c, xcb_query_tree(c, current), NULL);
        if (!tree) { return false; }
        current = tree->parent;
        free(tree);
    }
#else
    (void)c; (void)root; (void)previous; (void)win;
#endif
    return false;
}
