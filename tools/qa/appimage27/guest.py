#!/usr/bin/env python3
"""Offline, disposable Linux guest AppImage lifecycle acceptance."""

import argparse
import hashlib
import json
import os
import pathlib
import platform
import shutil
import struct
import subprocess
import tempfile
import time


HERE = pathlib.Path(__file__).resolve().parent
INSTALLER = pathlib.Path("/usr/local/bin/ming-appimage-installer")


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def sha256(path):
    checksum = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            checksum.update(chunk)
    return checksum.hexdigest()


def execute(argv, environment, timeout=30):
    return subprocess.run([str(item) for item in argv], env=environment, check=True,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True, timeout=timeout)


def build_fixture(root, runtime, version, environment):
    app_dir = root / ("AppDir " + version)
    app_dir.mkdir()
    run = app_dir / "AppRun"
    # All output is restricted to a path set by this disposable test fixture.
    run.write_text("#!/bin/sh\nset -eu\n: \"${MING_QA_RESULT:?}\"\n"
                   "{ printf '%s\\n' '" + version + "' \"$MING_QA_RUNTIME_MODE\"; "
                   "for arg in \"$@\"; do printf '%s\\n' \"$arg\"; done; } > \"$MING_QA_RESULT\"\n")
    run.chmod(0o755)
    fs = root / (version + ".squashfs")
    execute(["mksquashfs", app_dir, fs, "-noappend", "-all-root", "-no-xattrs", "-no-progress", "-processors", "1"], environment)
    data = bytearray(runtime.read_bytes())
    header = struct.unpack("<16sHHIQQQIHHHHHH", data[:64])
    elf_size = header[6] + header[11] * header[12]
    section = struct.unpack("<IIQQQQIIQQ", data[elf_size - header[11]:elf_size])
    elf_size = max(elf_size, section[4] + section[5])
    require(64 <= elf_size <= len(data), "Invalid QA ELF section table")
    data[8:11] = b"AI\x02"
    image = root / ('QA 示例 % "播放器" ' + version + ".AppImage")
    with image.open("wb") as handle, fs.open("rb") as filesystem:
        handle.write(data[:elf_size])
        shutil.copyfileobj(filesystem, handle)
    image.chmod(0o600)
    return image


def call(environment, *arguments, expected=0):
    process = subprocess.run([str(INSTALLER), *map(str, arguments)], env=environment, universal_newlines=True,
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=30)
    require(process.returncode == expected, f"Installer returned {process.returncode}: {process.stdout} {process.stderr}")
    result = json.loads(process.stdout)
    require(result["ok"] == (expected == 0), str(result))
    return result


def read_launch(marker, expected_version, expected_mode, arguments=()):
    deadline = time.monotonic() + 20
    expected = [expected_version, expected_mode, *arguments]
    while time.monotonic() < deadline:
        if marker.exists() and marker.read_text().splitlines() == expected:
            return expected
        time.sleep(0.1)
    raise RuntimeError(f"Application launch did not produce {expected!r}")


