from configparser import ConfigParser
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import stat
import subprocess

import pytest

from test_ming_agent_pi_config import ROOT


CHAT_FILES = (
    "computer.mjs", "computer-web.mjs", "computer-native.mjs", "computer-linux.py",
    "main.mjs", "preload.cjs", "index.html", "styles.css", "app.js",
    "conversation.mjs", "shell-security.mjs", "workspace-view.mjs", "reactions.mjs", "reactions.css", "pet.mjs", "pet.css", "settings.mjs", "settings.css", "catalog-view.mjs", "dom.mjs", "nested-corners.mjs",
)
ICON = "assets/ming-tea-icon.png"
OPTIONAL_CHAT_FILES = ("assets/ming-tea-idle.webp",)
CHAT_ARTIFACTS = ("node_modules", "dist", "test", "tests", "coverage")
WORKSPACE_TICK = "lib/workspace-tick.mjs"
WORKSPACE_STORE = "lib/workspace-store.mjs"
SCA_ACCOUNT = "lib/sca-account.mjs"
FEED_RUNTIME = "lib/feed-runtime.mjs"
SEARCH_TOOL = ".pi/extensions/ming-search.ts"
TICK_UNIT = "ming-agent-workspace-tick"
BUILD = (ROOT.parents[1] / "build_onion_os.sh").read_text()


@pytest.fixture
def assistant_installer(tmp_path):
    if shutil.which("rsync") is None:
        pytest.skip("Ming Agent system packaging requires rsync")
    tree = tmp_path / "tree"
    source = tree / "apps/ming-agent"
    for name in ("bin", "lib", ".pi", "app-editor", "app-chat"):
        (source / name).mkdir(parents=True)
    for name in ("package.json", "mobile-server.py", "bin/pi", "app-editor/package.json",
                 WORKSPACE_TICK, WORKSPACE_STORE, SCA_ACCOUNT, FEED_RUNTIME, SEARCH_TOOL, "lib/computer-tool.mjs",
                 "lib/office-export.mjs", ".pi/extensions/ming-office.ts", "office/ming-export.py"):
        fixture = source / name
        fixture.parent.mkdir(parents=True, exist_ok=True)
        fixture.write_text("fixture\n")
    (source / "app-chat/assets").mkdir()
    for connector_file in (
        "bin/connector.mjs", "lib/connector-catalog.mjs", "lib/connector-mcp.mjs",
        "lib/connector-mcp-oauth.mjs", "lib/connector-link.mjs", "lib/connector-feishu-link.mjs",
        "lib/im-binding.mjs", "lib/wechat-binding.mjs", "lib/wechat-ilink.mjs",
    ):
        (source / connector_file).write_text("connector fixture\n")
    for name in (*CHAT_FILES, *OPTIONAL_CHAT_FILES, ICON, "package.json"):
        (source / "app-chat" / name).write_text(f"fixture for {name}\n")
    for name in CHAT_ARTIFACTS:
        artifact = source / "app-chat" / name
        artifact.mkdir()
        (artifact / "local-only").write_text("artifact\n")
    for name in ("node_modules", "dist"):
        (source / "app-editor" / name).mkdir()
    (source / "app-chat/example.test.mjs").write_text("test artifact\n")
    (source / "app-chat/assets/example.spec.css").write_text("test artifact\n")

    rootfs = tmp_path / "rootfs"
    # Run the installer against a temporary root with mocked package installation.
    assert '"' not in str(rootfs)
    def redirect_install(path):
        script = path.read_text()
        for prefix in ("/usr/local/", "/usr/share/", "/usr/lib/", "/etc/systemd/", "/tmp/ming-agent-install."):
            script = re.sub(r"(?<!\.)" + re.escape(prefix), f"{rootfs}{prefix}", script)
        return script

    (tree / "modules").mkdir()
    (source / "bin/stage-office.sh").write_text(
        'mkdir -p "$2/vendor/pptx"\n'
        'cp "$1/ming-export.py" "$2/"\n'
        'touch "$2/vendor/pptx/__init__.py"\n'
    )
    service_module = ROOT.parents[1] / "modules/09_ai_services.sh"
    (tree / "modules" / service_module.name).write_text(redirect_install(service_module))
    for name in ("ming-ai", "ming-sentinel"):
        shutil.copytree(ROOT.parents[1] / "system" / name, tree / "system" / name)
    (rootfs / "tmp").mkdir(parents=True)
    install_script = source / "bin/install-system.sh"
    install_script.write_text(redirect_install(ROOT / "bin/install-system.sh"))

    tools = tmp_path / "tools"
    tools.mkdir()
    for name in ("apt-get", "python3", "chown", "runuser"):
        stub = tools / name
        stub.write_text("#!/bin/sh\nexit 0\n")
        stub.chmod(0o755)
    for name in ("ming-assistant", "systemctl", "loginctl"):
        stub = tools / name
        stub.write_text("#!/bin/sh\nexit 99\n")
        stub.chmod(0o755)

    def run(*args):
        return subprocess.run(
            ["bash", str(install_script), *args],
            env={**os.environ, "PATH": f"{tools}{os.pathsep}{os.environ['PATH']}"},
            capture_output=True, text=True, timeout=15,
        )

    return rootfs, source, run


