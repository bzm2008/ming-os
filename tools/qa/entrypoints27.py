"""Read back installed Ming 27 application identities without executing a launcher."""
import argparse
import configparser
import hashlib
import json
from pathlib import Path
import shlex


APPLICATIONS = tuple("ming-" + key for key in (
    "archive backup browser calculator calendar care checksum compat feedback files ime media-assist "
    "migrate monitor music notes open-package photos print reader recorder search settings share "
    "store tea terminal updates video"
).split()) + ("papyrus-workbench",)
HELPERS = ("papyrus-sca-account", "ming-local-deb")


def required(value, detail):
    if not value:
        raise ValueError(detail)


def entry_at(path):
    config = configparser.ConfigParser(interpolation=None, delimiters=("=",))
    config.optionxform = str
    config.read_string(path.read_text(encoding="utf-8"))
    return config["Desktop Entry"]


def inspect(root):
    root = root.resolve(strict=True)
    required(root != Path("/"), "Use an isolated, unpacked image")
    applications = root / "usr/share/applications"
    icons = root / "usr/share/icons/hicolor"
    report = {}
    for key in APPLICATIONS:
        entry = entry_at(applications / (key + ".desktop"))
        required(entry["Type"] == "Application" and entry["Name"] and entry["Categories"]
                 and not any(entry.getboolean(k, False) for k in ("NoDisplay", "Hidden", "Terminal")),
                 "Not a menu entry: " + key)
        required(entry["Icon"] == key, "Inconsistent ID: " + key)
        icon = icons / ("512x512/apps/ming-tea.png" if key == "ming-tea" else "scalable/apps/" + key + ".svg")
        data = icon.read_bytes()
        required(data and not icon.is_symlink(), "Missing icon: " + key)
        argv = shlex.split(entry["Exec"])
        for cmd in (argv[0], entry.get("TryExec")):
            if cmd:
                names = [cmd[1:]] if cmd.startswith("/") else ["usr/local/bin/" + cmd, "usr/bin/" + cmd]
                required(any((root / name).is_file() and (root / name).stat().st_mode & 0o111
                             for name in names), "Missing executable: " + key)
        if argv[0] == "/usr/bin/python3":
            required((root / argv[1].lstrip("/")).is_file(), "Missing program: " + key)
        report[key] = hashlib.sha256(data).hexdigest()
    required(len(set(report.values())) == len(APPLICATIONS), "Two apps share a fallback icon")
    for key in HELPERS:
        required(entry_at(applications / (key + ".desktop")).getboolean("NoDisplay"),
                 "Helper visible: " + key)
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", required=True, type=Path)
    print(json.dumps(inspect(parser.parse_args().root), sort_keys=True))
