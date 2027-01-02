import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

HERE = Path(__file__).resolve().parents[1] / 'tools/vm27'
sys.path.insert(0, str(HERE))
import tinglan_guest as guest
import tinglan_probe as probe


class ComparisonGates(unittest.TestCase):
    def test_four_field_pin_and_rc3_identity(self):
        run, sha, digest, size = '52129373411', 'a'*40, 'b'*64, '1859129344'
        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, {'CANDIDATE_SHA': sha}):
            media = Path(folder)
            pin = media / 'pin'
            pin.write_text(' '.join((run,sha,digest,size)))
            build = dict(source_commit=sha, iso_sha256=digest, iso_size=int(size), architecture='amd64',
                         version='27.0.0-rc.3', profile='beta-candidate', release_eligible=True,
                         build_id='2700-rc3-'+sha[:12]+'-20261228T120000Z')
            (media / 'build.json').write_text(json.dumps(build))
            mode = probe.MODE.read_text().strip()
            scenario = 'pair' if mode == 'short' else 'tinglan'
            with patch.object(probe, 'PIN', pin):
                result = probe.candidate(media, 2048, mode, scenario)
                self.assertEqual(result['run_id'], run)
                self.assertFalse(result['passed'])
                self.assertFalse(result['production_component_overlay'])
                self.assertEqual(result['network'], 'none')
                for change in (dict(release_eligible=False), dict(release_eligible=1),
                               dict(profile='vm-test'), dict(version='27.0.0-rc.2'),
                               dict(build_id='2700-rc3-'+'c'*12+'-20261228T120000Z'),
                               dict(source_commit='c'*40)):
                    (media / 'build.json').write_text(json.dumps(dict(build, **change)))
                    with self.assertRaises(RuntimeError):
                        probe.candidate(media, 2048, mode, scenario)
                (media / 'build.json').write_text(json.dumps(build))
                with patch.dict(os.environ, {'CANDIDATE_SHA': 'c'*40}), self.assertRaises(RuntimeError):
                    probe.candidate(media, 2048, mode, scenario)

    def test_native_requires_cycles_audio_and_profile(self):
        record = dict(status='passed', opens=20, exits=20, desktop=True, renderer_restricted=True,
                      audio_hda=True, tone_verified=True, reopened_existing_profile=True,
                      observations=25, first_window_ms=200, first_pss_kib=10000, cpu_peak_pct=3,
                      elapsed_s=12, signal_samples=4, left_peak=2000, right_peak=1900)
        self.assertTrue(probe.native_passed(record, 'short'))
        self.assertFalse(probe.native_passed(record, 'hour'))
        for field in ('renderer_restricted', 'tone_verified', 'reopened_existing_profile'):
            self.assertFalse(probe.native_passed(dict(record, **{field:False}), 'short'))
        self.assertFalse(probe.native_passed(dict(record, left_peak=0), 'short'))
        self.assertFalse(probe.native_passed(dict(record, exits=19), 'short'))

    def test_ui_probe_requires_all_fixed_checks(self):
        result = dict(electron_45_4_1=True, profile_saved=True, passed=True, ready_ms=400,
                      decoded_bytes=5000, duration_s=16, elapsed_s=.7, checks=list(guest.CHECKS))
        self.assertTrue(probe.ui_passed(result))
        self.assertFalse(probe.ui_passed(dict(result, checks=result['checks'][:-1])))
        self.assertFalse(probe.ui_passed(dict(result, duration_s=15)))

    def test_read_only_existing_library_track(self):
        with tempfile.TemporaryDirectory() as folder:
            profile = Path(folder)
            directory = profile / 'config/os.ming.Music'
            directory.mkdir(parents=True)
            db = directory / 'music.db'
            tone = profile / 'stereo-test-tinglan.wav'
            with sqlite3.connect(db) as connection:
                connection.execute('CREATE TABLE library_tracks(id TEXT, path TEXT)')
                connection.execute('INSERT INTO library_tracks VALUES(?,?)', ('fixture', str(tone)))
            before = db.read_bytes()
            self.assertEqual(guest.retained_track(profile, tone), 'fixture')
            self.assertEqual(db.read_bytes(), before)
            with self.assertRaises(RuntimeError):
                guest.retained_track(profile, profile / 'missing.wav')

    def test_removal_failure_cannot_claim_guest_completion(self):
        failed = dict(step='prompt', prompt='no-focus', store_state='not-observed', result='failed',
                      request_verified=True, request_claimed=False, auth_requested=False, error='prompt-timeout')
        data = dict(stage='failed', mode='short', scenario='pair', offline=True, failures=['tinglan_removal'],
                    tinglan_removal=failed, tinglan_removed=False, tinglan_data_retained=False)
        self.assertEqual(probe.verify_guest(data, 'short', 'pair'), data)
        self.assertFalse(probe.removal_passed(data, 'tinglan'))
        with self.assertRaises(RuntimeError):
            probe.verify_guest(dict(data, stage='done'), 'short', 'pair')
        with self.assertRaises(RuntimeError):
            probe.validate_removal(dict(failed, result='passed'))
        passed = dict(step='complete', prompt='ready', store_state='succeeded', result='passed',
                      request_verified=True, request_claimed=True, auth_requested=True, exit_code=0)
        probe.validate_removal(passed)
        self.assertTrue(probe.removal_passed(dict(tinglan_removal=passed, tinglan_removed=True,
                                                  tinglan_data_retained=True), 'tinglan'))
        with self.assertRaises(RuntimeError):
            probe.validate_removal(dict(failed, prompt='raw private prompt'))

    def test_root_journal_keeps_only_fixed_states(self):
        filesystem = Mock()
        filesystem.is_file.return_value = True
        filesystem.realpath.side_effect = lambda name: name
        filesystem.statns.return_value = {'st_uid': 0}
        filesystem.filesize.return_value = 1800
        rows = [dict(app_id='ming-music', provider='debian-apt', action='remove', state=state,
                     request_id='private-id', detail='private-detail') for state in probe.ROOT_STATES]
        filesystem.read_file.return_value = b'\n'.join(json.dumps(row).encode() for row in rows)
        self.assertEqual(probe.removal_journal(filesystem, 'ming-music', 'debian-apt'),
                         {'states': list(probe.ROOT_STATES), 'confirmed': True})
        rows[-1]['state'] = 'unrecognized private string'
        filesystem.read_file.return_value = b'\n'.join(json.dumps(row).encode() for row in rows)
        result = probe.removal_journal(filesystem, 'ming-music', 'debian-apt')
        self.assertEqual(result['states'][-1], 'other')
        self.assertFalse(result['confirmed'])

    def test_unpublished_client_list_never_counts_as_a_window(self):
        import subprocess
        process=Mock(pid=27)
        process.poll.return_value = None
        state={}
        failure=subprocess.CalledProcessError(1, ['wmctrl','-lpGx'])
        with patch.object(guest, 'window', side_effect=[failure, None, '0x102']), \
                patch.object(guest.time,'sleep'), patch.object(guest.time,'monotonic',side_effect=[1,2,3,4]):
            self.assertEqual(guest.await_window(process,0,state),'0x102')
        self.assertTrue(state['pending_client_list'])
        self.assertEqual(state['first_window_ms'],4000)
        process.poll.return_value=1
        with self.assertRaises(RuntimeError):
            guest.await_window(process,0,{})
        with self.assertRaises(RuntimeError):
            probe.verify_guest(dict(stage='failed', mode='hour', scenario='tinglan',
                             tinglan=dict(status='cycles',failure_type='/arbitrary/path')),'hour','tinglan')

    def test_guest_report_exports_no_paths_or_arbitrary_text(self):
        data = dict(stage='done', mode='short', scenario='pair', offline=True,
                    tinglan=dict(status='audio', opens=20), ui=dict(checks=['ready']), coexistence={})
        self.assertEqual(probe.verify_guest(data, 'short', 'pair'), data)
        for altered in (dict(data, secret='unexpected'), dict(data, tinglan=dict(status='/guest/path')),
                        dict(data, tinglan=dict(status='audio', opens=float('nan'))),
                        dict(data, ui=dict(checks=['untrusted string'])), dict(data, scenario='coco')):
            with self.assertRaises(RuntimeError):
                probe.verify_guest(altered, 'short', 'pair')


if __name__ == '__main__':
    unittest.main()