@pytest.fixture
def staged_assistant(assistant_installer):
    rootfs, _, run = assistant_installer
    result = run()
    assert result.returncode == 0, result.stderr
    return rootfs


def test_system_install_copies_native_assistant_and_registers_launcher(staged_assistant):
    agent = staged_assistant / "usr/local/lib/ming-os/ming-agent"
    chat = agent / "app-chat"
    for name in (*CHAT_FILES, *OPTIONAL_CHAT_FILES):
        assert (chat / name).read_text() == f"fixture for {name}\n"
    for name in (*CHAT_ARTIFACTS, "example.test.mjs", "assets/example.spec.css"):
        assert not (chat / name).exists()
    assert (agent / "app-editor/package.json").is_file()
    assert (agent / "office/ming-export.py").is_file()
    assert (agent / "office/vendor/pptx/__init__.py").is_file()
    for name in ("node_modules", "dist"):
        assert not (agent / "app-editor" / name).exists()
    local_bin = staged_assistant / "usr/local/bin"
    assert (local_bin / "ming-agent").resolve() == agent / "bin/pi"
    assert os.access(local_bin / "ming-assistant", os.X_OK)
    desktop = staged_assistant / "usr/share/applications/ming-assistant.desktop"
    desktop_lines = desktop.read_text().replace(str(staged_assistant), "").splitlines()
    assert "Exec=/usr/local/bin/ming-assistant" in desktop_lines
    assert "Name=Ming 助手" in desktop_lines
    assert "Icon=ming-assistant" in desktop_lines
    assert (staged_assistant / "usr/share/icons/hicolor/512x512/apps/ming-assistant.png").read_text() == f"fixture for {ICON}\n"
    for name, service in (("ming-ai", "AI1"), ("ming-sentinel", "Sentinel1")):
        assert os.access(staged_assistant / "usr/local/lib/ming-os" / name, os.X_OK)
        assert (staged_assistant / "usr/lib/systemd/user" / f"{name}.service").is_file()
        assert (staged_assistant / "usr/share/dbus-1/services" / f"os.ming.{service}.service").is_file()


def test_image_desktop_installer_leaves_service_installation_to_module_09(assistant_installer):
    rootfs, _, run = assistant_installer
    result = run("--image")
    assert result.returncode == 0, result.stderr
    assert (rootfs / "usr/share/applications/ming-assistant.desktop").is_file()
    assert not (rootfs / "usr/local/lib/ming-os/ming-sentinel").exists()


@pytest.mark.parametrize("missing", (WORKSPACE_TICK, WORKSPACE_STORE, SCA_ACCOUNT, FEED_RUNTIME, SEARCH_TOOL, "bin/stage-office.sh",
                                      "app-chat/reactions.mjs", "app-chat/pet.mjs", "app-chat/" + ICON))
def test_installer_preflight_rejects_missing_runtime_before_install(assistant_installer, missing):
    rootfs, source, run = assistant_installer
    assert run("--check-sources").returncode == 0
    assert not (rootfs / "usr").exists()
    (source / missing).unlink()
    for args in (("--check-sources",), ()):
        result = run(*args)
        assert result.returncode != 0
        assert missing in result.stderr
    assert not (rootfs / "usr").exists()


