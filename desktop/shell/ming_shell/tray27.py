"""Bounded StatusNotifierItem requests. This module has no GUI or I/O.

A peer is only a source of untrusted display text and actions on *itself*.
A service name identifies an owner to check, never a destination to invoke.
"""

from dataclasses import dataclass
import re

BUS = "org.freedesktop.DBus"
BUS_PATH = "/org/freedesktop/DBus"
WATCHER = "org.kde.StatusNotifierWatcher"
WATCH_PATH = "/StatusNotifierWatcher"
ITEM = "org.kde.StatusNotifierItem"
MENU = "com.canonical.dbusmenu"
FIELDS = ("label", "enabled", "visible", "type", "children-display", "toggle-type")
MAX_ITEMS = 24
MAX_PER_CONNECTION = 4
MAX_NODES = 48


@dataclass(frozen=True)
class Peer:
    owner: str
    service: str
    path: str


@dataclass(frozen=True)
class Item:
    identity: str
    name: str
    activate: bool
    menu: str


@dataclass(frozen=True)
class Action:
    revision: int
    node: int
    kind: str
    label: str


def object_path(value):
    return (isinstance(value, str) and 1 < len(value) <= 192
            and re.fullmatch(r"(?:/[A-Za-z0-9_]+)+", value) is not None)


def peer(sender, value):
    if not (isinstance(sender, str) and len(sender) <= 255
            and re.fullmatch(r":[\w-]+(?:\.[\w-]+)+", sender, re.ASCII)
            and isinstance(value, str) and 0 < len(value) <= 255):
        return None
    if object_path(value):
        return Peer(sender, sender, value)
    if value == sender or re.fullmatch(r"[A-Za-z_-][\w-]*(?:\.[A-Za-z_-][\w-]*)+", value, re.ASCII):
        return Peer(sender, value, "/StatusNotifierItem")
    return None


def plain(value):
    # No markup, directional controls, URLs, paths or command syntax.
    if (isinstance(value, str) and 0 < len(value) <= 64
            and all(c.isalnum() or c in " _-.+·（）()" for c in value)
            and any(c.isalnum() for c in value)):
        return value.strip()
    return ""


def _kind(label):
    if not isinstance(label, str) or len(label) > 96 or not label.isprintable():
        return None
    # DBusMenu uses '_' as a mnemonic. Never match "log out", "sign out",
    # "close", "quit meeting", a destructive label, or arbitrary submenus.
    clean = re.sub(r"^_(?=[a-zA-Z])| *\([&_]?[qQxXoO]\)$", "", label).strip().lower()
    if clean in ("quit", "exit", "退出", "退出应用", "退出程序"):
        return "quit"
    if clean in ("open", "show", "打开", "显示", "显示主窗口", "打开主窗口"):
        return "open"
    return None


def _branded_quit(label, item):
    # The application can only request an action on its own connection.
    # A generic item or an arbitrary "quit <something>" is never sufficient.
    if (not isinstance(item, Item) or not isinstance(label, str)
            or len(label) > 64 or not label.isprintable()):
        return False
    brand = plain(item.name).lower()
    # NoteGen's SNI title may use its package spelling, while both official
    # menus say NoteGen. Do not strip punctuation from any other title.
    if brand == "note-gen":
        brand = "notegen"
    if brand not in ("workbuddy", "飞书", "feishu", "钉钉", "dingtalk", "notegen"):
        return False
    return label.strip().lower() in ("退出"+brand, "退出 "+brand, "quit "+brand, "exit "+brand)


def actions(revision, nodes, item=None):
    """Only unambiguous, enabled, visible, first-level leaf actions."""
    if not nodes or len(nodes) > MAX_NODES:
        return ()
    seen, found = set(), {}
    for node, props, children in nodes:
        if type(node) is not int or node <= 0 or node in seen:
            return ()
        seen.add(node)
        if (children or not isinstance(props, dict) or not props.keys() <= set(FIELDS)
                or props.get("visible", True) is not True or props.get("enabled", True) is not True
                or props.get("type", "standard") != "standard"
                or props.get("children-display", "") != "" or props.get("toggle-type", "") != ""):
            continue
        label = props.get("label")
        kind = _kind(label)
        if not kind and _branded_quit(label, item):
            kind = "quit"
        if kind:
            found[kind] = None if kind in found else Action(revision, node, kind, props["label"])
    return tuple(found[k] for k in ("open", "quit") if found.get(k))


def verify(source, uid):
    actual = yield BUS, BUS_PATH, BUS, "GetConnectionUnixUser", "(s)", (source.owner,), "(u)"
    if actual != uid:
        return False
    if source.service != source.owner:
        owner = yield BUS, BUS_PATH, BUS, "GetNameOwner", "(s)", (source.service,), "(s)"
        if owner != source.owner:
            return False
    return True


def inspect(source):
    def read(field):
        return source.owner, source.path, BUS + ".Properties", "Get", "(ss)", (ITEM, field), "(v)"

    identity = yield read("Id")
    if not plain(identity):
        return None
    title = plain((yield read("Title")))
    if not title:
        # Chromium can export a generic chrome_status_icon_N and no Title.
        # Only the title field is decoded, never pixmaps or tooltip body.
        title = plain((yield read("ToolTip")))
    activate = (yield read("ItemIsMenu")) is False
    menu = yield read("Menu")
    if not object_path(menu) or menu == "/NO_DBUSMENU":
        menu = ""
    return Item(identity, title or plain(identity), activate, menu)


def menu_actions(source, item):
    if not item.menu:
        return ()
    result = yield (source.owner, item.menu, MENU, "GetLayout", "(iias)",
                    (0, 1, list(FIELDS)), "(u(ia{sv}av))")
    return actions(*result, item=item) if result else ()


def dispatch(source, uid, item, choice, allowed):
    """A stale widget may never target a new item, even at the same path."""
    if not allowed() or not (yield from verify(source, uid)):
        return False
    if (yield from inspect(source)) != item:
        return False
    if choice is None:
        if not item.activate:
            return False
        request = source.owner, source.path, ITEM, "Activate", "(ii)", (0, 0), "()"
    else:
        if choice not in (yield from menu_actions(source, item)):
            return False
        request = source.owner, item.menu, MENU, "Event", "(isvu)", (choice.node, "clicked", 0, 0), "()"
    if not (yield from verify(source, uid)) or not allowed():
        return False
    return (yield request) is True
