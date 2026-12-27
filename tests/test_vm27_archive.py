"""Checks for the bounded test archive transport. No host credentials or network."""
import copy
import json
from pathlib import Path
import runpy

import pytest


ROOT = Path(__file__).resolve().parents[1] / "tools/vm27"
API = runpy.run_path(str(ROOT / "archive_diff.py"))
PAIR = json.loads((ROOT / "archive-pair.json").read_bytes())


def metadata(pin):
    return dict(id=pin["id"], digest="sha256:"+pin["zip"], name="ming27-test-"+pin["commit"],
                expired=False, size_in_bytes=pin["size"], workflow_run={
                    "id":pin["run"], "head_sha":pin["commit"], "head_branch":API["BRANCH"],
                    "repository_id":100, "head_repository_id":100})


def test_transport_cannot_launch_on_a_host(monkeypatch):
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    with pytest.raises(ValueError, match="CI only"):
        API["main"]()


def test_restore_requires_the_original_full_verified_candidate():
    first, last = PAIR["source"], PAIR["target"]
    request = [str(last["run"]), last["commit"], last["iso"], str(last["run"])]
    API["check_pair"](first, last, request)
    for key, value in (("size",True),("size",0),("commit","x"*40),("id",last["id"]),("iso",last["iso"])):
        with pytest.raises(ValueError):
            API["check_pair"](dict(first,**{key:value}), last, request)
    for index in range(3):
        wrong=list(request)
        wrong[index]="0"
        with pytest.raises(ValueError):
            API["check_pair"](first, last, wrong)


@pytest.mark.parametrize("which",["source","target"])
def test_no_foreign_expired_or_replaced_artifact(which):
    pin = PAIR[which]
    base = metadata(pin)
    API["check_media"](base,pin)
    for section in ("archive","workflow_run"):
        for key in (base if section=="archive" else base[section]):
            if key=="workflow_run":
                continue
            altered = copy.deepcopy(base)
            (altered if section=="archive" else altered[section])[key] = True
            with pytest.raises(ValueError):
                API["check_media"](altered,pin)


@pytest.mark.parametrize("arch",["arm64","loong64"])
def test_previews_are_separate_from_system_installer_and_from_each_other(arch):
    pair = json.loads((ROOT/"preview-pairs.json").read_bytes())[arch]
    assert pair["source"]["tar"] != pair["target"]["tar"]
    for pin in pair.values():
        proof = metadata(pin)
        proof["name"] = "ming27-experimental-" + arch
        API["check_media"](proof, pin, arch)
        for other in (None, "amd64", "arm64" if arch=="loong64" else "loong64"):
            with pytest.raises(ValueError):
                API["check_media"](proof, pin, other)
