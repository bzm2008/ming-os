#!/usr/bin/env python3
"""Positive visual checks for only the fabricated 4 GiB utility workload."""
import hashlib
import json
import re


def squeeze(raw):
    return re.sub(r"[^a-z0-9\u3400-\u9fff.]", "", raw.lower())


def both_files(raw):
    s = squeeze(raw)
    return "ming文件" in s and "alphaledger.txt" in s and "betanotes.txt" in s


def filtered(raw):
    s = squeeze(raw)
    return ("ming文件" in s and "搜索结果" in s and
            "alphaledger.txt" in s and "betanotes" not in s)


def decimal_result(raw):
    s = squeeze(raw)
    return ("铭算计算器" in s and bool(re.search(r"0\s*\.\s*1\s*\+\s*0\s*\.\s*2", raw)) and
            bool(re.search(r"(?<![\d.])0\s*\.\s*3(?!\s*\d)", raw)))


def division_error(raw):
    return "铭算计算器" in squeeze(raw) and "不能除以零" in squeeze(raw)


def complete(raw):
    return "mingqautilityguestok" in squeeze(raw)


def collect(guest, native, fixture_sha):
    gates = [
        ("utils-calculator-decimal", decimal_result, 75),
        ("utils-calculator-div-zero", division_error, 60),
        ("utils-files-before", both_files, 80),
        ("utils-files-filtered", filtered, 62),
        ("utils-files-cleared", both_files, 62),
        ("utils-complete", complete, 55),
    ]
    phases = []
    for phase, predicate, timeout in gates:
        def outcome(raw):
            return predicate(raw) or "mingqautilityguestfailed" in squeeze(raw)
        raw = guest.wait_for(phase, outcome, timeout, prefer=outcome)
        if "mingqautilityguestfailed" in squeeze(raw):
            raise RuntimeError(f"{phase}: installed utility fixture reported failure: {raw[-900:]}")
        with (guest.out / f"{phase}.ppm").open("rb") as shot:
            frame = hashlib.file_digest(shot, "sha256").hexdigest()
        phases.append({"phase": phase, "frame_sha256": frame, "observed_text": raw[:650]})
    print("MING_QA_INSTALLED_UTILITIES_PROOF " + json.dumps({
        "checked_iso_sha256": native["checked_iso_sha256"], "fixture_sha256": fixture_sha,
        "guest_mib": 4096, "network": "none", "observations": phases,
        "scope": "installed calculator desktop entry, visible result and error; default directory app renders two fabricated files, searches and clears filter; guest hashes unchanged; not app drawer or checksum",
    }, ensure_ascii=False), flush=True)
