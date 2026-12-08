#!/usr/bin/env python3
"""Regression replay for the installed-app launch; no VM or sockets required."""
import importlib.util
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, main
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location('stock_runner', ROOT/'stock-install-runner.py')
runner = importlib.util.module_from_spec(spec)
spec.loader.exec_module(runner)
transport = runner.load('installed_app_transport', ROOT/'installed-app-transport.py')

# OCR emitted by the real #21 job. The last title-less observation was not
# enough by itself. Model another separately captured matching screen.
ACTUAL_MODAL = '|下一步将由系统安全窗口创建本机管理员密码。开机仍会自动进入桌 A; 安装软件或更改保护设置时需要输入此密码。 显示名称: Ming 用户 Cancel OK SS = Ey'
ACTUAL_PROMPT = '四 - + 0 CMO MOQ <> 368) % % @ @ user@ming-os:~$ | MBcearx ave oneea k 2% ia Ba AH oul me : ————— a pr 过'

class FakeQMP:
    def __init__(self, captures):
        self.captures = list(captures)
        self.keys = []
        self.shots = 0

    def query(self, verb, **kw):
        if verb == 'screendump':
            self.shots += 1
            Path(kw['filename']).write_text(str(min(self.shots-1,len(self.captures)-1)))
        elif verb == 'send-key':
            self.keys.append((self.shots,tuple(key['data'] for key in kw['keys'])))
        else:
            raise AssertionError(verb)

    def ocr(self, path, mode):
        return self.captures[int(Path(path).read_text())][mode]

class Clock:
    now = 0
    def sleep(self, amount):
        self.now += amount
    def read(self):
        return self.now

