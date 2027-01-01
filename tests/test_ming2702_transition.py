"""Exercise the real old writer gate and offline state fragment without disks or root."""
import hashlib
import json
from pathlib import Path
import shutil
import subprocess

import pytest

ROOT = Path(__file__).resolve().parents[1]
SHELL = ROOT / "desktop/shell/ming_shell"


def test_previous_release_recognizes_shared_state():
    for name, approved in {
        SHELL / "desktop_grid.py": "bb1d84a926dfb5dd9ff3539045a0372cb443b5fd9f303272053a7946a1403fef",
        SHELL / "dock_settings27.py": "9a4ecf94ec25836a50ddc1ee2e856176cefa05df32b0c469183aeaf638a87f2b",
        ROOT / "apps/ming-tools/journal.py": "0f1ceaa20e90c2864bd6be4fc77c0b40612f2cf9c074abdd85a6fa0f49f9eeef",
    }.items():
        assert hashlib.sha256(name.read_bytes()).hexdigest() == approved


def test_old_desktop_round_trip(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(SHELL.parent))
    from ming_shell import desktop_grid, install_layout27
    path = tmp_path / "layout.json"
    old = desktop_grid.Layout(("existing",), path)
    assert old.place("kept")
    current = install_layout27.Layout(path=path)
    assert current.auto_place("new")
    after = desktop_grid.Layout(path=path)
    assert not after.read_only and after.tiles == current.tiles
    assert after.place("started-on-rollback")
    assert install_layout27.Layout(path=path).tiles == after.tiles
    with pytest.raises(OSError, match="outside current desktop"):
        current.auto_remove("new")


@pytest.mark.skipif(not shutil.which("jq"), reason="jq required")
def test_noninteractive_stage_writes_exactly_one_receipt(tmp_path):
    source = (ROOT / "modules/06_ota_update.sh").read_text()
    part = source[source.index('    local record_tmp="${OFFLINE_BUNDLE_CACHE}'):source.index('\n}\n\noffline_bundle_status()')]
    script = """set -eu
OFFLINE_BUNDLE_CACHE="$1"
bundle="synthetic bundle"; bundle_sha=abc; payload="source file"
result='{"version":"27.0.2"}'; target_iso="verified.iso"
stage() {
""" + part + "\n}\nstage\n"
    for incoming in (b"", b'{}\n{}\n'):
        out = subprocess.check_output(["bash", "-c", script, "_", str(tmp_path)], input=incoming, timeout=5)
        path = tmp_path / "staging.json"
        assert json.loads(out)["state_path"] == str(path)
        receipt = json.loads(path.read_bytes())
        assert receipt["status"] == "staged" and receipt["scan"]["version"] == "27.0.2"
        assert receipt["iso_path"] == "verified.iso" and path.stat().st_mode & 0o777 == 0o600


def test_boot_guidance_keeps_firmware_unchanged(tmp_path):
    import ast
    tree = ast.parse((ROOT / 'assets/ming-settings.py').read_text())
    node = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == 'boot_path_hint')
    scope = {'Path': Path}
    exec(compile(ast.Module(body=[node], type_ignores=[]), '<boot-path>', 'exec'), scope)
    cmdline = tmp_path / 'cmdline'
    cmdline.write_text('quiet boot=live')
    def hint():
        return scope['boot_path_hint'](tmp_path, cmdline)
    assert '安装介质' in hint()
    cmdline.write_text('quiet')
    assert '传统 BIOS' in hint()
    folder = tmp_path / 'efi/efivars'
    folder.mkdir(parents=True)
    assert '无法读出' in hint()
    suffix = '-8be4df61-93ca-11d2-aa0d-00e098032b8c'
    current = folder / ('BootCurrent' + suffix)
    order = folder / ('BootOrder' + suffix)
    current.write_bytes(bytes([7, 0, 0, 0, 4, 0]))
    order.write_bytes(bytes([7, 0, 0, 0, 4, 0, 0, 0, 1, 0]))
    assert '排在启动列表首位' in hint()
    raw = bytes([7, 0, 0, 0, 1, 0, 4, 0])
    order.write_bytes(raw)
    assert '首项不同' in hint() and order.read_bytes() == raw
    order.write_bytes(raw[:-1])
    assert '无法读出' in hint()
