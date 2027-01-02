"""Coordinate automatic shortcuts without changing the shared layout writer."""
from .desktop_grid import Layout as SharedLayout, Tile, _checked, _load


class Layout(SharedLayout):
    def __init__(self, defaults=(), path=None):
        # The A/B migration contract pins the shared v1 writer byte-for-byte.
        # Only the unsaved initial view can use grouped tiles.
        defaults = tuple(defaults)
        grouped = bool(defaults and isinstance(defaults[0], Tile))
        super().__init__(() if grouped else defaults, path)
        self.before_manual = None
        self._has_disk = not self.read_only and bool(path and path.exists())
        if grouped and not self._has_disk:
            self.tiles = _checked(defaults)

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
        changed = super()._commit(updated, undo)
        if changed and self.path:
            self._has_disk = True
        if changed and automatic:
            self.history.clear()
        return changed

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