def test_installs_headless_timer_for_user_sessions(assistant_installer):
    rootfs, source, run = assistant_installer
    for name in OPTIONAL_CHAT_FILES:
        (source / "app-chat" / name).unlink()
    result = run()
    assert result.returncode == 0, result.stderr
    agent = rootfs / "usr/local/lib/ming-os/ming-agent"
    assert (agent / WORKSPACE_TICK).read_text() == "fixture\n"
    units = rootfs / "usr/lib/systemd/user"
    config = ConfigParser(interpolation=None)
    config.optionxform = str
    config.read(units / f"{TICK_UNIT}.service", encoding="utf-8")
    service = config["Service"]
    assert dict(service) == {
        "Type": "oneshot",
        "ExecStart": f"{agent}/bin/node {agent}/{WORKSPACE_TICK}",
    }
    config.clear()
    config.read(units / f"{TICK_UNIT}.timer", encoding="utf-8")
    assert dict(config["Timer"]) == {
        "OnStartupSec": "1min", "OnUnitInactiveSec": "1min", "AccuracySec": "30s",
    }
    assert config["Install"]["WantedBy"] == "timers.target"
    wants = rootfs / "etc/systemd/user/timers.target.wants"
    link = wants / f"{TICK_UNIT}.timer"
    assert link.is_symlink() and link.resolve() == units / link.name
    assert set(wants.iterdir()) == {link}


def test_assistant_launcher_checks_entrypoint_and_uses_shared_electron(staged_assistant, tmp_path):
    launcher = staged_assistant / "usr/local/bin/ming-assistant"
    agent = staged_assistant / "usr/local/lib/ming-os/ming-agent"
    electron = agent / "app-editor/node_modules/electron/dist/electron"
    electron.parent.mkdir(parents=True)
    electron.write_text(
        '#!/bin/sh\nprintf "%s\\n" "$#" "$1" "${ELECTRON_RUN_AS_NODE-unset}"\n'
    )
    electron.chmod(0o755)
    env = {**os.environ, "ELECTRON_RUN_AS_NODE": "1"}

    def launch():
        return subprocess.run(
            [str(launcher)], cwd=tmp_path, env=env, capture_output=True, text=True, timeout=5
        )

    result = launch()
    if os.geteuid() == 0:
        assert result.returncode != 0 and not result.stdout
        return
    main = agent / "app-chat/main.mjs"
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == ["1", str(main), "unset"]
    electron.chmod(0o644)
    result = launch()
    assert result.returncode != 0 and not result.stdout
    assert "shared Electron executable" in result.stderr
    electron.chmod(0o755)
    main.unlink()
    result = launch()
    assert result.returncode != 0 and not result.stdout
    assert "app-chat/main.mjs" in result.stderr


