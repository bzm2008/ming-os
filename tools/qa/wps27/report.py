"""Host-side allowlist. Never forward arbitrary browser or desktop output."""
import json
import sys

STAGES = {"environment", "banner", "deb", "fixture", "receiving", "complete"}
REASONS = {
    "session_error", "mode", "isolation", "control_not_found", "control_not_visible",
    "tree_limit", "sandbox_not_observed", "unsolicited_download", "consent_or_prompt",
    "ambiguous_control", "unexpected_site", "handoff_mismatch", "fixture_mismatch",
    "cleanup_failed", "file_changed", "cancelled", "timeout", "insufficient_space",
    "origin_mismatch", "invalid_package", "identity_mismatch", "size_mismatch",
    "integrity_failed", "browser_unavailable", "browser_busy", "wrong_user",
    "unsafe_cache", "io_error"
}
PINS = dict(package="wps-office", version="12.1.2.30327.AK.preread.sw", architecture="amd64",
            bytes=574534378, sha256="7b3b25acb55f66471981e2884990c235013feb097214e833815eb6cc19e988be")


def clean(value, online):
    data = {"stage": value["stage"], "mode": "official" if online else "offline"}
    if data["stage"] not in STAGES:
        raise ValueError
    for key in ("browser_found", "document_found", "page_checked", "control_found",
                "sandbox_observed", "passed", "website", "download_clicked", "deb_clicked",
                "private_save", "verified", "cleaned"):
        if type(value[key]) is not bool:
            raise ValueError
        data[key] = value[key]
    for key in ("installed", "launched", "publisher_signature_verified"):
        if value[key] is not False:
            raise ValueError
        data[key] = False
    if data["verified"]:
        if not online or any(value[k] != v for k, v in PINS.items()):
            raise ValueError
        data.update(PINS)
    if data["passed"]:
        if (data["stage"] != "complete" or not all(data[k] for k in
                ("browser_found", "document_found", "page_checked", "control_found",
                 "sandbox_observed", "download_clicked", "cleaned", "private_save"))
                or any(data[k] != online for k in ("website", "deb_clicked", "verified"))):
            raise ValueError
    elif value.get("reason") in REASONS:
        data["reason"] = value["reason"]
    else:
        raise ValueError
    return data


if __name__ == "__main__":
    output = {"passed": False, "reason": "no_valid_report"}
    try:
        lines = [line[6:] for line in sys.stdin.buffer if line.startswith(b"WPS27 ") and len(line) < 2048]
        if len(lines) == 1:
            output = clean(json.loads(lines[0]), sys.argv[1] == "official")
    except (KeyError, ValueError, TypeError):
        pass
    print(json.dumps(output, sort_keys=True))
    sys.exit(0 if output["passed"] else 1)
