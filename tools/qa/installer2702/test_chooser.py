"""No VM or host disk access. Synthetic pixel and summary guard regressions."""
from pathlib import Path
import sys
import unittest
from PIL import Image, ImageDraw

sys.path.insert(0, str(Path(__file__).resolve().parent))
from chooser import controls, ink, mount_cell, path_label, popup, safe_summary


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


if __name__ == "__main__":
    unittest.main()
