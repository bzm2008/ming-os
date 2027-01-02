"""No VM or host disk access. Synthetic pixel and summary guard regressions."""
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch
from PIL import Image, ImageDraw

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[2]/"vm27"))
from chooser import controls, ink, mount_cell, path_label, popup, safe_summary
import manual_form as form


# Bit-packed foreground samples from 53131785257 mount-options-1.png.
# The malformed path comes from 53000975253 esp-keep.png without its caret.
# No mock OCR return values or test VM in these pixel-level checks.
def glyph(width, height, bits):
    return Image.frombytes("1", (width, height), bytes.fromhex(bits))


ROOT = glyph(4, 11, "1010102020204040408080")
PLAIN_ROOT = glyph(5, 12, "18101010202020404040c080")
BOOT = glyph(31, 12, "1e000000160000081600001817c3873e2766cc98262468d8262c6858462468d84666cc8847c3870ec000000080000000")
ESP = glyph(48, 12, "1e000000301d16000008201116000018201017c3873e273d2766cc984c91262468d84891262c68584fd1462468d88811"
                    "4666cc888c9147c3870e8791c00000018000800000010000")
MISSING_OO = glyph(34, 12, "1e000807801604080c801604100c0017cf11dec02764136cc02624362cc0262427ecc04624260cc0"
                            "4666630cc047c341ccc0c0004000008000400000")


def sample(esp=ESP):
    frame = Image.new("RGB", (1280,800), "white")
    draw = ImageDraw.Draw(frame)
    for i, item in enumerate((ROOT, BOOT, esp)):
        frame.paste("black", (453, 256+i*18, 453+item.width, 256+i*18+item.height), item)
    # Only the first three labels are used to choose partitions. The five
    # other rows exercise the original spacing and line-count checks.
    for i in range(3,8):
        draw.rectangle((453,256+i*18,478,267+i*18),fill="black")
    return frame


class Guards(unittest.TestCase):
    def test_exact_labels(self):
        self.assertEqual(popup(sample()), {3:(510,261), 1:(510,297)})

    def test_no_path_correction(self):
        for bad in (MISSING_OO, ROOT, BOOT, ESP.crop((0,0,46,12))):
            with self.assertRaises(RuntimeError):
                popup(sample(bad))
            self.assertFalse(path_label(bad.convert("L"),"/boot/efi"))
        # Neither a changed glyph within the same bounds nor a suffix
        # beyond the prior 130-pixel crop is an approved mount point.
        for point in ((460,297), (619,297), (474,264)):
            frame = sample()
            frame.putpixel(point, (255,)*3 if frame.getpixel(point)==(0,)*3 else (0,)*3)
            with self.assertRaises(RuntimeError):
                popup(frame)

    def test_missing_popup(self):
        with self.assertRaises(RuntimeError):
            popup(Image.new("RGB",(1280,800),"white"))

    def test_not_root(self):
        self.assertFalse(path_label(Image.new("L",(5,12),255),"/"))
        self.assertFalse(path_label(BOOT.convert("L"),"/"))

    def test_selected_and_plain_cell(self):
        for bg, fg in (("white","black"), ("#308cc6","white")):
            for path, item in (("/",PLAIN_ROOT), ("/boot/efi",ESP)):
                frame = Image.new("RGB",(1280,800),"white")
                draw = ImageDraw.Draw(frame)
                for x in (1018,1074):
                    draw.line((x,196,x,212),fill="#cccccc")
                draw.rectangle((930,217,1090,233),fill=bg)
                draw.rectangle((1001,219,1015,229),fill=fg)
                frame.paste(fg,(1022,220,1022+item.width,220+item.height),item)
                self.assertTrue(path_label(mount_cell(frame,225),path))
                self.assertFalse(mount_cell(frame,245).getbbox())
                frame.putpixel((1074,205),(255,255,255))
                with self.assertRaises(RuntimeError):
                    mount_cell(frame,225)

    def test_editor_readback(self):
        for item, expected in ((ESP,True), (BOOT,False), (MISSING_OO,False)):
            frame = Image.new("RGB",(1280,800),"white")
            frame.paste("black",(453,233,453+item.width,233+item.height),item)
            self.assertEqual(path_label(ink(frame,(451,229,890,249)),"/boot/efi"),expected)
            frame.putpixel((610,237),(0,0,0))
            self.assertFalse(path_label(ink(frame,(451,229,890,249)),"/boot/efi"))

    def test_wrong_state(self):
        for part, formatting in ((1,True),(2,True),(3,False)):
            with self.assertRaises(RuntimeError):
                controls(sample(),part,formatting)

    def test_safe_summary(self):
        self.assertTrue(safe_summary(["在/dev/vda安装引导\n格式化20480MiB分区/dev/vda3为ext4"]))
        self.assertTrue(safe_summary(["/dev/vda3格式化为ext4\n挂载/dev/vda1到/boot/efi"]))

    def test_summary_rejection(self):
        base = "格式化20480MiB分区/dev/vda3为ext4"
        for bad in ("格式化/dev/vda1","格式化/dev/vda2","格式化/dev/vda3","删除分区","抹除磁盘",
                    "修改/dev/vdb","/dev/nvme0n1","修改/dev/vda4","/dev/vda30"):
            self.assertFalse(safe_summary([base + "\n" + bad]),bad)
        self.assertFalse(safe_summary(["格式化/dev/vda1\n安装到/dev/vda3"]))
        self.assertFalse(safe_summary(["安装到/dev/vda3"]))


