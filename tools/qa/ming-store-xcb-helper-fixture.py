import ctypes
import sys

def _x11_store_feedback_background(xid):
    """Best effort on the realized, still-unmapped X11 Store popup only.

    Use a private XCB connection and checked requests. No Xlib global error
    handler, color allocation, caller-supplied color, repaint, or renderer change.
    Unsupported visual/layout errors leave the existing behavior untouched.
    """
    import struct
    import sys
    if not xid or not (0 < xid <= 0xffffffff) or sys.byteorder != "little":
        return False
    c = ctypes
    U, I, P = c.c_uint32, c.c_int, c.c_void_p

    class Cookie(c.Structure):
        _fields_ = [("sequence", U)]

    class Iterator(c.Structure):
        _fields_ = [("data", P), ("rem", I), ("index", I)]

    conn = None
    try:
        core = c.CDLL("libxcb.so.1")
        render = c.CDLL("libxcb-render.so.0")
        libc = c.CDLL(None)

        def bind(host, name, returns, *args):
            call = getattr(host, name)
            call.restype, call.argtypes = returns, args
            return call

        free = bind(libc, "free", None, P)
        connect = bind(core, "xcb_connect", P, c.c_char_p, c.POINTER(I))
        close = bind(core, "xcb_disconnect", None, P)
        screen = I()
        conn = connect(None, c.byref(screen))
        if not conn or bind(core, "xcb_connection_has_error", I, P)(conn):
            return False

        def reply(api, opcode, params, argv, size=None):
            req = bind(api, opcode, Cookie, P, *params)
            recv = bind(api, opcode + "_reply", P, P, Cookie, c.POINTER(P))
            error = P()
            data = recv(conn, req(conn, *argv), c.byref(error))
            try:
                if error.value or not data:
                    return None
                if not size:
                    words = struct.unpack_from("<I", c.string_at(data, 8), 4)[0]
                    if words > 16384:
                        return None
                    size = 32 + 4 * words
                return c.string_at(data, size)
            finally:
                if data:
                    free(data)
                if error.value:
                    free(error)

        attr = reply(core, "xcb_get_window_attributes", [U], [xid], 44)
        geom = reply(core, "xcb_get_geometry", [U], [xid], 24)
        if not attr or not geom or attr[26] != 0 or attr[27] != 1:
            return False
        visual, = struct.unpack_from("<I", attr, 8)
        depth = geom[1]
        if depth not in (24, 32):
            return False

        setup = bind(core, "xcb_get_setup", P, P)(conn)
        screens = bind(core, "xcb_setup_roots_iterator", Iterator, P)(setup)
        next_screen = bind(core, "xcb_screen_next", None, c.POINTER(Iterator))
        for _ in range(screen.value):
            if not screens.rem:
                return False
            next_screen(c.byref(screens))
        if not screens.rem:
            return False
        depths = bind(core, "xcb_screen_allowed_depths_iterator", Iterator, P)(screens.data)
        next_depth = bind(core, "xcb_depth_next", None, c.POINTER(Iterator))
        visual_it = bind(core, "xcb_depth_visuals_iterator", Iterator, P)
        next_visual = bind(core, "xcb_visualtype_next", None, c.POINTER(Iterator))
        masks = None
        while depths.rem:
            if c.string_at(depths.data, 1)[0] == depth:
                visuals = visual_it(depths.data)
                while visuals.rem:
                    vi, kind, _bits, _entries, r, g, b = struct.unpack(
                        "<IBBHIII4x", c.string_at(visuals.data, 24))
                    if vi == visual and kind == 4:  # TrueColor; no color cells allocated.
                        masks = (r, g, b)
                        break
                    next_visual(c.byref(visuals))
            next_depth(c.byref(depths))
        if masks is None:
            return False

        data = reply(render, "xcb_render_query_pict_formats", [], [])
        if not data:
            return False
        nf, ns = struct.unpack_from("<II", data, 8)
        offset = 32 + 28 * nf
        if offset > len(data):
            return False
        format_id = None
        for _ in range(ns):
            nd, _fallback = struct.unpack_from("<II", data, offset)
            offset += 8
            if nd > (len(data) - offset) // 8:
                return False
            for _ in range(nd):
                pd, nv = struct.unpack_from("<BxH", data, offset)
                offset += 8
                if nv > (len(data) - offset) // 8:
                    return False
                for _ in range(nv):
                    v, f = struct.unpack_from("<II", data, offset)
                    offset += 8
                    if v == visual and pd == depth:
                        format_id = f

        for offset in range(32, 32 + 28 * nf, 28):
            f, kind, pd, rs, rm, gs, gm, bs, bm, als, alm, _cm = struct.unpack_from(
                "<IBB2x8HI", data, offset)
            if f != format_id or kind != 1 or pd != depth:  # PictTypeDirect
                continue
            if (rm, gm, bm) != (255, 255, 255) or max(rs, gs, bs, als) > 24:
                return False
            if ((rm << rs, gm << gs, bm << bs) != masks or
                    (depth == 32 and alm != 255) or (depth == 24 and alm != 0)):
                return False
            alpha = alm << als
            if (alpha & (masks[0] | masks[1] | masks[2])) != 0:
                return False
            value = U((247 << rs) | (252 << gs) | (250 << bs) | alpha)
            change = bind(core, "xcb_change_window_attributes_checked",
                          Cookie, P, U, U, c.POINTER(U))
            check = bind(core, "xcb_request_check", P, P, Cookie)
            err = check(conn, change(conn, xid, 1 << 1, c.byref(value)))  # XCB_CW_BACK_PIXEL
            if err:
                free(err)
                return False
            return True
        return False
    except (OSError, AttributeError, IndexError, ValueError, struct.error):
        return False
    finally:
        if conn:
            close(conn)


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit(2)
    raise SystemExit(0 if _x11_store_feedback_background(int(sys.argv[1], 0)) else 3)
