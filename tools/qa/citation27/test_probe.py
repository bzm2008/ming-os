"""No network, GUI, key material, filesystem writes or guest required."""
import base64
import io
import json
from pathlib import Path
import subprocess
import sys
import unittest

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
sys.path[:0] = [str(HERE), str(ROOT/'apps/papyrus')]
from workbench.__main__ import render_docx
from fixture import EXCLUDED, Fixture, QUOTE, SOURCE, TITLE
import proof


class ProbeTest(unittest.TestCase):
    def test_scope(self):
        class Request:
            def __init__(self, target):
                self.target = target

            def settimeout(self, timeout):
                self.timeout = timeout

            def recv(self, size):
                return self.target

            def sendall(self, message):
                self.response = message

        for item in (b'example.org:443', b'example.com:80', b'example.com:443@invalid',
                     b'example.com:4430', b'127.0.0.1:443'):
            conn = Request(b'CONNECT '+item+b' HTTP/1.1\r\n\r\n')
            Fixture(conn, None, None)
            self.assertTrue(conn.response.startswith(b'HTTP/1.1 403 '))

    def test_proof(self):
        import docx
        # The real local extraction and Papyrus rendering paths are pure here.
        payload = {'schema':'os.ming.browser.citation.v1', 'source':{'url':SOURCE,'title':TITLE},
                   'quote':{'text':QUOTE,'truncated':False}}
        script = """import {documentPlan} from './apps/ming-agent/lib/workflow.mjs';
                    console.log(JSON.stringify(documentPlan(JSON.parse(process.argv[1]))));"""
        plan = json.loads(subprocess.check_output(['node','--input-type=module','-e',script,json.dumps(payload)],
                                                  cwd=ROOT, timeout=20))
        original = base64.b64decode(render_docx(plan)['content'])
        proof.document(original)
        with self.assertRaises(RuntimeError):
            proof.document(original, edited=True)
        copy = docx.Document(io.BytesIO(original))
        copy.paragraphs[0].text = proof.EDIT + copy.paragraphs[0].text
        content = io.BytesIO()
        copy.save(content)
        proof.document(content.getvalue(), edited=True)
        stages = []
        proof.reopen_work(content.getvalue(),stages.append)
        self.assertEqual(stages,['writer_reopened','writer_styles'])
        # Splitting a sentence across runs is harmless. Mutating a paragraph
        # or replacing its heading style must never be accepted.
        para = copy.paragraphs[3]
        text = para.text
        para.text = text[:7]
        para.add_run(text[7:])
        split = io.BytesIO()
        copy.save(split)
        proof.reopen_work(split.getvalue(),stages.append)
        copy.paragraphs[1].style = 'Normal'
        plain = io.BytesIO()
        copy.save(plain)
        with self.assertRaises(RuntimeError):
            proof.reopen_work(plain.getvalue(),stages.append)
        copy.paragraphs[1].style = 'Heading 1'
        para.text = '2. Extra text.'
        altered = io.BytesIO()
        copy.save(altered)
        with self.assertRaises(RuntimeError):
            proof.document(altered.getvalue(), edited=True)
        para.text = text
        for word in EXCLUDED:
            copy.paragraphs[-1].text = word
            content = io.BytesIO()
            copy.save(content)
            with self.assertRaises(RuntimeError):
                proof.document(content.getvalue(), edited=True)

    def test_format_prompt(self):
        for label in ('使用 Word 2010–365 文档 格式', '使用 Word 2010–365 文档 格式(_U)',
                      '使用 Word 2007–365 格式(_U)', 'Use Word 2010-365 Format',
                      'Use Word 2010–365 Document Format',
                      '使用 Microsoft Word 2007-365 格式'):
            self.assertTrue(proof.word_format_button(label))
        for label in ('使用 ODF 格式','取消','保存','使用 Word 2007–365 格式并上传','Unknown',
                      '使用 Word 2010–365 文档 格式并上传','使用 Word 2010–365 模板格式',
                      '使用 Word 2010–365 文档','使用 Word 2010–365 文档或 ODF 格式'):
            self.assertFalse(proof.word_format_button(label))

    def test_no_ambiguous_default_on_another_window(self):
        from PIL import Image
        # Correct-looking geometry alone must never authorize a click.
        for size in ((520,220),(1278,695),(1280,800),(1920,1080)):
            for shade in ('white','black'):
                image=Image.new('RGB',size,shade)
                self.assertIsNone(proof.writer_format_pair(image,[(781,428),(411,193)]))

    def test_atspi_text_interface(self):
        # Some GI bindings resolve Accessible.get_text to the no-argument
        # interface accessor instead of the Text.get_text(start, end) method.
        class Accessible:
            def get_name(self):
                return 'safe name'
            def get_text(self):
                raise AssertionError('wrong method')
            def get_text_iface(self):
                return self
            def get_character_count(self):
                return len(QUOTE)
        class API:
            class Text:
                @staticmethod
                def get_text(node, start, end):
                    assert (start, end) == (0, len(QUOTE))
                    return QUOTE
        events = []
        self.assertIn(QUOTE, proof.accessible_text(Accessible(), API, events.append))
        self.assertEqual(events, ['text_interface'])
        class Bad:
            class Text:
                @staticmethod
                def get_text(*args):
                    raise TypeError('raw exception text')
        self.assertEqual(proof.accessible_text(Accessible(), Bad, events.append), 'safe name')
        self.assertEqual(events[-2:], ['text_type_error', 'text_name_only'])
        class Large(Accessible):
            def get_character_count(self):
                return 513
        self.assertEqual(proof.accessible_text(Large(), API, events.append), 'safe name')

    def test_visible_target(self):
        # D04's browser client was shorter than the 1280 x 800 screen.
        window = (0,0,1280,724)
        for rect, expected in [((27,864,228,44),'offscreen'), ((27,720,228,44),'offscreen'),
                               ((24,80,222,40),'offscreen'), ((520,320,300,44),'offscreen'),
                               ((0,0,0,0),'no_geometry'), ((24,490,250,40),(149,510))]:
            self.assertEqual(proof.locate('preview', window, rect, True), expected)
        self.assertEqual(proof.locate('transfer', window, (24,490,250,40),False), 'hidden')
        self.assertEqual(proof.locate('toolbar', window, (1138,60,40,40),True), (1158,80))
        modal = (359,171,540,458)
        self.assertEqual(proof.locate('write', modal, (440,550,72,34),True), (476,567))
        self.assertEqual(proof.locate('write', modal, (20,200,72,34),True), 'offscreen')

    def test_save_control(self):
        from PIL import Image, ImageDraw
        image = Image.new('RGB',(1278,695),'white')
        def glyph(x,y,dirty):
            draw = ImageDraw.Draw(image)
            draw.rectangle((x,y,x+19,y+19),fill=(146,46,155))
            draw.rectangle((x+4,y+1,x+15,y+6),fill='white')
            if dirty:
                draw.ellipse((x+13,y+13,x+21,y+21),fill=(225,60,60))
        self.assertIsNone(proof.writer_save_icon(image))
        glyph(97,37,False)
        self.assertIsNone(proof.writer_save_icon(image))
        glyph(97,37,True)
        self.assertEqual(proof.writer_save_icon(image),(106,46))
        glyph(130,37,True)
        self.assertIsNone(proof.writer_save_icon(image))

    def test_permission_geometry(self):
        from PIL import Image, ImageDraw
        deny = (18,366,64,36)
        allow = (90,366,64,36)
        blank = Image.new('RGB',(520,420),'black')
        self.assertFalse(proof.painted(blank))
        self.assertIsNone(proof.approval_target(blank,deny,allow))
        image = Image.new('RGB',(520,420),'white')
        draw = ImageDraw.Draw(image)
        for x in (41,113):
            draw.rectangle((x,378,x+14,388), fill='black')
        self.assertTrue(proof.painted(image))
        self.assertEqual(proof.approval_target(image,deny,allow),(122,384))
        for left,right in ((allow,deny),(deny,deny),(deny,(470,366,64,36)),
                           (deny,(200,366,64,36)),(deny,(90,338,64,36)),
                           ((398,546,64,36),(470,546,64,36))):
            self.assertIsNone(proof.approval_target(image,left,right))
        draw.rectangle((113,378,127,388),fill='white')
        self.assertIsNone(proof.approval_target(image,deny,allow))

    def test_identity(self):
        exe = b'/usr/lib/ming-tea/app-editor/node_modules/electron/dist/electron'
        command = (exe, b'/usr/lib/ming-tea/app-chat', b'--ming-citation-stdin')
        self.assertEqual(proof.citation_command(b'\0'.join(command)+b'\0'), 'tea_argv')
        self.assertEqual(proof.citation_command(b' '.join(command)+b'\0'), 'tea_argv_flat')
        for wrong in (command[:2], command+(b'--extra',),
                      (exe,b'/other/app-chat',command[-1]),(b'/tmp/electron',*command[1:])):
            self.assertEqual(proof.citation_command(b'\0'.join(wrong)), 'tea_argv_rejected')
        home = b'HOME=/home/mingtester\0'
        self.assertEqual(proof.session_home(home), 'verified')
        self.assertEqual(proof.session_home(b'\0'*128), 'missing')
        for bad in (home+home, b'HOME=/home/other', b'HOME=',home+b'XDG_CONFIG_HOME=/tmp',
                    home+b'XDG_DATA_HOME=/home/mingtester/../other', b'XDG_STATE_HOME=/private'):
            self.assertEqual(proof.session_home(bad), 'rejected')

    def test_runtime_display_is_not_launch(self):
        exe, app, flag = proof.ELECTRON_ARGV
        for known in (b' '.join((exe,flag,app)), b'electron '+flag+b' '+app,
                      b'Ming Tea', b'electron', exe):
            self.assertTrue(proof.permitted_title(known))
            self.assertEqual(proof.citation_command(known), 'tea_argv_rejected')
        for hostile in (b'', b'\0\0', b'Ming Tea malicious', b'other',
                        b' '.join((exe, flag, app, b'--extra')),
                        b'\0'.join((exe, app, flag, b'--extra')),
                        b' '.join((exe, flag, b'/tmp/substitute'))):
            self.assertFalse(proof.permitted_title(hostile))

    def test_normalized_vector_needs_exact_bound_input_and_private_lock(self):
        exe,app,flag=proof.ELECTRON_ARGV
        raw=b' '.join((exe,flag,app))
        required=['watch_memfd','watch_actor_verified','tea_lock','tea_state']
        for home in ('verified','missing'):
            seen=proof.observed_start(raw,home,True)
            self.assertTrue(proof.launch_proven(required+list(seen)))
            self.assertNotIn('watch_exact',seen)
            for name in required+list(seen):
                self.assertFalse(proof.launch_proven([v for v in required+list(seen) if v!=name]))
        self.assertFalse(proof.observed_start(raw,'missing',False))
        self.assertFalse(proof.observed_start(raw,'rejected',True))
        for value in (exe,b'Ming Tea',b'electron',raw+b' --extra',b' '.join((b'other',flag,app))):
            self.assertFalse(proof.observed_start(value,'verified',True))

    def test_initial_vector_with_environment_change_needs_private_binding(self):
        vector=b'\0'.join(proof.ELECTRON_ARGV)+b'\0'
        seen=proof.observed_start(vector,'missing',True)
        self.assertEqual(seen,('watch_bound_input','watch_complete_nul','watch_profile_pending'))
        needed=['watch_memfd','watch_actor_verified','tea_lock','tea_state']+list(seen)
        self.assertTrue(proof.launch_proven(needed))
        for tag in needed:
            self.assertFalse(proof.launch_proven([v for v in needed if v!=tag]))
        for tag in ('watch_reordered','watch_home','watch_wrong_home','watch_exact'):
            self.assertFalse(proof.launch_proven(needed+[tag]))
        self.assertFalse(proof.observed_start(vector,'rejected',True))
        self.assertFalse(proof.observed_start(vector,'missing',False))
        self.assertFalse(proof.observed_start(vector+b'--extra\0','missing',True))

    def test_only_confirmed_pointer_inside_editor_modal(self):
        self.assertTrue(proof.writer_popup_rect((683,428),(372,235,534,224)))
        self.assertTrue(proof.writer_popup_rect((683,428),(371,207,536,252)))
        for bounds in ((0,0,1278,695),(372,235,534,200),(372,224,534,224),
                       (385,235,534,224),(-30,235,534,224)):
            self.assertFalse(proof.writer_popup_rect((683,428),bounds))
        self.assertFalse(proof.writer_popup_rect((602,428),(372,235,534,224)))

    def test_reject_partial(self):
        sha = 'f'*40
        steps = ('installed_pins empty_profiles browser_profile toolbar_pointer '
                 'preview_found preview_pointer preview_pressed transfer_found review_verified '
                 'watch_ready transfer_pointer transfer_pressed watch_candidate watch_pidfd '
                 'watch_exact tea_argv watch_home tea_runtime watch_epoch tea_started '
                 'watch_continuity tea_title_rewrite tea_title_reordered tea_home tea_state tea_lock '
                 'tea_identity tea_window tea_ocr tea_action_rechecked save_pointer '
                 'sentinel_bus_owner create_verified create_pointer write_verified write_pointer '
                 'editor_pointer writer_home writer_identity writer_copy writer_saved '
                 'writer_focus writer_title writer_typed writer_marker writer_save_requested '
                 'writer_new_bytes writer_content_valid writer_reopened writer_styles '
                 'writer_save_icon writer_save_hover writer_save_verified writer_save_pointer '
                 'writer_original_verified writer_saved_stable writer_popup_closed writer_stable_window writer_post_save_frame writer_checked_disk').split()
        for op in ('create','write'):
            steps.extend(op+'_'+tag for tag in ('identity','focused','frame','scope','deny','allow',
                         'buttons_visible','labels_drawn','window_coords','hover','stable','pressed','closed'))
        report = dict(schema=1, passed=True, product='MingQAWorkspace', phase='passed', source_commit=sha,
                      interaction='pointer', events=steps)
        report.update({k:True for k in proof.FLAGS})
        report.update({k:proof.digest(k.encode()) for k in proof.HASHES})
        proof.validate(report, sha)
        prompt=['writer_modal_seen','writer_format_odf','writer_format_exact',
                'writer_format_control','writer_format_checked','writer_format_accepted']
        proof.validate({**report,'events':steps+prompt},sha)
        visual=['writer_format_ambiguous','writer_format_visual_pair','writer_format_hover_confirmed']
        proof.validate({**report,'events':steps+prompt+visual},sha)
        popup=['writer_popup_verified','writer_popup_pid','writer_popup_owner','writer_popup_shape']
        proof.validate({**report,'events':steps+prompt+visual+popup},sha)
        for item in popup[1:]+visual[1:]:
            with self.assertRaises(RuntimeError):
                proof.validate({**report,'events':[v for v in steps+prompt+visual+popup if v!=item]},sha)
        for required in visual[1:]:
            with self.assertRaises(RuntimeError):
                proof.validate({**report,'events':steps+prompt+[v for v in visual if v!=required]},sha)
        for required in prompt[2:]:
            with self.assertRaises(RuntimeError):
                proof.validate({**report,'events':steps+[v for v in prompt if v!=required]},sha)
        missing = [k for k in report['events'] if k != 'tea_home'] + ['tea_home_missing']
        proof.validate({**report, 'events': missing}, sha)
        with self.assertRaises(RuntimeError):
            proof.validate({**report, 'events':[k for k in missing if k != 'tea_lock']}, sha)
        for event in ('writer_save_icon','writer_save_hover','writer_save_pointer','writer_marker','writer_new_bytes','writer_original_verified','writer_styles',
                      'create_hover','write_deny','write_stable','create_frame','write_window_coords',
                      'watch_ready','watch_exact','watch_home','watch_epoch','watch_pidfd',
                      'watch_continuity','tea_argv','tea_lock','tea_action_rechecked','writer_stable_window','writer_popup_closed'):
            with self.assertRaises(RuntimeError):
                proof.validate({**report,'events':[k for k in steps if k != event]},sha)
        for event in ('tea_argv_rejected','tea_title_unknown','tea_title_extra','watch_error',
                      'watch_missed_argv','watch_replaced','watch_timeout','watch_wrong_home'):
            with self.assertRaises(RuntimeError):
                proof.validate({**report,'events':steps+[event]},sha)
        for field in list(report):
            with self.assertRaises(RuntimeError):
                proof.validate({k:v for k,v in report.items() if k != field}, sha)
        for wrong in ({'write_once':False},{'create_once':1},{'edited':report['document']},
                      {'log':'private'},{'interaction':'injected'},{'source_commit':'0'*40},
                      {'events':['raw exception text']},{'events':['preview_pressed']*2},
                      {'events':list(set(report['events'])-{'write_verified'})},
                      {'events':list(set(report['events'])-{'create_pointer'})}):
            with self.assertRaises(RuntimeError):
                proof.validate({**report, **wrong}, sha)


if __name__ == '__main__':
    unittest.main()
