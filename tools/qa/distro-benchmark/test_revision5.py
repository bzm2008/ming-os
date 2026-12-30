"""Replay the exact recorded real desktops, launcher windows and focus failures."""
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from PIL import Image
import ui_guard as guard

EVIDENCE=(Path(__file__).resolve().parents[5]/"outputs"/"Ming-27-release"/"多系统StockLive对照"/"artifacts-third")
@unittest.skipUnless(EVIDENCE.is_dir(),"local actual artifact replay only")
class ActualRevision5(unittest.TestCase):
    def test_ming_dock_click_only_exact_terminal_icon(self):
        for memory in (2048,4096):
            desktop=EVIDENCE/"ming"/"ming"/f"{memory}MiB"/"desktop-before-terminal.png"
            self.assertEqual(guard.ming_terminal_dock_point(desktop),(734,754))
        self.assertIsNone(guard.ming_terminal_dock_point(EVIDENCE/"ubuntu"/"2048MiB"/"desktop-before-terminal.png"))
    def test_lubuntu_exact_terminal_title_rescues_geometry_false_negative(self):
        p=EVIDENCE/"lubuntu"/"2048MiB"
        bbox=guard.changed_window(p/"desktop-before-terminal.png",p/"final-boot-observation.png","lubuntu")
        self.assertIsNotNone(bbox)
        self.assertTrue(bbox[0]<=270<bbox[2] and bbox[1]<=170<bbox[3])
        self.assertIsNone(guard.changed_window(p/"desktop-before-terminal.png",p/"desktop-before-terminal.png","lubuntu"))
    def test_ubuntu_activate_only_actual_terminal_title(self):
        for memory in (2048,4096):
            p=EVIDENCE/"ubuntu"/f"{memory}MiB"
            self.assertEqual(guard.ubuntu_terminal_focus_point(p/"launcher-candidate-window.png"),(672,188))
            self.assertIsNone(guard.ubuntu_terminal_focus_point(p/"desktop-before-terminal.png"))
        # Actual wrong-focus overlay has dimmed title text and must not provide a focus target.
        self.assertIsNone(guard.ubuntu_terminal_focus_point(EVIDENCE/"ubuntu"/"2048MiB"/"visual-shell-0.png"))
    def test_fourth_ubuntu_inactive_terminal_is_distinct_from_find_files(self):
        q=EVIDENCE.parent/"artifacts-fourth"/"ubuntu"/"2048MiB"
        self.assertEqual(guard.ubuntu_terminal_focus_point(q/"launcher-candidate-window.png"),(672,188))
        self.assertEqual(guard.ubuntu_terminal_focus_point(q/"visual-shell-before.png"),(672,188))
        self.assertIsNone(guard.ubuntu_terminal_focus_point(q/"visual-shell-0.png"))
        self.assertIsNone(guard.ubuntu_terminal_focus_point(q/"desktop-before-terminal.png"))
    def test_exact_controls_reject_unknown_content(self):
        with TemporaryDirectory() as tmp:
            p=Path(tmp)/"white.png"
            Image.new("RGB",(1280,800),"white").save(p)
            self.assertIsNone(guard.ming_terminal_dock_point(p))
            self.assertIsNone(guard.ubuntu_terminal_focus_point(p))
if __name__=="__main__":unittest.main()
