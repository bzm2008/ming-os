import importlib.util
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]
MODULE = ROOT / 'tools/qa/dot-publisher27/pin.py'


class DotPublisherTests(unittest.TestCase):
    def setUp(self):
        self.assertTrue(MODULE.is_file(), 'missing fixed isolated vendor pin')
        spec = importlib.util.spec_from_file_location('dot_pin27', MODULE)
        self.pin = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.pin)

    def test_fixed_signed_chain_never_accepts_unreviewed_or_reordered_parent(self):
        p = self.pin
        self.assertEqual(p.APP, 'com.rustdesk.RustDesk')
        self.assertEqual(p.SOURCE, '84ad76c9fafe1da13b44617e6963f26f17b89466')
        self.assertEqual(p.CURRENT, '0107ce3c438aa0986aeda307558c2e449643359ed361a6cbfb5f627a63ca3fae')
        for sha in (p.CURRENT, *p.OLD, p.POLICY):
            self.assertRegex(sha, r'^([0-9a-f]{64})$')
        self.assertEqual(p.parent(p.CURRENT), p.OLD[0])
        self.assertEqual(p.parent(p.OLD[0]), p.OLD[1])
        for invalid in ('a'*64, p.OLD[1]):
            with self.assertRaises(ValueError):
                p.parent(invalid)

    def test_isolated_application_is_not_enabled_in_stock_product(self):
        namespace = []
        self.assertEqual(self.pin.fixture_catalog(namespace), [self.pin.ITEM])
        self.assertEqual(namespace, [])
        with self.assertRaises(ValueError):
            self.pin.fixture_catalog([self.pin.ITEM])
        stock = (ROOT/'apps/ming-compat/publisher_catalog27.py').read_text()
        self.assertNotIn(self.pin.APP, stock)

    def test_no_broader_or_changed_permissions_are_admitted(self):
        p = self.pin
        safe = [('Context','shared','ipc;network;'), ('Context','sockets','pulseaudio;x11;'),
                ('Context','devices','dri;'), ('Context','filesystems','home;')]
        self.assertEqual(p.permission_hash(safe), p.POLICY)
        for add in [('Context','filesystems','home;host;'), ('Context','devices','all;')]:
            changed = [r for r in safe if r[1] != add[1]] + [add]
            with self.assertRaises(ValueError):
                p.require_policy(changed)

    def test_nearly_black_pixel_format_error_never_passes_the_receipt(self):
        # Quantized approximation to the manually rejected screenshot; not a
        # fixture substitute for reviewing the original image.
        hist = [0]*256
        hist[0], hist[20], hist[43] = 999600, 100, 300
        self.assertTrue(self.pin.low_information(hist))
        hist[0], hist[240] = 960000, 39600
        self.assertFalse(self.pin.low_information(hist))
        with self.assertRaises(ValueError):
            self.pin.low_information([0]*256)

if __name__ == '__main__': unittest.main()
