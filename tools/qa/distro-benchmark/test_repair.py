import importlib.util
from pathlib import Path
import tempfile
import unittest
import json
import socket
import subprocess
import sys
import time
from unittest.mock import patch

from PIL import Image,ImageDraw

HERE=Path(__file__).resolve().parent
s=importlib.util.spec_from_file_location("ui_guard",HERE/"ui_guard.py")
guard=importlib.util.module_from_spec(s);s.loader.exec_module(guard)
def load(name):
    spec=importlib.util.spec_from_file_location(name,HERE/(name+".py"))
    m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m);return m
run=load("run")
guest=load("guest")


class RepairContract(unittest.TestCase):
    def test_real_ming_wizard_and_unsafe_install_negative(self):
        text="Ming OS 27.0.0 安装 向 导\n选择 安装 方式\n继续 试用"
        self.assertEqual(guard.safe_try_button("ming",text,[("继续 试用",489,606)]),(489,606))
        self.assertIsNone(guard.safe_try_button("ming",text,[("继续 安装",489,606)]))
        self.assertIsNone(guard.safe_try_button("ming","我的存储 继续试用",[("继续试用",489,606)]))

    def test_real_lubuntu_icon_ocr_and_install_negatives(self):
        text="lulbuntu®\nSelect Your Language | English (United States)\nInternet Connection |\n(S) Try Lubuntu\n| Install Lubuntu"
        self.assertEqual(guard.safe_try_button("lubuntu",text,[("(S) Try Lubuntu",370,600),("| Install Lubuntu",820,600)]),(370,600))
        self.assertIsNone(guard.safe_try_button("lubuntu",text,[("(S) Try Lubuntu",820,600),("| Install Lubuntu",370,600)]))
        self.assertIsNone(guard.safe_try_button("lubuntu",text,[("Try or Install Lubuntu",370,600),("Install Lubuntu",820,600)]))
        self.assertIsNone(guard.safe_try_button("lubuntu","GNU GRUB\n"+text,[("Try Lubuntu",370,600),("Install Lubuntu",820,600)]))
        self.assertFalse(guard.desktop_hint("lubuntu","Welcome to Lubuntu Select Your Language",True))
        self.assertTrue(guard.desktop_hint("lubuntu","Install Lubuntu",True))

    def test_ubuntu_welcome_safe_initial_geometry_and_negative(self):
        with tempfile.TemporaryDirectory() as t:
            file=Path(t)/"initial.png";im=Image.new("RGB",(1280,800),(247,247,247))
            draw=ImageDraw.Draw(im);draw.ellipse((506,709,518,721),fill=(227,81,21));draw.ellipse((525,710,535,720),fill=(128,128,128))
            draw.line((1094,95,1101,102),fill=(68,68,68),width=2);draw.line((1094,102,1101,95),fill=(68,68,68),width=2)
            im.save(file)
            text="Welcome to Ubuntu\nChoose your language:\nNext"
            self.assertEqual(guard.ubuntu_initial_close(file,text),(1098,99))
            self.assertIsNone(guard.ubuntu_initial_close(file,text+"\nErase disk"))
            self.assertIsNone(guard.ubuntu_initial_close(file,"Welcome to Ubuntu\nPreparing Ubuntu...\nNext"))
            im.putpixel((512,715),(120,120,120));im.save(file)
            self.assertIsNone(guard.ubuntu_initial_close(file,text))
        self.assertEqual(guard.ubuntu_quit_confirmation("Are you sure you want to quit the installer?",[("Quit",800,600)]),(800,600))
        self.assertIsNone(guard.ubuntu_quit_confirmation("Are you sure you want to quit the installer? Erase disk",[("Quit",800,600)]))
        self.assertIsNone(guard.ubuntu_quit_confirmation("Are you sure you want to quit the installer?",[("Yes",800,600)]))

    def test_ubuntu_title_ocr_never_accept_prompt_only(self):
        self.assertEqual(guard.terminal_title([("ubuntu@ubuntu: ~",640,186)]),(640,186))
        self.assertEqual(guard.terminal_title([("ubuntu@ubunti",690,236),("ubuntu@ubuntu:~$ fj",420,284)]),(690,236))
        self.assertIsNone(guard.terminal_title([("ubuntu@ubuntu:~$ ls",640,186)]))
        self.assertIsNone(guard.terminal_title([("ubuntu@ubunti",640,186)]))

    def test_title_without_prompt_and_actual_marker(self):
        self.assertEqual(guard.terminal_title([("Ming 终 端",640,144),("IningLiveening-os",387,180)]),(640,144))
        self.assertIsNone(guard.terminal_title([("Open Terminal",100,300),("Terminal emulator",700,200)]))
        token="BENCHREADYA9N4M2"
        command=guard.marker_command(token)
        self.assertNotIn(token,command)
        self.assertFalse(guard.marker_observed(command,token))
        self.assertFalse(guard.marker_observed("search "+token,token))
        self.assertTrue(guard.marker_observed("shell prompt\n"+token+"\nshell prompt",token))
        actual=subprocess.check_output(["/bin/sh","-c",command],text=True)
        self.assertEqual(actual.strip(),token)
        with self.assertRaises(ValueError):guard.marker_command("BENCHREADY;bad")

    def test_visual_terminal_surface_and_plain_desktop_gate(self):
        with tempfile.TemporaryDirectory() as t:
            d=Path(t);a=d/"desktop.png";b=d/"terminal.png";c=d/"clock.png"
            im=Image.new("RGB",(1280,800),(92,145,103));im.save(a)
            w=im.copy();draw=ImageDraw.Draw(w);draw.rectangle((320,122,960,600),fill=(5,5,5));w.save(b)
            w=im.copy();draw=ImageDraw.Draw(w);draw.rectangle((1120,10,1270,85),fill=(240,240,240));w.save(c)
            self.assertTrue(guard.terminal_surface(b,(640,144)))
            self.assertFalse(guard.terminal_surface(a,(640,144)))
            self.assertFalse(guard.same_desktop(a,b))
            self.assertTrue(guard.same_desktop(a,c))


    def test_explicit_keydown_then_release_and_no_second_exit(self):
        fake=run.Guest.__new__(run.Guest)
        events=[]
        fake.call=lambda method,**args:events.append((method,args))
        with patch.object(run.time,"sleep",return_value=None):
            fake.key("shift+x")
        self.assertEqual(len(events),2)
        self.assertEqual(events[0][0],"input-send-event")
        self.assertEqual([(e["data"]["key"]["data"],e["data"]["down"]) for e in events[0][1]["events"]],[("shift",True),("x",True)])
        self.assertEqual([(e["data"]["key"]["data"],e["data"]["down"]) for e in events[1][1]["events"]],[("x",False),("shift",False)])
        self.assertNotIn('g.type_line("exit")',(HERE/"run.py").read_text())
        self.assertIn("exit",(HERE/"start.sh").read_text())
        self.assertIn("*,ro,*)",(HERE/"prepare.sh").read_text())
        self.assertIn("BENCHDATA",(HERE/"start.sh").read_text())
        self.assertNotRegex((HERE/"prepare.sh").read_text(),r"(?m)^\s*sudo\b")
        self.assertNotRegex((HERE/"start.sh").read_text(),r"(?m)^\s*sudo\b")

    def test_dirty_gui_gate_stops_before_original_20sec_settle(self):
        class Fake:
            def __init__(self,t):
                self.t=0;self.launch_t=0;self.launch_epoch_ns=1234;self.out=t;self.stopped=False
                self.proc=self;self.sock=self
            def elapsed(self):return self.t
            def poll(self):return None
            def terminate(self):self.stopped=True
            def gettimeout(self):return 12
            def settimeout(self,_):pass
        with tempfile.TemporaryDirectory() as t:
            fake=Fake(Path(t));result={}
            def frame(*_):return {"same_desktop_reference":False}
            with patch.object(run,"host_frame",side_effect=frame),patch.object(run.time,"sleep",side_effect=lambda t:setattr(fake,"t",fake.t+t)):
                self.assertFalse(run.confirm_terminal_closed(fake,result))
            self.assertTrue(fake.stopped)
            self.assertLess(fake.t,20)
            self.assertFalse(result["idle_gate"]["authorized"])

    def test_clean_gui_gate_requires_two_consecutive_real_frames(self):
        class Fake:
            def __init__(self,t):
                self.t=0;self.launch_t=0;self.launch_epoch_ns=1234;self.out=t;self.stopped=False
                self.proc=self;self.sock=self
            def elapsed(self):return self.t
            def poll(self):return None
            def terminate(self):self.stopped=True
            def gettimeout(self):return 12
            def settimeout(self,_):pass
        with tempfile.TemporaryDirectory() as t:
            fake=Fake(Path(t));result={}
            with patch.object(run,"host_frame",side_effect=[{"same_desktop_reference":False},{"same_desktop_reference":True},{"same_desktop_reference":True}]),patch.object(run.time,"sleep",side_effect=lambda t:setattr(fake,"t",fake.t+t)):
                self.assertTrue(run.confirm_terminal_closed(fake,result))
            self.assertFalse(fake.stopped)
            self.assertEqual(len(result["idle_gate"]["observations"]),3)

    def test_guest_requires_real_nonce_readback(self):
        source=(HERE/"guest.py").read_text()
        i=source.index('GATE=text(ROOT / "gate.txt").strip()')
        self.assertLess(i,source.index('result = dict(base,gate_nonce=GATE)',i))
        self.assertIn('unique lab evidence nonce absent',source)
        self.assertIn('event("desktop_session_verified"',source)
        self.assertIn('gate_nonce=GATE',source)

    def test_qmp_capture_timeout_fails_closed_without_reusing_stream(self):
        class Fake:
            def __init__(self,t):
                self.t=0;self.launch_t=0;self.launch_epoch_ns=1234;self.out=t;self.stopped=False
                self.proc=self;self.sock=self
            def elapsed(self):return self.t
            def poll(self):return None
            def terminate(self):self.stopped=True
            def gettimeout(self):return 12
            def settimeout(self,_):pass
        with tempfile.TemporaryDirectory() as t:
            fake=Fake(Path(t));result={}
            with patch.object(run,"host_frame",side_effect=[TimeoutError("QMP read"),{"same_desktop_reference":True},{"same_desktop_reference":True}]) as frames,patch.object(run.time,"sleep",side_effect=lambda t:setattr(fake,"t",fake.t+t)):
                self.assertFalse(run.confirm_terminal_closed(fake,result))
                self.assertEqual(frames.call_count,1)
            self.assertTrue(fake.stopped)
            self.assertIn("capture_failure",result["idle_gate"])

    def test_real_utc_alignment_rejects_wrong_gate_or_dirty_frame(self):
        second=10**9;token="A23456789ABCDEFG"; launch=100*second
        result={"idle_gate":{"authorized":True,"launch_epoch_ns":launch},"timed_screens":[]}
        guest={"complete":True,"gate_nonce":token,"idle":{"samples":[{"elapsed_ms":j*2000,"memory_kib":{"MemTotal":2048000,"MemAvailable":1200000}} for j in range(31)]}}
        events=[{"event":name,"gate_nonce":token,"guest_epoch_ns":(t+100)*second}
                for name,t in (("probe_started",0),("desktop_session_verified",1),("idle_start",21),("idle_end",81))]
        for t in range(21,82,4):
            result["timed_screens"].append({"wall_ns_before":launch+t*second,"wall_ns_after":launch+t*second+1000,
                                           "png":f"{t}.png","resolution":[1280,800],"same_desktop_reference":True})
        self.assertTrue(run.align_guest_events(result,guest,events,token)["eligible"])
        self.assertFalse(run.align_guest_events(result,guest,events[1:],token)["eligible"])
        result["timed_screens"][3]["same_desktop_reference"]=False
        self.assertFalse(run.align_guest_events(result,guest,events,token)["eligible"])
        self.assertFalse(run.align_guest_events(result,guest,events,"wrong")["eligible"])

    def test_only_failed_lanes_can_be_selected(self):
        config={"configuration":{"memory_mib":[2048,4096]},"media":{"ming":{},"mint":{},"lubuntu":{}},"case_memory_mib":{"ming":[2048,4096],"mint":[2048]}}
        self.assertEqual(run.selected_lanes(config,"ming"),[2048,4096])
        self.assertEqual(run.selected_lanes(config,"mint"),[2048])
        self.assertEqual(run.selected_lanes(config,"lubuntu"),[])
        config["case_memory_mib"]["mint"]=[8192]
        with self.assertRaises(RuntimeError):run.selected_lanes(config,"mint")


if __name__=="__main__":unittest.main()
