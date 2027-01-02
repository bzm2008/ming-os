"""Local media helpers. No thumbnail cache and no in-place writes."""
from dataclasses import dataclass
import os
import sys
import stat
from pathlib import Path


IMAGES = frozenset((".jpg", ".jpeg", ".png", ".webp", ".bmp", ".tif", ".tiff", ".gif"))
VIDEOS = frozenset((".avi", ".flv", ".m4v", ".mkv", ".mov", ".mp4", ".mpeg", ".mpg", ".webm", ".ts", ".wmv", ".ogv"))
SUBTITLES = frozenset((".ass", ".ssa", ".srt", ".vtt", ".sub"))
RATIOS = {"原比例": None, "正方形": (1, 1), "4 ∶ 3": (4, 3), "16 ∶ 9": (16, 9)}
MAX_PIXELS = 25_000_000
MAX_FILES = 500


def checked(path, extensions=None):
    local = Path(path).absolute()
    if local.is_symlink() or not local.is_file():
        raise ValueError("找不到所选文件，请重新选择。")
    if extensions and local.suffix.lower() not in extensions:
        raise ValueError("不支持这种文件格式。")
    return local


def gallery(paths):
    """Enumerate only explicitly selected files or folders, without recursion."""
    result = {}
    for path in paths:
        if path.is_dir():
            candidates = (p for p in path.iterdir() if not p.name.startswith(".") and not p.is_symlink())
        else:
            candidates = (path,)
        for candidate in candidates:
            if candidate.suffix.lower() in IMAGES and not candidate.is_symlink() and candidate.is_file():
                result[candidate.absolute()] = None
                if len(result) > MAX_FILES:
                    raise ValueError("图片太多，请分批选择，每批最多 500 张。")
    if not result:
        raise ValueError("没有找到可打开的图片，请选择其他文件或文件夹。")
    return sorted(result, key=lambda p: p.name.casefold())


@dataclass(frozen=True)
class Edit:
    turns: int = 0
    crop: str = "原比例"

    def box(self, width, height):
        ratio = RATIOS[self.crop]
        if not ratio:
            return (0, 0, width, height)
        x, y = ratio
        w = min(width, max(1, height * x // y))
        h = min(height, max(1, width * y // x))
        left = (width - w) // 2
        top = (height - h) // 2
        return left, top, left + w, top + h


def identity(info):
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def render(path, edit=Edit(), *, size=None, expected=None):
    from PIL import Image, ImageOps
    fd = os.open(checked(path, IMAGES), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or (expected and expected != identity(info)):
            raise ValueError("原图已更改，请重新预览后另存。")
        with Image.open(stream, formats=("JPEG", "PNG", "WEBP", "GIF", "TIFF", "BMP")) as image:
            if image.width * image.height > MAX_PIXELS:
                raise ValueError("图片超过 2500 万像素，请用专业图片工具打开。")
            if getattr(image, "is_animated", False) and size is None:
                raise ValueError("暂时只能预览动画或多页图片的第一页。")
            if size:
                image.draft("RGB", size)
            result = ImageOps.exif_transpose(image)
        if identity(info) != identity(os.fstat(fd)):
            raise ValueError("原图已更改，请重新预览后另存。")
    if edit.turns % 4:
        angle = (None, Image.Transpose.ROTATE_270, Image.Transpose.ROTATE_180,
                 Image.Transpose.ROTATE_90)[edit.turns % 4]
        result = result.transpose(angle)
    if RATIOS[edit.crop]:
        result = result.crop(edit.box(*result.size))
    if size:
        result.thumbnail(size, Image.Resampling.LANCZOS)
    result = result.convert("RGBA")
    result.info.clear()  # Do not copy private camera/location tags to exports.
    return result


def preview(path, edit, size=(1200, 800)):
    snapshot = identity(Path(path).lstat())
    result = render(path, edit, size=size, expected=snapshot)
    return result.size, result.tobytes(), snapshot


def photo_folder():
    base = Path("/usr/local/lib/ming-os")
    if not (base / "ming_storage_routes.py").is_file():
        return None
    if str(base) not in sys.path:
        sys.path.insert(0, str(base))
    from ming_storage_routes import lease
    try:
        with lease(Path.home(), "photos", 128 << 20) as folder:
            if folder:
                return folder.path, folder.target
    except (OSError, ValueError):
        return False
    return None


def _managed_png(result, target, proposal):
    from ming_storage_routes import lease, storage
    with lease(Path.home(), "photos", 128 << 20, proposal[1]) as folder:
        with storage._temporary_copy(folder.directory) as (stream, name):
            result.save(stream, format="PNG")
            stream.flush()
            os.fsync(stream.fileno())
            folder.verify(Path.home())
            written = os.fstat(stream.fileno())
            anonymous = name.startswith("/")
            if not os.path.samestat(written, os.stat(name, dir_fd=folder.directory, follow_symlinks=anonymous)):
                raise ValueError("暂存文件已变化。")
            os.link(name, target.name, src_dir_fd=folder.directory,
                    dst_dir_fd=folder.directory, follow_symlinks=anonymous)
        os.fsync(folder.directory)
        folder.verify(Path.home())
        if not os.path.samestat(written, os.stat(target.name, dir_fd=folder.directory, follow_symlinks=False)):
            raise ValueError("目标文件已变化。")
    return target


def export(path, edit, destination, expected=None, proposal=None):
    target = Path(destination)
    if target.suffix.lower() != ".png":
        target = target.with_name(target.name + ".png")
    result = render(path, edit, expected=expected)
    if proposal and target.parent == proposal[0]:
        return _managed_png(result, target, proposal)
    # Create exclusively even if the chooser has offered to replace an existing file.
    with target.open("xb") as stream:
        created = os.fstat(stream.fileno())
        try:
            os.fchmod(stream.fileno(), 0o600)
            result.save(stream, format="PNG")
            stream.flush()
            os.fsync(stream.fileno())
        except Exception:
            if target.exists() and os.path.samestat(created, target.lstat()):
                target.unlink()
            raise
    return target


def play(video, subtitle=None):
    argv = ["/usr/bin/mpv", "--no-config", "--load-scripts=no", "--ytdl=no",
            "--sub-auto=no", "--access-references=no", "--keep-open=yes"]
    if subtitle:
        argv.append("--sub-file=" + str(checked(subtitle, SUBTITLES)))
    return [*argv, "--", str(checked(video, VIDEOS))]


def assist(video):
    return ["/usr/local/bin/ming-media-assist", str(checked(video, VIDEOS))]


def archive(paths=(), create=False):
    argv = ["/usr/bin/file-roller"]
    if create:
        if not paths:
            raise ValueError("请先选择要压缩的文件。")
        argv.append("--add")
    for path in paths:
        if create and path.is_dir():
            argv.append(str(path.absolute()))
        else:
            argv.append(str(checked(path)))
    return argv


def printer():
    command = "/usr/bin/system-config-printer"
    fallback = "/usr/share/system-config-printer/system-config-printer.py"
    if not os.access(command, os.X_OK) and Path(fallback).is_file():
        return ["/usr/bin/python3", fallback]
    return [command]
