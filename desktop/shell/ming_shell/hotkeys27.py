"""Split I/O from the GTK main loop. One atomic WM rename is one request."""
from collections import deque
import os
import threading

from . import osd_model, status_collect, sounds27


class MediaKeys:
    def __init__(self, idle_add, report, write=status_collect.write_control):
        self.idle_add = idle_add
        self.report = report
        self.write = write
        self.last = None
        self.pending = deque(maxlen=16)
        self.busy = self.closed = False

    def receive(self, path):
        if self.closed:
            return
        try:
            with open(path, encoding="utf-8") as stream:
                stat = os.fstat(stream.fileno())
                identity = (stat.st_dev, stat.st_ino, stat.st_ctime_ns, stat.st_mtime_ns)
                action, _ = osd_model.parse_request(stream.read(64))
        except (OSError, UnicodeError):
            return
        if action is None or identity == self.last:
            return
        self.last = identity
        # Merge auto-repeat while the previous request is reading back.
        if self.pending and self.pending[-1][0] == action and action != "volume-mute":
            action, count = self.pending.pop()
            self.pending.append((action, min(20, count + 1)))
        else:
            self.pending.append((action, 1))
        self._start()

    def _start(self):
        if self.closed or self.busy or not self.pending:
            return
        action, count = self.pending.popleft()
        name, command = action.split("-")
        step = osd_model.VOLUME_STEP if name == "volume" else osd_model.BRIGHTNESS_STEP
        options = ({"toggle": True} if command == "mute" else
                   {"delta": step * count * (1 if command == "up" else -1)})
        self.busy = True

        def apply():
            try:
                result = self.write(name, None, **options)
            except Exception:
                result = {"ok": False, "reason": "设备暂时不可用。"}
            self.idle_add(self._finish, name, result)

        threading.Thread(target=apply, daemon=True).start()

    def _finish(self, name, result):
        self.busy = False
        if not self.closed:
            self.report(name, result)
            if not any(action.startswith(name + "-") for action, _count in self.pending):
                if name == "volume" and sounds27.cue_for_volume(result):
                    sounds27.play_async("volume")
                elif not result.get("ok"):
                    sounds27.play_async("warning")
            self._start()
        return False

    def stop(self):
        self.closed = True
        self.pending.clear()