def test_build_stages_and_hashes_only_shipping_chat_files(tmp_path):
    if any(shutil.which(tool) is None for tool in ("rsync", "sha256sum")):
        pytest.skip("build input contract requires rsync and sha256sum")
    source = tmp_path.resolve() / "repo"
    agent = "apps/ming-agent"
    chat = source / agent / "app-chat"
    for directory in ("modules", "config", "assets", "scripts", "apps/ming-browser",
                      "apps/ming-recorder", "apps/ming-calculator", "system/ming-ai", "system/ming-sentinel"):
        (source / directory).mkdir(parents=True)
    for name in ("build_onion_os.sh", "resume_build.sh", "scripts/ming_build_state.py"):
        (source / name).write_text("build input\n")
    chat.mkdir(parents=True)
    (chat / "assets").mkdir()
    lib = source / agent / "lib"
    lib.mkdir()
    runtime_paths = [chat / name for name in (*CHAT_FILES, *OPTIONAL_CHAT_FILES)]
    runtime_paths.extend(source / agent / name for name in (WORKSPACE_TICK, WORKSPACE_STORE))
    (source / agent / "office").mkdir()
    runtime_paths.append(source / agent / "office/ming-export.py")
    for path in runtime_paths:
        path.write_text("runtime asset\n")
    for name in CHAT_ARTIFACTS:
        (chat / name).mkdir()
        (chat / name / "local-link").symlink_to(tmp_path / "outside")
    local_test = chat / "example.test.mjs"
    local_test.write_text("test fixture\n")
    nested_tests = chat / "assets/tests"
    nested_tests.mkdir()
    (nested_tests / "local-link").symlink_to(tmp_path / "outside")
    nested_test = chat / "assets/example.spec.css"
    nested_test.write_text("test fixture\n")
    sca = source / "system/ming-ai/ming_sca.py"
    sca.write_text("# SCA module\n")

    rootfs = tmp_path / "rootfs"
    staged_chat = rootfs / "tmp/ming-build" / agent / "app-chat"
    (staged_chat / "dist").mkdir(parents=True)
    stage_copy = BUILD[BUILD.index('    mkdir -p "${CHROOT_DIR}/tmp/ming-build/apps/ming-agent"'):]
    stage_copy = stage_copy.split('    if [[ -n "${MING_OTA_RELEASE_PUBLIC_KEY_SOURCE}"', 1)[0]
    functions = BUILD[BUILD.index("assert_path_has_no_symlink_components() {"):]
    functions = functions.split("tools_fingerprint() {", 1)[0]
    setup = f"""
set -euo pipefail
SCRIPT_DIR={shlex.quote(str(source))}
SCRIPT_DIR_LEXICAL="$SCRIPT_DIR"
MODULES_DIR="$SCRIPT_DIR/modules"
CONFIG_DIR="$SCRIPT_DIR/config"
BUILD_STATE_HELPER="$SCRIPT_DIR/scripts/ming_build_state.py"
CHROOT_DIR={shlex.quote(str(rootfs))}
MING_OS_BUILD_SUFFIX=test ISO_VOLUME_ID=test MING_SKIP_XIAHAI=1 MING_BUILD_PROFILE=test
MING_OTA_RELEASE_PUBLIC_KEY_SOURCE= MING_OFFICIAL_CATALOG_SOURCE=
MING_OFFICIAL_CATALOG_SIGNATURE_SOURCE= MING_OFFICIAL_PUBLIC_KEY_SOURCE=
log_error() {{ printf '%s\\n' "$*" >&2; }}
source_tree_sha256() {{ printf fixture; }}
{functions}
"""

    def run(command):
        return subprocess.run(
            ["bash", "-s"], input=setup + command, capture_output=True, text=True, timeout=15
        )

    result = run("copy_agent() {\n" + stage_copy + "\n}\nassert_source_tree_has_no_symlinks\ncopy_agent")
    assert result.returncode == 0, result.stderr
    assert {str(path.relative_to(staged_chat)) for path in staged_chat.rglob("*") if path.is_file()} == {
        *CHAT_FILES, *OPTIONAL_CHAT_FILES,
    }
    assert not (staged_chat / "assets/tests").exists()
    assert not (staged_chat / "dist").exists()
    assert (staged_chat.parent / WORKSPACE_TICK).is_file()
    assert (staged_chat.parent / "office/ming-export.py").is_file()
    before = run("build_inputs_sha256")
    assert before.returncode == 0, before.stderr
    local_test.write_text("changed local test\n")
    nested_test.write_text("changed local test\n")
    after = run("build_inputs_sha256")
    assert after.returncode == 0, after.stderr
    assert after.stdout == before.stdout
    for path in runtime_paths:
        path.write_text("updated runtime asset\n")
        after = run("build_inputs_sha256")
        assert after.returncode == 0, after.stderr
        assert after.stdout != before.stdout, path
        path.write_text("runtime asset\n")
    sca.write_text("# updated SCA module\n")
    service_changed = run("build_inputs_sha256")
    assert service_changed.returncode == 0, service_changed.stderr
    assert service_changed.stdout != before.stdout
    (chat / "assets/ming-tea-link.webp").symlink_to(chat / "main.mjs")
    result = run("assert_source_tree_has_no_symlinks")
    assert result.returncode != 0
    assert "assets/ming-tea-link.webp" in result.stderr


