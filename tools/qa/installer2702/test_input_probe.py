"""No VM, X server or host input. Validate the diagnostic-only interface."""
from pathlib import Path
import sys
import types
import unittest
from unittest.mock import Mock,patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
with patch.dict(sys.modules,guestfs=types.ModuleType("guestfs")):
    import input_probe as probe

GOOD=b"QF1 installer installer layout hidden ps2 absent unset other off clear\n"


class Diagnostic(unittest.TestCase):
    def test_enum_only(self):
        self.assertTrue(probe.has_target(probe.decode(GOOD)))
        for bad in (GOOD+b"more", GOOD.replace(b"layout",b"not-approved"),
                    GOOD.replace(b"installer",b"1234"), b"QF1 unavailable", b""):
            with self.assertRaises(RuntimeError):
                probe.decode(bad)
        with self.assertRaises(RuntimeError):
            probe.query(Mock(), b"exec")

    def test_lost_focus(self):
        vm=Mock(report={"trials":[]})
        state = dict(probe.decode(GOOD),focus="root")
        with patch.object(probe,"query",return_value=state), patch.object(probe,"focus_first"), \
             patch.object(probe,"field",return_value="first"), patch.object(probe,"send") as send, \
             patch.object(probe.time,"sleep"):
            probe.trial(vm,(),Mock(),"default","send-key")
            self.assertEqual([call.args[2] for call in send.call_args_list],["caps_lock","caps_lock","tab"])
            self.assertEqual(vm.report["trials"][0]["result"],"lost_focus")

    def test_two_transports(self):
        vm = Mock()
        probe.send(vm,"input-send-event","tab")
        vm.key.assert_called_once_with("tab")
        with patch.object(probe.time,"sleep"):
            probe.send(vm,"send-key","tab")
        self.assertEqual(vm.call.call_args.args,("send-key",))

    def test_approved_synthetic_only(self):
        vm=Mock(report={"trials":[]})
        ok=probe.decode(GOOD)
        read=[dict(verified=False,marks=[dict(pixels=0,valid=False)]*3),
              dict(verified=True,marks=[dict(pixels=230,valid=True)]*3)]
        with patch.object(probe,"query",return_value=ok), patch.object(probe,"focus_first"), \
             patch.object(probe,"field",return_value="second"), patch.object(probe,"private_frame"), \
             patch.object(probe,"read_identity",side_effect=read),patch.object(probe.time,"sleep"):
            probe.trial(vm,(),Mock(),"default","input-send-event")
        self.assertEqual(vm.report["trials"][0]["result"],"confirmed")
        self.assertNotIn("mingtester",str(vm.report))
        vm.click.assert_not_called()


if __name__ == "__main__":
    unittest.main()
