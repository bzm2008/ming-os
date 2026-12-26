"""Desktop grouping, layout recovery and geometry. No GTK or installed apps."""
import json
import os
from pathlib import Path
import random
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from ming_shell.desktop_grid import FOLDER_SIZE, Layout, TILE_HEIGHT, TILE_WIDTH, Tile, intersects, neighbor, positions


class Geometry(unittest.TestCase):
    def test_default_targets_clock_and_taskbar(self):
        for width, height in ((1024, 768), (1280, 800), (1366, 768), (1440, 900), (1920, 1080)):
            cells = positions(width, height)
            for y, pos in zip((65, 165, 262, 390), cells):
                self.assertTrue(intersects((73, y - 1), (75, y + 1), pos))
            for i, (x, y) in enumerate(cells):
                self.assertLessEqual(x + TILE_WIDTH, width)
                self.assertLessEqual(y + TILE_HEIGHT, height - 156)
                self.assertFalse(intersects((width - 295, 0), (width, 218), (x, y)))
                for other in cells[i + 1:]:
                    self.assertFalse(intersects((x, y), (x + TILE_WIDTH, y + TILE_HEIGHT), other))

    def test_keyboard_movement_skips_holes(self):
        cells = positions(1024, 768)
        visible = [0, 2, 6, 7]
        self.assertEqual(neighbor(cells, visible, 0, (0, 1)), 2)
        self.assertEqual(neighbor(cells, visible, 2, (1, 0)), 7)
        self.assertEqual(neighbor(cells, visible, 7, (1, 0)), 7)

    def test_custom_dock_leaves_a_clear_row_for_page_controls(self):
        for reserve in (56, 64, 76, 84, 136):
            for x, y in positions(1024, 768, reserve=reserve):
                self.assertLessEqual(y + TILE_HEIGHT, 768 - reserve - 69)

    def test_selection_in_both_directions(self):
        cells = positions(1024, 768)
        for first, last in (((148, 465), (8, 132)), ((8, 132), (148, 465))):
            self.assertEqual([i for i, p in enumerate(cells) if intersects(first, last, p)],
                             [1, 2, 3, 6, 7, 8])

    def test_same_slots_remain_accessible_when_monitor_changes(self):
        for dims in ((640, 480), (1024, 768), (1920, 1080)):
            cells = positions(*dims)
            seen = {(slot // len(cells), cells[slot % len(cells)]) for slot in range(400)}
            self.assertEqual(len(seen), 400)


class DesktopLayout(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.base = Path(directory.name)
        self.path = self.base / "ming" / "desktop-grid.json"
        self.defaults = ("files", "world", "store", "tea")
        self.grid = Layout(self.defaults, self.path)

    def test_shortcuts_no_commands_no_source_file_edits(self):
        source = self.base / "file.desktop"
        source.write_text("[Desktop Entry]\nExec=/bin/true\n")
        before = source.stat()
        self.assertFalse(self.path.exists())
        self.assertTrue(self.grid.place("file"))
        self.assertFalse(self.grid.place("file"))
        self.assertTrue(self.grid.group(["file"], self.grid.at(0)))
        self.assertTrue(self.grid.dissolve(self.grid.at(0)))
        self.assertTrue(self.grid.unpin(["file"]))
        self.assertEqual(source.stat().st_mtime_ns, before.st_mtime_ns)
        self.assertNotIn("Exec", self.path.read_text())
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)

    def test_swap_and_drag_folder_preserve_identity(self):
        grid = self.grid
        grid.place("files", 3)
        self.assertEqual(grid.at(0).apps, ("tea",))
        grid.group(["world"], grid.at(3))
        grid.rename(grid.at(3), " 文档与办公 ")
        grid.place("files", 0, whole=True)
        self.assertEqual(grid.at(0), Tile(0, ("files", "world"), "文档与办公"))
        self.assertEqual(grid.at(3), Tile(3, ("tea",)))
        self.assertEqual(Layout(path=self.path).tiles, grid.tiles)
        self.assertTrue(grid.undo())
        self.assertEqual(Layout(path=self.path).at(3).name, "文档与办公")

    def test_four_icon_cover_pages_reorder_extract_and_dissolve(self):
        grid = self.grid
        grid.group(self.defaults)
        grid.group(["app%d" % i for i in range(12)], grid.at(0))
        self.assertEqual(grid.at(0).apps[:4], self.defaults)
        self.assertEqual(len(grid.at(0).apps[FOLDER_SIZE:]), 7)
        grid.reorder(grid.at(0), "app0", FOLDER_SIZE)
        self.assertEqual(grid.at(0).apps[FOLDER_SIZE], "app0")
        self.assertTrue(grid.place("app0", 16))
        self.assertNotIn("app0", grid.at(0).apps)
        self.assertEqual(grid.at(16), Tile(16, ("app0",)))
        old = grid.tiles
        grid.dissolve(grid.at(0))
        self.assertEqual(len(grid.tiles), 16)
        self.assertTrue(grid.undo())
        self.assertEqual(grid.tiles, old)

    def test_empty_desktop_stays_empty_on_restart(self):
        self.grid.unpin(self.defaults)
        self.assertEqual(Layout(self.defaults, self.path).tiles, ())

    def test_automatic_collapse_and_duplicate_drop(self):
        grid = self.grid
        grid.group(["files", "world"])
        self.assertFalse(grid.group(["files"], grid.at(0)))
        self.assertFalse(grid.rename(grid.at(0), "   "))
        self.assertFalse(grid.rename(grid.at(0), "x" * 25))
        grid.unpin(["files"])
        self.assertEqual(grid.at(0), Tile(0, ("world",)))

    def test_bad_or_future_data_is_retained(self):
        self.path.parent.mkdir()
        item = {"slot": 0, "apps": ["safe"], "name": ""}
        for raw in ("{", '{"version":2,"tiles":[]}', "[]",
                    json.dumps({"version": 1, "tiles": [item, item]}),
                    json.dumps({"version": 1, "tiles": [dict(item, apps=["/bin/true"])]}),
                    json.dumps({"version": 1, "tiles": [dict(item, slot=True)]}),
                    json.dumps({"version": 1, "tiles": [dict(item, apps=[])]})):
            self.path.write_text(raw)
            grid = Layout(self.defaults, self.path)
            self.assertTrue(grid.read_only)
            with self.assertRaises(OSError):
                grid.place("another")
            self.assertEqual(self.path.read_text(), raw)

    def test_undo_and_changes_rollback_if_replace_fails(self):
        grid = self.grid
        grid.place("calc")
        before = grid.tiles, list(grid.history), self.path.read_bytes()
        with patch.object(os, "replace", side_effect=OSError("disk full")):
            for operation in (grid.undo, lambda: grid.unpin(["tea"])):
                with self.assertRaises(OSError):
                    operation()
                self.assertEqual((grid.tiles, grid.history, self.path.read_bytes()), before)
                self.assertEqual(list(self.path.parent.iterdir()), [self.path])

    def test_sort_is_stable_and_undo_is_bounded(self):
        grid = Layout(["b", "A", "c"])
        grid.sort(str)
        self.assertEqual([t.apps[0] for t in grid.tiles], ["A", "b", "c"])
        for slot in range(40):
            grid.place("A", slot)
        self.assertEqual(len(grid.history), 20)
        for _ in range(20):
            self.assertTrue(grid.undo())
        self.assertFalse(grid.undo())

    def test_randomized_non_destructive_rearrangement(self):
        rng = random.Random(27)
        ids = ["id%d" % i for i in range(45)]
        grid = Layout(ids)
        for _ in range(700):
            key = rng.choice(ids)
            target = rng.choice(grid.tiles)
            rng.choice((lambda: grid.place(key, rng.randrange(60), whole=rng.choice([True, False])),
                        lambda: grid.group([key], target), lambda: grid.dissolve(target),
                        lambda: grid.sort(str), grid.undo))()
            self.assertCountEqual([app for tile in grid.tiles for app in tile.apps], ids)


if __name__ == "__main__":
    unittest.main()
