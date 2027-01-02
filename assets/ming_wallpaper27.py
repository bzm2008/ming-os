"""Private, content-addressed personal backgrounds and the official collection."""
import hashlib
import io
import os
from pathlib import Path
import stat
import tempfile

BUILTIN = Path("/usr/share/backgrounds/ming")
COLLECTION = {
    "terrace": "青岚流光",
    "jade-estuary": "玉汐",
    "evening-silk": "暮绡",
    "white-jade": "青衿白玉",
}
FITS = ("cover", "contain", "center")
MAX_BYTES = 32 * 1024 * 1024
MAX_PIXELS = 24_000_000
MAX_EDGE = 8192


def personal_dir():
    return Path.home() / ".local" / "share" / "ming" / "wallpapers"


def official(path):
    return path.parent == BUILTIN and path.name in {name + ".png" for name in COLLECTION}


def decode(path):
    """Read a bounded snapshot. Reject devices, animated files and oversized rasters."""
    from PIL import Image, ImageOps, UnidentifiedImageError
    path = Path(path)
    if not path.is_absolute() or path.suffix.lower() not in (".png", ".jpeg", ".jpg"):
        raise ValueError("请选择本机的 PNG 或 JPEG 图片。")
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as source:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or not 0 < info.st_size <= MAX_BYTES:
                raise ValueError("请选择不超过 32 MiB 的普通图片文件。")
            data = source.read(MAX_BYTES + 1)
        if len(data) != info.st_size:
            raise ValueError("图片已发生变化，请重新选择。")
        with Image.open(io.BytesIO(data), formats=("JPEG", "PNG")) as image:
            if (image.width * image.height > MAX_PIXELS or max(image.size) > MAX_EDGE
                    or getattr(image, "is_animated", False)):
                raise ValueError("请选择不超过 2400 万像素、单边不超过 8192 像素的静态图片。")
            image.load()
            # Bake EXIF rotation into the pixels, discard GPS, metadata and thumbnails.
            upright = ImageOps.exif_transpose(image)
            if "A" in upright.getbands() or "transparency" in upright.info:
                layer = upright.convert("RGBA")
                result = Image.new("RGB", layer.size, (23, 49, 50))
                result.paste(layer, mask=layer.getchannel("A"))
            else:
                result = upright.convert("RGB")
            result.info.clear()
            return result, hashlib.sha256(data).hexdigest()
    except (OSError, UnidentifiedImageError, Image.DecompressionBombError, SyntaxError, MemoryError) as exc:
        raise ValueError("无法读取这张图片。请检查文件是否完整、设备是否在线。") from exc


def prepare(path):
    """Produce only a small preview and an identity for the user's confirmation."""
    image, digest = decode(path)
    original = image.size
    image.thumbnail((768, 512))
    return image.tobytes(), image.size, original, digest


def import_image(path, expected=None):
    """Finish writing and verifying the file before the caller replaces settings."""
    path = Path(path)
    if official(path):
        if path.is_file() and not path.is_symlink():
            return str(path)
        raise ValueError("找不到这张系统壁纸。")
    image, digest = decode(path)
    if expected is not None and expected != digest:
        raise ValueError("预览后文件有变化，请重新选择图片。")
    folder = personal_dir()
    if folder.resolve() != folder:
        raise ValueError("壁纸目录必须位于个人主目录。")
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = folder.lstat()
    if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077
            or folder.resolve() != folder):
        raise ValueError("壁纸目录权限异常，请检查个人文件夹。")
    # Immutable names keep the previous wall available during a failed write,
    # concurrent edits, and slot rollback. The source filename stays private.
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(dir=folder, mode="w+b", delete=False) as output:
            temporary = Path(output.name)
            image.save(output, format="PNG", compress_level=4)
            output.flush()
            os.fsync(output.fileno())
            output.seek(0)
            fingerprint = hashlib.sha256()
            for chunk in iter(lambda: output.read(256 * 1024), b""):
                fingerprint.update(chunk)
        target = folder / (fingerprint.hexdigest() + ".png")
        os.replace(temporary, target)
        directory = os.open(folder, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
        return str(target)
    finally:
        if temporary:
            temporary.unlink(missing_ok=True)


def placement(source, viewport, fit):
    """Image rectangle in logical screen pixels. Keep the aspect ratio."""
    w, h = source
    width, height = viewport
    if min(w, h, width, height) <= 0 or fit not in FITS:
        raise ValueError("无效的壁纸布局。")
    if fit == "center":
        factor = 1.0
    elif fit == "cover":
        factor = max(width / w, height / h)
    else:
        factor = min(width / w, height / h)
    return (width - w * factor) / 2, (height - h * factor) / 2, w * factor, h * factor


def preview(owner, path, prepared, on_apply):
    """A local selection is never applied by dismissing its preview."""
    from gi.repository import Adw, Gdk, GdkPixbuf, GLib, Gtk
    pixels, size, original, digest = prepared
    bitmap = GdkPixbuf.Pixbuf.new_from_bytes(
        GLib.Bytes.new(pixels), GdkPixbuf.Colorspace.RGB, False, 8, *size, 3 * size[0])
    display = owner.get_display()
    monitor = display.get_monitor_at_surface(owner.get_surface())
    rect = monitor.get_geometry() if monitor else None
    viewport = (rect.width, rect.height) if rect else (1280, 720)
    dialog = Adw.Dialog(title="预览壁纸", content_width=min(540, owner.get_width()), content_height=432)
    pane = Adw.ToolbarView()
    pane.add_top_bar(Adw.HeaderBar())
    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=16, margin_start=20, margin_end=20,
                  margin_top=8, margin_bottom=20)
    area = Gtk.DrawingArea(hexpand=True, content_height=200)
    selector = Gtk.DropDown.new_from_strings(["裁切填满", "完整适配", "原尺寸居中"])
    selector.update_property([Gtk.AccessibleProperty.LABEL], ["图片位置"])
    apply = Gtk.Button(label="设为壁纸")
    apply.add_css_class("suggested-action")

    def draw(widget, cr, width, height):
        if not width or not height:
            return
        scale = min(width / viewport[0], height / viewport[1])
        fit = FITS[selector.get_selected()]
        x, y, w, h = placement(original, viewport, fit)
        cr.save()
        cr.translate((width - viewport[0] * scale) / 2, (height - viewport[1] * scale) / 2)
        cr.scale(scale, scale)
        cr.rectangle(0, 0, *viewport)
        cr.clip()
        cr.set_source_rgb(.09, .19, .20)
        cr.paint()
        cr.translate(x, y)
        cr.scale(w / size[0], h / size[1])
        Gdk.cairo_set_source_pixbuf(cr, bitmap, 0, 0)
        cr.paint()
        cr.restore()

    def confirm(*_):
        dialog.close()
        on_apply(str(path), FITS[selector.get_selected()], digest)

    area.set_draw_func(draw)
    selector.connect("notify::selected", lambda *_: area.queue_draw())
    apply.connect("clicked", confirm)
    box.append(area)
    box.append(selector)
    info = Gtk.Label(label="图片会存入本机个人目录。锁屏和登录页使用系统壁纸。", wrap=True, xalign=0)
    info.add_css_class("dim-label")
    box.append(info)
    box.append(apply)
    scroll = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER)
    scroll.set_child(box)
    pane.set_content(scroll)
    dialog.set_child(pane)
    dialog.present(owner)
