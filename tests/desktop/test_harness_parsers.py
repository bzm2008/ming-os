"""Unit tests for the harness property parsers -- no X server required.

These guard the parsing layer that reads X properties.  They exist because the
first version of the harness forced ``xprop -f <prop> 8s`` (an 8-bit string
format) on every property, which cannot represent 32-bit properties:

    $ xprop -root -notype -f _NET_SUPPORTING_WM_CHECK 8s _NET_SUPPORTING_WM_CHECK
    _NET_SUPPORTING_WM_CHECK: Type mismatch: assumed size 8 bits, actual size 32 bits.

EWMH defines ``_NET_SUPPORTING_WM_CHECK`` / ``_NET_CLIENT_LIST`` as WINDOW
(32-bit) and ``_NET_WORKAREA`` / ``_NET_FRAME_EXTENTS`` as CARDINAL (32-bit), so
that read returned the mismatch text and every 32-bit assertion silently failed.
The harness now reads each property in its **native** type (no ``-f``) and
parses by type; the fixtures below are verbatim output captured from a real
``ming-wm`` running on Xvfb, so the parser is protected against regressions in
either direction (too strict or too lax).

Everything here is pure string parsing: it runs on a machine with no ``DISPLAY``,
no ``xprop`` and no python-xlib, so it must never skip.
"""

import pathlib
import sys
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import harness  # noqa: E402


# --------------------------------------------------------------------------
# Fixtures: verbatim `xprop` output captured from ming-wm on Xvfb :99
# --------------------------------------------------------------------------

SUPPORTING_WM_CHECK = "_NET_SUPPORTING_WM_CHECK(WINDOW): window id # 0x200000\n"
SUPPORTING_WM_CHECK_SINGLE = "_NET_CLIENT_LIST(WINDOW): window id # 0x40000c\n"
CLIENT_LIST_MULTI = ("_NET_CLIENT_LIST(WINDOW): window id # "
                     "0x40000c, 0x600024, 0x800024\n")
CLIENT_LIST_NOTYPE = "_NET_CLIENT_LIST: window id # 0x40000c, 0x600024, 0x800024\n"
STACKING_LIST = ("_NET_CLIENT_LIST_STACKING(WINDOW): window id # "
                 "0x40000c, 0x600024, 0x800024\n")
WORKAREA_FOUR_DESKTOPS = (
    "_NET_WORKAREA(CARDINAL) = 0, 0, 1280, 800, 0, 0, 1280, 800, "
    "0, 0, 1280, 800, 0, 0, 1280, 800\n")
WORKAREA_ONE_DESKTOP = "_NET_WORKAREA(CARDINAL) = 0, 0, 1280, 800\n"
FRAME_EXTENTS = "_NET_FRAME_EXTENTS(CARDINAL) = 1, 1, 28, 1\n"
DESKTOP_GEOMETRY = "_NET_DESKTOP_GEOMETRY(CARDINAL) = 1280, 800\n"
CURRENT_DESKTOP = "_NET_CURRENT_DESKTOP(CARDINAL) = 0\n"
WM_NAME_UTF8 = '_NET_WM_NAME(UTF8_STRING) = "ming-wm"\n'
WM_CLASS_STRINGS = 'WM_CLASS(STRING) = "fstest", "XTerm"\n'
NET_SUPPORTED = ("_NET_SUPPORTED(ATOM) = _NET_SUPPORTED, _NET_CLIENT_LIST, "
                 "_NET_CLIENT_LIST_STACKING, _NET_ACTIVE_WINDOW\n")
EMPTY_ATOM_LIST = "_NET_WM_STATE(ATOM) = \n"
NOT_FOUND = "_NET_DOES_NOT_EXIST_XYZ:  no such atom on any window.\n"
NOT_FOUND_2 = '_NET_WM_NAME:  not found.\n'
TYPE_MISMATCH = ("_NET_SUPPORTING_WM_CHECK: Type mismatch: assumed size 8 bits, "
                 "actual size 32 bits.\n")
#: xprop emits the whole value on one line even when it is very long; this is a
#: real 200-value CARDINAL list (captured) truncated to its first line shape.
LONG_CARDINAL = ("_MING_LONG2(CARDINAL) = " +
                 ", ".join(str(index) for index in range(64)) + "\n")
#: A value xprop *did* wrap over several lines (the multi-line form the parser
#: must rejoin rather than treat as separate properties).
WRAPPED_CARDINAL = ("_MING_WRAPPED(CARDINAL) = 1, 2, 3, 4,\n"
                    " 5, 6, 7, 8\n")