class TransportRegression(TestCase):
    def replay(self, frames, success, click_race=False, click_error=None):
        qmp = FakeQMP(frames)
        clock = Clock()
        clicks = []
        with TemporaryDirectory() as work, patch.object(runner.H,'scan_frame',qmp.ocr), \
             patch.object(runner.time,'monotonic',clock.read), patch.object(runner.time,'sleep',clock.sleep):
            guest = runner.Guest(qmp,Path(work),None)
            def click(phase, labels, y):
                self.assertTrue(guest.predicates[phase](ACTUAL_MODAL))
                self.assertFalse(guest.predicates[phase]('Ming Terminal '+ACTUAL_PROMPT))
                self.assertEqual(labels, ('Cancel','取消'))
                self.assertEqual(y, 0.35)
                clicks.append(phase)
                if click_error is not None:
                    raise click_error
                if click_race and len(clicks)==2:
                    raise runner.ScreenChanged('cancel disappeared during fresh capture; no input sent')
            guest.click_label = click
            if success:
                raw=runner.start_workload_terminal(guest,transport)
                self.assertEqual(runner.G.installed_terminal_identity(raw),'user@ming-os:~$')
                self.assertTrue(all(keys==('ctrl','alt','t') for _,keys in qmp.keys))

            elif click_error is not None:
                with self.assertRaisesRegex(RuntimeError,'ambiguous control'):
                    runner.start_workload_terminal(guest,transport)
                self.assertTrue(all(keys==('ctrl','alt','t') for _,keys in qmp.keys))
                self.assertLessEqual(len(qmp.keys),1)
            else:
                with self.assertRaises(runner.ScreenTimeout):
                    runner.start_workload_terminal(guest,transport)
                self.assertTrue(all(keys==('ctrl','alt','t') for _,keys in qmp.keys))
                self.assertLessEqual(len(qmp.keys),1)
        return qmp, clicks

    def test_real_modal_then_terminal_in_fallback_mode_confirmed_across_captures(self):
        qmp, clicks = self.replay([{11:ACTUAL_MODAL, 6:ACTUAL_MODAL},
                                  {11:'Xfce desktop', 6:ACTUAL_PROMPT},
                                  {11:ACTUAL_PROMPT, 6:ACTUAL_PROMPT}], True)
        self.assertEqual(clicks, ['workload-entry-0'])
        self.assertEqual(qmp.shots, 3)

    def test_unchanged_frame_is_resampled_separately(self):
        qmp, clicks = self.replay([{11:ACTUAL_PROMPT, 6:ACTUAL_PROMPT}], True)
        self.assertEqual(qmp.shots, 2)
        self.assertFalse(clicks)

    def test_two_ocr_modes_are_not_two_captures(self):
        self.replay([{11:ACTUAL_PROMPT, 6:ACTUAL_PROMPT},
                     {11:'Desktop', 6:'Desktop'}], False)

    def test_modal_reopens_once_then_titled_terminal(self):
        qmp, clicks = self.replay([{11:ACTUAL_MODAL, 6:ACTUAL_MODAL},
                                  {11:ACTUAL_MODAL, 6:ACTUAL_MODAL},
                                  {11:'Ming Terminal '+ACTUAL_PROMPT, 6:'ignored'}], True)
        self.assertEqual(len(clicks),2)
        self.assertEqual(qmp.shots,3)

    def test_run_22_stale_modal_then_titleless_prompt(self):
        qmp, clicks = self.replay([{11:ACTUAL_MODAL, 6:ACTUAL_MODAL},
                                  {11:ACTUAL_MODAL, 6:ACTUAL_MODAL},
                                  {11:ACTUAL_PROMPT, 6:ACTUAL_PROMPT}], True, click_race=True)
        self.assertEqual(clicks,['workload-entry-0','workload-entry-1'])
        self.assertEqual(qmp.shots,4)

    def test_other_click_errors_still_fail_without_a_command(self):
        self.replay([{11:ACTUAL_MODAL, 6:ACTUAL_MODAL}], False,
                    click_error=RuntimeError('ambiguous control'))

    def test_real_click_guard_does_not_send_any_qmp_input_on_transition(self):
        class GuardQMP:
            calls=[]
            def query(self, verb, **kw):
                self.calls.append(verb)
                if verb != 'screendump':
                    raise AssertionError(f'unsafe QMP request: {verb}')
                Path(kw['filename']).write_bytes(ppm)
        ppm=b'P6\n320 240\n255\n'+bytes(320*240*3)
        with TemporaryDirectory() as work:
            out=Path(work)
            (out/'workload-entry-1.ppm').write_bytes(ppm)
            guest=runner.Guest(GuardQMP(),out,None)
            guest.predicates['workload-entry-1']=runner.G.installed_account_intro
            with patch.object(runner.G,'unique_control',return_value=(12000,16000)), \
                 patch.object(runner.subprocess,'run') as tesseract, \
                 patch.object(runner.H,'scan_frame',return_value=ACTUAL_PROMPT):
                tesseract.return_value.stdout=''
                with self.assertRaisesRegex(runner.ScreenChanged,'no input sent'):
                    guest.click_label('workload-entry-1',('Cancel','取消'),0.35)
            self.assertEqual(guest.qmp.calls,['screendump'])

    def test_unsafe_or_unrelated_screens_never_enter_command(self):
        bad = ['otheruser@ming-os:~$', 'root@ming-os:~#', 'user@other-os:~$',
               'user@ming-os:/tmp$', '当前为 Live 模式 '+ACTUAL_PROMPT,
               'GNU GRUB '+ACTUAL_PROMPT, 'Ming Terminal only', '取消 确定',
               ACTUAL_PROMPT+' ming@ming-os:~$', ACTUAL_PROMPT+' root@ming-os:~#',
               '正在运行 Shell 进程']
        for screen in bad:
            with self.subTest(screen=screen):
                self.replay([{11:screen, 6:screen}], False)

    def test_two_distinct_nonroot_users_do_not_corroborate(self):
        self.replay([{11:ACTUAL_PROMPT, 6:ACTUAL_PROMPT},
                     {11:'ming@ming-os:~$', 6:'ming@ming-os:~$'},
                     {11:'Desktop', 6:'Desktop'}], False)

