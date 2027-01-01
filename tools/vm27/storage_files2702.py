"""Exact, same-job 27.0.2 binding for the files:bios lane only."""
import json
import os
from pathlib import Path
import re
import sys

from candidate_identity import match, verify_profile

TEMP = Path("/home/runner/work/_temp")
MEDIA = TEMP / "media"
REF = "refs/heads/codex/ming-os-27-0-2"
SCOPE = {"CI": "true", "GITHUB_ACTIONS": "true", "GITHUB_REPOSITORY": "bzm2008/ming-os",
         "GITHUB_REF": REF, "GITHUB_JOB": "image", "GITHUB_EVENT_NAME": "push",
         "RUNNER_ENVIRONMENT": "github-hosted", "MING_STORAGE_2702": "files", "LIBGUESTFS_BACKEND": "direct"}


def require(ok):
    if not ok:
        raise ValueError("Unbound 27.0.2 storage rehearsal")


def binding(build, profile, env):
    require(all(env.get(key) == value for key, value in SCOPE.items()) and "MING_STORAGE_2701" not in env)
    require(match(build, env.get("GITHUB_SHA")) and build["version"] == "27.0.2"
            and env.get("CANDIDATE_SHA") == build["source_commit"]
            and re.fullmatch("[a-f0-9]{64}", env.get("SEALED_MEDIA_HASH", ""))
            and build["iso_sha256"] == env["SEALED_MEDIA_HASH"]
            and type(build["iso_size"]) is int and 1024**3 <= build["iso_size"] <= 4*1024**3
            and str(build["iso_size"]) == env.get("SEALED_MEDIA_BYTES"))
    require(profile["source_ref"] == REF and profile["production_signed"] is False
            and profile["ship_authorized"] is False and profile["qa_hooks_installed"] is False
            and profile["compressed_readback"] is True and profile["embedded"] ==
            {key: value for key, value in build.items() if key not in ("iso_size", "iso_sha256")})
    for key, var in (("run", "GITHUB_RUN_ID"), ("run_attempt", "GITHUB_RUN_ATTEMPT")):
        require(type(profile[key]) is int and profile[key] > 0 and str(profile[key]) == env.get(var))


def host():
    from owner_probe import private_network
    require(__debug__ and sys.flags.isolated and sys.dont_write_bytecode and sys.platform == "linux"
            and os.geteuid() == 0 and private_network() and Path("/dev/kvm").is_char_device()
            and MEDIA.resolve(strict=True) == MEDIA)
    build = json.loads((MEDIA / "build.json").read_bytes())
    profile = json.loads((MEDIA / "profile.json").read_bytes())
    binding(build, profile, os.environ)
    return build


def media():
    from initial_owner import detect
    for name in ("ming-os-27.0.2-amd64.iso", "build.json", "profile.json", "index-check.json", "live-efi.json",
                 "sources/manifest.json", "sources/notices.tar.gz", "sources/boot-payloads.json"):
        path = MEDIA / name
        require(path.is_file() and path.resolve(strict=True) == path and path.stat().st_nlink == 1)
    build = host()
    verify_profile(MEDIA, build)
    require(detect(MEDIA / "ming-os-27.0.2-amd64.iso"))
    # run.main additionally hashes the actual image before constructing its VM.
    return build


def check_machine(vm, phase, build):
    require(phase in ("setup", "returned") and vm.firmware == "bios" and not vm.flags
            and vm.disk_gib == 48 and vm.memory == 4096 and vm.storage_check and vm.fresh_owner is True
            and not any(getattr(vm, name, False) for name in
                        ("cow_check", "replacement_check", "storage_recovery_only", "c04_layout_only",
                         "compat_check", "online_check", "usb_check", "wifi_check", "update_check",
                         "interaction_check", "metrics", "extended", "player_check", "resume_check")))
    require(host() == build)
