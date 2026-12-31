"""Model persistence evidence rejects generic window and unrelated file claims."""
from pathlib import Path
import runpy
import tempfile
import unittest

MODULE = Path(__file__).resolve().parents[1] / "tools/qa/catalog-installed27/blender_usage.py"


class BlenderWitnessTests(unittest.TestCase):
    def setUp(self):
        self.witness = runpy.run_path(str(MODULE)) if MODULE.is_file() else {}
        self.assertIn("blend_file", self.witness, "missing isolated Blender evidence reader")

    def test_output_requires_real_versioned_regular_private_file(self):
        import os
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp).resolve() / "object.blend"
            lookup = self.witness["blend_file"]
            path.write_bytes(b"BLENDER-v403" + bytes(24_000))
            path.chmod(0o600)
            original = lookup(path, os.getuid())
            self.assertEqual(24_012, original["bytes"])
            self.assertRegex(original["sha256"], r"^[0-9a-f]{64}$")
            alias = path.parent / "alias.blend"
            alias.symlink_to(path)
            with self.assertRaises(RuntimeError):
                lookup(alias, os.getuid())
            with self.assertRaises(RuntimeError):
                lookup(path, os.getuid() + 1)
            path.write_bytes(b"BLENDER-v402" + bytes(24_000))
            with self.assertRaises(RuntimeError):
                lookup(path, os.getuid())
            path.write_bytes(b"BLENDER-v403")
            with self.assertRaises(RuntimeError):
                lookup(path, os.getuid())

    def test_continue_button_is_not_an_agreement_grant(self):
        permit = self.witness["setup_continue"]
        valid = "Blender 4.3.2 Quick Setup Language Keymap Continue"
        self.assertTrue(permit(valid))
        for mutated in (valid + " Terms", valid + " Privacy Policy", valid + " License Agreement",
                        valid.replace("Quick Setup", "Login"), valid.replace("Continue", "Agree")):
            self.assertFalse(permit(mutated), mutated)

    def test_pinned_setup_uses_distinctive_controls_not_tiny_version_glyphs(self):
        permit = self.witness["setup_continue"]
        self.assertTrue(permit("Quick Setup Language Theme Keymap Mouse Select Continue"))
        for text in ("Quick Setup Language Keymap Continue",
                     "Quick Setup Language Theme Keymap Mouse Select Continue Terms",
                     "Quick Setup Language Theme Keymap Mouse Select Cancel"):
            self.assertFalse(permit(text), text)

    def test_view_requires_real_layout_and_object_mode_not_only_a_label(self):
        verify = self.witness.get("viewport_ready")
        self.assertTrue(callable(verify), "missing bounded viewport witness")
        self.assertTrue(verify("Layout Object Mode Scene Collection MingQAWitness", named=True))
        self.assertTrue(verify("Layout Object Mode Scene Collection mingqawitness", named=True))
        self.assertTrue(verify("Layout Object Mode Scene Collection MingQA Witness", named=True))
        for text in ("MingQAWitness", "Layout Python Console Collection MingQAWitness",
                     "Layout Object Mode Scene Collection", "Layout Object Mode Collection Login MingQAWitness"):
            self.assertFalse(verify(text, named=True), text)
