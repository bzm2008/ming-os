"""Glance render placement cannot mutate existing layout or hide tiles."""
import ast
from pathlib import Path
import unittest

PATH = Path(__file__).resolve().parents[1] / "assets/ming-phone-desktop.py"
SYMBOLS = {"PAD_X", "PAD_Y", "GRID_W", "GRID_H", "TILE_W", "TILE_H",
           "clamp_grid_position", "glance_geometry", "glance_covers_tile", "glance_safe_positions",
           "displayed_glance_layout", "glance_drop_position"}
logic = {}
selected = []
for node in ast.parse(PATH.read_text()).body:
    if isinstance(node, ast.FunctionDef) and node.name in SYMBOLS:
        selected.append(node)
    if isinstance(node, ast.Assign) and any(getattr(x, "id", None) in SYMBOLS for x in node.targets):
        selected.append(node)
exec(compile(ast.Module(body=selected, type_ignores=[]), str(PATH), "exec"), logic)


def tile(name, x, y):
    return {"id": name, "x": x, "y": y, "type": "app"}


class GlanceOverlap(unittest.TestCase):
    def test_existing_narrow_tiles_with_scaled_card_relocate_visually_only(self):
        geometry = *logic["glance_geometry"](320), 110
        old_tiles = [tile("pin-a", 34, 92), tile("pin-b", 126, 200), tile("pin-c", 218, 92)]
        visible, overrides = logic["displayed_glance_layout"](old_tiles, 320, 480, geometry)
        self.assertTrue(visible)
        self.assertEqual(set(overrides), {"pin-a", "pin-c"})
        self.assertEqual((old_tiles[0]["x"], old_tiles[0]["y"]), (34, 92))
        self.assertEqual((old_tiles[2]["x"], old_tiles[2]["y"]), (218, 92))
        self.assertEqual(len(set(overrides.values()) | {(126, 200)}), 3)
        for x, y in overrides.values():
            self.assertFalse(logic["glance_covers_tile"](geometry, x, y))

    def test_wide_tiles_outside_card_keep_saved_positions(self):
        geometry = *logic["glance_geometry"](1366), 110
        items = [tile("left", 34, 92), tile("other-row", 1040, 416)]
        self.assertEqual(logic["displayed_glance_layout"](items, 1366, 800, geometry),
                         (True, {}))
        item = tile("right", 1138, 92)
        shown, overrides = logic["displayed_glance_layout"]([*items, item], 1366, 800, geometry)
        self.assertTrue(shown)
        self.assertEqual(set(overrides), {"right"})
        self.assertFalse(logic["glance_covers_tile"](geometry, *overrides["right"]))

    def test_narrow_drag_and_extreme_overflow(self):
        geometry = *logic["glance_geometry"](320), 105
        drop = logic["glance_drop_position"](35, 12, 320, 480, geometry, (34, 200))
        self.assertEqual(drop, (34, 200))
        self.assertEqual(logic["glance_drop_position"](200, 250, 320, 480, geometry, (34, 200)),
                         (204, 200))
        self.assertEqual(logic["displayed_glance_layout"]([tile("pin", 34, 92)], 320, 240, geometry),
                         (False, {}))
        self.assertEqual(logic["glance_drop_position"](35, 12, 320, 240, geometry, (34, 200)), (34, 200))
        source = PATH.read_text()
        self.assertEqual(source.count("x, y = self.safe_drag_position(item, x, y)"), 2)
        self.assertIn("self.day.set_ellipsize(Pango.EllipsizeMode.END)", source)


if __name__ == "__main__":
    unittest.main()
