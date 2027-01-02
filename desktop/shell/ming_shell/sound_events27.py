"""Optional feedback at verified UI/mount completion, never a status authority.

The shell observes volume changes once per graphical session. All sound requests
use the existing session policy and fixed PCM names; no polling daemon, device
writes, or filesystem traversal of the mounted medium.
"""
from pathlib import Path
import os
import re
import time

from . import sounds27

DEV = re.compile(r'/dev/[A-Za-z0-9_.-]{1,120}')
MAJMIN = re.compile(r'[0-9]+:[0-9]+')
SYS_BLOCK = Path('/sys/class/block')
COALESCE_MS = 300
RECONNECT_QUIET_SECONDS = 3.0


def request(event):
    """Incidental audio must never break the actual user operation."""
    return event in sounds27.OPTIONAL_EVENTS and sounds27.play_async(event)


def _unescape(value):
    return re.sub(r'\\([0-7]{3})', lambda m: chr(int(m[1], 8)), value)


def kernel_mounts(path=Path('/proc/self/mountinfo')):
    """Read the kernel's mount identity, not the drive's contents or labels."""
    try:
        with path.open(encoding='utf-8', errors='surrogateescape') as stream:
            text = stream.read(4 * 1024 * 1024 + 1)
        if len(text) > 4 * 1024 * 1024:
            return None
        rows = []
        for line in text.splitlines():
            parts = line.split()
            split = parts.index('-')
            if split < 6 or len(parts) <= split + 2 or not MAJMIN.fullmatch(parts[2]):
                return None
            rows.append((parts[2], _unescape(parts[4]), _unescape(parts[split + 2])))
        return rows
    except (OSError, ValueError, IndexError):
        return None


def _device(obj):
    try:
        value = obj.get_identifier('unix-device')
        return value if isinstance(value, str) and DEV.fullmatch(value) else None
    except Exception:
        return None


def _drive(mount):
    volume = mount.get_volume()
    return (volume.get_drive() if volume else None) or mount.get_drive()


def _major_minor(path):
    value = (path / 'dev').read_text().strip()
    if not MAJMIN.fullmatch(value):
        raise ValueError('invalid block-device identity')
    return value


def _block(dev, sys_block):
    if not dev or not DEV.fullmatch(dev):
        raise ValueError('no block-device identifier')
    return (sys_block / Path(dev).name).resolve(strict=True)


def _external_identity(mount, sys_block=SYS_BLOCK):
    """Accept only a known physical removable/USB disk, not shares or loops."""
    try:
        volume = mount.get_volume()
        drive = _drive(mount)
        drive_dev, volume_dev = _device(drive), _device(volume)
        node = _block(drive_dev, sys_block)
        part = _block(volume_dev, sys_block)
        if (node / 'partition').exists() or not (part == node or part.parent == node):
            return None
        usb = any(re.fullmatch(r'usb[0-9]+', segment) for segment in node.parts)
        removable = bool(drive.is_removable() or drive.is_media_removable())
        if not (usb or removable) or node.name.startswith(('loop', 'ram', 'dm-', 'zram')):
            return None
        root = mount.get_root()
        root_path = root.get_path()
        if not root.is_native() or not isinstance(root_path, str) or not root_path.startswith('/'):
            return None
        return drive, drive_dev, volume_dev, node, _major_minor(part), root_path
    except Exception:
        return None


def _source_device(source):
    return os.path.realpath(source) if source.startswith('/dev/') else ''


def ready_drive(mount, rows, sys_block=SYS_BLOCK):
    """Both a GIO mount and a matching live kernel mount must be present."""
    identity = _external_identity(mount, sys_block)
    if identity is None or rows is None:
        return None
    _, drive_dev, volume_dev, _, part_mm, root_path = identity
    if any(root_path == path and (mm == part_mm or _source_device(source) == volume_dev)
           for mm, path, source in rows):
        return drive_dev
    return None


