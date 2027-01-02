"""X11 离屏缩略图。只从已重定向的客户窗口读取，绝不回退到屏幕截图。"""

import ctypes as c
import ctypes.util

from . import x11


class _Image(c.Structure):
    # XImage 的固定头。只处理本机 Debian/X11 的 32bpp little-endian ZPixmap。
    _fields_ = [
        ("width", c.c_int), ("height", c.c_int), ("xoffset", c.c_int),
        ("format", c.c_int), ("data", c.c_void_p), ("byte_order", c.c_int),
        ("bitmap_unit", c.c_int), ("bitmap_bit_order", c.c_int),
        ("bitmap_pad", c.c_int), ("depth", c.c_int),
        ("bytes_per_line", c.c_int), ("bits_per_pixel", c.c_int),
    ]


def _pixels(image, size, *, rgba=False):
    w, h = image.width, image.height
    if not (image.data and 0 < w <= 4096 and 0 < h <= 4096 and min(size) > 0
            and image.depth in (24, 32) and image.bits_per_pixel == 32
            and image.byte_order == 0 and image.format == 2
            and w * 4 <= image.bytes_per_line <= w * 4 + 64):
        return None
    # 缩采样后才交给 GTK。每次最多持有一张原图，不把 XImage 指针交给渲染器。
    step = max(1, w // size[0], h // size[1])
    # XComposite 的 32 位 ARGB 表面已预乘，保留原始 alpha，避免圆角变成黑块。
    # 24 位 XRGB 的第四个字节是填充，不能把它当透明度。诊断调用仍返回 RGB。
    width = (w + step - 1) // step
    height = (h + step - 1) // step
    channels = 4 if rgba else 3
    result = bytearray(width * height * channels)
    opaque = b"\xff" * width if rgba and image.depth == 24 else None
    for y in range(0, h, step):
        line = c.string_at(image.data + image.bytes_per_line * y, w * 4)
        offset = (y // step) * width * channels
        end = offset + width * channels
        result[offset:end:channels] = line[2::4 * step]
        result[offset + 1:end:channels] = line[1::4 * step]
        result[offset + 2:end:channels] = line[::4 * step]
        if rgba:
            result[offset + 3:end:channels] = opaque if opaque is not None else line[3::4 * step]
    return width, height, bytes(result)


def _parent(lib, display, xid):
    root, parent, count = c.c_ulong(), c.c_ulong(), c.c_uint()
    children = c.POINTER(c.c_ulong)()
    ok = lib.XQueryTree(display, xid, c.byref(root), c.byref(parent),
                        c.byref(children), c.byref(count))
    if children:
        lib.XFree(children)
    return (parent.value, count.value) if ok else (0, 0)


class WindowPreview:
    def __init__(self, lib, display):
        self.display = display
        self.lib = lib
        self.composite = None
        if not display or not lib:
            return
        try:
            name = ctypes.util.find_library("Xcomposite")
            if not name or not x11._load_xlib_move(lib):
                return
            ext = c.CDLL(name)
            ext.XCompositeQueryExtension.argtypes = [
                c.c_void_p, c.POINTER(c.c_int), c.POINTER(c.c_int)]
            event, error = c.c_int(), c.c_int()
            if not ext.XCompositeQueryExtension(display, c.byref(event), c.byref(error)):
                return
            ext.XCompositeNameWindowPixmap.argtypes = [c.c_void_p, c.c_ulong]
            ext.XCompositeNameWindowPixmap.restype = c.c_ulong
            lib.XQueryTree.argtypes = [
                c.c_void_p, c.c_ulong, c.POINTER(c.c_ulong), c.POINTER(c.c_ulong),
                c.POINTER(c.POINTER(c.c_ulong)), c.POINTER(c.c_uint)]
            lib.XGetImage.argtypes = [c.c_void_p, c.c_ulong, c.c_int, c.c_int,
                                      c.c_uint, c.c_uint, c.c_ulong, c.c_int]
            lib.XGetImage.restype = c.POINTER(_Image)
            lib.XDestroyImage.argtypes = [c.POINTER(_Image)]
            lib.XFreePixmap.argtypes = [c.c_void_p, c.c_ulong]
            self.composite = ext
        except (OSError, AttributeError):
            pass

    def read(self, xid, size, *, rgba=False):
        lib, display = self.lib, self.display
        if not self.composite or not xid:
            return None
        root = lib.XDefaultRootWindow(display)
        if not root or xid == root:
            return None
        with x11._XErrorTrap(lib, display) as trap:
            parent, _ = _parent(lib, display, xid)
            if not parent or trap.errors:
                return None
            target = xid
            x, y = c.c_int(), c.c_int()
            w, h, border, depth = c.c_uint(), c.c_uint(), c.c_uint(), c.c_uint()
            screen = c.c_ulong()
            if not lib.XGetGeometry(display, xid, c.byref(screen), c.byref(x), c.byref(y),
                                    c.byref(w), c.byref(h), c.byref(border), c.byref(depth)):
                return None
            if not (0 < w.value <= 4096 and 0 < h.value <= 4096
                    and w.value * h.value <= 4_194_304 and depth.value in (24, 32)):
                return None
            if parent != root:
                # ming-wm 对带边框的应用重定向的是 frame。只接受唯一子窗口，
                # 仅裁取内部客户区，绝不向上遍历到根窗口。
                grandparent, count = _parent(lib, display, parent)
                if grandparent != root or count != 1 or x.value < 0 or y.value < 0:
                    return None
                target = parent
            else:
                x.value = y.value = 0
            pixmap = self.composite.XCompositeNameWindowPixmap(display, target)
            lib.XSync(display, 0)
            if trap.errors or not pixmap or pixmap == root:
                return None
            try:
                raw = lib.XGetImage(display, pixmap, x.value, y.value,
                                    w.value, h.value, 0xffffffff, 2)
                if not raw:
                    return None
                try:
                    return _pixels(raw.contents, size, rgba=rgba)
                finally:
                    lib.XDestroyImage(raw)
            finally:
                lib.XFreePixmap(display, pixmap)
