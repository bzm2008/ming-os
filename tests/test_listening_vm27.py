import copy
import io
import json
from pathlib import Path
import sys
import tarfile
import unittest
from unittest.mock import patch

from PIL import Image, PngImagePlugin

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tools/vm27'))
import ab_probe
import listening_guest as guest
import listening_probe as probe


def archive(items):
    output = io.BytesIO()
    with tarfile.open(fileobj=output, mode='w:xz') as tar:
        for name, data in items:
            entry = tarfile.TarInfo(name)
            if data is None:
                entry.type = tarfile.SYMTYPE
                entry.linkname = '/etc/passwd'
                tar.addfile(entry)
            else:
                entry.size = len(data)
                tar.addfile(entry, io.BytesIO(data))
    return output.getvalue()


def launch_data():
    data = dict(stage='complete', failures={}, **dict.fromkeys(probe.FLAGS, True))
    for key in probe.CYCLES:
        data[key] = dict(window_ms=1700, pss_kib=52000, pss_processes=3, processes=5, renderers=1,
                         restricted=True, partial_pss=True, drained=True, zero_exit=True, cpu_tenths_pct=187,
                         gio_pid_verified=True,runtime_inode=True,window_verified=True,argv_exact=False,argv_flattened=True)
    data['play'].update(signal_samples=3, left_peak=1000, right_peak=1200)
    return data


def report(label):
    raw = dict(ok=True, synthetic=True, muted=True, electron='45.4.1')
    if label == 'local':
        raw.update(checks=list(probe.native.CHECKS), readyMs=2345, audio=dict(duration=16, elapsed=.42, decoded=4096),
                   saved=dict(theme='dark', scale=200, queue=5, history=2))
    else:
        raw.update(checks=list(guest.PROVIDERS), decodedBytes=2048, logout=3, nativeDialogs='simulated')
    return raw