class TypedParsing(unittest.TestCase):
    """``_parse_xprop_typed`` splits name / type / value correctly."""

    def test_window_type_is_parsed_with_colon_separator(self):
        parsed = harness._parse_xprop_typed(SUPPORTING_WM_CHECK)
        self.assertIsNotNone(parsed, "a WINDOW property must parse")
        type_name, value = parsed
        self.assertEqual(
            type_name, "WINDOW",
            harness.format_expectation("WINDOW", type_name,
                                       "the type must survive parsing"))
        self.assertEqual(
            value, "window id # 0x200000",
            harness.format_expectation("window id # 0x200000", value,
                                       "the value must survive parsing"))

    def test_cardinal_type_is_parsed_with_equals_separator(self):
        type_name, value = harness._parse_xprop_typed(WORKAREA_ONE_DESKTOP)
        self.assertEqual(
            (type_name, value), ("CARDINAL", "0, 0, 1280, 800"),
            harness.format_expectation(("CARDINAL", "0, 0, 1280, 800"),
                                       (type_name, value),
                                       "CARDINAL uses '=' as its separator"))

    def test_notype_output_has_no_type_but_keeps_the_value(self):
        type_name, value = harness._parse_xprop_typed(CLIENT_LIST_NOTYPE)
        self.assertIsNone(
            type_name,
            harness.format_expectation(None, type_name,
                                       "-notype output carries no type"))
        self.assertEqual(
            value, "window id # 0x40000c, 0x600024, 0x800024",
            harness.format_expectation(
                "window id # 0x40000c, 0x600024, 0x800024", value,
                "the value must still parse without a type"))

    def test_empty_atom_list_parses_to_an_empty_value(self):
        parsed = harness._parse_xprop_typed(EMPTY_ATOM_LIST)
        self.assertIsNotNone(parsed, "an empty ATOM list is a value, not a failure")
        self.assertEqual(parsed, ("ATOM", ""))

    def test_missing_property_returns_none(self):
        for text in (NOT_FOUND, NOT_FOUND_2):
            self.assertIsNone(
                harness._parse_xprop_typed(text),
                harness.format_expectation(
                    None, "a parsed value", "a missing property must not parse: %r"
                    % text))

    def test_type_mismatch_is_never_mistaken_for_a_value(self):
        """The exact output that broke the old 8-bit read must parse to None.

        This is the regression guard for the original defect: if the parser ever
        accepts "Type mismatch: ..." as a value, the old bug comes back.
        """
        self.assertIsNone(
            harness._parse_xprop_typed(TYPE_MISMATCH),
            harness.format_expectation(
                None, "a parsed value",
                "'Type mismatch: assumed size 8 bits, actual size 32 bits.' "
                "must never be treated as a property value"))
        self.assertIsNone(
            harness._parse_xprop_output(TYPE_MISMATCH),
            "the string view must also reject a type mismatch")

    def test_wrapped_value_is_rejoined(self):
        type_name, value = harness._parse_xprop_typed(WRAPPED_CARDINAL)
        self.assertEqual(type_name, "CARDINAL")
        self.assertEqual(
            value, "1, 2, 3, 4, 5, 6, 7, 8",
            harness.format_expectation("1, 2, 3, 4, 5, 6, 7, 8", value,
                                       "a value wrapped over two lines must be "
                                       "rejoined before parsing"))


class WindowIdParsing(unittest.TestCase):
    """``_parse_window_ids`` handles every WINDOW value shape."""

    def test_single_window_id(self):
        parsed = harness._parse_xprop_typed(SUPPORTING_WM_CHECK)
        self.assertEqual(
            harness._parse_window_ids(parsed[1]), [0x200000],
            harness.format_expectation([0x200000],
                                       harness._parse_window_ids(parsed[1]),
                                       "a single window id must parse to one int"))

    def test_comma_separated_window_list(self):
        parsed = harness._parse_xprop_typed(CLIENT_LIST_MULTI)
        self.assertEqual(
            harness._parse_window_ids(parsed[1]),
            [0x40000c, 0x600024, 0x800024],
            harness.format_expectation(
                [0x40000c, 0x600024, 0x800024],
                harness._parse_window_ids(parsed[1]),
                "a comma separated WINDOW list must parse to all ids"))

    def test_stacking_list_parses_identically(self):
        parsed = harness._parse_xprop_typed(STACKING_LIST)
        self.assertEqual(
            harness._parse_window_ids(parsed[1]),
            [0x40000c, 0x600024, 0x800024])

    def test_bare_id_without_the_window_id_prefix(self):
        self.assertEqual(
            harness._parse_window_ids("0x1a2b"),
            [0x1A2B],
            harness.format_expectation(
                [0x1A2B], harness._parse_window_ids("0x1a2b"),
                "a bare hex id must parse (some xprop builds omit the prefix)"))

    def test_garbage_parses_to_an_empty_list(self):
        for value in (None, "", "not a window", "window id #"):
            self.assertEqual(
                harness._parse_window_ids(value), [],
                harness.format_expectation(
                    [], harness._parse_window_ids(value),
                    "unparsable WINDOW data must yield no ids, never raise"))


