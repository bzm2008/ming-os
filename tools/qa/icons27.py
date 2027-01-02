"""Check Qinglan app icon identity and optionally measure native GTK rendering.

Run without arguments in a checkout, with --root on a staged ISO readback,
or under xvfb-run --auto-servernum with --gtk for an offline GTK 4 probe.
No wallpaper, browser process, network request, or user profile is needed.
"""
import argparse
import hashlib
import json
from pathlib import Path
import re
import resource
import time
import xml.etree.ElementTree as ET


REPO = Path(__file__).resolve().parents[2]
ART = Path("desktop/shell/ming_shell/art27")
STORE = Path("assets/ming-store-art27")
HICOLOR = Path("usr/share/icons/hicolor/scalable/apps")
SIZES = (16, 24, 32, 48, 96)
# Approved second-draft vectors in art27 are the source of truth. Independent
# packages and the store must also work when the desktop checkout is absent.
ICONS = {
    "files": ("ming-files", ()),
    "world": ("ming-browser", ("apps/ming-browser/icons/ming-browser.svg",
                               "apps/ming-browser/extension/icons/ming-browser.svg",
                               "apps/ming-browser/extension/start/mark.svg")),
    "store": ("ming-store", ()),
    "note": ("papyrus-workbench", ("apps/papyrus/papyrus-workbench.svg",)),
    "photo": ("ming-photos", ("apps/ming-tools/ming-photos.svg",)),
    "video": ("ming-recorder", ("apps/ming-recorder/ming-recorder.svg",)),
    "terminal": ("ming-terminal", ()),
    "settings": ("ming-settings", ()),
    "calculator": ("ming-calculator", ("apps/ming-calculator/ming-calculator.svg",)),
    "bin": ("ming-trash", ()),
}
STORE_NAMES = {"store": "store", "world": "app-world", "note": "app-note",
               "video": "app-video", "calculator": "calc"}


def require(ok, message):
    if not ok:
        raise ValueError(message)


def same(path, original):
    require(path.is_file() and not path.is_symlink() and path.read_bytes() == original,
            f"missing or inconsistent icon: {path}")


def inspect(repo=REPO, root=None):
    result = {}
    for key, (name, copies) in ICONS.items():
        filename = f"app-{key}.svg"
        path = repo / ART / filename
        require(path.is_file() and not path.is_symlink(), f"missing {path}")
        data = path.read_bytes()
        svg = ET.fromstring(data)
        require(svg.tag == "{http://www.w3.org/2000/svg}svg" and svg.get("viewBox") == "0 0 100 100",
                f"invalid geometry: {name}")
        ids = {el.get("id") for el in svg.iter() if el.get("id")}
        for el in svg.iter():
            require(el.tag.split("}")[-1] in ("svg", "defs", "linearGradient", "stop", "g", "clipPath",
                                             "circle", "rect", "path"), f"unsupported SVG element: {name}")
            for prop, value in el.attrib.items():
                require("href" not in prop and not prop.startswith("on") and prop != "style",
                        f"non-static attribute: {name}")
                if "url(" in value:
                    require(value in {f"url(#{target})" for target in ids}, f"nonlocal paint: {name}")
        for relative in copies:
            same(repo / relative, data)
        if key in STORE_NAMES:
            store_file = STORE_NAMES[key] + ".svg"
            same(repo / STORE / store_file, data)
            if root:
                same(root / "usr/local/lib/ming-os/ming-store-art27" / store_file, data)
        if root:
            same(root / "usr/lib/ming-os/ming_shell/art27" / filename, data)
            same(root / HICOLOR / (name + ".svg"), data)
            if key != "bin":
                entry = root / "usr/share/applications" / (name + ".desktop")
                require(re.findall(r"^Icon=(.*)$", entry.read_text(), re.M) == [name], f"wrong icon: {entry}")
            if key == "world":
                same(root / HICOLOR / "ruoheng-browser.svg", data)
                same(root / "usr/share/ming-os/homepage/mark.svg", data)
            if key in ("photo", "video"):
                group = "ming-tools" if key == "photo" else "ming-recorder"
                same(root / "usr/local/lib/ming-os" / group / (name + ".svg"), data)
        result[name] = hashlib.sha256(data).hexdigest()
    require(len(set(result.values())) == len(ICONS), "two distinct apps share an icon")
    return result


def measure(root=None):
    import gi
    gi.require_version("Gtk", "4.0")
    gi.require_version("GdkPixbuf", "2.0")
    from gi.repository import GdkPixbuf, Gtk

    require(Gtk.init_check(), "a display such as Xvfb is required")
    if root:
        theme = Gtk.IconTheme.new()
        theme.set_search_path([str(root / "usr/share/icons")])
        theme.set_theme_name("hicolor")
    started = time.perf_counter()
    measurements = {}
    for key, (name, _) in ICONS.items():
        path = root / HICOLOR / (name + ".svg") if root else REPO / ART / f"app-{key}.svg"
        image = Gtk.Image.new_from_file(str(path))
        require(image.get_paintable() is not None, f"GTK did not load {name}")
        results = {}
        for size in SIZES:
            if root:
                icon = theme.lookup_icon(name, [], size, 1, Gtk.TextDirection.LTR, Gtk.IconLookupFlags.FORCE_REGULAR)
                require(icon.get_file() and icon.get_file().get_path() == str(path), f"theme mismatch: {name}")
            image.set_pixel_size(size)
            for axis in (Gtk.Orientation.HORIZONTAL, Gtk.Orientation.VERTICAL):
                require(image.measure(axis, -1)[1] == size, f"wrong GTK extent: {name} at {size}")
            start = time.perf_counter()
            pix = GdkPixbuf.Pixbuf.new_from_file_at_scale(str(path), size, size, True)
            elapsed = (time.perf_counter() - start) * 1000
            require((pix.get_width(), pix.get_height(), pix.get_n_channels()) == (size, size, 4),
                    f"unexpected bitmap: {name} at {size}")
            pixels, stride = pix.get_pixels(), pix.get_rowstride()
            rgba = [pixels[n:n+4] for y in range(size) for n in range(y * stride, y * stride + 4 * size, 4)]
            opaque = [px for px in rgba if px[3] >= 192]
            clear = sum(px[3] == 0 for px in rgba)
            colored = sum(max(px[:3]) - min(px[:3]) > 20 for px in opaque)
            require(clear >= size and len(opaque) > size * size * .2 and colored >= size,
                    f"empty, monochrome or opaque tile: {name} at {size}")
            results[size] = dict(clear=clear, opaque=len(opaque), colored=colored, decode_ms=round(elapsed, 3))
        measurements[name] = results
    return dict(icons=measurements, total_ms=round((time.perf_counter() - started) * 1000, 2),
                process_peak_rss_kib=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, help="separate installed image readback")
    parser.add_argument("--gtk", action="store_true", help="measure GTK 4 image sizes and SVG decoding")
    args = parser.parse_args()
    root = args.root.resolve(strict=True) if args.root else None
    require(root != Path("/"), "an isolated readback root is required")
    report = {"sha256": inspect(root=root)}
    if args.gtk:
        report["gtk"] = measure(root)
    print(json.dumps(report, indent=2))
