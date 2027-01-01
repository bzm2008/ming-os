"""Small user-session system cues. No daemon, no device/volume modification.

Only the nine installed, fixed PCM WAV assets can be played. Normal desktop callers
schedule asynchronously; the CLI waits and emits a small JSON result for QA.
"""
import argparse
import errno
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import threading
import time
import wave

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from ming_shell import levels27, notify_model, oobe_launch
else:
    from . import levels27, notify_model, oobe_launch


ASSETS = Path('/usr/share/sounds/ming')
OPTIONAL_EVENTS = {
    'screenshot': 'sound_screenshot',
    'storage-ready': 'sound_storage_ready',
    'storage-ejected': 'sound_storage_ejected',
    'task-complete': 'sound_task_complete',
}
EVENTS = ('login', 'notify', 'warning', 'volume', 'test') + tuple(OPTIONAL_EVENTS)
# Routine feedback should not arrive seconds after a longer welcome or alert.
MAX_FEEDBACK_LATENCY = 0.65
VOLUME_DELAY = 0.24
NOTIFY_DELAY = 0.09
LOGIN_RETRIES = (0, 0.25, 0.5, 0.75, 0.75)


def read_preferences():
    try:
        with open(oobe_launch.settings_path(), encoding='utf-8') as stream:
            text = stream.read(1024 * 1024 + 1)
        if len(text) > 1024 * 1024:
            return None
        data = json.loads(text)
        return data if isinstance(data, dict) else None
    except FileNotFoundError:
        return {}
    except (OSError, ValueError):
        return None


def preference_status(data, event=None):
    if data is None:
        return 'settings-unavailable'
    audio = data.get('audio', {})
    if not isinstance(audio, dict) or audio.get('system_sounds', True) is not True:
        return 'disabled'
    notifications = data.get('notifications', {})
    if not isinstance(notifications, dict):
        return 'settings-unavailable'
    schedule = notifications.get('dnd_schedule', [])
    if notify_model.dnd_active(notifications.get('dnd') is True, schedule if isinstance(schedule, list) else []):
        return 'dnd'
    if event in OPTIONAL_EVENTS and audio.get(OPTIONAL_EVENTS[event], False) is not True:
        return 'event-disabled'
    return ''


def runtime_root():
    root = os.environ.get('XDG_RUNTIME_DIR')
    if not root or not os.path.isabs(root):
        return None
    path = Path(root)
    try:
        info = path.stat()
        if path.resolve() != path or not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o022:
            return None
    except (OSError, RuntimeError, ValueError):
        return None
    return path


def login_session():
    # LightDM/PAM provides the graphical login identity. Replacing ming-shell
    # keeps this ID; a new login gets a new ID. No guessed PID/boot-only marker.
    value = os.environ.get('XDG_SESSION_ID', '')
    if re.fullmatch(r'[A-Za-z0-9_.:-]{1,80}', value):
        return value
    try:
        result = subprocess.run(['loginctl', 'show-session', 'auto', '-p', 'Id', '-p', 'Active',
                                 '-p', 'Remote', '-p', 'Type', '-p', 'Class'], stdin=subprocess.DEVNULL,
                                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=1.5,
                                universal_newlines=True, check=True)
        properties = dict(line.split('=', 1) for line in result.stdout.splitlines() if '=' in line)
        value = properties.get('Id', '')
        if (properties.get('Active') == 'yes' and properties.get('Remote') == 'no'
                and properties.get('Type') in ('x11', 'wayland') and properties.get('Class') == 'user'
                and re.fullmatch(r'[A-Za-z0-9_.:-]{1,80}', value)):
            return value
    except (OSError, ValueError, subprocess.SubprocessError):
        pass
    return None


def default_output():
    return levels27.read_control('volume')


def run_player(command, timeout):
    result = subprocess.run(command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL, timeout=timeout, check=False)
    return result.returncode == 0