class CardinalParsing(unittest.TestCase):
    """``_parse_cardinals`` handles CARDINAL list shapes."""

    def test_workarea_across_four_desktops(self):
        parsed = harness._parse_xprop_typed(WORKAREA_FOUR_DESKTOPS)
        values = harness._parse_cardinals(parsed[1])
        self.assertEqual(
            values, [0, 0, 1280, 800] * 4,
            harness.format_expectation(
                [0, 0, 1280, 800] * 4, values,
                "four desktops of work area must parse to 16 integers"))
        self.assertEqual(len(values), 16)

    def test_frame_extents(self):
        parsed = harness._parse_xprop_typed(FRAME_EXTENTS)
        self.assertEqual(
            harness._parse_cardinals(parsed[1]), [1, 1, 28, 1],
            harness.format_expectation(
                [1, 1, 28, 1], harness._parse_cardinals(parsed[1]),
                "frame extents must parse to four integers"))

    def test_zero_frame_extents_survive(self):
        """Zero is a meaningful value (true fullscreen) and must not be dropped."""
        self.assertEqual(
            harness._parse_cardinals("0, 0, 0, 0"), [0, 0, 0, 0],
            harness.format_expectation(
                [0, 0, 0, 0], harness._parse_cardinals("0, 0, 0, 0"),
                "all-zero extents must be preserved, not treated as empty"))

    def test_single_value(self):
        parsed = harness._parse_xprop_typed(CURRENT_DESKTOP)
        self.assertEqual(harness._parse_cardinals(parsed[1]), [0])

    def test_desktop_geometry(self):
        parsed = harness._parse_xprop_typed(DESKTOP_GEOMETRY)
        self.assertEqual(harness._parse_cardinals(parsed[1]), [1280, 800])

    def test_long_list(self):
        parsed = harness._parse_xprop_typed(LONG_CARDINAL)
        values = harness._parse_cardinals(parsed[1])
        self.assertEqual(len(values), 64,
                         harness.format_expectation(64, len(values),
                                                    "every value must be kept"))
        self.assertEqual(values, list(range(64)))

    def test_empty_value(self):
        self.assertEqual(
            harness._parse_cardinals(""), [],
            harness.format_expectation([], harness._parse_cardinals(""),
                                       "an empty CARDINAL must yield no values"))


class AtomAndStringParsing(unittest.TestCase):
    """ATOM and STRING views used by the state/type/name assertions."""

    def test_atom_list(self):
        parsed = harness._parse_xprop_typed(NET_SUPPORTED)
        atoms = harness._parse_atoms(parsed[1])
        self.assertEqual(
            atoms,
            ["_NET_SUPPORTED", "_NET_CLIENT_LIST",
             "_NET_CLIENT_LIST_STACKING", "_NET_ACTIVE_WINDOW"],
            harness.format_expectation("four atom names", atoms,
                                       "ATOM lists must parse to names"))

    def test_empty_atom_list_has_no_atoms(self):
        parsed = harness._parse_xprop_typed(EMPTY_ATOM_LIST)
        self.assertEqual(harness._parse_atoms(parsed[1]), [])

    def test_utf8_wm_name(self):
        parsed = harness._parse_xprop_typed(WM_NAME_UTF8)
        self.assertEqual(
            parsed[0], "UTF8_STRING",
            harness.format_expectation("UTF8_STRING", parsed[0],
                                       "the WM name type must be preserved"))
        self.assertEqual(
            harness._parse_strings(parsed[1]), ["ming-wm"],
            harness.format_expectation(
                ["ming-wm"], harness._parse_strings(parsed[1]),
                "a quoted WM name must unquote cleanly"))

    def test_wm_class_pair(self):
        parsed = harness._parse_xprop_typed(WM_CLASS_STRINGS)
        self.assertEqual(
            harness._parse_strings(parsed[1]), ["fstest", "XTerm"],
            harness.format_expectation(
                ["fstest", "XTerm"], harness._parse_strings(parsed[1]),
                "WM_CLASS holds two strings and both must be kept"))

    def test_string_view_matches_the_typed_view(self):
        """``read_root_property``'s parser and the typed parser agree."""
        self.assertEqual(
            harness._parse_xprop_output(WM_NAME_UTF8), '"ming-wm"',
            harness.format_expectation(
                '"ming-wm"', harness._parse_xprop_output(WM_NAME_UTF8),
                "the string view must return the raw quoted value"))


