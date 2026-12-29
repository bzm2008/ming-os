"""Strictly bounded installed DEB permission-center observation."""
from pathlib import Path
import runpy

import pytest

ROOT = Path(__file__).resolve().parents[1]
Q = runpy.run_path(str(ROOT/"tools/qa/vendor27/permission_boundary.py"))


def report():
    return dict(Q["DATA"],entry_sha256="a"*64,window_sha256="b"*64,launches=[
        dict(executable="/opt/wemeet/bin/wemeetapp",package_window=True,shared_mount_namespace=True)
        for _ in range(2)])


def test_both_processes_and_a_real_unmanaged_panel_are_required():
    assert Q["checked"](report())==report()
    for invalid in [
            dict(kind="flatpak"),dict(real_login=True),dict(control_count=False),dict(device_capture=1),
            dict(launches=[]),dict(launches=report()["launches"][:1]),
            dict(token="must not leave guest"),dict(window_sha256="missing")]:
        with pytest.raises(RuntimeError):
            Q["checked"](dict(report(),**invalid))
    for update in (dict(executable="/other/path"),dict(executable="/opt/wemeet/../foo"),
                   dict(shared_mount_namespace="unknown"),dict(package_window=False),dict(credential=True)):
        sample=report()
        sample["launches"][0].update(update)
        with pytest.raises(RuntimeError):
            Q["checked"](sample)


def test_only_reviewed_x11_window_layouts_are_read():
    for depth in (24, 32):
        assert Q["capture_size"](740,630,depth)==740*630*4
    for sizes in ((1300,720,32), (1280,801,24), (1,1,32), (640,480,16)):
        with pytest.raises(RuntimeError, match="scope-size"):
            Q["capture_size"](*sizes)
