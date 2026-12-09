import json
from pathlib import Path
import sys

KNOWN = frozenset(("form_accepted", "retry", "bootstrap_failed", "bootstrap_returned_zero",
                   "status_not_ready", "fullname_update_failed", "retry_exhausted",
                   "status_ready", "fullname_verified", "fullname_readback_mismatch",
                   "fullname_rc_cancelled", "fullname_rc_not_authorized_or_error", "fullname_rc_other",
                   "configured_marker_written", "configured_marker_failed",
                   "completion_dialog_start", "completion_dialog_ack", "completion_dialog_closed_or_error",
                   "bootstrap_rc_helper_failure", "bootstrap_rc_cancelled",
                   "bootstrap_rc_not_authorized_or_error", "bootstrap_rc_other",
                   "bootstrap_reason_unclassified", "bootstrap_reason_policy_denial",
                   "bootstrap_reason_policy_service", "bootstrap_reason_helper_identity",
                   "bootstrap_reason_already_initialized", "bootstrap_reason_display_or_dialog",
                   "bootstrap_reason_prompt_cancelled", "bootstrap_reason_lock",
                   "bootstrap_stage_unavailable", "bootstrap_stage_prompt1", "bootstrap_stage_prompt2",
                   "bootstrap_stage_prompt1_failed", "bootstrap_stage_prompt2_failed", "bootstrap_stage_existing",
                   "bootstrap_stage_uid", "bootstrap_stage_identity", "bootstrap_stage_locked",
                   "bootstrap_stage_lock_error", "bootstrap_stage_dialog_xauth",
                   "bootstrap_stage_dialog_display", "bootstrap_stage_dialog_options",
                   "bootstrap_stage_dialog_render", "bootstrap_stage_dialog_dbus",
                   "bootstrap_stage_dialog_exec", "bootstrap_stage_dialog_timeout",
                   "bootstrap_stage_dialog_unknown", "bootstrap_stage_dialog_stderr_empty",
                   "bootstrap_stage_dialog_rc_one", "bootstrap_stage_dialog_rc_two",
                   "bootstrap_stage_dialog_rc_255", "bootstrap_stage_dialog_rc_trap",
                   "bootstrap_stage_dialog_rc_abort", "bootstrap_stage_dialog_rc_segv",
                   "bootstrap_stage_dialog_rc_other"))


def summary(lines):
    ready = False
    events = []
    for raw in lines:
        line = raw.strip()
        if line == "MING_QA_OOBE_CATEGORICAL_MONITOR_READY":
            ready = True
        if not ready or not line.startswith("MING_QA_OOBE_CATEGORICAL_EVENTS "):
            continue
        try:
            payload = json.loads(line.split(" ", 1)[1])
        except ValueError:
            continue
        if (isinstance(payload, list) and len(payload) <= 128
                and all(isinstance(item, str) and item in KNOWN for item in payload)):
            events = payload
    return {"monitor_ready": ready, "events": events}


if __name__ == "__main__":
    source = Path(sys.argv[1])
    if source.is_file():
        with source.open("r", errors="replace") as stream:
            result = summary(stream)
    else:
        result = {"monitor_ready": False, "events": []}
    print("MING_QA_OOBE_SERIAL_CHECKPOINT " + json.dumps(result))