class Listening(unittest.TestCase):
    def test_exact_release_only(self):
        sha = guest.COMMIT
        build = dict(iso_sha256='a'*64, source_commit=sha, iso_size=1872930816, version='27.0.0',
                     profile='release-candidate', architecture='amd64', xiahai_included=False,
                     release_eligible=True, build_id='2700-release-' + sha[:12] + '-20261229T150000Z')
        text = '52511111111 ' + sha + ' ' + 'a'*64 + ' 1872930816'
        self.assertEqual(probe.pin(text + '\n', build)['source_commit'], sha)
        for request in (text + ' extra', text + '\n' + text, text[:-1], text.replace('a'*64, 'b'*64)):
            with self.assertRaises(RuntimeError):
                probe.pin(request, build)
        for change in (dict(profile='vm-test'), dict(architecture='arm64'), dict(iso_size=True),
                       dict(release_eligible=False), dict(version='27.0.0-rc.3')):
            with self.assertRaises(RuntimeError):
                probe.pin(text, dict(build, **change))
        with self.assertRaises(RuntimeError):
            probe.pin(text.replace(sha, 'b'*40), dict(build, source_commit='b'*40,
                      build_id='2700-release-' + 'b'*12 + '-20261229T150000Z'))

    def test_gio_process_identity_is_exact_even_with_chromium_switch_order_and_padding(self):
        expected = [b'/opt/electron', b'/usr/share/ming-music', b'--class=ming-music', b'/data/tone.wav', b'']
        raw = b'\0'.join(expected)
        self.assertTrue(guest.same_arguments(raw, expected))
        self.assertTrue(guest.same_arguments(raw + b'\0', expected))
        self.assertTrue(guest.same_arguments(b'\0'.join([expected[0],expected[2],expected[1],*expected[3:]]), expected))
        for bad in (raw[:-1], raw + b'--unsafe\0', raw.replace(b'ming-music',b'ming-tea'),
                    raw.replace(b'/data/tone.wav',b''), raw.replace(b'\0--class',b'\0\0--class')):
            self.assertFalse(guest.same_arguments(bad, expected))

    def test_real_pid_visible_painted_application_required(self):
        import types
        from unittest.mock import MagicMock
        import ab_guest
        X=types.SimpleNamespace(IsViewable=2,AnyPropertyType=0)
        xlib=types.SimpleNamespace(X=X,error=types.SimpleNamespace(XError=OSError))
        w=MagicMock()
        screen=MagicMock()
        screen.display.create_resource_object.return_value=w
        owner=[42]
        screen.ids.side_effect=lambda win,key: [37] if key=='CLIENT_LIST' else owner
        w.get_attributes.return_value.map_state=2
        w.get_geometry.return_value=types.SimpleNamespace(width=1024,height=700)
        w.get_full_property.return_value=types.SimpleNamespace(value='听岚音乐'.encode(),format=8)
        w.get_wm_class.return_value=('app','Ming-Music')
        with patch.dict(sys.modules,{'Xlib':xlib}), patch.object(ab_guest,'painted',return_value=True) as paint:
            self.assertEqual(guest.music_frame(screen,42,{}),hex(37))
            self.assertIsNone(guest.music_frame(screen,43,{}))
            paint.return_value=False
            self.assertIsNone(guest.music_frame(screen,42,{}))
            paint.return_value=True
            w.get_attributes.return_value.map_state=0
            self.assertIsNone(guest.music_frame(screen,42,{}))
            w.get_attributes.return_value.map_state=2
            w.get_geometry.return_value.width=80
            self.assertIsNone(guest.music_frame(screen,42,{}))
            w.get_geometry.return_value.width=600
            w.get_wm_class.return_value=('another','app')
            w.get_full_property.return_value.value=b'Other'
            self.assertIsNone(guest.music_frame(screen,42,{}))

    def test_gio_runtime_and_window_are_all_required_when_process_title_changes(self):
        args=[b'/usr/bin/electron',b'/usr/share/ming-music',b'--class=ming-music',b'']
        fields=dict.fromkeys(('gio_bound','same_uid','adopted','main_in_session','same_inode','profile_secure',
            'x11_pid','x11_visible','x11_bounds','x11_title','x11_class','x11_painted','pid_bound','session_member'),True)
        for text in (b'\0'.join(args),b' '.join(args[:-1])+b'\0',b'Application name\0'):
            valid=dict(fields,**guest.identify_title(text,args))
            self.assertTrue(guest.bound_application(valid))
            for key in fields:
                self.assertFalse(guest.bound_application(dict(valid,**{key:False})),key)
        for bad in (b'',b'other\0program\0',b'app --type=renderer\0',b'app --no-sandbox\0'):
            self.assertFalse(guest.bound_application(dict(fields,**guest.identify_title(bad,args))))

    def test_startup_failure_classification_does_not_export_application_output(self):
        observed=guest.classified(b"FATAL: gpu launch failed. /private/binary --secret TOKEN")
        self.assertEqual(observed, {"log_fatal":True,"log_gpu":True,"log_stderr":True})
        self.assertEqual(guest.classified(b""),{})
        self.assertTrue(all(key in guest.TRACE for key in observed))
        self.assertNotIn("TOKEN",json.dumps(observed))

    def test_closed_mode_dispatch(self):
        vm = type('Fake', (), {'ab_check': 'listening'})()
        with patch.object(probe, 'exercise_listening') as fn:
            ab_probe.exercise_apps(vm, 'synthetic')
            fn.assert_called_once_with(vm, 'synthetic')
        with self.assertRaises(RuntimeError):
            guest.isolation()

    def test_product_and_real_qa_archive(self):
        hashes = probe.manifest()
        inputs = {}
        for name, digest in hashes['source'].items():
            path = ROOT / ('tools/iso27-apps/build-music' if name == 'build-music' else 'apps/ming-music/' + name)
            data = path.read_bytes()
            if name == 'ming/README.md':
                # The archived integration18 test remains tied to its exact
                # historical packaged README, not a later source-only note.
                historical = (ROOT / 'tools/qa/listen-vm27/readme-integration18.md').read_bytes()
                self.assertEqual(probe.sha(historical), digest)
                old_note = '验证使用自有 HTTPS 合成服务，尚未对真实部署进行互操作验收。'.encode()
                new_note = ('已在自有 HTTPS 合成服务及隔离的真实 Jellyfin 10.11.5 服务中验证；'
                            '实际曲库仅含测试用无旋律信号，未验证用户的线上部署或商业平台。'
                            '见[隔离互操作回执](https://github.com/bzm2008/ming-os/actions/runs/52549012018)。').encode()
                self.assertEqual(historical.count(old_note), 1)
                self.assertEqual(data, historical.replace(old_note, new_note, 1))
                data = historical
            self.assertEqual(probe.sha(data), digest, name)
            inputs['source/' + name] = data
        actual = probe.packaged_tests(archive(inputs.items()), hashes['source'])
        self.assertEqual(set(actual), set(guest.TESTS))
        self.assertEqual(len(hashes['core']), 17)
        launcher = inputs['source/build-music'].split(b"<<'LAUNCH'\n")[1].split(b'\nLAUNCH\n')[0] + b'\n'
        self.assertEqual(probe.sha(launcher), hashes['launcher'])
        self.assertIn(b"listen(0,'127.0.0.1'", actual['synthetic.cjs'])
        for test in guest.TESTS[:2]:
            self.assertIn(b"require('../main.cjs')", actual[test])

    def test_reject_changed_missing_duplicate_and_link_members(self):
        entries = [('source/ming/test/' + name, name.encode()) for name in guest.TESTS]
        expected = {name[7:]: probe.sha(data) for name, data in entries}
        self.assertEqual(len(probe.packaged_tests(archive(entries), expected)), 4)
        for invalid in (entries[1:], entries + entries[:1], [(entries[0][0], b'changed')] + entries[1:],
                        [(entries[0][0], None)] + entries[1:], entries + [('source/../test.cjs', b'test')],
                        entries + [('source/ming/extra.cjs', b'test')]):
            with self.assertRaises(RuntimeError):
                probe.packaged_tests(archive(invalid), expected)

    def test_complete_desktop_cycles_sandbox_signal_and_clean_exit(self):
        data = launch_data()
        self.assertTrue(probe.desktop(data))
        for key in probe.CYCLES:
            for field, bad in (('window_ms', 0), ('pss_kib', 0), ('restricted', False), ('renderers', 0),
                               ('drained', False), ('zero_exit', False), ('partial_pss', False),('runtime_inode',False),
                               ('gio_pid_verified',False),('window_verified',False)):
                changed = copy.deepcopy(data)
                changed[key][field] = bad
                self.assertFalse(probe.desktop(changed))
        for field in ('signal_samples', 'left_peak', 'right_peak'):
            changed = copy.deepcopy(data)
            changed['play'][field] = 0
            self.assertFalse(probe.desktop(changed))
        self.assertFalse(probe.desktop(dict(data, failures={'play': 'TimeoutError'})))
        self.assertFalse(probe.desktop(dict(data, warm={})))
        for bad in (dict(data, error='private'), dict(data, failures={'private': 'Error'}),
                    dict(data, play={'private': 1}), dict(data, warm={'window_ms': True})):
            with self.assertRaises(RuntimeError):
                probe.desktop(bad)

    def test_both_ui_receipts_and_redaction(self):
        for label, length in (('local', 24), ('providers', 39)):
            raw = report(label)
            self.assertEqual(len(raw['checks']), length)
            self.assertTrue(probe.ui(label, raw, True)['passed'])
            self.assertFalse(probe.ui(label, raw, False)['passed'])
            for flag in ('ok', 'muted', 'synthetic'):
                self.assertFalse(probe.ui(label, dict(raw, **{flag: False}), True)['passed'])
            partial = probe.ui(label, dict(raw, checks=raw['checks'][:6], error='private', token='private'), True)
            self.assertFalse(partial['passed'])
            self.assertEqual(partial['next_step'], raw['checks'][6])
            self.assertNotIn('private', json.dumps(partial))
            with self.assertRaises(RuntimeError):
                probe.ui(label, dict(raw, checks=raw['checks'] + ['private']), True)
        raw = report('providers')
        self.assertEqual(raw['checks'].count('address'), 3)
        for change in (dict(decodedBytes=0), dict(logout=2), dict(nativeDialogs='real')):
            self.assertFalse(probe.ui('providers', dict(raw, **change), True)['passed'])
        with self.assertRaises(RuntimeError):
            probe.ui('providers', dict(raw, checks=list(dict.fromkeys(raw['checks']))), True)
        for change in (dict(saved={}), dict(audio={}), dict(readyMs=True)):
            self.assertFalse(probe.ui('local', dict(report('local'), **change), True)['passed'])

    def test_only_painted_application_frames_strip_metadata(self):
        def png(size, painted):
            image = Image.new('RGB', size, 'white')
            if painted:
                image.paste('black', (60, 130, 160, 230))
            metadata = PngImagePlugin.PngInfo()
            metadata.add_text('Comment', 'private')
            raw = io.BytesIO()
            image.save(raw, 'PNG', pnginfo=metadata)
            return raw.getvalue()
        self.assertEqual(Image.open(io.BytesIO(probe.frame(png((390, 585), True)))).info, {})
        for img in (png((1280, 800), True), png((390, 585), False)):
            with self.assertRaises(RuntimeError):
                probe.frame(img)


if __name__ == '__main__':
    unittest.main()
