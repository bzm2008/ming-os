"""Regression contract for the QA-only, non-OCR desktop/terminal proof."""
from pathlib import Path
import tempfile
import subprocess
import unittest
import re
import inspect
import os
import time
from unittest.mock import patch
import run
from PIL import Image, ImageDraw
import ui_guard as guard


class VisualProof(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.d=Path(self.tmp.name)
        self.addCleanup(self.tmp.cleanup)
        self.colors=[196,46,21,226,201,51]
        self.rgb={196:(255,0,0),46:(0,255,0),21:(0,0,255),226:(255,255,0),201:(255,0,255),51:(0,255,255)}

    def save(self,name,img):
        path=self.d/name
        img.save(path)
        return path

    def dark_desktop(self):
        # Entire main background is deliberately very dark, like stock Mint.
        im=Image.new("RGB",(1280,800))
        p=im.load()
        for y in range(800):
            for x in range(1280):
                n=14+(x*19//1280)+(y*12//800)
                if (x+2*y)%151<4:n=max(8,n-5)
                p[x,y]=(n,n,n+2)
        d=ImageDraw.Draw(im)
        d.rectangle((0,770,1279,799),fill=(40,40,40))
        for i in range(7):d.rectangle((8+i*32,778,22+i*32,793),fill=(90+i*12,160-i*8,145))
        d.ellipse((18,18,54,54),fill=(175,175,175))
        return im

    def terminal(self,desktop,box=(300,120,960,590)):
        im=desktop.copy();d=ImageDraw.Draw(im)
        x,y,r,b=box
        d.rectangle(box,fill=(5,6,5))
        d.rectangle((x,y,r,y+36),fill=(232,232,232))
        d.text((x+6,y+43),"user@live:~$",fill=(50,220,60))
        return im

    def bar(self,img,order,origin=(350,260)):
        im=img.copy();d=ImageDraw.Draw(im);x,y=origin
        for i,v in enumerate(order):
            d.rectangle((x+i*36,y,x+(i+1)*36-1,y+16),fill=self.rgb[v])
        return im

    def test_dark_wallpaper_and_known_reference_are_accepted_without_brightness(self):
        d=self.save("dark.png",self.dark_desktop())
        before=Image.open(d);s=getattr(guard,"desktop_signature",lambda *a:None)("mint",d)
        self.assertIsNotNone(s,"missing non-brightness template")
        self.assertTrue(getattr(guard,"structured_desktop",lambda *_:False)(d))
        self.assertTrue(guard.desktop_signature_matches("mint",d,s))
        blank=Image.new("RGB",(1280,800),(0,0,0));ImageDraw.Draw(blank).rectangle((0,770,1279,799),fill=(40,40,40))
        blankpath=self.save("panel-only.png",blank)
        self.assertFalse(guard.desktop_signature_matches("mint",blankpath,s))
        self.assertFalse(guard.structured_desktop(blankpath))
        blocked=before.copy();ImageDraw.Draw(blocked).rectangle((120,80,1160,745),fill=(232,232,232))
        self.assertFalse(guard.desktop_signature_matches("mint",self.save("installer.png",blocked),s))

    def test_deepin_graphical_grub_only_accepts_matching_highlighted_first_try(self):
        def menu(selected):
            im=Image.new("RGB",(1920,1080),(3,19,39));d=ImageDraw.Draw(im)
            d.text((850,365),"deepin",fill=(240,240,240))
            rows=[493,537,582,628,674,720]
            for i,y in enumerate(rows):
                if i==selected:d.rounded_rectangle((326,y-18,1667,y+21),6,fill=(51,69,87))
                label="Try Deepin Desktop 27" if i==0 else ("Check SHA256" if i==5 else "Install Deepin 27")
                d.text((364,y-7),label,fill=(220,220,220))
            d.text((500,1020),"Use keys Enter to confirm",fill="white")
            return im
        first=self.save("first-try.png",menu(0));sig=getattr(guard,"deepin_menu_signature",lambda *_:None)(first)
        self.assertIsNotNone(sig)
        self.assertTrue(guard.deepin_try_selected(first,sig))
        wrong_highlight=self.save("install-highlighted.png",menu(1))
        self.assertTrue(guard.deepin_menu_visible(wrong_highlight,sig))
        self.assertFalse(guard.deepin_try_selected(wrong_highlight,sig))
        changed=menu(0);ImageDraw.Draw(changed).rectangle((350,482,575,508),fill=(51,69,87))
        self.assertFalse(guard.deepin_try_selected(self.save("wrong-label.png",changed),sig))
        self.assertFalse(guard.deepin_try_selected(self.save("wrong-resolution.png",menu(0).resize((1280,800))),sig))
        self.assertFalse(guard.deepin_try_selected(self.save("blank-grub.png",Image.new("RGB",(1920,1080),"black")),sig))

        class FakeBoot:
            def __init__(self,outer,screens):
                self.t=0;self.out=outer.d;self.proc=self;self.reference=None
                self.screens=screens;self.index=0;self.keys=[];self.size=(1920,1080)
            def elapsed(self):return self.t
            def poll(self):return None
            def capture(self,label):
                return self.screens[min(self.index,len(self.screens)-1)]
            def key(self,chord):self.keys.append(chord)
            def click(self,*_):raise AssertionError("unexpected deepin mouse/install choice")
            def events(self):return []
            def advance(self,_):self.t+=120;self.index+=1
        correct=FakeBoot(self,[first])
        with patch.object(run,"DEEPIN_TRY_REFERENCE",sig),patch.object(run.time,"sleep",side_effect=correct.advance),patch.object(run,"ocr",return_value=("",[])):
            result=run.boot_live(correct,"deepin")
        self.assertEqual(correct.keys,["ret"])
        self.assertTrue(result["deepin_graphical_try_confirmed"])
        wrong=FakeBoot(self,[self.d/"install-highlighted.png"])
        with patch.object(run,"DEEPIN_TRY_REFERENCE",sig),patch.object(run.time,"sleep",side_effect=wrong.advance),patch.object(run,"ocr",return_value=("GNU GRUB\nTry Deepin Desktop 27\nInstall Deepin 27",[])):
            result=run.boot_live(wrong,"deepin")
        self.assertEqual(wrong.keys,[])
        self.assertNotIn("deepin_graphical_try_confirmed",result)
        other=self.save("deepin-other-resolution.png",self.dark_desktop().resize((1920,1080)))
        mismatch=FakeBoot(self,[first,other])
        with patch.object(run,"DEEPIN_TRY_REFERENCE",sig),patch.object(run.time,"sleep",side_effect=mismatch.advance),patch.object(run,"ocr",return_value=("计算机\n应用商店",[])):
            result=run.boot_live(mismatch,"deepin")
        self.assertEqual(mismatch.keys,["ret"])
        self.assertEqual(result["desktop_resolution_mismatch"],[1920,1080])
        self.assertNotIn("idle_gate",result)

    def test_changed_terminal_window_rect_is_detected_not_full_screen_change(self):
        d=self.dark_desktop();p=self.save("desktop.png",d)
        changed=self.save("terminal.png",self.terminal(d))
        box=getattr(guard,"changed_window",lambda *a:None)(p,changed)
        self.assertIsNotNone(box,"actual change must not require OCR title")
        self.assertTrue(box[0]<=350<box[2] and box[1]<=260<box[3])
        self.assertIsNone(guard.changed_window(p,p))
        self.assertIsNone(guard.changed_window(p,self.save("new-full.png",Image.new("RGB",(1280,800),"white"))))

    def test_real_color_marker_requires_new_order_inside_candidate_window(self):
        d=self.dark_desktop();t=self.terminal(d);p=self.save("before.png",t)
        correct=self.save("color.png",self.bar(t,self.colors))
        rect=(300,120,960,590)
        proof=getattr(guard,"new_color_marker",lambda *a:None)(p,correct,self.colors,rect)
        self.assertIsNotNone(proof,"colored shell output should not depend on title OCR")
        self.assertIsNone(guard.new_color_marker(correct,correct,self.colors,rect))
        self.assertIsNone(guard.new_color_marker(p,self.save("reverse.png",self.bar(t,list(reversed(self.colors)))),self.colors,rect))
        self.assertIsNone(guard.new_color_marker(p,self.save("wrong-location.png",self.bar(t,self.colors,origin=(35,650))),self.colors,rect))
        self.assertIsNone(guard.new_color_marker(p,self.save("partial.png",self.bar(t,self.colors[:5])),self.colors,rect))
        plain=t.copy();ImageDraw.Draw(plain).text((350,260),"bmark 196 46 21 226 201 51",fill="white")
        self.assertIsNone(guard.new_color_marker(p,self.save("printed-command.png",plain),self.colors,rect))

    def test_benchmark_opens_only_from_verified_geometry_and_short_guarded_steps(self):
        source=inspect.getsource(run.boot_live)
        self.assertNotIn("terminal_title(",source)
        self.assertNotIn("terminal_surface(",source)
        self.assertNotIn("populated_scene(",source)
        self.assertIn("changed_window(",source)
        steps=getattr(run,"PREPARE_STEPS",())
        self.assertGreaterEqual(len(steps),5)
        self.assertTrue(all(len(command)<220 for _,command in steps))
        joined=" ".join(command for _,command in steps)
        self.assertIn("BENCHDATA",joined)
        self.assertIn("33554432",joined)
        self.assertIn("mount -o ro",joined)
        self.assertIn("sha256sum -c bench.sha256",joined)
        self.assertNotIn("sudo",joined)
        self.assertTrue(all(c.isascii() and (c.isalnum() or c in run.SYMBOL) for c in joined))

    def test_real_shell_output_enters_the_color_proof_path(self):
        class ShellFrame:
            def __init__(self,outer,real):
                self.out=outer.d;self.outer=outer;self.real=real
                self.base=outer.terminal(outer.dark_desktop());self.screen=self.base.copy()
                self.started=time.monotonic()
            def capture(self,label):
                return self.outer.save(label+".png",self.screen)
            def elapsed(self):return time.monotonic()-self.started
            def type_line(self,command):
                if not self.real:
                    self.screen=self.base.copy();ImageDraw.Draw(self.screen).text((350,260),command,fill="white")
                    return
                # Real POSIX shell emits SGR; this fixture renders its actual
                # decoded background sequence into an isolated fake viewport.
                raw=subprocess.check_output(["/bin/sh","-c",command])
                parsed=[int(v) for v in re.findall(rb"\x1b\[48;5;(\d+)m",raw)]
                self.screen=self.outer.bar(self.base,parsed)
        result={}
        with patch.object(run.time,"sleep",return_value=None):
            self.assertTrue(run.prove_terminal_colors(ShellFrame(self,True),(300,120,960,590),result,200))
            self.assertTrue(result["visual_challenges"][0]["actual_new_color_band"])
            result={}
            self.assertFalse(run.prove_terminal_colors(ShellFrame(self,False),(300,120,960,590),result,200))
            self.assertFalse(result["visual_challenges"][0]["actual_new_color_band"])

    def test_preparation_fails_closed_before_later_commands(self):
        delivered=[]
        def proof(g,box,result,label,**kw):
            delivered.append(label);return label!="identity"
        with patch.object(run,"color_challenge",side_effect=proof):
            result={}
            self.assertFalse(run.prepare_terminal_colors(None,None,result,200))
        self.assertEqual(delivered,["locate","size","identity"])
        self.assertEqual(result["media_preparation"]["failed_step"],"identity")

    def test_optional_deepin_mirror_is_exact_and_requires_same_checksum(self):
        source=getattr(run,"approved_image_source",lambda *_:None)
        record=dict(run.CFG["media"]["deepin"])
        self.assertEqual(source(record),record["base"]+record["file"])
        record["image_url"]="https://mirrors.cicku.me/deepin-cd/27.0.0/amd64/"+record["file"]
        self.assertEqual(source(record),record["image_url"])
        sums=self.d/"SHA256SUMS"
        sums.write_text(record["sha256"]+"  "+record["file"]+"\n")
        self.assertTrue(run.published_checksum_matches(record,sums))
        sums.write_text("0"*64+"  "+record["file"]+"\n")
        self.assertFalse(run.published_checksum_matches(record,sums))
        sums.write_text((record["sha256"]+"  "+record["file"]+"\n")*2)
        self.assertFalse(run.published_checksum_matches(record,sums))
        record["image_url"]="https://unverified.example/"+record["file"]
        with self.assertRaises(RuntimeError):source(record)

    def test_real_posix_serial_and_size_guard_without_disk_operations(self):
        for label,command in run.PREPARE_STEPS:
            self.assertEqual(subprocess.run(["/bin/sh","-n","-c",command],capture_output=True).returncode,0,label)
        bin=self.d/"bin";bin.mkdir()
        for name,source in {
            "lsblk":'#!/bin/sh\ncase "$1" in -dnbo) echo "$TEST_SIZE";; -dnro) echo "$TEST_SERIAL";; *) exit 2;; esac\n',
            "udevadm":'#!/bin/sh\nprintf "ID_SERIAL_SHORT=%s\\n" "$TEST_UDEV"\n',
        }.items():
            path=bin/name;path.write_text(source);path.chmod(0o755)
        steps=dict(run.PREPARE_STEPS)
        command=steps["size"]+" || exit 3; "+steps["identity"]+" || exit 4; sizeok && serialok"
        for size,serial,udev,ok in (("33554432","BENCHDATA","OTHER",True),
                                   ("33554432","OTHER","BENCHDATA",True),
                                   ("33554432","BENCHSYSTEM","BENCHSYSTEM",False),
                                   ("51539607552","BENCHDATA","BENCHDATA",False)):
            env=dict(os.environ,PATH=str(bin)+":"+os.environ["PATH"],TEST_SIZE=size,TEST_SERIAL=serial,TEST_UDEV=udev,dev="/dev/fake-lab")
            self.assertEqual(subprocess.run(["/bin/sh","-c",command],env=env,capture_output=True).returncode==0,ok)

    def test_actual_shell_color_encoding_and_nonce_validation(self):
        command=getattr(guard,"color_marker_command",lambda *args,**kwargs:"")(self.colors,define=True)
        self.assertTrue(command)
        raw=subprocess.check_output(["/bin/sh","-c",command])
        expected=b"".join(b"\x1b[48;5;"+str(c).encode()+b"m      " for c in self.colors)+b"\x1b[0m\n"
        self.assertEqual(raw,expected)
        with self.assertRaises(ValueError):guard.color_marker_command([196]*6,define=True)
        with self.assertRaises(ValueError):guard.color_marker_command(self.colors+[0],define=True)


if __name__=="__main__": unittest.main()
