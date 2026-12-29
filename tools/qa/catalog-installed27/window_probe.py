"""Exact installed package process and visible X11 window observation."""
import os
import subprocess

import psutil
from Xlib import X, Xatom, display, error
from Xlib.ext import res
from process_identity import owned_launch_paths


class WindowProbe:
    def __init__(self, owned):
        self.owned = owned
        self.connection = display.Display()
        self.baseline = set(self.client_windows())

    def close(self):
        self.connection.close()

    def processes(self):
        result = set()
        for process in psutil.process_iter():
            try:
                if process.uids().real != os.getuid() or process.status() == psutil.STATUS_ZOMBIE:
                    continue
                if owned_launch_paths(process.exe(), process.cmdline(), process.cwd(), self.owned):
                    result.add(process.pid)
            except (OSError, psutil.Error):
                continue
        return result

    def client_windows(self):
        prop = self.connection.screen().root.get_full_property(
            self.connection.intern_atom('_NET_CLIENT_LIST'), Xatom.WINDOW)
        return [int(wid) for wid in prop.value] if prop else []

    def owner_pid(self, window, wid):
        query = getattr(self.connection, 'res_query_client_ids', None)
        if query is not None:
            try:
                reply = query([{'client': wid, 'mask': res.LocalClientPIDMask}])
                pids = {int(entry.value[0]) for entry in reply.ids if entry.spec.mask & res.LocalClientPIDMask
                        and len(entry.value) == 1 and int(entry.value[0]) > 1}
                if len(pids) == 1:
                    return next(iter(pids)), 'x-resource-client'
            except (AttributeError, KeyError, TypeError, ValueError, error.XError):
                pass
        prop = window.get_full_property(self.connection.intern_atom('_NET_WM_PID'), Xatom.CARDINAL)
        return (int(prop.value[0]), 'window-pid') if prop and len(prop.value) else (0, 'none')

    def geometry(self, wid):
        output = subprocess.check_output(['xwininfo', '-id', hex(wid)], timeout=3,
                                         stderr=subprocess.DEVNULL, universal_newlines=True)
        fields = ('Absolute upper-left X', 'Absolute upper-left Y', 'Width', 'Height')
        values = {key.strip(): int(value.strip()) for row in output.splitlines()
                  for key, separator, value in [row.partition(':')] if separator and key.strip() in fields}
        if set(values) != set(fields):
            return None
        x, y, width, height = (values[name] for name in fields)
        screen = self.connection.screen()
        visible = (max(0, min(screen.width_in_pixels, x+width)-max(0, x)),
                   max(0, min(screen.height_in_pixels, y+height)-max(0, y)))
        if visible[0] < 180 or visible[1] < 100:
            return None
        return (width, height)

    def sample(self):
        processes = self.processes()
        counts = {'owned_processes': len(processes), 'new_mapped_windows': 0,
                  'owned_mapped_windows': 0, 'owned_primary_windows': 0, 'xresource_owned_windows': 0}
        samples = []
        for wid in self.client_windows():
            if wid in self.baseline:
                continue
            try:
                window = self.connection.create_resource_object('window', wid)
                if window.get_attributes().map_state != X.IsViewable:
                    continue
                counts['new_mapped_windows'] += 1
                pid, method = self.owner_pid(window, wid)
                if pid not in processes:
                    continue
                counts['owned_mapped_windows'] += 1
                if method == 'x-resource-client':
                    counts['xresource_owned_windows'] += 1
                types = window.get_full_property(self.connection.intern_atom('_NET_WM_WINDOW_TYPE'), Xatom.ATOM)
                if window.get_wm_transient_for() is not None or (types and self.connection.intern_atom('_NET_WM_WINDOW_TYPE_DIALOG') in types.value):
                    continue
                size = self.geometry(wid)
                if not size:
                    continue
                counts['owned_primary_windows'] += 1
                samples.append((pid, wid, size, method))
            except (error.XError, OSError, subprocess.SubprocessError, TypeError, ValueError):
                continue
        return (samples[0] if samples else None), counts
