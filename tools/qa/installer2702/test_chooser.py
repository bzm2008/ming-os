"""No VM or host disk access. Synthetic pixel and summary guard regressions."""
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock
from PIL import Image, ImageDraw

sys.path.insert(0, str(Path(__file__).resolve().parent))
from chooser import controls, path_label, popup, safe_summary


def sample():
    frame = Image.new("RGB", (1280,800), "white")
    draw = ImageDraw.Draw(frame)
    for i, width in enumerate((5,30,51,38,24,21,22,23)):
        y = 256 + i*20
        if i == 0:
            draw.rectangle((451,252,580,271),fill="#308cc6")
            draw.line((457,y,453,y+11),fill="white",width=1)
        else:
            draw.rectangle((453,y,452+width,y+11),fill="black")
    return frame


class Guards(unittest.TestCase):
    def test_exact_labels(self):
        read = Mock(return_value="/boot/efi")
        result = popup(sample(), read)
        self.assertEqual(result,{3:(510,261),1:(510,301)})
        read.assert_called_once()

    def test_no_path_correction(self):
        for bad in ("/bt/efi","/boot","/boot/efi2","/boot/efl","/boot/efi/"):
            with self.assertRaises(RuntimeError):
                popup(sample(),Mock(return_value=bad))

    def test_missing_popup(self):
        with self.assertRaises(RuntimeError):
            popup(Image.new("RGB",(1280,800),"white"), Mock(return_value="/boot/efi"))

    def test_not_root(self):
        self.assertFalse(path_label(Image.new("L",(5,12),255),"/",Mock()))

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
