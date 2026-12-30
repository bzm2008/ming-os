"""Check the boot theme staged for both the Live image and installed system."""
from configparser import ConfigParser
from pathlib import Path
import shlex
import struct
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
SPLASH = ROOT / "tools/iso27/bootsplash"
THEME = Path("usr/share/plymouth/themes")
PLUGINS = Path("usr/lib/x86_64-linux-gnu/plymouth")


def package_fixture(root):
    stock = root / THEME / "spinner"
    stock.mkdir(parents=True)
    for name in ("animation-0001.png", "animation-0002.png", "throbber-0001.png",
                 "throbber-0002.png", "keyboard.png", "keymap-render.png",
                 "capslock.png", "bullet.png", "entry.png", "lock.png"):
        (stock / name).write_bytes(name.encode())
    (stock / "spinner.plymouth").touch()
    (root / PLUGINS).mkdir(parents=True)
    for name in ("two-step.so", "label-pango.so", "text.so", "details.so"):
        (root / PLUGINS / name).write_bytes(b"fixture")


def read_ini(path):
    config = ConfigParser()
    config.read(path, encoding="utf-8")
    return config


def install(root, *args):
    return subprocess.run([sys.executable, "-IB", SPLASH / "stage.py", root, *args],
                          capture_output=True, text=True)


def test_stages_own_theme_complete_with_stock_prompt_and_details_plugins(tmp_path):
    package_fixture(tmp_path)
    result = install(tmp_path)
    assert result.returncode == 0, result.stderr
    dest = tmp_path / THEME / "ming-os"
    config = read_ini(tmp_path / "etc/plymouth/plymouthd.conf")
    assert config.get("Daemon", "Theme") == "ming-os"
    assert config.getfloat("Daemon", "ShowDelay") == 0
    theme = read_ini(dest / "ming-os.plymouth")
    assert theme.get("Plymouth Theme", "ModuleName") == "two-step"
    assert theme.get("two-step", "ImageDir") == "/usr/share/plymouth/themes/ming-os"
    assert theme.get("two-step", "Transition") == "none"
    assert theme.getboolean("boot-up", "UseAnimation")
    assert not theme.getboolean("boot-up", "UseEndAnimation")
    assert not theme.getboolean("boot-up", "SuppressMessages")
    for name in ("keyboard.png", "capslock.png", "lock.png", "entry.png", "bullet.png",
                 "animation-0001.png", "throbber-0002.png"):
        assert (dest / name).read_bytes() == (tmp_path / THEME / "spinner" / name).read_bytes()
    assert not (dest / "spinner.plymouth").exists()
    png = (dest / "watermark.png").read_bytes()
    assert png.startswith(b"\x89PNG\r\n\x1a\n")
    assert struct.unpack_from(">II", png, 16) == (160, 145)
    assert len(png) <= 32 * 1024
    assert not (dest / "watermark.png").is_symlink()


def test_refuses_missing_prompt_backend_before_selecting_theme(tmp_path):
    package_fixture(tmp_path)
    (tmp_path / PLUGINS / "label-pango.so").unlink()
    result = install(tmp_path)
    assert result.returncode != 0
    assert "label-pango.so" in result.stderr
    assert not (tmp_path / "etc/plymouth/plymouthd.conf").exists()


def test_readback_rejects_reset_theme_or_replaced_watermark(tmp_path):
    package_fixture(tmp_path)
    result = install(tmp_path)
    assert result.returncode == 0, result.stderr
    result = install(tmp_path, "--check")
    assert result.returncode == 0, result.stderr
    logo = tmp_path / THEME / "ming-os/watermark.png"
    logo.write_bytes(b"wrong image")
    result = install(tmp_path, "--check")
    assert result.returncode != 0
    assert "packaged boot-splash asset differs" in result.stderr and "watermark.png" in result.stderr


def test_live_normal_animates_and_compatibility_and_diagnostics_bypass_plymouth():
    cfg = (SPLASH / "live-grub.cfg").read_text(encoding="utf-8")
    launch = [shlex.split(line.strip()) for line in cfg.splitlines()
              if line.strip().startswith("linux ")]
    assert len(launch) == 3
    normal, compat, debug = launch
    # Plymouth otherwise forces its own text display when it sees ttyS0,
    # even though the final kernel console still targets the display.
    plymouth_serial = "plymouth.ignore-serial-consoles"
    assert {"quiet", "splash", plymouth_serial} <= set(normal)
    assert all(plymouth_serial not in row for row in (compat, debug))
    assert {"$ming_fb", "ming.graphics=compat", "quiet", "nosplash"} <= set(compat)
    assert {"nosplash", "systemd.show_status=true"} <= set(debug)
    assert "splash" not in compat and "splash" not in debug and "quiet" not in debug
    assert all({"boot=live", "console=ttyS0,115200", "console=tty0"} <= set(row)
               for row in launch)
    assert cfg.count("initrd /live/initrd.img") == len(launch)
    assert "nomodeset" in cfg and "gfxpayload=1024x768,800x600,auto" in cfg


def test_installed_grub_defaults_animates_normal_boot_but_not_recovery():
    rows = (SPLASH / "installed-grub").read_text(encoding="utf-8").splitlines()
    values = dict(row.split("=", 1) for row in rows if row and not row.startswith("#"))
    assert shlex.split(values["GRUB_CMDLINE_LINUX_DEFAULT"])[0].split() == [
        "quiet", "splash", "systemd.show_status=auto"]
    assert "splash" not in shlex.split(values["GRUB_CMDLINE_LINUX_RECOVERY"])[0].split()
    assert "nosplash" in shlex.split(values["GRUB_CMDLINE_LINUX_RECOVERY"])[0].split()
    assert values["GRUB_DEFAULT"] == "saved"
    assert values["GRUB_TIMEOUT"] == "3"
