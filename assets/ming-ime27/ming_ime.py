"""Fcitx 5 settings for Ming OS 27. No keyboard hooks, background loop or network."""
import json
import math
import os
from pathlib import Path
import re
import subprocess
import tempfile

RC1_PROFILE = """[Groups/0]
Name=Default
Default Layout=us
DefaultIM=pinyin

[Groups/0/Items/0]
Name=keyboard-us
Layout=

[Groups/0/Items/1]
Name=pinyin
Layout=

[Groups/0/Items/2]
Name=rime
Layout=

[GroupOrder]
0=Default
"""
PROFILE = RC1_PROFILE.replace("[GroupOrder]", "[Groups/0/Items/3]\nName=wbx\nLayout=\n\n[GroupOrder]")
ENGINES = {"keyboard-us": "英文", "pinyin": "全拼", "wbx": "五笔", "rime": "中州韵"}
LIGHT, DARK = "Ming-Candidate", "Ming-Candidate-Dark"
UI = "conf/classicui.conf"
PINYIN = "conf/pinyin.conf"
WUBI = "table/wbx.conf"
TABLE = "conf/table.conf"
WUBI_ORDERS = ("Freq", "Fast", "No")
PUNCT = "conf/punctuation.conf"
RIME = "rime/default.custom.yaml"
LEGACY_UI = """Theme=Ming-Candidate
Font=Noto Sans CJK SC 15
MenuFont=Noto Sans CJK SC 16
Vertical Candidate List=True
"""
DEFAULTS = {
    "profile": PROFILE,
    UI: """Theme=Ming-Candidate
DarkTheme=Ming-Candidate-Dark
UseDarkTheme=True
UseAccentColor=False
Font=Noto Sans CJK SC 13
MenuFont=Noto Sans CJK SC 11
Vertical Candidate List=False
WheelForPaging=True
""",
    "config": """[Hotkey/TriggerKeys]
0=Control+space

[Behavior]
DefaultPageSize=5
ShowInputMethodInformation=True
showInputMethodInformationWhenFocusIn=False
CompactInputMethodInformation=True
ShowFirstInputMethodInformation=True
AllowInputMethodForPassword=False
ShowPreeditForPassword=False

[Behavior/DisabledAddons]
0=cloudpinyin
1=clipboard

[Hotkey/EnumerateForwardKeys]
0=Control+Shift+space
""",
    PINYIN: """PageSize=5
PreeditMode=Commit preview
CloudPinyinEnabled=False
FirstRun=False
Prediction=False
SymbolsEnabled=False
""",
}
# Preserve the exact historical templates for opt-in-by-identity migration.
# AltTriggerKeys (Shift_L upstream) only toggles after activation. TriggerKeys
# works in either direction, and Fcitx handles a lone modifier on release.
PRE_SHIFT_CONFIG = DEFAULTS["config"]
RC1_CONFIG = PRE_SHIFT_CONFIG.split("1=clipboard\n", 1)[0]
DEFAULTS["config"] = PRE_SHIFT_CONFIG.replace(
    "0=Control+space\n", "0=Control+space\n1=Shift_L\n2=Shift_R\n")
FUZZY = ("Z_ZH", "C_CH", "S_SH", "L_N", "AN_ANG", "EN_ENG", "IN_ING")
PREEDIT_MODES = ("Commit preview", "Composing pinyin", "Do not show")
TRIGGERS = ("Control+space", "Control+Shift_L", "Control+Shift_R")


def rime_patch(count):
    # Swap only the two Luna entries in Debian 13's prelude; keep all other schemas.
    return (f'# Ming OS 27\npatch:\n  "menu/page_size": {count}\n'
            '  "schema_list/@0/schema": luna_pinyin_simp\n'
            '  "schema_list/@1/schema": luna_pinyin\n')


