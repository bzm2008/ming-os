"""Synthetic device, clock and player fixtures; no sound assets or host audio."""
from pathlib import Path
import os
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from ming_shell import hotkeys27, notify_model, sounds27


def pulse(level=40, muted=False):
    return {'ok': True, 'available': True, 'muted': muted, 'level': level,
            'backend': 'pactl', 'sink': 'synthetic_output', 'device': '7'}


class SystemSounds(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.runtime = Path(directory.name).resolve()
        self.settings = {}
        self.state = pulse()
        self.player = Mock(return_value=True)
        self.sleep = Mock()
        self.engine = sounds27.SoundEngine(preferences=lambda: self.settings, output=lambda: self.state,
                                            runtime=lambda: self.runtime, session=lambda: 'synthetic-session-1',
                                            player=self.player, sleep=self.sleep)
        # Actual WAV bytes belong to the separate original audio and virtual-output test workflow.
        self.engine._asset = Mock(return_value=(Path('/fixed/synthetic.wav'), 0.25))

    def test_default_route_and_no_volume_override(self):
        self.assertEqual({'event': 'test', 'ok': True, 'status': 'played'}, self.engine.play('test'))
        command, timeout = self.player.call_args[0]
        self.assertEqual('paplay', command[0])
        self.assertIn('--device=synthetic_output', command)
        self.assertIn('--property=media.role=event', command)
        self.assertFalse(any(arg.startswith('--volume') for arg in command))
        self.assertEqual('/fixed/synthetic.wav', command[-1])
        self.assertLessEqual(timeout, 8)

    def test_native_pipewire_default_without_pulse(self):
        self.state = dict(pulse(), backend='wpctl', device='42')
        self.assertEqual('played', self.engine.play('test')['status'])
        self.assertEqual(['pw-play', '--target=42', '/fixed/synthetic.wav'], self.player.call_args[0][0])

    def test_disabled_dnd_schedule_zero_mute_and_missing_output(self):
        self.settings = {'audio': {'system_sounds': False}}
        for cue in ('test', 'volume', 'notify', 'warning'):
            self.assertEqual('disabled', self.engine.play(cue)['status'])
        self.settings = {'notifications': {'dnd': True}}
        self.assertEqual('dnd', self.engine.play('warning')['status'])
        now = time.localtime()
        minute = now.tm_hour * 60 + now.tm_min

        def clock(value):
            return '%02d:%02d' % divmod(value % 1440, 60)

        self.settings = {'notifications': {'dnd_schedule': [clock(minute-1) + '-' + clock(minute+1)]}}
        self.assertEqual('dnd', self.engine.play('test')['status'])
        self.settings = {}
        for state in (pulse(muted=True), pulse(level=0)):
            self.state = state
            self.assertEqual('muted', self.engine.play('volume')['status'])
        self.state = {'ok': False, 'available': False}
        self.assertEqual('no-output', self.engine.play('test')['status'])
        self.player.assert_not_called()

    def test_optional_events_are_independent_opt_in_and_rechecked(self):
        expected = {
            'screenshot': 'sound_screenshot',
            'storage-ready': 'sound_storage_ready',
            'storage-ejected': 'sound_storage_ejected',
            'task-complete': 'sound_task_complete',
        }
        self.assertEqual(expected, sounds27.OPTIONAL_EVENTS)
        for event, setting in expected.items():
            self.settings = {}
            self.assertEqual('event-disabled', self.engine.play(event)['status'])
            self.settings = {'audio': {setting: 'true'}}
            self.assertEqual('event-disabled', self.engine.play(event)['status'])
            self.settings = {'audio': {setting: True}}
            for other in expected:
                result = self.engine.play(other)
                self.assertEqual('played' if other == event else 'event-disabled', result['status'])
            self.settings['audio']['system_sounds'] = False
            self.assertEqual('disabled', self.engine.play(event)['status'])
        self.settings = {'audio': {'sound_screenshot': True}, 'notifications': {'dnd': True}}
        self.assertEqual('dnd', self.engine.play('screenshot')['status'])
        self.settings['notifications']['dnd'] = False
        self.state = pulse(muted=True)
        self.assertEqual('muted', self.engine.play('screenshot')['status'])
        self.state = pulse()
        self.engine.preferences = Mock(side_effect=[
            {'audio': {'sound_screenshot': True}}, {'audio': {'sound_screenshot': False}}])
        self.assertEqual('event-disabled', self.engine.play('screenshot')['status'])

    def test_long_login_holds_cross_process_lock_for_notifications_and_volume(self):
        # The lock models actual running 1.93 second playback. It is shared by
        # application processes; a final volume cue retries then yields.
        self.settings = {'audio': {'sound_task_complete': True}}
        fd = self.engine._locked(self.engine._directory())
        try:
            for event in ('notify', 'warning', 'task-complete', 'volume'):
                self.assertEqual('busy', self.engine.play(event)['status'])
            self.player.assert_not_called()
            self.assertEqual(5, self.sleep.call_count)
        finally:
            os.close(fd)
        self.assertEqual('played', self.engine.play('login')['status'])
        self.assertEqual('already-played', self.engine.play('login')['status'])

    def test_login_claim_survives_new_engine_and_skipped_login(self):
        self.assertEqual('played', self.engine.play('login')['status'])
        other = sounds27.SoundEngine(preferences=lambda: {}, output=lambda: pulse(),
                                    runtime=lambda: self.runtime, session=lambda: 'synthetic-session-1',
                                    player=self.player, sleep=self.sleep)
        other._asset = self.engine._asset
        self.assertEqual('already-played', other.play('login')['status'])
        self.engine.session = lambda: 'synthetic-session-2'
        self.settings = {'audio': {'system_sounds': False}}
        self.assertEqual('disabled', self.engine.play('login')['status'])
        self.settings = {}
        self.assertEqual('already-played', self.engine.play('login')['status'])
        self.player.assert_called_once()

    def test_login_retries_only_unavailable_route(self):
        self.engine.output = Mock(side_effect=[{'ok': False}, pulse(), pulse()])
        self.assertEqual('played', self.engine.play('login')['status'])
        self.sleep.assert_called_once_with(0.25)
        self.player.assert_called_once()
        self.engine.session = lambda: 'synthetic-session-3'
        self.engine.output = Mock(return_value=pulse(muted=True))
        self.sleep.reset_mock()
        self.assertEqual('muted', self.engine.play('login')['status'])
        self.sleep.assert_not_called()

    def test_login_session_fallback_requires_local_active_graphical_user(self):
        class Result:
            stdout = 'Id=c7\nActive=yes\nRemote=no\nType=x11\nClass=user\n'

        with patch.dict(os.environ, {'XDG_SESSION_ID': ''}), patch.object(sounds27.subprocess, 'run', return_value=Result()):
            self.assertEqual('c7', sounds27.login_session())
            Result.stdout = Result.stdout.replace('Active=yes', 'Active=no')
            self.assertIsNone(sounds27.login_session())
            Result.stdout = Result.stdout.replace('Active=no', 'Active=yes').replace('Remote=no', 'Remote=yes')
            self.assertIsNone(sounds27.login_session())

    def test_busy_lock_and_unavailable_asset_are_not_played(self):
        fd = self.engine._locked(self.engine._directory())
        try:
            self.assertEqual('busy', self.engine.play('notify')['status'])
            self.player.assert_not_called()
        finally:
            os.close(fd)
        self.engine._asset.return_value = (None, None)
        self.assertEqual('asset-unavailable', self.engine.play('test')['status'])
        self.assertEqual('invalid-event', self.engine.play('../../unknown')['status'])
        self.player.assert_not_called()

    def test_failed_player_is_explicit_and_lock_released(self):
        self.player.return_value = False
        self.assertEqual('playback-failed', self.engine.play('test')['status'])
        self.player.return_value = True
        self.assertEqual('played', self.engine.play('test')['status'])

    def test_current_policy_and_output_are_rechecked(self):
        self.engine.preferences = Mock(side_effect=[{}, {'audio': {'system_sounds': False}}])
        self.assertEqual('disabled', self.engine.play('notify')['status'])
        self.player.assert_not_called()
        self.engine.preferences = lambda: {}
        self.engine.output = Mock(side_effect=[pulse(), pulse(muted=True)])
        self.assertEqual('muted', self.engine.play('login')['status'])
        self.player.assert_not_called()


class CueDispatch(unittest.TestCase):
    def test_rapid_volume_and_warning_notifications_coalesce(self):
        observed = []
        done = threading.Event()

        class Engine:
            def runtime(self):
                return object()

            def play(self, event):
                observed.append(event)
                done.set()

        dispatch = sounds27.CueDispatcher(Engine())
        for _ in range(10):
            self.assertTrue(dispatch.schedule('volume'))
        self.assertTrue(done.wait(2))
        self.assertEqual(['volume'], observed)
        done.clear()
        dispatch.schedule('notify')
        dispatch.schedule('warning')
        dispatch.schedule('notify')
        self.assertTrue(done.wait(2))
        self.assertEqual(['volume', 'warning'], observed)

    def test_delayed_optional_and_volume_feedback_is_not_replayed_after_long_login(self):
        playing = threading.Event()
        release = threading.Event()
        observed = []
        class Engine:
            def runtime(self):
                return object()
            def play(self, event):
                observed.append(event)
                if event == 'login':
                    playing.set()
                    release.wait(3)
        dispatch = sounds27.CueDispatcher(Engine())
        self.assertTrue(dispatch.schedule('login'))
        self.assertTrue(playing.wait(1))
        dispatch.schedule('volume')
        dispatch.schedule('screenshot')
        # These are now stale after the login cue occupied the single worker.
        time.sleep(sounds27.MAX_FEEDBACK_LATENCY + sounds27.VOLUME_DELAY + .1)
        release.set()
        deadline=time.monotonic()+2
        while dispatch.worker is not None and time.monotonic()<deadline:
            time.sleep(.01)
        self.assertIsNone(dispatch.worker)
        self.assertEqual(['login'], observed)

    def test_notification_policy_respects_dedup_suppression_and_critical(self):
        model = notify_model.NotificationModel()

        def send(summary, hints):
            return model.notify('Synthetic', 0, '', summary, 'body', [], hints, 5000)

        decision = send('ordinary', {})
        self.assertEqual('notify', sounds27.cue_for_notification(decision, {}))
        self.assertIsNone(sounds27.cue_for_notification(decision, {'suppress-sound': True}))
        self.assertEqual('notify', sounds27.cue_for_notification(decision, {'sound-file': '/untrusted'}))
        self.assertIsNone(sounds27.cue_for_notification(send('ordinary', {}), {}))
        warning = send('warning', {'urgency': 2})
        self.assertEqual('warning', sounds27.cue_for_notification(warning, {'urgency': 2}))
        model.set_dnd(True)
        self.assertIsNone(sounds27.cue_for_notification(send('quiet', {}), {}))

    def test_media_keys_only_request_after_final_volume_update(self):
        media = hotkeys27.MediaKeys(lambda *_: None, Mock())
        media._start = Mock()
        media.pending.append(('volume-up', 1))
        with patch.object(sounds27, 'play_async') as play:
            media._finish('volume', pulse())
            play.assert_not_called()
            media.pending.clear()
            media._finish('volume', pulse())
            play.assert_called_once_with('volume')
            play.reset_mock()
            media._finish('volume', pulse(muted=True))
            play.assert_not_called()
            media._finish('brightness', {'ok': False})
            play.assert_called_once_with('warning')


if __name__ == '__main__':
    unittest.main()
