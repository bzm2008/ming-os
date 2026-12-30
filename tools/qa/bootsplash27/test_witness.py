from pathlib import Path
import sys
import unittest
from PIL import Image, ImageDraw
sys.path.insert(0,str(Path(__file__).resolve().parent))
from witness import match_logo, witnessed_pair, textlike

ROOT=Path(__file__).resolve().parents[2]
MARK=Image.open(ROOT/'iso27/bootsplash/watermark.png').convert('RGBA')


class WitnessTests(unittest.TestCase):
    def fixture(self, name='a', offset=0, logo=True):
        im=Image.new('RGB',(1024,768),(8,20,25))
        if logo:
            p=(int((im.width-MARK.width)*.5)+offset,int((im.height-MARK.height)*.373))
            im.paste(MARK,p,MARK)
        d=ImageDraw.Draw(im)
        x,y=im.width//2,int(im.height*.60)
        if name=='a':
            d.rectangle((x-5,y,x-1,y+8),fill=(230,210,210))
        else:
            d.rectangle((x+1,y,x+5,y+8),fill=(230,210,210))
        return im

    def test_pair(self):
        proof=witnessed_pair(self.fixture(),self.fixture('b'),MARK,.19)
        self.assertGreaterEqual(proof['spinner_changed_pixels'],8)

    def test_static_is_not_a_loop(self):
        self.assertIsNone(witnessed_pair(self.fixture(),self.fixture(),MARK,.19))

    def test_motion_without_correct_logo_is_not_a_loop(self):
        self.assertIsNone(witnessed_pair(self.fixture(logo=False),self.fixture('b',logo=False),MARK,.19))
        self.assertIsNone(match_logo(self.fixture(offset=90),MARK))

    def test_invalid_time_not_a_pair(self):
        self.assertIsNone(witnessed_pair(self.fixture(),self.fixture('b'),MARK,0))

    def test_non_spinner_motion(self):
        a=self.fixture()
        b=a.copy()
        ImageDraw.Draw(b).rectangle((990,600,1000,620),fill='white')
        self.assertIsNone(witnessed_pair(a,b,MARK,.2))

    def test_log_shape(self):
        a=Image.new('RGB',(1024,768))
        for y in (30,48,66,84,102):
            ImageDraw.Draw(a).text((16,y),'[ OK ] Starting service from the boot image',fill='white')
        self.assertTrue(textlike(a))
        self.assertFalse(textlike(Image.new('RGB',(1024,768))))


if __name__=="__main__":
    unittest.main()
