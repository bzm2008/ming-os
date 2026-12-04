from pathlib import Path


SCRIPT = Path(__file__).parents[1] / "apps/ming-agent/bin/package-windows.ps1"
INSTALLER = Path(__file__).parents[1] / "apps/ming-agent/bin/ming-tea-installer.nsi"


def test_windows_packaging_script_validates_platform_and_runtime_inputs():
    source = SCRIPT.read_text(encoding="utf-8")
    assert "PlatformID]::Win32NT" in source
    assert "node-v22.19.0-win-x64.zip" in source
    assert "electron-v45.4.1-win32-x64.zip" in source
    assert "Get-FileHash" in source
    assert "npm.cmd" in source
    assert "Join-Path $agentDirectory '../..'" in source


def test_windows_packaging_script_emits_distributable_launcher():
    source = SCRIPT.read_text(encoding="utf-8")
    assert "Ming Tea.cmd" in source
    assert "MING_AGENT_BUNDLED_ELECTRON" in source
    assert "Created Windows x86_64 distributable" in source


def test_windows_packaging_script_requires_a_native_installer_and_ota_archive():
    source = SCRIPT.read_text(encoding="utf-8")
    assert "makensis.exe" in source
    assert "windows-x86_64-setup.exe" in source
    assert "windows-x86_64.zip" in source
    assert 'MING_AGENT_BUNDLED_NODE=%~dp0apps\\ming-agent\\bin\\node.exe' in source


def test_windows_installer_waits_for_the_running_app_before_overwriting_it():
    source = INSTALLER.read_text(encoding="utf-8")
    assert '"/WAITPID="' in source
    assert "kernel32::OpenProcess" in source
    assert "kernel32::WaitForSingleObject" in source
    assert "kernel32::CloseHandle" in source
    assert 'ExecShell "" "$INSTDIR\\Ming Tea.cmd"' in source
