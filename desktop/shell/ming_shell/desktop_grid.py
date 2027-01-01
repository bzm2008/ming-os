"""Ming 27 desktop layout. Only opaque launcher IDs enter this file, never commands.

A slot is a zero-based reading-order position. Changing monitors changes the
number of slots per page, without losing icons or rewriting the user's file.
"""
from dataclasses import asdict, dataclass
import json
import os
import stat
from pathlib import Path
from tempfile import NamedTemporaryFile


HOVER_MS = 440
FOLDER_SIZE = 9
MAX_ITEMS = 4096
TILE_WIDTH, TILE_HEIGHT = 100, 86


def positions(width, height, reserve=87):
    """Keep the clock, taskbar and page controls clear at every resolution."""
    rows = range(32, height - reserve - 69 - TILE_HEIGHT + 1, 110 if height >= 620 else 94)
    return [(x, y) for x in range(24, width - TILE_WIDTH + 1, 112) for y in rows
            if width < 580 or x + TILE_WIDTH < width - 295 or y >= 218] or [(0, 0)]


def neighbor(cells, visible, current, direction):
    """Find an icon in the requested direction, favoring its own row or column."""
    x, y = cells[current]
    dx, dy = direction
    candidates = []
    for index in visible:
        a, b = cells[index]
        distance = (a - x) * dx + (b - y) * dy
        offset = abs((a - x) * dy - (b - y) * dx)
        if distance > 0:
            candidates.append((offset, distance, index))
    return min(candidates)[2] if candidates else current


def intersects(start, end, point):
    x, y = point
    left, right = sorted((start[0], end[0]))
    top, bottom = sorted((start[1], end[1]))
    return x < right and x + TILE_WIDTH > left and y < bottom and y + TILE_HEIGHT > top


@dataclass(frozen=True)
class Tile:
    slot: int
    apps: tuple
    name: str = ""

    @property
    def folder(self):
        return len(self.apps) > 1


def _valid_text(text, length):
    return (isinstance(text, str) and bool(text.strip()) and len(text) <= length
            and all(char.isprintable() or char == "　" for char in text))


def _checked(tiles):
    seen, slots = set(), set()
    for tile in tiles:
        if (type(tile.slot) is not int or not 0 <= tile.slot < MAX_ITEMS
                or tile.slot in slots or not tile.apps
                or (tile.folder and not _valid_text(tile.name, 24))
                or (not tile.folder and tile.name != "")):
            raise ValueError("invalid tile")
        slots.add(tile.slot)
        for app in tile.apps:
            if (not _valid_text(app, 255) or "/" in app or app in seen or len(seen) >= MAX_ITEMS):
                raise ValueError("invalid application ID")
            seen.add(app)
    return tuple(sorted(tiles, key=lambda tile: tile.slot))


def _load(path):
    if not stat.S_ISREG(path.lstat().st_mode):
        raise ValueError("expected regular layout file")
    with path.open("rb") as stream:
        raw = stream.read(4 * 1024 * 1024 + 1)
    if len(raw) > 4 * 1024 * 1024:
        raise ValueError("layout too large")
    data = json.loads(raw)
    if type(data["version"]) is not int or data["version"] != 1 or not isinstance(data["tiles"], list):
        raise ValueError("unsupported layout")
    items = []
    for item in data["tiles"]:
        if not isinstance(item["apps"], list):
            raise ValueError("invalid folder")
        items.append(Tile(item["slot"], tuple(item["apps"]), item["name"]))
    return _checked(items)


def _write(path, tiles):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    payload = {"version": 1, "tiles": [asdict(tile) for tile in tiles]}
    with NamedTemporaryFile("w", encoding="utf-8", dir=path.parent, delete=False) as tmp:
        try:
            json.dump(payload, tmp, ensure_ascii=False)
            tmp.flush()
            os.fsync(tmp.fileno())
            tmp.close()
            os.replace(tmp.name, path)
        finally:
            Path(tmp.name).unlink(missing_ok=True)