class ExternalStorageCues:
    """A single shell-owned monitor; debounce by physical drive, not partition."""

    def __init__(self, monitor, schedule, cancel, *, emit=request,
                 read_mounts=kernel_mounts, sys_block=SYS_BLOCK, clock=time.monotonic):
        self.monitor, self.schedule, self.cancel = monitor, schedule, cancel
        self.emit, self.read_mounts, self.sys_block, self.clock = emit, read_mounts, sys_block, clock
        self.ready = None
        self.handlers = []
        self.source = None
        self.added = False
        self.recent = {}
        self.running = False

    def _snapshot(self):
        rows = self.read_mounts()
        if rows is None:
            return None
        try:
            keys = (ready_drive(mount, rows, self.sys_block)
                    for mount in self.monitor.get_mounts())
            return {key for key in keys if key is not None}
        except Exception:
            return None

    def start(self):
        if self.running:
            return
        self.running = True
        try:
            # Existing mounts are the baseline: boot/resume of the shell alone
            # cannot sound a reconnect. No connection to raw volume-added.
            self.ready = self._snapshot()
            self.handlers.append(self.monitor.connect('mount-added', self._mount_added))
            self.handlers.append(self.monitor.connect('mount-removed', self._mount_removed))
        except Exception:
            self.stop()

    def stop(self):
        self.running = False
        if self.source is not None:
            try:
                self.cancel(self.source)
            except Exception:
                pass
            self.source = None
        for handler in self.handlers:
            try:
                self.monitor.disconnect(handler)
            except Exception:
                pass
        self.handlers.clear()
        self.added = False

    def _queue(self, added):
        if self.running:
            self.added |= added
            if self.source is None:
                self.source = self.schedule(COALESCE_MS, self._refresh)

    def _mount_added(self, *_):
        self._queue(True)

    def _mount_removed(self, *_):
        self._queue(False)

    def _refresh(self):
        self.source = None
        added, self.added = self.added, False
        if not self.running:
            return False
        current = self._snapshot()
        if current is None:
            # Lost evidence is not a disconnect or a new device.
            return False
        now = self.clock()
        self.recent = {key: when for key, when in self.recent.items()
                       if now - when < RECONNECT_QUIET_SECONDS}
        if self.ready is not None and added:
            fresh = current - self.ready - self.recent.keys()
            if fresh:
                self.recent.update(dict.fromkeys(fresh, now))
                self.emit('storage-ready')   # at most once per coalesced batch
        self.ready = current
        return False


class StorageCueController:
    """Only create the volume monitor for a user who opted in.

    Reuse the shell's existing settings-directory watch. Enabling afterwards
    starts with a fresh silent baseline; disabling releases its subscriptions.
    DND/mute still act at the single central playback policy, not here.
    """

    def __init__(self, factory):
        self.factory = factory
        self.watch = None

    def configure(self, settings):
        audio = settings.get('audio', {}) if isinstance(settings, dict) else {}
        enabled = (isinstance(audio, dict) and audio.get('system_sounds', True) is True
                   and audio.get(sounds27.OPTIONAL_EVENTS['storage-ready'], False) is True)
        if not enabled:
            self.stop()
        elif self.watch is None:
            try:
                watch = self.factory()
                watch.start()
                if watch.running:
                    self.watch = watch
            except Exception:
                pass

    def stop(self):
        if self.watch is not None:
            self.watch.stop()
            self.watch = None


class EjectProof:
    """Capture device identity before the explicit eject request, use once."""

    def __init__(self, drive, device, node):
        self.drive, self.device, self.node = drive, device, node
        children = [node] + [item for item in node.iterdir() if (item / 'partition').is_file()]
        self.dev_nodes = {'/dev/' + item.name for item in children}
        self.major_minors = {_major_minor(item) for item in children}
        # A mapper, LVM or other holder needs stronger proof than an ordinary
        # removable-disk cue. Be silent for those configurations.
        if any(list((item / 'holders').iterdir()) for item in children):
            raise ValueError('dependent device')
        self.used = False

    def confirmed(self, monitor, *, read_mounts=kernel_mounts):
        if self.used:
            return False
        self.used = True
        rows = read_mounts()
        if rows is None:
            return False
        try:
            if any(mm in self.major_minors or _source_device(source) in self.dev_nodes
                   for mm, _, source in rows):
                return False
            if any(volume.get_mount() is not None for volume in self.drive.get_volumes()):
                return False
            new_mounts = monitor.get_mounts()
            if any(_drive(mount) == self.drive or _device(_drive(mount)) == self.device
                   for mount in new_mounts):
                return False
            # If a device remains, refuse a retry where a new dependent holder
            # appeared between the transaction and readback.
            if self.node.exists():
                children = [self.node] + [item for item in self.node.iterdir()
                                          if (item / 'partition').is_file()]
                if any(list((item / 'holders').iterdir()) for item in children):
                    return False
            return True
        except Exception:
            return False


def capture_eject(mount, sys_block=SYS_BLOCK):
    identity = _external_identity(mount, sys_block)
    if identity is None:
        return None
    try:
        return EjectProof(identity[0], identity[1], identity[3])
    except (OSError, ValueError, TypeError):
        return None
