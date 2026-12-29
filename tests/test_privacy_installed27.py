"""Synthetic observations only. No session, login, devices or guest filesystem."""
from contextlib import nullcontext
from pathlib import Path
import json
import runpy
import sys
from types import SimpleNamespace

import pytest

pytest.importorskip("PIL")
ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def checks(monkeypatch):
    monkeypatch.setattr(sys, "path", sys.path[:])
    probe = runpy.run_path(str(ROOT / "tools/qa/privacy27/probe.py"))
    env = probe["readback"].__globals__
    monkeypatch.setattr(probe["lab"], "save", lambda vm, stage: None)
    cache = str(probe["GUEST"]["CACHE"])
    record = {"schema": 1, "rules": {"ming-recorder/screen": {"decision": "deny"}},
              "events": [[123, "ming-recorder", "screen", "deny"]] * 3}
    report = {"stage": "verified", "interfaces": ["camera", "notifications"], "line": 0}
    fixture = {probe["RECORD"]: record, cache + "/second.json": report}
    env.update(appliance=lambda vm, readonly: nullcontext((None, {})),
               read=lambda g, path: fixture[path], check_installed=lambda g: None)
    return probe["readback"], record, report


def test_verified_refusal_after_reboot(checks):
    check, _, _ = checks
    vm = SimpleNamespace(report={"events": []})
    check(vm, "second")
    assert vm.report["events"] == [{"session": "second", "screen": "deny", "microphone": "ask",
                                   "capture_started": False, "denials": 3}]


@pytest.mark.parametrize("bad", ["allowed", "new_grant", "missing_request", "portal", "incomplete", "unexpected_data"])
def test_incomplete_or_untrusted_result_does_not_pass(checks, bad):
    check, record, report = checks
    if bad == "allowed":
        record["rules"]["ming-recorder/screen"]["decision"] = "allow"
    elif bad == "new_grant":
        record["rules"]["ming-recorder/microphone"] = {"decision": "allow"}
    elif bad == "missing_request":
        record["events"].pop()
    elif bad == "portal":
        report["interfaces"].append("unknown")
    elif bad == "incomplete":
        report["stage"] = "confirm"
    else:
        report["unexpected"] = "extra"
    vm = SimpleNamespace(report={"events": []})
    with pytest.raises(RuntimeError):
        check(vm, "second")
    assert vm.report["events"] == [] and "extra" not in json.dumps(vm.report)