class Layout:
    """Atomic edits and in-session undo. Never drop entries when an app goes offline."""

    def __init__(self, defaults=(), path=None):
        self.path = path
        self.history = []
        self.before_manual = None
        self.read_only = False
        self._has_disk = False
        self.tiles = _checked([Tile(i, (app,)) for i, app in enumerate(defaults)])
        if path:
            try:
                self.tiles = _load(path)
                self._has_disk = True
            except FileNotFoundError:
                pass
            except (OSError, ValueError, TypeError, KeyError, RecursionError):
                # Keep newer or damaged files intact. Never overwrite on fallback.
                self.read_only = True

    def containing(self, app):
        return next((item for item in self.tiles if app in item.apps), None)

    def at(self, slot):
        return next((item for item in self.tiles if item.slot == slot), None)

    def _commit(self, tiles, undo=False, automatic=False):
        updated = _checked(tiles)
        if updated == self.tiles:
            return False
        if self.read_only:
            raise OSError("layout unavailable")
        if automatic and self.path:
            try:
                if _load(self.path) != self.tiles:
                    raise OSError("layout changed outside current desktop")
            except FileNotFoundError:
                if self._has_disk:
                    raise OSError("layout removed outside current desktop")
        if not automatic and self.before_manual:
            self.before_manual(self.tiles, updated)
        if self.path:
            _write(self.path, updated)
            self._has_disk = True
        if automatic:
            self.history.clear()  # cannot undo a completed install/uninstall transaction
        elif undo:
            self.history.pop()
        else:
            self.history = self.history[-19:] + [self.tiles]
        self.tiles = updated
        return True

    def undo(self):
        return bool(self.history) and self._commit(self.history[-1], undo=True)

    @staticmethod
    def _without(tiles, apps):
        result = []
        for tile in tiles:
            remaining = tuple(key for key in tile.apps if key not in apps)
            if remaining:
                result.append(Tile(tile.slot, remaining, tile.name if len(remaining) > 1 else ""))
        return result

    @staticmethod
    def _free(tiles):
        taken = {item.slot for item in tiles}
        return next(i for i in range(len(tiles) + 1) if i not in taken)

    def auto_place(self, app):
        if self.containing(app):
            return False
        return self._commit(self.tiles + (Tile(self._free(self.tiles), (app,)),), automatic=True)

    def auto_remove(self, app):
        tile = self.containing(app)
        if not tile or tile.folder:
            return False
        return self._commit(self._without(self.tiles, {app}), automatic=True)

    def auto_replace(self, old, new):
        origin = self.containing(old)
        if not origin or origin.folder or self.containing(new):
            return False
        return self._commit([Tile(t.slot, (new,)) if t == origin else t
                             for t in self.tiles], automatic=True)

    def unpin(self, apps):
        return self._commit(self._without(self.tiles, set(apps)))

    def place(self, app, slot=None, whole=False):
        """Pin, move, or drag one member out. Swap on occupied cells."""
        origin = self.containing(app)
        if slot is None and origin and (whole or not origin.folder):
            return False
        moving = origin if origin and whole else Tile(0, (app,))
        rest = self._without(self.tiles, moving.apps)
        if slot is None:
            slot = self._free(rest)
        target = next((item for item in rest if item.slot == slot), None)
        if target:
            rest.remove(target)
            free = origin.slot if origin and moving.apps == origin.apps else self._free(rest + [target])
            rest.append(Tile(free, target.apps, target.name))
        return self._commit(rest + [Tile(slot, moving.apps, moving.name)])

    def group(self, apps, target=None):
        """Group a selection, or append to a named target. Never nest folders."""
        apps = tuple(dict.fromkeys(apps))
        if not apps:
            return False
        if target is None:
            target = self.containing(apps[0])
        if not target or target not in self.tiles:
            return False
        merged = tuple(dict.fromkeys(target.apps + apps))
        if merged == target.apps:
            return False
        rest = self._without(self.tiles, set(merged))
        return self._commit(rest + [Tile(target.slot, merged, target.name or "新建文件夹")])

    def rename(self, folder, title):
        if not folder.folder or not _valid_text(title.strip(), 24):
            return False
        return self._commit([Tile(item.slot, item.apps, title.strip()) if item == folder else item
                             for item in self.tiles])

    def reorder(self, folder, app, index):
        if not folder.folder or app not in folder.apps or not 0 <= index < len(folder.apps):
            return False
        order = list(folder.apps)
        order.remove(app)
        order.insert(index, app)
        return self._commit([Tile(item.slot, tuple(order), item.name) if item == folder else item
                             for item in self.tiles])

    def dissolve(self, folder):
        if not folder.folder or folder not in self.tiles:
            return False
        rest = [tile for tile in self.tiles if tile != folder]
        for i, app in enumerate(folder.apps):
            rest.append(Tile(self._free(rest) if i else folder.slot, (app,)))
        return self._commit(rest)

    def sort(self, title):
        order = sorted(self.tiles, key=lambda item: (item.name or title(item.apps[0])).casefold())
        return self._commit([Tile(i, tile.apps, tile.name) for i, tile in enumerate(order)])