def fields(text):
    """Preserve Fcitx's unnamed root section, comments and extension keys."""
    section = ""
    for index, line in enumerate(text.splitlines()):
        line = line.strip()
        if line.startswith("[") and line.endswith("]"):
            section = line[1:-1]
            yield index, section, "", ""
        elif "=" in line and not line.startswith(("#", ";")):
            key, value = line.split("=", 1)
            yield index, section, key.strip(), value.strip()


def values(text):
    return {(s, k): v for _, s, k, v in fields(text) if k}


def patch(text, changes):
    lines = text.splitlines(keepends=True)
    if lines and not lines[-1].endswith("\n"):
        lines[-1] += "\n"
    for (section, key), value in changes.items():
        pos = 0 if section == "" else None
        replacement = f"{key}={value}\n"
        for index, current, name, _ in fields("".join(lines)):
            if section != current:
                continue
            if name == key:
                lines[index] = replacement
                pos = -1
            elif not name and pos != -1:
                pos = index + 1
        if pos is None:
            lines.extend([f"\n[{section}]\n", replacement])
        elif pos >= 0:
            lines.insert(pos, replacement)
    return "".join(lines)


def read(path):
    try:
        return path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return ""


def atomic(path, data, *, new=False, mode=0o600):
    """Same-filesystem publish. A new file must never clobber a racing creator."""
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as temp:
        name = Path(temp.name)
        try:
            temp.write(data if isinstance(data, bytes) else data.encode())
            temp.flush()
            os.fchmod(temp.fileno(), mode)
            if new:
                os.link(name, path)
            else:
                os.replace(name, path)
        finally:
            name.unlink(missing_ok=True)


def controller(method, signature=None, *args):
    # Only address a running daemon on this user's session bus.
    from gi.repository import Gio, GLib
    params = GLib.Variant(signature, args) if signature else None
    try:
        bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        return bus.call_sync("org.fcitx.Fcitx5", "/controller",
                             "org.fcitx.Fcitx.Controller1", method, params, None,
                             Gio.DBusCallFlags.NO_AUTO_START, 2500, None).unpack()
    except GLib.Error as error:
        raise OSError("未能连接输入法，请重新登录后再试。") from error


def action(name):
    from gi.repository import GLib
    controller("SetConfig", "(sv)", "fcitx://config/addon/" + name, GLib.Variant("a{sv}", {}))


def active_engines():
    # FullInputMethodGroupInfo resolves an empty name to the current group
    # and filters entries whose engine is missing. Never reset custom groups.
    entries = controller("FullInputMethodGroupInfo", "(s)", "")[-1]
    return [entry[0] for entry in entries if entry[0] in ENGINES]


def reload_settings(changed):
    if not changed:
        return True
    try:
        if "config" in changed:
            controller("ReloadConfig")
        for filename, addon in ((UI, "classicui"), (PINYIN, "pinyin"), (PUNCT, "punctuation"),
                                (TABLE, "table")):
            if filename in changed:
                controller("ReloadAddonConfig", "(s)", addon)
        if RIME in changed:
            action("rime/deploy")
        # ResetIMList would discard custom groups. A restored profile is read at login.
        # ReloadAddonConfig(table) reloads conf/table.conf only. The per-scheme
        # dictionaries and add-on allow/deny list are loaded at startup.
        return not {"profile", WUBI}.intersection(changed)
    except (OSError, ImportError):
        return False


