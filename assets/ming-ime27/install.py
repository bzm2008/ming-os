#!/usr/bin/env python3
"""Stage Ming IME in a separate image tree. Do not start a session or touch HOME."""
from pathlib import Path
import sys

sys.dont_write_bytecode = True
from ming_ime import DEFAULTS, DARK, LIGHT, RIME, atomic, rime_patch

HERE = Path(__file__).resolve().parent


def install(root):
    if not root.is_absolute() or not root.is_dir() or root.resolve() == Path("/") or root.is_symlink():
        raise ValueError("requires an existing, absolute, non-root staging directory")
    root = root.resolve()

    def put(relative, content, mode=0o644):
        path = root / relative
        # Do not follow directory links from a pre-populated staging tree.
        if path.resolve() != path or not path.is_relative_to(root):
            raise ValueError(f"unsafe staging path: {relative}")
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o755)
        atomic(path, content, mode=mode)

    put("usr/local/bin/ming-ime", (HERE / "main.py").read_bytes(), 0o755)
    put("usr/local/lib/ming-os/ming_ime.py", (HERE / "ming_ime.py").read_bytes())
    put("usr/share/applications/ming-ime.desktop", """[Desktop Entry]
Type=Application
Name=铭言输入法
Comment=切换英文、全拼、五笔和中州韵，调整候选窗与离线词库
Exec=ming-ime
Icon=ming-ime
Keywords=拼音;全拼;五笔;英文;中文;输入法;Fcitx;Rime;Wubi;wbx;
Categories=Settings;Utility;
Terminal=false
""")
    put("usr/share/icons/hicolor/scalable/apps/ming-ime.svg", (HERE / "ming-ime.svg").read_bytes())
    put("etc/xdg/autostart/ming-ime-upgrade.desktop", """[Desktop Entry]
Type=Application
Name=铭言输入法配置迁移
Exec=/usr/local/bin/ming-ime --migrate
OnlyShowIn=Ming;
NoDisplay=true
""")
    for filename, content in DEFAULTS.items():
        put("etc/skel/.config/fcitx5/" + filename, content)
    put("etc/skel/.local/share/fcitx5/" + RIME, rime_patch(5))
    for theme in (LIGHT, DARK):
        for asset in (HERE / theme).iterdir():
            if asset.name == "theme.conf" or asset.suffix == ".png":
                put(f"usr/share/fcitx5/themes/{theme}/{asset.name}", asset.read_bytes())


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit("usage: install.py /absolute/staging/root")
    install(Path(sys.argv[1]))
