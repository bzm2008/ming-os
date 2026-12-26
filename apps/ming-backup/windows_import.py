"""Windows profile reader. A user selects one profile and the categories to visit."""
import html
import json
import os
from pathlib import PurePosixPath
import re
import stat
from urllib.parse import urlsplit

from backup_engine import BackupError, Entry, directory, read_file, valid, walk

GROUPS = {"Desktop": "桌面", "Documents": "文档", "Pictures": "图片",
          "bookmarks": "书签", "fonts": "字体", "software": "软件建议"}
PROFILE = "AppData/Local/"
BROWSERS = (PROFILE + "Google/Chrome/User Data", PROFILE + "Microsoft/Edge/User Data")
INVENTORY = ("Desktop", "Downloads", "AppData/Roaming/Microsoft/Windows/Start Menu/Programs")
FONTS = PROFILE + "Microsoft/Windows/Fonts"
PERSONAL = ("Desktop", "Documents", "Pictures")
PROGRAMS = {".exe", ".msi", ".lnk", ".msix", ".appx"}
BLOCKED = PROGRAMS | {
    ".com", ".cmd", ".bat", ".ps1", ".vbs", ".js", ".jse", ".vbe", ".scr", ".wsf",
    ".url", ".reg", ".pif", ".hta", ".sh", ".desktop", ".dll", ".sys", ".appimage",
}
ALTERNATIVES = (
    (r"office|word|excel|powerpoint|wps|微软办公", "LibreOffice、WPS Office 或 Papyrus"),
    (r"chrome|edge|firefox|浏览器", "若蘅或 Firefox"),
    (r"photoshop|画图|paint", "GIMP"),
    (r"illustrator|coreldraw", "Inkscape"),
    (r"notepad|记事本|sublime|visual studio code|vscode", "文本编辑器或 VS Code"),
    (r"acrobat|pdf", "铭阅"),
    (r"微信|wechat|weixin", "微信 Linux 版"),
    (r"腾讯qq|^qq", "QQ Linux 版"),
    (r"winrar|7-zip|bandizip|好压", "归档管理器"),
    (r"vlc|potplayer|影音", "VLC"),
    (r"steam", "Steam，游戏兼容性需单独核对"),
)


def suggestion(name):
    for pattern, recommendation in ALTERNATIVES:
        if re.search(pattern, name, re.IGNORECASE):
            return recommendation
    return "先在商店查找原生版，再评估 Wine 兼容性"


def generated(path, text):
    data = text.encode("utf-8")
    return Entry(path, len(data), data=data)


def existing(root, path, skipped):
    try:
        with directory(root, path):
            return True
    except FileNotFoundError:
        return False
    except NotADirectoryError:
        skipped.append(path)
        return False
    except OSError as exc:
        import errno
        if exc.errno == errno.ELOOP:
            skipped.append(path)
            return False
        raise


