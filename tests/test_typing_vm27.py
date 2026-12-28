"""Host-side validation, without opening a desktop or any device."""
import json
import runpy
from pathlib import Path
import sys
import unittest

VM = Path(__file__).resolve().parents[1] / 'tools/vm27'
sys.path.insert(0, str(VM))
try:
    import typing_guest as guest
    import typing_probe as probe
finally:
    sys.path.pop(0)

SHA = 'a' * 40
HASH = 'b' * 64
PIN = '52120384906 ' + SHA + ' ' + HASH + ' 1852088320\n'
BUILD = dict(source_commit=SHA,iso_sha256=HASH,iso_size=1852088320,
             architecture='amd64',version='27.0.0-rc.3',profile='beta-candidate',release_eligible=True,
             build_id='2700-rc3-'+SHA[:12]+'-20261227T120000Z')


def result():
    plain = dict(state='eligible_plain',known=['plain_utf8','targets'],unknown=0)
    marked = dict(state='extra_targets',known=['plain_utf8','private_fixture','targets'],unknown=0)
    return dict(schema=1,passed=True,source_commit=SHA,product=guest.DMI,phase='passed',
                memory_kib=1960000,minimum_available_kib=190000,
                electron_page_stage='state_ready',electron_page_failure='none',
                electron_runtime_check='ready',electron_script_check='ready',browser_completion='passed',
                **{field:'ocr_exact' for field in probe.BUTTON_METHOD_FIELDS},
                **{field:dict(label_method='ocr_target',markers=[],markers_observed=True) for field in probe.EMPTY_OBSERVATIONS},
                **{field:dict(heading='ocr_target',enable='ocr_target') for field in probe.DISABLE_OBSERVATIONS},
                clipboard_first_formats=plain,clipboard_second_formats=plain,
                clipboard_password_formats=plain,clipboard_marked_formats=marked,
                **{flag:True for flag in probe.FLAGS},
                **{field:HASH for field,_marker in probe.PROOFS.values()})


class IdentityTests(unittest.TestCase):
    def test_candidate(self):
        for memory in (2048,4096):
            with self.subTest(memory=memory):
                report = probe.candidate(PIN,BUILD,SHA,memory)
                self.assertEqual(report['memory_mib'],memory)
                self.assertEqual(report['network'],'none')
                self.assertFalse(report['passed'])
                self.assertFalse(report['production_component_overlay'])
                for field,bad in (('profile','release'),('release_eligible',False),('iso_size',100),
                                  ('source_commit','c'*40),('version','27.0.0-rc.1'),('architecture','arm64')):
                    with self.assertRaises(RuntimeError):
                        probe.candidate(PIN,dict(BUILD,**{field:bad}),SHA,memory)

    def test_serial_only_fixed_outcomes(self):
        self.assertFalse(probe.ci_only())
        for status in guest.STATUS:
            events = ('session','typing-start','typing-'+status,'done')
            self.assertTrue(all(probe.valid_event(i,value) for i,value in enumerate(events)))
        for index,value in ((2,'done'),(1,'typing-pass'),(-1,'done'),(4,'done')):
            self.assertFalse(probe.valid_event(index,value))

    def test_panel_template_rejects_unrelated_screenshot(self):
        from PIL import Image
        import base64
        qa = runpy.run_path(str(VM.parents[1] / 'tools/qa/typing27/panel.py'))
        image = Image.new('RGB',(540,800),(9,47,50))
        for y in range(200,600):
            for x in range(45,495):
                image.putpixel((x,y),(223,246,241))
        for name,box,color in (('ICON_MASK',(89,233,123,271),(110,70,205)),
                               ('TITLE_MASK',(130,240,230,265),(22,45,43))):
            mask = base64.b64decode(qa[name])
            w,h = box[2]-box[0],box[3]-box[1]
            for i in range(w*h):
                if mask[i//8] & (1 << (i%8)):
                    image.putpixel((box[0]+i%w,box[1]+i//w),color)
        self.assertEqual(qa['panel_bounds'](image),(45,200,495,600))
        image.paste((223,246,241),(130,233,230,275))
        with self.assertRaises(ValueError):
            qa['panel_bounds'](image)
        with self.assertRaises(ValueError):
            qa['panel_bounds'](Image.new('RGB',(1280,800)))

    def test_clear_caption_is_not_the_help_text(self):
        locate = runpy.run_path(str(VM.parents[1] / 'tools/qa/typing27/typing.py'))['action_caption']
        help_text = ('固定项保留 1 小时。清空历史不影响当前剪贴板。',450,250,820,270)
        clear = ('清 空 历 史',510,670,560,690)
        disable = ('停用并清空',710,671,777,692)
        self.assertEqual(locate([help_text,clear,disable],'清空历史'),clear)
        self.assertEqual(locate([help_text,clear,disable],'停用并清空'),disable)
        self.assertIsNone(locate([help_text],'清空历史'))
        self.assertIsNone(locate([help_text,('清空历史',480,260,540,280)],'清空历史'))

    def test_readback_rejects_private_data_and_incomplete_success(self):
        data = result()
        self.assertEqual(probe.validated(data,SHA,2048),data)
        for flag in probe.FLAGS:
            with self.assertRaises(RuntimeError):
                probe.validated(dict(data,**{flag:False}),SHA,2048)
        for field,value in (('password','private'),('text','private'),('electron_sandbox',1),
                            ('minimum_available_kib',0),('memory_kib',4096000),('gtk_sha256','bad'),
                            ('phase','clipboard_capture'),('source_commit','c'*40),
                            ('engine_state','private'),('engine_status_exit',1),
                            ('electron_page_stage','private'),('electron_page_failure','page_load'),
                            ('electron_runtime_check','missing'),('electron_script_check','missing'),
                            ('browser_completion','failed'),('clipboard_clear_button_method','unknown')):
            with self.assertRaises(RuntimeError):
                probe.validated(dict(data,**{field:value}),SHA,2048)
        bad_formats = (
            dict(state='extra_targets',known=['plain_utf8','private random atom'],unknown=0),
            dict(state='eligible_plain',known=['plain_utf8','private_fixture'],unknown=0),
            dict(state='eligible_plain',known=['plain_utf8'],unknown=1),
            dict(state='targets_timeout',known=['plain_utf8'],unknown=0),
            dict(state='eligible_plain',known=['plain_utf8'],unknown=-1),
        )
        for format_data in bad_formats:
            with self.assertRaises(RuntimeError):
                probe.validated(dict(data,clipboard_first_formats=format_data),SHA,2048)
        fail = dict(data,passed=False,phase='clipboard_capture',exception_type='private message')
        self.assertNotIn('private message',json.dumps(probe.validated(fail,SHA,2048)))


if __name__ == '__main__':
    unittest.main()