class Settings:
    def __init__(self, config, data):
        self.config = Path(config) / "fcitx5"
        self.data = Path(data) / "fcitx5"

    @classmethod
    def current(cls):
        return cls(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config",
                   os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share")

    def path(self, name):
        return (self.data if name == RIME else self.config) / name

    def native_theme(self):
        try:
            prefs = json.loads(read(self.config.parent / "ming/settings.json"))
            appearance = prefs.get("appearance", {})
            name = prefs.get("appearance.theme", appearance.get("theme"))
            if name in ("light", "dark"):
                return name
            if prefs.get("appearance.dark", appearance.get("dark")) is True:
                return "dark"
        except (ValueError, OSError, AttributeError):
            pass
        return "system"

    @staticmethod
    def follows_system(ui):
        return (ui.get(("", "UseDarkTheme")) == "True" and
                ui.get(("", "Theme")) in (LIGHT, DARK) and
                ui.get(("", "DarkTheme")) in (LIGHT, DARK))

    def sync_theme(self):
        path = self.path(UI)
        if path.is_symlink() or path.parent.is_symlink() or self.config.is_symlink():
            return []
        if self.follows_system(values(read(path))):
            return self.apply({"theme": "system"})
        return []

    def personal_themes(self):
        """Discover local theme IDs. Never load user CSS, images or executable code."""
        result = {}
        directory = self.data / "themes"
        try:
            paths = sorted(directory.iterdir(), key=lambda p: p.name.casefold())
        except OSError:
            return result
        for folder in paths:
            name = folder.name
            if (name in ("system", "custom", LIGHT, DARK) or
                    not re.fullmatch(r"[\w-][\w. -]{0,95}", name) or name != name.strip()):
                continue
            path = folder / "theme.conf"
            try:
                if (folder.is_symlink() or path.is_symlink() or not path.is_file()
                        or path.stat().st_size > 256 * 1024):
                    continue
                conf = values(read(path))
            except (OSError, UnicodeError):
                continue
            if not any(section.startswith("InputPanel") for section, _ in conf):
                continue
            label = conf.get(("Metadata", "Name[zh_CN]")) or conf.get(("Metadata", "Name")) or name
            if not label.isprintable() or len(label) > 36:
                label = name

            def color(section, key, default):
                value = conf.get((section, key), "")
                return value if re.fullmatch(r"#[0-9a-fA-F]{6}(?:[0-9a-fA-F]{2})?", value) else default

            result[name] = (label, (
                color("InputPanel/Background", "Color", "#f8fcfa"),
                color("InputPanel", "NormalColor", "#183834"),
                color("InputPanel/Highlight", "Color", "#007761"),
                color("InputPanel", "HighlightCandidateColor", "#ffffff"),
            ))
        return result

    def migrate(self):
        changed = []
        legacy = {UI: LEGACY_UI, "profile": RC1_PROFILE,
                  "config": "[Behavior]\nDefaultPageSize=7\n"}
        config = self.path("config")
        if not self.config.is_symlink() and not config.is_symlink() and config.is_file():
            raw = config.read_bytes()
            for template in (RC1_CONFIG, PRE_SHIFT_CONFIG):
                if raw == template.encode():
                    legacy["config"] = template
                    break
        # Only our untouched Pinyin seed qualifies. An edited scheme, a
        # user-selected preedit style or a dictionary is never replaced.
        legacy[PINYIN] = DEFAULTS[PINYIN].replace("PreeditMode=Commit preview\n", "")
        seeds = dict(DEFAULTS)
        # Avoid patching an existing Rime installation, even if it has no default.custom.yaml.
        if not (self.data / "rime").exists():
            seeds[RIME] = rime_patch(5)
        for name, content in seeds.items():
            path = self.path(name)
            if (path.is_symlink() or path.parent.is_symlink() or
                    (self.data if name == RIME else self.config).is_symlink()):
                continue
            if path.exists():
                # Upgrade only exact templates emitted by the old Ming repair tool.
                if name not in legacy or path.read_bytes() != legacy[name].encode():
                    continue
                suffix = ".ming27-rc1.bak" if legacy[name] in (RC1_PROFILE, RC1_CONFIG) else ".ming27.bak"
                if name == "config" and legacy[name] == PRE_SHIFT_CONFIG:
                    suffix = ".ming2701-shift.bak"
                backup = path.with_name(path.name + suffix)
                if backup.exists() or backup.is_symlink():
                    continue
                atomic(backup, legacy[name], new=True)
                if path.is_symlink() or path.read_bytes() != legacy[name].encode():
                    continue
                atomic(path, content)
            else:
                try:
                    atomic(path, content, new=True)
                except FileExistsError:
                    continue
            changed.append(name)
        for name in self.sync_theme():
            if name not in changed:
                changed.append(name)
        return changed

    def options(self):
        ui, config, py, punct = (values(read(self.path(name))) for name in (UI, "config", PINYIN, PUNCT))
        wubi = values(read(self.path(WUBI)))
        theme = ui.get(("", "Theme"), "default")
        if ui.get(("", "UseDarkTheme")) == "True":
            theme = "system" if self.follows_system(ui) else "custom"
        font = ui.get(("", "Font"), "Sans 10")
        size = font.rsplit(" ", 1)[-1]
        # Fcitx rewrites enum values that contain a space with double
        # quotes when the engine saves its state. Preserve unrelated fields.
        style = py.get(("", "PreeditMode"), "Composing pinyin")
        if style in ('"'+name+'"' for name in PREEDIT_MODES):
            style = style[1:-1]
        result = {
            "theme": theme, "size": size,
            "vertical": ui.get(("", "Vertical Candidate List")) == "True",
            "count": py.get(("", "PageSize"), "7"),
            "preedit": style,
            "shortcut": config.get(("Hotkey/TriggerKeys", "0"), "Control+space"),
            "hint": config.get(("Behavior", "ShowInputMethodInformation"), "True") == "True",
            "symbols": py.get(("", "SymbolsEnabled"), "True") == "True",
            "prediction": py.get(("", "Prediction")) == "True",
            "typo": py.get(("Fuzzy", "NG_GN"), "True") == "True",
            "correction": py.get(("Fuzzy", "Correction"), "None"),
            "wubi_order": wubi.get(("Table", "OrderPolicy"), "Freq"),
            "wubi_learning": wubi.get(("Table", "Learning"), "True") == "True",
            "wubi_count": wubi.get(("Table", "PageSize"), "5"),
            "paired": punct.get(("", "TypePairedPunctuationsTogether")) == "True",
            "chinese": punct.get(("", "Enabled"), "True") == "True",
        }
        result.update({name: py.get(("Fuzzy", name)) == "True" for name in FUZZY})
        return result

    def apply(self, changes, journal=None):
        """Only touch controls explicitly edited in the window."""
        updates = {}

        def put(file, key, value, section=""):
            updates.setdefault(file, {})[section, key] = value

        if "theme" in changes:
            theme = changes["theme"]
            if theme not in (LIGHT, DARK, "system") and theme not in self.personal_themes():
                raise ValueError("主题不可用，请重新打开铭言并选择已安装的主题。")
            # Native Ming stores explicit overrides in settings.json. When auto,
            # let Fcitx track the desktop portal without another resident process.
            native = self.native_theme() if theme == "system" else "system"
            if theme == "system":
                put(UI, "Theme", DARK if native == "dark" else LIGHT)
                put(UI, "DarkTheme", LIGHT if native == "light" else DARK)
            else:
                put(UI, "Theme", theme)
            put(UI, "UseDarkTheme", theme == "system")
        if "size" in changes:
            size = int(changes["size"])
            if not 9 <= size <= 26:
                raise ValueError("字号应在 9 到 26 之间。")
            font = values(read(self.path(UI))).get(("", "Font"), "Noto Sans CJK SC 13")
            put(UI, "Font", re.sub(r"\s+\d+(?:\.\d+)?$", "", font) + f" {size}")
        if "preedit" in changes:
            if changes["preedit"] not in PREEDIT_MODES:
                raise ValueError("不支持这种拼音预览方式。")
            put(PINYIN, "PreeditMode", changes["preedit"])
        if "count" in changes:
            count = int(changes["count"])
            if not 3 <= count <= 10:
                raise ValueError("候选数应在 3 到 10 之间。")
            put("config", "DefaultPageSize", count, "Behavior")
            put(PINYIN, "PageSize", count)
        if "shortcut" in changes:
            if changes["shortcut"] not in TRIGGERS:
                raise ValueError("切换键不可用。")
            put("config", "0", changes["shortcut"], "Hotkey/TriggerKeys")
        if "correction" in changes:
            if changes["correction"] not in ("None", "QWERTY"):
                raise ValueError("请选择支持的纠错键盘。")
            put(PINYIN, "Correction", changes["correction"], "Fuzzy")
        if "wubi_order" in changes:
            if changes["wubi_order"] not in WUBI_ORDERS:
                raise ValueError("请选择支持的五笔排序方式。")
            put(WUBI, "OrderPolicy", changes["wubi_order"], "Table")
        if "wubi_count" in changes:
            count_wb = int(changes["wubi_count"])
            if not 3 <= count_wb <= 10:
                raise ValueError("五笔候选数应在 3 到 10 之间。")
            put(WUBI, "PageSize", count_wb, "Table")
        if changes.get("offline"):
            put(PINYIN, "CloudPinyinEnabled", False)
            put(PINYIN, "FirstRun", False)
            put(PINYIN, "Prediction", False)
            if values(read(self.path(TABLE))).get(("", "Prediction")) == "True":
                put(TABLE, "Prediction", False)
            disabled = {key: value for (section, key), value in values(read(self.path("config"))).items()
                        if section == "Behavior/DisabledAddons"}
            for addon in ("cloudpinyin", "clipboard"):
                if addon not in disabled.values():
                    index = next(str(i) for i in range(len(disabled)+1) if str(i) not in disabled)
                    put("config", index, addon, "Behavior/DisabledAddons")
                    disabled[index] = addon
            for key in ("AllowInputMethodForPassword", "ShowPreeditForPassword"):
                put("config", key, False, "Behavior")
        for key, (file, section, field) in {
            "hint": ("config", "Behavior", "ShowInputMethodInformation"),
            "vertical": (UI, "", "Vertical Candidate List"),
            "prediction": (PINYIN, "", "Prediction"),
            "typo": (PINYIN, "Fuzzy", "NG_GN"),
            "wubi_learning": (WUBI, "Table", "Learning"),
            "symbols": (PINYIN, "", "SymbolsEnabled"),
            "chinese": (PUNCT, "", "Enabled"),
            "paired": (PUNCT, "", "TypePairedPunctuationsTogether"),
            **{name: (PINYIN, "Fuzzy", name) for name in FUZZY},
        }.items():
            if key in changes:
                put(file, field, bool(changes[key]), section)

        pending, before = {}, {}
        for name, edits in updates.items():
            path = self.path(name)
            if path.is_symlink() or path.parent.is_symlink() or self.config.is_symlink():
                raise ValueError("配置使用了符号链接，已保留原文件。请使用高级设置修改。")
            before[name] = path.read_bytes() if path.exists() else None
            old = (before[name] or b"").decode()
            new = patch(old, edits)
            if old != new:
                pending[name] = new
        if "count" in changes:
            before[RIME] = self.managed_patch()
            if before[RIME] and before[RIME] != rime_patch(count).encode():
                pending[RIME] = rime_patch(count)
        if any(self.path(name).is_symlink() for name in pending):
            raise ValueError("配置使用了符号链接，已保留原文件。请使用高级设置修改。")
        completed = {}
        try:
            for name, content in pending.items():
                path = self.path(name)
                if before[name] is not None and path.read_bytes() != before[name]:
                    raise ValueError("配置已在其他地方修改，请重新打开铭言。")
                atomic(path, content, new=before[name] is None)
                completed[name] = (before[name], content.encode())
        except (OSError, ValueError):
            self.undo(completed)
            raise
        if journal is not None:
            journal.update(completed)
        return list(pending)

    def undo(self, journal):
        """One in-memory undo step. Never roll back external edits or personal data."""
        for name, (_, applied) in journal.items():
            path = self.path(name)
            if (name not in (UI, PINYIN, PUNCT, WUBI, TABLE, "config", RIME) or path.is_symlink()
                    or path.parent.is_symlink() or (self.data if name == RIME else self.config).is_symlink()
                    or not path.is_file() or path.read_bytes() != applied):
                raise ValueError("配置已在其他地方修改，已保留当前设置。")
        for name, (previous, _) in journal.items():
            if previous is None:
                self.path(name).unlink()
            else:
                atomic(self.path(name), previous)
        return list(journal)

    def managed_patch(self):
        path = self.path(RIME)
        if path.is_symlink() or not path.is_file() or path.stat().st_size > 256:
            return None
        data = path.read_bytes()
        return data if data in (rime_patch(i).encode() for i in range(3, 11)) else None

    def managed_rime(self):
        return self.managed_patch() is not None

    def private(self):
        global_config = values(read(self.path("config")))
        py = values(read(self.path(PINYIN)))
        disabled = {v for (s, _), v in global_config.items() if s == "Behavior/DisabledAddons"}
        return ({"cloudpinyin", "clipboard"} <= disabled
                and values(read(self.path(TABLE))).get(("", "Prediction"), "False") == "False"
                and py.get(("", "Prediction"), "False") == "False"
                and py.get(("", "CloudPinyinEnabled"), "False") == "False" and
                all(global_config.get(("Behavior", key), "False") == "False"
                    for key in ("AllowInputMethodForPassword", "ShowPreeditForPassword")))

    def status(self):
        try:
            engine, = controller("CurrentInputMethod")
        except (ImportError, OSError):
            engine = None
        try:
            available = active_engines()
        except (ImportError, OSError):
            available = None
        return {"engine": engine, "preferences": self.options(), "offline_defaults": self.private(),
                "active_group_engines": available, "managed_rime": self.managed_rime()}

    def import_dict(self, source):
        # libime accepts malformed rows silently. Validate, then round-trip before publishing.
        source = Path(source)
        if not source.is_file() or source.stat().st_size > 8 * 1024 * 1024:
            raise ValueError("请选择不超过 8 MB 的本地文本词库。")
        rows = []
        for line in source.read_text(encoding="utf-8-sig").splitlines():
            cols = line.split()
            if not cols or line.lstrip().startswith("#"):
                continue
            if (len(cols) not in (2, 3) or len(cols[0]) > 128 or
                    not re.fullmatch(r"[a-z]+(?:'[a-z]+)*", cols[1]) or len(cols[1]) > 256 or
                    (len(cols) == 3 and not math.isfinite(float(cols[2])))):
                raise ValueError("词库格式不正确，请使用“词语 拼音 权重”。")
            rows.append(" ".join(cols))
        if not rows:
            raise ValueError("没有可导入的词条。")
        folder = self.data / "pinyin/dictionaries"
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=folder) as work:
            txt, binary = Path(work) / "words.txt", Path(work) / "words.bin"
            txt.write_text("\n".join(rows) + "\n", encoding="utf-8")
            convert(txt, binary)
            convert("-d", binary, txt)
            if len(txt.read_bytes().splitlines()) != len(rows):
                raise ValueError("词条重复或拼音无效，未导入。")
            os.chmod(binary, 0o600)
            os.link(binary, folder / (source.stem + ".dict"))
        return len(rows)

    def export_dict(self, destination):
        # Export the engine's native user dictionary only, never history, Rime or system data.
        source = self.data / "pinyin/user.dict"
        if not source.is_file():
            raise ValueError("暂无已保存的拼音学习词条。")
        with tempfile.TemporaryDirectory() as work:
            txt = Path(work) / "words.txt"
            convert("-d", source, txt)
            if not txt.stat().st_size:
                raise ValueError("拼音学习词库为空。")
            atomic(destination, txt.read_bytes(), new=True)


def convert(*argv):
    subprocess.run(["libime_pinyindict", *argv], check=True, timeout=30,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
