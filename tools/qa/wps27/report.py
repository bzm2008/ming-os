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
    "unsafe_cache", "io_error", "tree_timeout", "profile_permissions"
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


# These are fixed event identifiers, never paths, titles, URLs or error text.
EVENTS = frozenset("""
container private_home display desktop python_ready isolated bus_connected a11y_enabled
atspi_ready fixture banner deb display_connected desktop_lookup native_app browser_found
web_document document_found document_no_url internal_page page_checked enabled_link
control_found hit_test sandbox_observed target_stable native_retry download_clicked
deb_clicked fixture_page fixture_file starting_esr esr_started profile_private
fixture_received closing_esr esr_closed profile_removed receiving settling
stopping_endpoint endpoint_stopped session_timeout session_exit container_ok
container_error container_timeout container_start_failed client_wait client_active
geometry_empty geometry_outside geometry_retry hit_wait screen_coords window_coords
reading_name anonymous_node reading_text label_iface label_range label_read
document_tree_ready banner_label banner_version document_busy banner_still_visible
deb_heading package_label deb_version_row missing_attribute type_error text_error
value_error system_error native_error lookup_error other_error in_session in_click
in_tree in_document in_label in_selection in_client in_hit_test in_sandbox_check
in_pointer_check in_download
""".split())


def collect(stream, online):
    events = []
    final = None
    malformed = False
    while True:
        line = stream.readline(2048)
        if not line:
            break
        if len(line) == 2048:
            while line and not line.endswith(b"\n"):
                line = stream.readline(2048)
            continue
        if line.startswith(b"WPS27@"):
            event = line[6:].strip()
            if event.isascii():
                token = event.decode("ascii")
                if token in EVENTS and token not in events:
                    events.append(token)
        elif line.startswith(b"WPS27 "):
            if final is not None:
                malformed = True
            try:
                final = clean(json.loads(line[6:]), online)
            except (ValueError, TypeError, KeyError, RecursionError):
                malformed = True
    failure = next((event for event in ("session_timeout", "container_timeout",
                    "container_start_failed") if event in events), None)
    if failure or malformed or final is None or (final["passed"] and (
            "container_ok" not in events or "session_exit" not in events
            or "container_error" in events)):
        final = {"passed": False, "reason": failure or "no_valid_report",
                 "mode": "official" if online else "offline"}
    final["events"] = events
    return final


if __name__ == "__main__":
    output = collect(sys.stdin.buffer, sys.argv[1] == "official")
    print(json.dumps(output, sort_keys=True))
    sys.exit(0 if output["passed"] else 1)