def test_rootfs_checks_require_assistant_and_sca_service_files(staged_assistant):
    path_helpers = BUILD.split("def _rootfs_path(", 1)[1].split(
        "\ndef verify_openpgp_keyring(", 1
    )[0]
    assistant_checks = BUILD.split("assistant_launcher = ", 1)[1].split("\nfor retired ", 1)[0]
    service_checks = BUILD.split('ai_service = require_file(', 1)[1].split(
        "\nsentinel_service =", 1
    )[0]
    assistant = staged_assistant / "usr/local/bin/ming-assistant"
    desktop = staged_assistant / "usr/share/applications/ming-assistant.desktop"
    for file in (assistant, desktop):
        file.write_text(file.read_text().replace(str(staged_assistant), ""))
    tick_service = staged_assistant / f"usr/lib/systemd/user/{TICK_UNIT}.service"
    tick_service.write_text(tick_service.read_text().replace(str(staged_assistant), ""))
    agent_dir = "usr/local/lib/ming-os/ming-agent"
    service_dir = staged_assistant / "usr/local/lib/ming-os"
    (service_dir / "ming-ai").write_text("# os.ming.AI1\n")
    sca = service_dir / "ming_sca.py"
    sca.write_text("# SCA module\n")
    sca_settings = service_dir / "ming_sca_settings.py"
    sca_settings.write_text("# Settings SCA module\n")

    def validate():
        namespace = {
            "Path": Path, "os": os, "stat": stat, "root": staged_assistant,
            "agent_dir": agent_dir, "assistant_entry": "usr/local/bin/ming-assistant", "errors": [],
        }
        exec("def _rootfs_path(" + path_helpers, namespace)
        exec("assistant_launcher = " + assistant_checks, namespace)
        exec("ai_service = require_file(" + service_checks, namespace)
        return namespace["errors"]

    assert validate() == []
    (staged_assistant / agent_dir / "app-chat/main.mjs").unlink()
    desktop.write_text(desktop.read_text().replace("Exec=/usr/local/bin/", "Exec=/tmp/"))
    sca.unlink()
    sca_settings.unlink()
    assert validate() == [
        "Ming Assistant desktop entry missing Exec=/usr/local/bin/ming-assistant",
        "Ming Assistant desktop entry missing TryExec=/usr/local/bin/ming-assistant",
        f"missing or empty {agent_dir}/app-chat/main.mjs",
        "missing or empty usr/local/lib/ming-os/ming_sca.py",
        "missing or empty usr/local/lib/ming-os/ming_sca_settings.py",
    ]

    (staged_assistant / agent_dir / WORKSPACE_TICK).unlink()
    (staged_assistant / agent_dir / "app-chat/pet.mjs").unlink()
    (staged_assistant / f"etc/systemd/user/timers.target.wants/{TICK_UNIT}.timer").unlink()
    tick_service.write_text(tick_service.read_text().replace("/bin/node ", "/bin/ming-assistant "))
    residue = staged_assistant / agent_dir / "app-chat/assets/unshipped.test.mjs"
    residue.write_text("// local test\n")
    editor_dev = staged_assistant / agent_dir / "app-editor/node_modules/.bin/esbuild"
    editor_dev.parent.mkdir(parents=True)
    editor_dev.symlink_to("../esbuild/bin/esbuild")
    errors = validate()
    assert f"missing or empty {agent_dir}/{WORKSPACE_TICK}" in errors
    assert f"missing or empty {agent_dir}/app-chat/pet.mjs" in errors
    assert any(TICK_UNIT + ".timer" in error and "enable" in error for error in errors)
    assert any(TICK_UNIT + ".service" in error and "ExecStart" in error for error in errors)
    assert "local Ming Assistant artifact shipped: app-chat/assets/unshipped.test.mjs" in errors
    assert "Ming Assistant editor build dependency shipped: esbuild" in errors


def test_local_pi_installation(tmp_path):
    cli = ROOT / "node_modules/.bin/pi"
    assert cli.is_file(), "Pi is missing. Run npm install in apps/ming-agent."
    assert cli.resolve().is_relative_to(ROOT / "node_modules")
    package = json.loads((ROOT / "package.json").read_text())
    expected_version = package["dependencies"]["@earendil-works/pi-coding-agent"]
    result = subprocess.run(
        [str(ROOT / "bin/pi"), "--version"],
        cwd=ROOT,
        env={**os.environ, "MING_AGENT_STATE_DIR": str(tmp_path / "state")},
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == expected_version
