"""One user-requested screenshot; no background capture or account dependencies."""
import os
from pathlib import Path
import stat
import struct
import subprocess
import tempfile
import time
from urllib.parse import unquote_to_bytes, urlsplit
import zlib

from gi.repository import GLib

from .encoder import OutputFile
from .portal import CaptureCancelled, CaptureDenied, PortalUnavailable, ScreenshotPortal, explicit_x11

MAX_BYTES = 96 * 1024 * 1024
MAX_PIXELS = 40_000_000
PNG_SIGNATURE = b'\x89PNG\r\n\x1a\n'


class ScreenshotError(RuntimeError):
    pass


def local_path(uri):
    try:
        value = urlsplit(uri)
        if value.scheme != 'file' or value.netloc or not value.path.startswith('/') or value.query or value.fragment:
            raise ValueError
        path = os.fsdecode(unquote_to_bytes(value.path))
        if '\x00' in path or not path.startswith('/'):
            raise ValueError
        return Path(path)
    except (ValueError, TypeError, AttributeError) as error:
        raise ScreenshotError('The screenshot portal did not provide a local file.') from error


def copy_valid_png(source, destination, cancelled):
    """Copy in small chunks; verify structure, dimensions and CRCs before publishing."""
    fd = os.open(source, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    with os.fdopen(fd, 'rb') as picture:
        info = os.fstat(picture.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or not 45 <= info.st_size <= MAX_BYTES:
            raise ScreenshotError('The captured screenshot is missing or exceeds the size limit.')

        total = 0
        def read(size):
            nonlocal total
            if cancelled():
                raise CaptureCancelled()
            total += size
            if total > info.st_size:
                raise ScreenshotError('The captured PNG ended before it was complete.')
            chunk = picture.read(size)
            if len(chunk) != size:
                raise ScreenshotError('The captured PNG ended before it was complete.')
            return chunk

        with destination.open('wb') as target:
            header = read(8)
            if header != PNG_SIGNATURE:
                raise ScreenshotError('The desktop did not return a PNG screenshot.')
            target.write(header)
            first, image_data = True, False
            while True:
                header = read(8)
                size, name = struct.unpack('>I4s', header)
                if (first and (name != b'IHDR' or size != 13) or
                        not first and name == b'IHDR' or name == b'IEND' and size):
                    raise ScreenshotError('The screenshot PNG has an invalid chunk.')
                first = False
                target.write(header)
                crc = zlib.crc32(name)
                if name == b'IHDR':
                    data = read(size)
                    width, height = struct.unpack('>II', data[:8])
                    if not 0 < width * height <= MAX_PIXELS:
                        raise ScreenshotError('The screenshot exceeds the safe pixel limit.')
                    crc = zlib.crc32(data, crc)
                    target.write(data)
                else:
                    if name == b'IDAT' and size:
                        image_data = True
                    remaining = size
                    while remaining:
                        data = read(min(65536, remaining))
                        crc = zlib.crc32(data, crc)
                        target.write(data)
                        remaining -= len(data)
                declared = read(4)
                if struct.unpack('>I', declared)[0] != crc:
                    raise ScreenshotError('The captured PNG failed its integrity check.')
                target.write(declared)
                if name == b'IEND':
                    if not image_data or picture.read(1):
                        raise ScreenshotError('The captured PNG does not contain a complete image.')
                    break


def capture_x11(target, mode, cancelled):
    if cancelled():
        raise CaptureCancelled()
    args = ['scrot']
    if mode == 'area':
        args.append('--select')
    args.append(str(target))
    try:
        child = subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except FileNotFoundError as error:
        raise PortalUnavailable('Install scrot for direct X11 screenshots.') from error
    try:
        deadline = time.monotonic() + 180
        while child.poll() is None:
            if cancelled():
                raise CaptureCancelled()
            if time.monotonic() >= deadline:
                raise ScreenshotError('Screenshot selection timed out.')
            time.sleep(0.05)
        if cancelled():
            raise CaptureCancelled()
        if child.returncode or not target.is_file():
            # scrot aborts an interactive selection on Escape without output.
            if mode == 'area' and not target.exists():
                raise CaptureCancelled()
            raise ScreenshotError('X11 did not return a screenshot.')
    finally:
        if child.poll() is None:
            child.terminate()
            try:
                child.wait(timeout=2)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait(timeout=2)


def save_screenshot(destination, mode='screen', *, cancelled=None, allow_x11_fallback=False, automatic=False):
    """Capture once and publish a new PNG. Call from a user action, on a worker."""
    if mode not in ('screen', 'area'):
        raise ValueError('Unsupported screenshot mode.')
    destination = Path(destination).absolute()
    if destination.suffix.lower() != '.png':
        raise ScreenshotError('Save the screenshot with a .png extension.')
    if destination.exists() or destination.is_symlink():
        raise ScreenshotError('A file already exists at the screenshot destination.')
    cancelled = cancelled or (lambda: False)
    if cancelled():
        raise CaptureCancelled()

    context = GLib.MainContext.new()
    context.push_thread_default()
    try:
        with OutputFile(destination, overwrite=False, purpose='pictures' if automatic else None) as output:
            try:
                source = local_path(ScreenshotPortal(context, cancelled).screenshot(mode))
                copy_valid_png(source, output.path, cancelled)
            except PortalUnavailable:
                # Never fallback after denial, cancellation, or invalid portal output.
                if not allow_x11_fallback or not explicit_x11():
                    raise
                with tempfile.TemporaryDirectory(prefix='ming-screenshot-') as work:
                    source = Path(work) / 'screenshot.png'
                    capture_x11(source, mode, cancelled)
                    copy_valid_png(source, output.path, cancelled)
            if cancelled():
                raise CaptureCancelled()
            return output.publish()
    except CaptureDenied as error:
        raise ScreenshotError(str(error)) from error
    except (OSError, GLib.Error) as error:
        raise ScreenshotError('Screenshot could not be captured or saved: ' + str(error)) from error
    finally:
        context.pop_thread_default()
