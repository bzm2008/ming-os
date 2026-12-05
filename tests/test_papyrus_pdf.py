import importlib.util
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock


LIB = Path(__file__).resolve().parents[1] / 'apps/papyrus/lib'


def load(name):
    spec = importlib.util.spec_from_file_location(name, LIB / (name + '.py'))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class BusTests(unittest.TestCase):
    def test_approval_uses_reviewed_path(self):
        service = Mock()
        ai = load('ai-integration')
        service.return_value.RequestPermission.return_value = False, {}
        with self.assertRaises(PermissionError):
            ai.approve_read('/original', service)
        with tempfile.NamedTemporaryFile() as reviewed:
            service.return_value.RequestPermission.return_value = True, {'path': reviewed.name}
            self.assertEqual(ai.approve_read('/original', service), Path(reviewed.name))
        service.assert_called_with('os.ming.Sentinel1')

    def test_chat_uses_service_contract(self):
        service = Mock(return_value={"choices": [{"message": {"content": " 摘要 "}}]})
        ai = load('ai-integration')
        self.assertEqual(ai.ask_ai('合同内容', transport=service), '摘要')
        method, route, payload = service.call_args.args
        self.assertEqual((method, route, payload["model"]), ("POST", "/v1/chat/completions", "auto"))
        self.assertIn("合同内容", payload["messages"][0]["content"])
        with self.assertRaises(ValueError):
            ai.ask_ai(" ", transport=service)
        self.assertEqual(service.call_count, 1)



@unittest.skipUnless(importlib.util.find_spec('pypdf'), 'install python3-pypdf for PDF round-trip tests')
class PdfTests(unittest.TestCase):
    def setUp(self):
        from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

        self.pdf = load('pdf-core')
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.path = Path(temporary.name) / 'original.pdf'
        writer = self.pdf.PdfWriter()
        writer.add_blank_page(180, 240)
        page = writer.add_blank_page(180, 240)
        font = DictionaryObject({NameObject('/Type'): NameObject('/Font'),
                                 NameObject('/Subtype'): NameObject('/Type1'),
                                 NameObject('/BaseFont'): NameObject('/Helvetica')})
        page['/Resources'][NameObject('/Font')] = DictionaryObject({NameObject('/F1'): font})
        content = DecodedStreamObject()
        content.set_data(b'BT /F1 10 Tf 10 40 Td (page two) Tj ET')
        page[NameObject('/Contents')] = writer._add_object(content)
        writer.write(self.path)

    def test_annotation_round_trip(self):
        original = self.path.read_bytes()
        text, revision = self.pdf.excerpt(self.path, 2, 2)
        self.assertEqual(text, 'page two')
        target = self.path.with_name('copy.pdf')
        self.pdf.save_note(self.path, target, 2, '复核金额', revision)
        reader = self.pdf.PdfReader(target)
        self.assertFalse(reader.pages[0].get('/Annots'))
        self.assertEqual(reader.pages[1]['/Annots'][0].get_object()['/Contents'], '复核金额')
        self.assertEqual(self.path.read_bytes(), original)
        with self.assertRaises(FileExistsError):
            self.pdf.save_note(self.path, target, 2, 'again', revision)

    def test_invalid_page_and_stale_source(self):
        for first, last in ((0, 1), (1, 33), (2, 3), (1, 1)):
            with self.assertRaises(ValueError):
                self.pdf.excerpt(self.path, first, last)
        _, revision = self.pdf.excerpt(self.path, 2, 2)
        with self.path.open('ab') as output:
            output.write(b'\n')
        target = self.path.with_name('copy.pdf')
        with self.assertRaises(ValueError):
            self.pdf.save_note(self.path, target, 2, 'stale', revision)
        self.assertFalse(target.exists())