def cue_for_notification(decision, hints):
    if not decision.show or decision.reason != notify_model.REASON_NEW or decision.notification is None:
        return None
    if notify_model.parse_hints(hints).get('suppress_sound'):
        return None
    return 'warning' if decision.notification.urgency >= notify_model.URGENCY_CRITICAL else 'notify'


def cue_for_volume(result):
    return bool(result and result.get('ok') and result.get('available') and not result.get('muted')
                and isinstance(result.get('level'), (int, float)) and result['level'] > 0)


class SoundEngine:
    def __init__(self, assets=ASSETS, preferences=read_preferences, output=default_output,
                 runtime=runtime_root, session=login_session, player=run_player, sleep=time.sleep):
        self.assets = Path(assets)
        self.preferences = preferences
        self.output = output
        self.runtime = runtime
        self.session = session
        self.player = player
        self.sleep = sleep

    @staticmethod
    def result(event, status):
        return {'event': event, 'ok': status == 'played', 'status': status}

    def _directory(self):
        root = self.runtime()
        if root is None or os.getuid() != os.geteuid():
            return None
        directory = Path(root) / 'ming-sounds'
        try:
            directory.mkdir(mode=0o700, exist_ok=True)
            info = directory.lstat()
            if (directory.resolve() != directory or not stat.S_ISDIR(info.st_mode)
                    or info.st_uid != os.getuid() or info.st_mode & 0o077):
                return None
        except (OSError, RuntimeError, ValueError):
            return None
        return directory

    @staticmethod
    def _claim_login(directory, identity):
        marker = directory / ('login-' + hashlib.sha256(identity.encode()).hexdigest())
        try:
            # Mark the session even when muted/disabled. A shell restart must
            # never turn a skipped login cue into a new welcome later.
            fd = os.open(str(marker), os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
            os.close(fd)
            return 'claimed'
        except FileExistsError:
            return 'already-played'
        except OSError:
            return 'runtime-unavailable'

    def _locked(self, directory):
        fd = os.open(str(directory / 'play.lock'), os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
                raise OSError(errno.EPERM, 'invalid sound lock')
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return fd
        except OSError:
            os.close(fd)
            raise

    def _asset(self, event):
        path = self.assets / (event + '.wav')
        try:
            info = path.lstat()
            if not stat.S_ISREG(info.st_mode) or info.st_size > 4 * 1024 * 1024:
                return None, None
            with wave.open(str(path), 'rb') as audio:
                rate = audio.getframerate()
                duration = audio.getnframes() / rate
                if audio.getcomptype() != 'NONE' or not 0 < duration <= 6:
                    return None, None
            return path, duration
        except (OSError, ValueError, EOFError, wave.Error, ZeroDivisionError):
            return None, None

    def _route(self):
        try:
            status = self.output()
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
            return 'no-output', None
        if not status or status.get('available') is not True or status.get('ok') is not True:
            return 'no-output', None
        level = status.get('level')
        if not isinstance(level, (int, float)) or not status.get('sink'):
            return 'no-output', None
        if status.get('muted') or level <= 0:
            return 'muted', None
        if status.get('backend') == 'pactl':
            # Bind the stream to this verified current default. No volume
            # override; the user's actual sink volume and mute stay in effect.
            return '', ['paplay', '--device=' + status['sink'], '--client-name=Ming OS',
                        '--stream-name=Ming system sounds', '--property=media.role=event']
        if status.get('backend') == 'wpctl' and re.fullmatch(r'\d+', str(status.get('device', ''))):
            return '', ['pw-play', '--target=' + str(status['device'])]
        return 'no-output', None

    def play(self, event):
        if event not in EVENTS:
            return self.result(event, 'invalid-event')
        directory = self._directory()
        if directory is None:
            return self.result(event, 'runtime-unavailable')
        if event == 'login':
            identity = self.session()
            if not identity:
                return self.result(event, 'no-login-session')
            claimed = self._claim_login(directory, identity)
            if claimed != 'claimed':
                return self.result(event, claimed)
        reason = preference_status(self.preferences(), event)
        if reason:
            return self.result(event, reason)
        asset, duration = self._asset(event)
        if asset is None:
            return self.result(event, 'asset-unavailable')
        # A new desktop can be ready before PipeWire/Pulse. Retry only a
        # genuinely unavailable default output, never muted or DND decisions.
        if event == 'login':
            route_reason = 'no-output'
            for delay in LOGIN_RETRIES:
                if delay:
                    self.sleep(delay)
                reason = preference_status(self.preferences(), event)
                if reason:
                    return self.result(event, reason)
                route_reason, _ = self._route()
                if route_reason != 'no-output':
                    break
            if route_reason:
                return self.result(event, route_reason)
        try:
            fd = self._locked(directory)
        except BlockingIOError:
            # Prevent concurrent shell/settings or notification streams. For
            # a final volume cue, wait briefly for an existing short cue.
            if event == 'volume':
                for _ in range(5):
                    self.sleep(0.06)
                    try:
                        fd = self._locked(directory)
                        break
                    except BlockingIOError:
                        continue
                    except OSError:
                        return self.result(event, 'runtime-unavailable')
                else:
                    return self.result(event, 'busy')
            else:
                return self.result(event, 'busy')
        except OSError:
            return self.result(event, 'runtime-unavailable')
        try:
            # Re-read policy and route immediately before the actual play.
            reason = preference_status(self.preferences(), event)
            if reason:
                return self.result(event, reason)
            reason, command = self._route()
            if reason:
                return self.result(event, reason)
            try:
                ok = self.player(command + [str(asset)], min(8, duration + 2))
            except (OSError, ValueError, subprocess.SubprocessError):
                ok = False
            return self.result(event, 'played' if ok else 'playback-failed')
        finally:
            os.close(fd)


class CueDispatcher:
    """An on-demand worker coalesces repeated events without retaining a daemon."""
    def __init__(self, engine=None):
        self.engine = engine or SoundEngine()
        self.condition = threading.Condition()
        self.pending = {}
        self.worker = None

    def schedule(self, event):
        if event not in EVENTS:
            return False
        # No host runtime means no desktop playback; no persistent worker or
        # filesystem state is created simply by importing the module.
        if self.engine.runtime() is None:
            return False
        delay = VOLUME_DELAY if event == 'volume' else NOTIFY_DELAY if event in ('notify', 'warning') else 0
        with self.condition:
            if event == 'warning':
                self.pending.pop('notify', None)
            if event == 'notify' and 'warning' in self.pending:
                return True
            self.pending[event] = time.monotonic() + delay
            if self.worker is None:
                self.worker = threading.Thread(target=self._work, daemon=True, name='ming-system-cues')
                self.worker.start()
            self.condition.notify()
        return True

    def _work(self):
        while True:
            with self.condition:
                if not self.pending:
                    self.worker = None
                    return
                event, deadline = min(self.pending.items(), key=lambda item: item[1])
                delay = deadline - time.monotonic()
                if delay > 0:
                    self.condition.wait(delay)
                    continue
                self.pending.pop(event)
            if (event == 'volume' or event in OPTIONAL_EVENTS) and time.monotonic() - deadline > MAX_FEEDBACK_LATENCY:
                continue
            try:
                self.engine.play(event)
            except Exception:
                # Cues are incidental; unexpected audio failures cannot
                # interrupt the control that requested a sound.
                pass


_DISPATCHER = CueDispatcher()


def play_async(event):
    try:
        return _DISPATCHER.schedule(event)
    except (OSError, RuntimeError, ValueError):
        return False


def main(argv=None):
    parser = argparse.ArgumentParser(description='Play a fixed Ming system sound in the current user session')
    parser.add_argument('event', choices=EVENTS)
    args = parser.parse_args(argv)
    result = SoundEngine().play(args.event)
    print(json.dumps(result, ensure_ascii=False))
    # Skipped cues are normal for muted, DND, disabled, no-output or already
    # claimed login sessions. The JSON tells diagnostics exactly what happened.
    return 1 if result['status'] in ('asset-unavailable', 'playback-failed', 'runtime-unavailable') else 0


if __name__ == '__main__':
    raise SystemExit(main())
