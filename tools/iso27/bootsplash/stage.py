"""Stage the small Ming theme using Debian's two-step assets and prompt UI."""
from pathlib import Path
import os
import re
import shutil
import sys

SOURCE = Path(__file__).resolve().parent
THEMES = Path("usr/share/plymouth/themes")
PLUGINS = Path("usr/lib/x86_64-linux-gnu/plymouth")
THEME = THEMES / "ming-os"
PROMPT_IMAGES = ("entry.png", "bullet.png", "lock.png", "keyboard.png",
                 "keymap-render.png", "capslock.png")


def require_file(path):
    if path.is_symlink() or not path.is_file() or path.stat().st_size == 0:
        raise ValueError(f"missing ordinary boot-splash asset: {path}")
    return path


def files(root):
    for plugin in ("two-step.so", "label-pango.so", "text.so", "details.so"):
        require_file(root / PLUGINS / plugin)
    stock = root / THEMES / "spinner"
    for name in PROMPT_IMAGES:
        yield require_file(stock / name), THEME / name
    for stem in ("animation", "throbber"):
        frames = sorted(path for path in stock.glob(f"{stem}-*.png")
                        if re.fullmatch(rf"{stem}-[0-9]{{4}}\.png", path.name))
        if len(frames) < 2:
            raise ValueError(f"incomplete Debian spinner frames: {stem}")
        for path in frames:
            yield require_file(path), THEME / path.name
    for name in ("ming-os.plymouth", "watermark.png"):
        yield require_file(SOURCE / name), THEME / name
    yield SOURCE / "installed-grub", Path("etc/default/grub")
    yield SOURCE / "plymouthd.conf", Path("etc/plymouth/plymouthd.conf")


def stage(root, check=False):
    if root == Path("/") and (os.geteuid() != 0 or
                             not Path("/tmp/ming-build/iso27/.building").is_file()):
        raise ValueError("target root is not a disposable Ming builder")
    if not root.is_dir():
        raise ValueError("target root does not exist")
    # Validate the exact package assets before selecting the new theme.
    for original, relative in tuple(files(root)):
        dest = root / relative
        if check:
            if require_file(dest).read_bytes() != original.read_bytes():
                raise ValueError(f"packaged boot-splash asset differs: {relative}")
        else:
            dest.parent.mkdir(parents=True, exist_ok=True)
            if dest.is_symlink():
                raise ValueError(f"refusing to replace a symlink: {relative}")
            shutil.copyfile(original, dest)
            dest.chmod(0o644)


if __name__ == "__main__":
    if len(sys.argv) not in (2, 3) or (len(sys.argv) == 3 and sys.argv[2] != "--check"):
        sys.exit("usage: stage.py ROOT [--check]")
    try:
        stage(Path(sys.argv[1]).resolve(strict=True), check=len(sys.argv) == 3)
    except (OSError, ValueError) as error:
        sys.exit(f"ming boot splash: {error}")