class FormChecks(unittest.TestCase):
    def test_focus_and_match_gates(self):
        vm = Mock(report={})
        with patch.object(form, "move"), patch.object(form, "private_frame",return_value=Image.new("RGB",(1280,800),"white")), \
             patch.object(form, "page_state",return_value={"step":"user"}), \
             patch.object(form, "name_box",return_value=(327,100,527,124)), \
             patch.object(form, "confirmed_name",return_value=True), \
             patch.object(form.time, "sleep"), patch.object(form, "await_action"), \
             patch.object(form, "confirm_entry") as entries:
            secret = form.personal_fields(vm)
            self.assertEqual([call.args[2] for call in entries.call_args_list],[0,1,2])
            self.assertNotIn("tab", [call.args[0] for call in vm.key.call_args_list])
            self.assertNotIn(secret, str(vm.report))
            self.assertNotIn("mingtester", str(vm.report))
            self.assertEqual([c.args for c in vm.click.call_args_list], [(417,112),(1009,632)])
            vm.reset_mock()
            entries.side_effect = (None, None, RuntimeError("unmatched fields"))
            with self.assertRaisesRegex(RuntimeError, "unmatched fields"):
                form.personal_fields(vm)
            vm.click.assert_called_once_with(417,112)

    def test_shifted_validation_marks_must_match(self):
        im = Image.new("RGB",(1280,800),"white")
        draw = ImageDraw.Draw(im)
        for x,y in [(533,100),(719,161),(668,222)]:
            draw.ellipse((x,y,x+23,y+23),fill="#27ae60")
            draw.line([(x+5,y+14),(x+9,y+18),(x+19,y+8)],fill="white",width=4)
        def read():
            with patch.object(form,"page_state",return_value={"step":"user"}), \
                 patch.object(form,"name_box",return_value=(327,100,527,124)), \
                 patch.object(form,"confirmed_name",return_value=False), \
                 patch.object(form,"exact_name",return_value=True):
                return form.read_identity(im,(327,100,527,124))
        self.assertTrue(read()["verified"])
        draw.rectangle((719,161,742,184),fill="#27ae60")
        self.assertFalse(read()["verified"])
        draw.rectangle((719,161,742,184),fill="white")
        self.assertFalse(read()["verified"])

    def test_synthetic_diagnostics_never_include_later_rows(self):
        frame = Image.new("RGB",(1280,800),"white")
        draw = ImageDraw.Draw(frame)
        draw.rectangle((0,278,1279,799),fill="red")
        draw.rectangle((327,157,527,250),fill="red")
        vm=Mock(report={"form":{"observations":[dict(marks=[dict(valid=False,bounds=(0,0,0,0))]*3)]}})
        vm.out = Path(".")
        rect = (327,100,527,124)
        with patch.object(form,"name_box",return_value=rect), \
             patch.object(form,"page_state",return_value={"step":"user"}), \
             patch.object(Image.Image,"save",autospec=True) as save:
            form.synthetic_sample(vm,frame,rect,1)
            self.assertEqual(save.call_args.args[0].getcolors(), [(246*94,(255,255,255))])
            vm.report["form"]["name_and_generated_valid"]=True
            with self.assertRaises(RuntimeError):
                form.synthetic_sample(vm,frame,rect,2)
            save.assert_called_once()

    def test_slow_name_reentry_stops_before_credentials(self):
        vm = Mock(report={"form":{}})
        rect = (327,100,527,124)
        with patch.object(form, "private_frame"), patch.object(form.time, "sleep"), \
             patch.object(form,"name_box",return_value=rect), patch.object(form,"synthetic_sample") as samples, \
             patch.object(form,"read_identity",return_value={"verified":False}):
            with self.assertRaisesRegex(RuntimeError,"not confirmed"):
                form.enter_identity(vm,rect)
        self.assertEqual(len(vm.report["form"]["observations"]),10)
        self.assertEqual(samples.call_count,2)
        self.assertEqual(vm.key.call_count,24)
        self.assertEqual([c.args for c in vm.click.call_args_list],[(417,112),(417,112)])

    def test_no_wrong_or_disabled_action(self):
        state = dict(step="summary", action_green=True, action_disabled=False, caption=True, geometry=True)
        self.assertTrue(form.ready(state,"summary"))
        self.assertFalse(form.ready(state,"user"))
        for key in ("action_disabled","action_green","caption","geometry"):
            self.assertFalse(form.ready(dict(state, **{key:not state[key]}),"summary"))

    def test_changed_plan_blocks_install(self):
        vm = Mock(report=dict(form={"matched_and_valid":True},vda1_mount="/boot/efi",vda1_format=False,
                              vda3_mount="/",vda3_format=True))
        original = Image.new("RGB",(1280,800),"gray")
        changed = original.copy()
        changed.putpixel((375,350),(0,0,0))
        with patch.object(form, "await_action",return_value=original), patch.object(form, "confirm_summary"), \
             patch.object(form, "private_frame",return_value=changed), patch.object(form, "ready",return_value=True):
            with self.assertRaisesRegex(RuntimeError,"changed"):
                form.review(vm)
            vm.click.assert_not_called()
            with patch.object(form,"private_frame",return_value=original):
                form.review(vm)
            vm.click.assert_called_once_with(1010,632)


if __name__ == "__main__":
    unittest.main()