def bookmarks(root, skipped, notes, progress):
    links = {}

    def add(title, url):
        if not isinstance(url, str) or len(url) > 8192 or not url.isprintable():
            return
        try:
            parts = urlsplit(url)
            if (parts.scheme not in ("https", "http") or not parts.hostname
                    or parts.username is not None or any(c.isspace() for c in url)):
                return
        except ValueError:
            return
        title = title if isinstance(title, str) and title.isprintable() else parts.hostname
        if len(links) >= 20000:
            raise BackupError("书签超过 2 万条，请先在原浏览器中分批导出。")
        links.setdefault(url, title[:400] or parts.hostname)

    def chromium(data):
        roots = data.get("roots") if isinstance(data, dict) else None
        if not isinstance(roots, dict):
            raise ValueError()
        stack = list(roots.values())
        while stack:
            node = stack.pop()
            if not isinstance(node, dict):
                continue
            if node.get("type") == "url":
                add(node.get("name"), node.get("url"))
            if isinstance(node.get("children"), list):
                stack.extend(reversed(node["children"]))

    for browser in BROWSERS:
        if not existing(root, browser, skipped):
            continue
        with directory(root, browser) as place, os.scandir(place) as profiles:
            for profile in profiles:
                progress("正在读取网页书签")
                if not re.fullmatch("Default|Profile [0-9]+", profile.name):
                    continue
                prefix = browser + "/" + profile.name
                if not existing(root, prefix, skipped):
                    continue
                with directory(root, prefix) as folder:
                    try:
                        info = os.stat("Bookmarks", dir_fd=folder, follow_symlinks=False)
                    except FileNotFoundError:
                        continue
                    path = prefix + "/Bookmarks"
                    if not stat.S_ISREG(info.st_mode) or info.st_size > 8 * 1024 * 1024:
                        skipped.append(path)
                        continue
                    from backup_engine import identity
                    item = Entry(path, info.st_size, identity=identity(info))
                    with read_file(root, item) as stream:
                        try:
                            chromium(json.loads(stream.read(item.size)))
                        except (ValueError, RecursionError):
                            skipped.append(path)

    if existing(root, "Favorites", skipped):
        for item in walk(root, "Favorites", skipped, progress, lambda p: p.lower().endswith(".url")):
            if item.size > 65536:
                skipped.append(item.path)
                continue
            with read_file(root, item) as stream:
                data = stream.read(item.size)
            encoding = "utf-16" if data.startswith((b"\xff\xfe", b"\xfe\xff")) else "utf-8-sig"
            for line in data.decode(encoding, errors="replace").splitlines():
                if line.lower().startswith("url="):
                    add(PurePosixPath(item.path).stem, line[4:])
                    break
    if links:
        header = ('<!DOCTYPE NETSCAPE-Bookmark-file-1>\n'
                  '<META HTTP-EQUIV="Content-Type" CONTENT="text/html; charset=UTF-8">\n'
                  '<TITLE>Windows 书签</TITLE>\n<H1>Windows 书签</H1>\n<DL><p>\n')
        rows = [f'<DT><A HREF="{html.escape(url)}">{html.escape(title)}</A>\n'
                for url, title in links.items()]
        notes.append(f"已整理 {len(links)} 条网页书签。可在浏览器中导入「网页书签.html」。")
        yield generated("网页书签.html", header + "".join(rows) + "</DL><p>\n")
    else:
        notes.append("未找到可导入的 Chrome、Edge 或收藏夹网页书签。")


def software(root, skipped, notes, progress):
    names = set()
    for prefix in INVENTORY:
        if not existing(root, prefix, skipped):
            continue
        for item in walk(root, prefix, [], progress, lambda p: PurePosixPath(p).suffix.lower() in PROGRAMS):
            names.add(PurePosixPath(item.path).name)
            if len(names) > 5000:
                raise BackupError("软件线索过多，请取消软件建议后重试。")
    if names:
        rows = [f"{name}  →  {suggestion(name)}" for name in sorted(names, key=str.casefold)]
        notes.extend([f"按文件名推测 {len(rows)} 条软件线索，不代表已安装。", *rows[:3]])
        intro = ("Windows 软件建议\n\n仅按桌面、下载、开始菜单的文件名推测，可能有误或遗漏。\n"
                 "优先在软件商店查找原生应用，可用性以商店为准。Wine 为可选兼容环境，"
                 "不保证兼容驱动、反作弊或授权服务。不要运行不可信的安装文件。\n\n")
        yield generated("软件建议.txt", intro + "\n".join(rows) + "\n")
    else:
        notes.append("桌面、下载和开始菜单中没有找到软件线索。")


def windows_files(root, groups, skipped, notes, progress):
    if not groups or set(groups) - GROUPS.keys():
        raise BackupError("请勾选希望迁移的项目。")

    def personal(path):
        file = PurePosixPath(path)
        return file.suffix.lower() not in BLOCKED and file.name.lower() not in ("desktop.ini", "thumbs.db")

    for key in PERSONAL:
        if key not in groups:
            continue
        found = False
        for prefix in (key, "OneDrive/" + key):
            if existing(root, prefix, skipped):
                found = True
                yield from walk(root, prefix, skipped, progress, personal)
        if not found:
            notes.append(f"未找到{GROUPS[key]}文件夹。")
    if "fonts" in groups:
        if existing(root, FONTS, skipped):
            def font(path):
                return PurePosixPath(path).suffix.lower() in (".ttf", ".otf", ".ttc")
            for item in walk(root, FONTS, skipped, progress, font):
                # Keep the original path for reads but never import unrelated app settings.
                yield item
            notes.append("用户字体按原路径复制到 AppData 下。请核实授权后自行安装。")
        else:
            notes.append("未找到个人安装的字体。")
    if "bookmarks" in groups:
        yield from bookmarks(root, skipped, notes, progress)
    if "software" in groups:
        yield from software(root, skipped, notes, progress)