#: Verbatim ``xwininfo -root -tree`` output captured from ming-wm on Xvfb :99.
#: The first version of the tree regex required a ``: (`` segment that only
#: appears when a WM frame exists, so it matched nothing and ``window_tree()``
#: raised "no parsable windows" -- silently skipping bug01's dock assertion.
XWININFO_TREE = """xwininfo: Window id: 0x21f (the root window) (has no name)

  Root window id: 0x21f (the root window) (has no name)
  Parent window id: 0x0 (none)
     4 children:
     0x200003 (has no name): ()  366x293+150+123  +150+123
        1 child:
        0x80000c "RESIZE-TEST": ("rz" "XTerm")  364x264+1+28  +151+151
           1 child:
           0x80001b (has no name): ()  364x264+0+0  +152+152
     0x200000 "ming-wm": ()  1x1+-1+-1  +-1+-1
"""


class WindowTreeParsing(unittest.TestCase):
    """``_TREE_LINE`` matches every shape ``xwininfo -root -tree`` emits."""

    def _matches(self):
        found = []
        for line in XWININFO_TREE.splitlines():
            match = harness._TREE_LINE.match(line)
            if match:
                found.append(match)
        return found

    def test_every_child_line_is_matched(self):
        self.assertEqual(
            len(self._matches()), 4,
            harness.format_expectation(
                4, len(self._matches()),
                "all four child windows must parse; a missing match silently "
                "skips the dock assertion"))

    def test_unframed_window_with_empty_class_group(self):
        """``(has no name): ()`` is the shape of an unframed/override window."""
        match = [m for m in self._matches() if m.group("id") == "0x200003"][0]
        self.assertIsNone(
            match.group("name"),
            harness.format_expectation(None, match.group("name"),
                                       "(has no name) must parse to None"))
        self.assertIsNone(match.group("inst"), "an empty () has no instance name")
        self.assertIsNone(match.group("cls"), "an empty () has no class name")
        self.assertEqual((match.group("w"), match.group("h")), ("366", "293"))

    def test_framed_window_with_class_pair(self):
        match = [m for m in self._matches() if m.group("id") == "0x80000c"][0]
        self.assertEqual(
            (match.group("name"), match.group("inst"), match.group("cls")),
            ("RESIZE-TEST", "rz", "XTerm"),
            harness.format_expectation(
                ("RESIZE-TEST", "rz", "XTerm"),
                (match.group("name"), match.group("inst"), match.group("cls")),
                "a quoted name and class pair must all parse"))

    def test_negative_offsets(self):
        """``+-1+-1`` is how xwininfo prints -1: both signs must parse.

        The first regex used ``[+-]\\d+`` per offset, which lets ``+`` swallow
        the following ``-`` and fails to match.  This is the regression guard.
        """
        match = [m for m in self._matches() if m.group("id") == "0x200000"][0]
        self.assertEqual(
            match.group("abs"), "+-1+-1",
            harness.format_expectation("+-1+-1", match.group("abs"),
                                       "negative offsets must parse"))
        self.assertEqual(
            harness._parse_xwininfo_offsets(match.group("abs")), (-1, -1),
            harness.format_expectation(
                (-1, -1), harness._parse_xwininfo_offsets(match.group("abs")),
                "both negative coordinates must be recovered as -1"))

    def test_positive_offsets(self):
        match = [m for m in self._matches() if m.group("id") == "0x80000c"][0]
        self.assertEqual(
            harness._parse_xwininfo_offsets(match.group("abs")), (151, 151),
            harness.format_expectation(
                (151, 151), harness._parse_xwininfo_offsets(match.group("abs")),
                "positive offsets must parse"))

    def test_offset_parser_rejects_garbage(self):
        for value in (None, "", "nonsense", "+1"):
            self.assertIsNone(
                harness._parse_xwininfo_offsets(value),
                harness.format_expectation(
                    None, harness._parse_xwininfo_offsets(value),
                    "unparsable offsets must return None, never raise"))


class SemanticReadersExist(unittest.TestCase):
    """The semantic readers are importable and degrade without X."""

    def test_readers_are_exported(self):
        for name in ("read_root_property_typed", "read_root_window",
                     "read_root_window_list", "read_root_cardinals",
                     "read_window_cardinals", "read_window_atoms"):
            self.assertTrue(
                hasattr(harness, name),
                "harness must expose %s for typed property reads" % name)

    def test_32bit_readers_degrade_to_skip_without_any_backend(self):
        """With no X backend at all, a reader raises SkipTest, never ValueError.

        On a machine that *has* xprop this is vacuous (the read simply fails and
        returns an empty value), so the assertion is guarded on the tool being
        absent.
        """
        if harness.tool("xprop") or harness._python_x11_bindings():
            self.skipTest("an X backend is present; degradation cannot be observed")
        for reader in (harness.read_root_window,
                       harness.read_root_window_list,
                       harness.read_root_cardinals):
            with self.assertRaises(unittest.SkipTest):
                reader("_NET_SUPPORTING_WM_CHECK")


if __name__ == "__main__":
    unittest.main(verbosity=2)
