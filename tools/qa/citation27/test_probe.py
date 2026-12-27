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
        for word in EXCLUDED:
            copy.paragraphs[-1].text = word
            content = io.BytesIO()
            copy.save(content)
            with self.assertRaises(RuntimeError):
                proof.document(content.getvalue(), edited=True)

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

    def test_reject_partial(self):
        sha = 'f'*40
        report = dict(schema=1, passed=True, product='MingQAWorkspace', phase='passed', source_commit=sha,
                      interaction='atspi', events=list(proof.EVENTS))
        report.update({k:True for k in proof.FLAGS})
        report.update({k:proof.digest(k.encode()) for k in proof.HASHES})
        proof.validate(report, sha)
        for field in list(report):
            with self.assertRaises(RuntimeError):
                proof.validate({k:v for k,v in report.items() if k != field}, sha)
        for wrong in ({'write_once':False},{'create_once':1},{'edited':report['document']},
                      {'log':'private'},{'interaction':'injected'},{'source_commit':'0'*40},
                      {'events':['raw exception text']},{'events':['preview_pressed']*2},
                      {'events':list(set(proof.EVENTS)-{'write_verified'})}):
            with self.assertRaises(RuntimeError):
                proof.validate({**report, **wrong}, sha)


if __name__ == '__main__':
    unittest.main()