def run_test(root):
    home = root / "temporary user home"
    home.mkdir(mode=0o700)
    marker = root / "launch-result.txt"
    environment = dict(os.environ, HOME=str(home), XDG_DATA_HOME=str(home / ".local/share"),
                       XDG_CONFIG_HOME=str(home / ".config"), MING_QA_RESULT=str(marker), LC_ALL="C.UTF-8")
    runtime = root / "fixture-runtime"
    execute(["cc", "-O2", "-Wall", "-Wextra", "-Werror", HERE / "runtime.c", "-o", runtime], environment)
    first = build_fixture(root, runtime, "version1", environment)
    second = build_fixture(root, runtime, "version2", environment)
    initial = call(environment, "inspect", "--", first)
    require(initial["sha256"] == sha256(first) and not initial["publisher_verified"], "Preview digest/trust mismatch")
    require(not (home / ".local").exists() and not marker.exists(), "Preview has side effects")
    bare = call(environment, first)
    require(bare["state"] == "inspected" and not (home / ".local").exists(), "Legacy preview auto-installed")

    mismatch = call(environment, "install", "--sha256", initial["sha256"], "--", second, expected=2)
    require(mismatch["state"] == "integrity_failed", "Digest mismatch was not rejected")
    fake = root / "header-only.AppImage"
    fake.write_bytes(first.read_bytes()[:20])
    require(call(environment, "inspect", fake, expected=2)["state"] == "validation_failed", "Forged header accepted")
    wrong = root / "wrong-architecture.AppImage"
    content = bytearray(first.read_bytes())
    machine = int.from_bytes(content[18:20], "little")
    content[18:20] = (183 if machine != 183 else 62).to_bytes(2, "little")
    wrong.write_bytes(content)
    require(call(environment, "inspect", wrong, expected=2)["state"] == "wrong_architecture", "Wrong architecture accepted")

    installed = call(environment, "install", "--sha256", initial["sha256"], "--", first)
    app_id = installed["app_id"]
    target = pathlib.Path(installed["installed_file"])
    desktop = pathlib.Path(installed["desktop_file"])
    require(sha256(target) == initial["sha256"] and target.stat().st_mode & 0o777 == 0o700, "Installed readback mismatch")
    require(desktop.is_file() and desktop.stat().st_mode & 0o777 == 0o644 and not marker.exists(), "Install executed code or failed to register")
    # Test the generated desktop entry using the actual system launcher in a
    # disposable guest session. The fixture emits its own execution evidence.
    execute(["gio", "launch", desktop], environment)
    launches = {"desktop": read_launch(marker, "version1", installed["run_mode"])}
    marker.unlink()
    execute([INSTALLER, "run", app_id, "--", "argument with spaces", "$(literal)"], environment)
    launches["reopen"] = read_launch(marker, "version1", installed["run_mode"], ("argument with spaces", "$(literal)"))
    marker.unlink()
    config = home / ".config" / "QAPlayer" / "state.json"
    config.parent.mkdir(parents=True)
    config.write_text('{"playlist": ["synthetic"]}')
    config_digest = sha256(config)
    preview2 = call(environment, "inspect", second)
    upgraded = call(environment, "upgrade", "--sha256", preview2["sha256"], "--", app_id, second)
    require(upgraded["app_id"] == app_id and pathlib.Path(upgraded["desktop_file"]) == desktop, "Upgrade broke pinned identity")
    require(not target.exists() and not marker.exists(), "Old binary remained or upgrade executed code")
    execute(["gio", "launch", desktop], environment)
    launches["upgraded_desktop"] = read_launch(marker, "version2", upgraded["run_mode"])
    require(sha256(config) == config_digest, "Upgrade changed unrelated data")
    removed = call(environment, "remove", app_id)
    require(removed["state"] == "removed" and not desktop.exists() and not pathlib.Path(upgraded["installed_file"]).exists(), "Removal incomplete")
    require(sha256(config) == config_digest and call(environment, "list")["apps"] == [], "Removal changed user data or left an entry")
    return {"accepted": True, "platform": platform.platform(), "architecture": initial["architecture"],
            "fixture": "original C extraction runtime plus actual local SquashFS; no upstream FUSE runtime",
            "installer_sha256": sha256(INSTALLER), "version1_sha256": initial["sha256"],
            "version2_sha256": preview2["sha256"], "run_mode": installed["run_mode"],
            "fuse_ready": installed["fuse_ready"], "launches": launches, "installed_readback": True,
            "preview_only": True, "wrong_architecture_rejected": True, "forged_header_rejected": True,
            "changed_file_rejected": True, "stable_upgrade_identity": True, "removed": True,
            "user_data_sha256": config_digest, "user_data_preserved": True}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=pathlib.Path, required=True, help="New JSON evidence path")
    args = parser.parse_args()
    require(platform.system() == "Linux" and os.geteuid() != 0, "Run as a nonroot user in a disposable Linux guest")
    require(INSTALLER.is_file() and os.access(INSTALLER, os.X_OK), "Install candidate helper at /usr/local/bin first")
    for tool in ("cc", "mksquashfs", "unsquashfs", "gio"):
        require(shutil.which(tool), f"Missing existing guest QA dependency: {tool}")
    require(not args.output.exists(), "Evidence output already exists")
    with tempfile.TemporaryDirectory(prefix="ming-appimage27-") as directory:
        report = run_test(pathlib.Path(directory))
    with args.output.open("x", encoding="utf-8") as handle:
        json.dump(report, handle, ensure_ascii=False, indent=2)
        handle.write("\n")
    print(json.dumps(report, ensure_ascii=False))


if __name__ == "__main__":
    main()