class ReceiptRegression(TestCase):
    def drive(self, frames, success):
        class Guest:
            qmp=FakeQMP([])
            def wait_for(self, phase, predicate, limit, *, prefer):
                raw=frames[phase]
                if not predicate(raw):
                    raise runner.ScreenTimeout(phase)
                self.assert_ready=raw
                return raw
        guest=Guest()
        with patch.object(transport.time,'sleep',lambda _:None):
            if success:
                transport.launch_with_two_receipts(guest,ACTUAL_PROMPT,runner.G.installed_terminal_identity,focus=lambda _, ident:self.assertEqual(ident,"user@ming-os:~$"))
            else:
                with self.assertRaises(runner.ScreenTimeout):
                    transport.launch_with_two_receipts(guest,ACTUAL_PROMPT,runner.G.installed_terminal_identity,focus=lambda _, ident:self.assertEqual(ident,"user@ming-os:~$"))
        return [keys for _,keys in guest.qmp.keys]

    def test_full_handshake(self):
        receives={
            'workload-shell-receipt': 'echo MINGQAREADY MINGQAREADY user@ming-os:~$',
            'workload-media-receipt': 'Mounted /dev/sda at /media/user/MINGQAFIX user@ming-os:~$',
        }
        keys=self.drive(receives,True)
        expected=[('ctrl','u')]
        for command in (transport.READY,transport.MOUNT,'sh /media/user/MINGQAFIX/run.sh'):
            expected.extend([*transport.qcodes(command),('ret',)])
        self.assertEqual(keys,expected)

    def test_typing_echo_is_not_a_ready_receipt(self):
        keys=self.drive({'workload-shell-receipt':'user@ming-os:~$ echo MINGQAREADY'},False)
        self.assertEqual(keys,[('ctrl','u'),*transport.qcodes(transport.READY),('ret',)])

    def test_other_volume_or_session_never_starts_fixture(self):
        for bad in ('Mounted /dev/sda at /media/user/MINGQAFIX-copy user@ming-os:~$',
                    'Mounted /dev/sda at /media/ming/MINGQAFIX user@ming-os:~$',
                    'Mounted /dev/sda at /media/user/MINGQAFIX root@ming-os:~#'):
            with self.subTest(receipt=bad):
                keys=self.drive({'workload-shell-receipt':'MINGQAREADY user@ming-os:~$',
                                 'workload-media-receipt':bad},False)
                self.assertEqual(keys,[('ctrl','u'),*transport.qcodes(transport.READY),('ret',),
                                       *transport.qcodes(transport.MOUNT),('ret',)])

class FocusRegression(TestCase):
    def test_focus_targets_only_one_exact_idle_prompt(self):
        def row(text, y=55):
            return runner.G.TextLine(text,(30,y,112,y+12),80)
        expected=('user@ming-os:~$',)
        rows=[row('user@ming-os:~$ echo nope'),row('root@ming-os:~#'),
              row('otheruser@ming-os:~$'),row('│ user@ming-os:~$ |')]
        prompt=runner.G.idle_prompt_rows(rows,expected)
        self.assertEqual([x.text for x in prompt],list(expected))
        runner.G.unique_control(prompt,expected,320,240)
        with self.assertRaises(runner.G.AmbiguousControl):
            runner.G.unique_control(prompt+runner.G.idle_prompt_rows([row(expected[0],100)],expected),
                                    expected,320,240)

    def test_explicit_focus_required_before_any_keys(self):
        class Guest:
            qmp=FakeQMP([])
        guest=Guest()
        def failed_focus(guest,identity):
            raise RuntimeError("ambiguous console")
        with self.assertRaisesRegex(RuntimeError,"ambiguous console"):
            transport.launch_with_two_receipts(guest,ACTUAL_PROMPT,runner.G.installed_terminal_identity,
                                               focus=failed_focus)
        self.assertEqual(guest.qmp.keys,[])

if __name__ == '__main__':
    main()

