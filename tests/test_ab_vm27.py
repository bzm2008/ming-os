"""Contracts for the offline benchmark, without any VM, user session, device or account access."""
import ast
import contextlib
import hashlib
import io
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from PIL import Image, ImageDraw

HERE = Path(__file__).resolve().parents[1] / 'tools/vm27'
sys.path.insert(0, str(HERE))
try:
    import ab_compare as compare
    import ab_guest as guest
    import ab_probe as probe
finally:
    sys.path.pop(0)


def closed(**kwargs):
    row = dict(stage='closed', mapped_ms=120, paint_ms=150, response_low_ms=12, response_ms=30, search_m=1,
               reused=0, resident_before=0, processes=3, pss_kib=23000, cpu_ms=50, read_bytes=8192,
               write_bytes=4096, pss_missing=0, io_missing=0)
    return dict(row, **kwargs)


def report(side, row):
    return dict(pair='one', mode='pilot', side=side, memory_mib=2048, network='none', graphics='std VGA',
                launch_passed=True, iso_sha256=side, source_commit=side, results=dict(apps={'search': [row]}))


class ApplicationBenchmark(unittest.TestCase):
    def test_pin_and_runner(self):
        self.assertFalse(probe.ci_only())
        self.assertEqual(probe.request('pilot 01\n')[1], {'baseline': probe.BASE})
        candidate = '123456 ' + '1'*40 + ' ' + '2'*64 + ' 2100000000'
        self.assertEqual(probe.request('full 09\n' + candidate)[1]['candidate'][3], 2100000000)
        for bad in ('pilot 1', 'full 00\nnot a pin', 'pilot 09\n' + ' '.join(map(str, probe.BASE)),
                    'hour 96\n' + candidate + '\nextra', 'hour 00\n' + candidate + ' junk'):
            with self.assertRaises(RuntimeError):
                probe.request(bad)

    def test_guest_counter_contract(self):
        # Inspect the actual return expression without running the Linux sampler here.
        tree = ast.parse((HERE / 'performance_agent.py').read_bytes())
        func = next(node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == 'counters')
        fields = func.body[-1].value.elts[1].elts
        self.assertEqual(len(fields), len(compare.COUNTERS))
        raw = dict(initial=[2**18]*len(fields), apps={'search': [closed()]})
        self.assertEqual(probe.validated(raw, 'pilot'), raw)
        with self.assertRaises(RuntimeError):
            probe.validated(dict(raw, initial=raw['initial']+[1]), 'pilot')

    def test_unsanitized_and_fabricated_values_fail(self):
        for row in (closed(token='not allowed'), closed(paint_ms=99), closed(response_low_ms=80),
                    closed(cpu_ms=True), closed(gpu_busy_pct=190), closed(processes=0)):
            with self.assertRaises(RuntimeError):
                probe.validate_row(row)
        row = dict(stage='window', error='unreviewed detail')
        probe.validate_row(row)
        self.assertNotIn('unreviewed', json.dumps(row))

    def test_window_owner(self):
        self.assertTrue(guest.owns('music', ['/runtime/electron', '/usr/share/ming-music']))
        self.assertFalse(guest.owns('music', ['/runtime/electron', '/usr/lib/ming-tea/app-chat']))
        self.assertTrue(guest.owns('tea', ['/runtime/electron', '/usr/lib/ming-tea/app-chat']))
        self.assertFalse(guest.owns('tea', ['/runtime/electron', '--type=renderer']))
        self.assertTrue(guest.owns('papyrus', ['/usr/bin/python3', '-m', 'workbench', 'ui']))
        self.assertFalse(guest.owns('papyrus', ['/usr/bin/python3', '-m', 'workbench', 'account']))
        self.assertTrue(guest.owns('migrate', ['/usr/local/bin/ming-backup', '--migrate']))
        self.assertFalse(guest.owns('backup', ['/usr/local/bin/ming-backup', '--migrate']))
        self.assertFalse(guest.owns('video', ['ming-tools', '--page', 'notes']))
        self.assertTrue(guest.owns('checksum', ['python3', '-B', '/usr/share/ming-checksum/app.py']))
        self.assertFalse(guest.owns('checksum', ['python3', '-B', '/tmp/app.py']))
        self.assertEqual(guest.desktop('papyrus'), 'papyrus-workbench.desktop')

    def test_response_control_and_search_crop(self):
        before = Image.new('RGB', (1120, 600), 'white')
        after = before.copy()
        ImageDraw.Draw(after).rectangle((945, 220, 1020, 350), fill='black')
        for app in ('browser', 'tea'):
            self.assertFalse(guest.change(guest.response_region(app, before), guest.response_region(app, after)))
        self.assertTrue(guest.change(guest.response_region('store', before), guest.response_region('store', after)))
        frame = io.BytesIO()
        Image.new('RGB', (264, 40), 'white').save(frame, format='PNG')
        rows = [dict(search_patch=1), dict(search_patch=1)]
        with patch.object(probe, 'read', return_value=frame.getvalue()), patch.object(
                probe.subprocess, 'check_output', side_effect=[b'MINGCALCULATOR', b'ingcalculator', b'text']):
            probe.confirm_search(None, rows)
        self.assertEqual(rows, [dict(search_patch=1, search_ocr=1), dict(search_patch=1)])

    def test_window_paint_and_scroll(self):
        im = Image.new('RGB', (700, 510), 'white')
        self.assertFalse(guest.painted(im))
        sparse = im.copy()
        ImageDraw.Draw(sparse).line([(50, 112), (540, 112)], fill='black')
        self.assertTrue(guest.painted(sparse))
        draw = ImageDraw.Draw(im)
        for i in range(18):
            draw.rectangle((300, 11+i*29, 460+(i*23)%110, 17+i*29), fill=(10, 35, i))
        self.assertTrue(guest.painted(im))
        shifted = im.transform(im.size, Image.Transform.AFFINE, (1, 0, 0, 0, 1, 49))
        self.assertEqual(guest.scroll_delta(im, shifted), 49)
        self.assertEqual(guest.scroll_delta(im, im), 0)
        self.assertEqual(guest.scroll_delta(im, Image.new('RGB', im.size, 'grey')), 0)

    def test_pairing_and_counter_exclusions(self):
        a = report('baseline', closed())
        b = report('candidate', closed(paint_ms=127, search_m=0, pss_missing=2, io_missing=1))
        result = compare.compare(a, b)['apps']['search']['first']
        self.assertEqual(result['compared']['paint_ms']['delta'], -23)
        self.assertTrue({'response_ms', 'read_bytes', 'pss_kib'} <= set(result['unresolved']))
        c = report('candidate', closed(reused=1, resident_before=1))
        self.assertFalse(compare.compare(a, c)['apps']['search']['first']['compared'])
        for bad in (dict(b, pair='two'), dict(b, memory_mib=4096), dict(b, network='user'),
                    dict(b, iso_sha256='baseline'), dict(b, source_commit='baseline')):
            with self.assertRaises(ValueError):
                compare.compare(a, bad)

    def test_readback_reencodes_and_distinguishes_missing_response(self):
        from PIL.PngImagePlugin import PngInfo
        frame = Image.new('RGB', (400, 250), 'white')
        ImageDraw.Draw(frame).rectangle((33, 79, 204, 138), fill='navy')
        info = PngInfo()
        info.add_text('private', 'must not be relayed')
        encoded = io.BytesIO()
        frame.save(encoded, format='PNG', pnginfo=info)
        disk = Mock()
        disk.realpath.side_effect = lambda path: path
        disk.is_file.return_value = True
        disk.is_symlink.return_value = False
        record = dict(initial=[2000000, 990000, 0, 2000, 500, 30, 700000, 33, 0],
                      final=[2000000, 980000, 0, 4000, 900, 32, 710000, 45, 0],
                      elapsed_ms=98534, start_services={}, end_services={}, apps={})
        for name in guest.PRIMARY:
            record['apps'][name] = [closed(screenshot=1, scroll_px=45), closed(scroll_px=45)]
        record['apps']['search'][0]['search_m'] = 0

        def contents(path):
            if path.endswith('/settings.json'):
                return b'{"oobe":{"completed":true}}'
            if path.endswith('/report'):
                return json.dumps(record).encode()
            if path.endswith('.png'):
                return encoded.getvalue()
            raise AssertionError('unexpected path')

        disk.read_file.side_effect = contents
        disk.filesize.side_effect = lambda path: len(contents(path))
        with tempfile.TemporaryDirectory() as scratch, patch.object(
                probe, 'appliance', side_effect=lambda vm, ro: contextlib.nullcontext((disk, {}))):
            vm = SimpleNamespace(ab_check='pilot', memory=2048, evidence=Path(scratch),
                                 report=dict(completed=True, clean_shutdown=True))
            probe.inspect(vm)
            self.assertTrue(vm.report['launch_passed'])
            self.assertFalse(vm.report['response_coverage'])
            self.assertEqual(vm.report['response_unresolved'], ['search'])
            png = vm.evidence / 'search.png'
            self.assertNotIn(b'must not be relayed', png.read_bytes())
            self.assertEqual(vm.report['results']['apps']['search'][0]['png_sha256'],
                             hashlib.sha256(png.read_bytes()).hexdigest())
            record['apps']['browser'] = [dict(stage='window', error='unexpected output')]
            probe.inspect(vm)
            self.assertFalse(vm.report['launch_passed'])
            self.assertEqual(vm.report['unverified_launch'], ['browser'])
            self.assertNotIn('unexpected output', json.dumps(vm.report))
            vm.memory = 4096
            with self.assertRaises(RuntimeError):
                probe.inspect(vm)

    def test_idle_and_services(self):
        data = dict(initial=[2048000, 1024000, 0, 8000, 2000, 32, 900000, 500, 0],
                    idle=[2048000, 1000000, 0, 16000, 2800, 32, 901000, 504, 0], idle_ms=20005)
        self.assertEqual(compare.idle(data)['busy_pct'], 10)
        with self.assertRaises(ValueError):
            compare.idle(dict(data, idle_ms=4000))
        a = dict(service_fields=['cpu_ms', 'pss_kib', 'processes'],
                 results=dict(idle_services={'ming-wm': [10, 5000, 1], 'ming-shell': [50, 30000, 1]}))
        b = dict(results=dict(idle_services={'ming-shell': [22, 23000, 1]}))
        result = compare.session(a, b)['idle_services']
        self.assertEqual(result['not_seen_on_both'], ['ming-wm'])
        self.assertEqual(result['delta']['ming-shell']['pss_kib'], -7000)

    def test_report_inventory_is_bounded(self):
        self.assertEqual(len(set(guest.PRIMARY + guest.OTHER)), 30)
        self.assertEqual(sum(guest.attempts(name, 'full') for name in guest.PRIMARY + guest.OTHER), 57)
        data = dict(apps={}, start_services={'ming-shell': [10, 12000, 1]},
                    xdg=dict(declared=8, eligible=5, missing_or_invalid=0, reviewed={'ming-polkit': 1}))
        self.assertEqual(probe.validated(data, 'full'), data)
        for bad in (dict(data, start_services={'private': [10, 5, 1]}),
                    dict(data, xdg=dict(data['xdg'], reviewed={'unknown': 1})),
                    dict(data, quiet=[[9]*10], endurance=[])):
            with self.assertRaises(RuntimeError):
                probe.validated(bad, 'full')

    def test_hour_continuity_and_growth(self):
        rows = [[36000*i, 2000000, 1200000, 1000, i*4000, i*250, 40, 150000, 800, 1] for i in range(1, 101)]
        self.assertFalse(compare.endurance(rows)['growth_alerts'])
        for item in rows[-10:]:
            item[6] += 25
        self.assertIn('processes', compare.endurance(rows)['growth_alerts'])
        with self.assertRaises(ValueError):
            compare.endurance(rows[:-1])
        rows[10][0] += 20000
        with self.assertRaises(ValueError):
            compare.endurance(rows)


if __name__ == '__main__':
    unittest.main()
