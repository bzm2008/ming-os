"""QA-only normal local account first run, in an isolated disposable VM.

Never use on a user's machine and never use an existing password. This
does not alter the administrator helper, policy, readiness marker, or
permissions. Only type into the confirmed native masked password dialog.
"""
import hashlib
import json
import re
import secrets
import time


SIGNALS = {
    "intro_body": ("系统安全窗口创建本机管理员密码",),
    "setup_title": ("Ming OS 管理员初始化",),
    "first_step_body": ("请输入新的管理员密码",),
    "second_step_body": ("请再次输入同一密码",),
    "first_step_indicator": ("第 1 次", "1/2"),
    "second_step_indicator": ("第 2 次", "2/2"),
    "polkit_auth": ("身份验证", "Authentication", "授权验证"),
    "blocked_or_error": ("无法完成", "失败", "警告"),
    "terminal": ("终端", "Ming Terminal"),
    "success": ("本机管理员已建立",),
    "success_title": ("账户设置完成",),
    "success_button": ("开始使用",),
    "success_detail": ("开机仍会自动进入桌面",),
}


def prompt_signals(norm, raw):
    """Categorical evidence only: never return any characters from OCR."""
    if not raw or not raw.strip():
        return {"ocr_empty"}
    normalized = norm(raw)
    return {key for key, phrases in SIGNALS.items()
            if any(norm(phrase) in normalized for phrase in phrases)}


def password_prompt(norm, raw, number):
    s = norm(raw)
    # The friendly initial setup and all unexpected prompts are excluded even
    # if backgrounds happen to contain these strings.
    if any(norm(x) in s for x in (
        "系统安全窗口创建本机管理员密码", "警告", "身份验证", "Authentication",
        "终端", "Ming Terminal", "无法完成", "失败",
    )):
        return False
    if norm("Ming OS 管理员初始化") not in s:
        return False
    prompt = {1: "请输入新的管理员密码", 2: "请再次输入同一密码"}[number]
    other = 2 if number == 1 else 1
    return (norm(prompt) in s and
            (norm(f"第 {number} 次") in s or f"{number}/2" in s) and
            norm(("请输入新的管理员密码", "请再次输入同一密码")[other-1]) not in s)


def completed(norm, raw):
    s = norm(raw)
    return all(norm(x) in s for x in ("本机管理员已建立", "开机仍会自动进入桌面", "开始使用"))


def completion_checkpoint(lines):
    """Report fixed stages from the disposable guest without echoing serial."""
    ready = False
    flags = {}
    for raw in lines:
        text = raw.strip()
        if text == "MING_QA_OOBE_CATEGORICAL_MONITOR_READY":
            ready = True
        if not ready or not text.startswith("MING_QA_OOBE_CATEGORICAL_EVENTS "):
            continue
        try:
            tokens = json.loads(text.split(" ", 1)[1])
        except ValueError:
            continue
        if not isinstance(tokens, list) or len(tokens) > 128 or not all(isinstance(v, str) for v in tokens):
            continue
        flags = {
            "admin_verified": "status_ready" in tokens,
            "marker_written": "configured_marker_written" in tokens,
            "completion_ack": "completion_dialog_ack" in tokens,
            "fullname_verified": "fullname_verified" in tokens,
        }
    return flags


def complete_first_run(guest, gates, live, native):
    # The caller must already have confirmed the digest, offline firmware
    # cold boot, and newly created 36 GiB isolated image. The proof here
    # does not authorize work on a non-disposable machine.
    assert (native.get("new_disposable_disk_gib") == 36
            and native.get("guest_mib") == 4096 and native.get("network") == "none"
            and native.get("native_disk_uefi") is True and native.get("media_on_cold_boot") is False
            and re.fullmatch(r"[a-f0-9]{64}", native["checked_iso_sha256"])), "Not a confirmed disposable guest"
    b = guest.out / "serial.log"
    assert gates.native_disk_boot(b.read_text(errors="replace"))
    guest.wait_for("oobe-name-prompt", gates.installed_account_intro, 60, prefer=gates.installed_account_intro)
    guest.click_label("oobe-name-prompt", ("确定", "OK"), 0.35, press_seconds=0.18)
    password = "ming" + secrets.token_hex(14)
    observed = {}
    try:
        for number in (1, 2):
            phase = f"oobe-local-masked-prompt-{number}"
            flags = observed.setdefault(phase, set())

            def predicate(raw, number=number, flags=flags):
                flags.update(prompt_signals(gates.norm, raw))
                return password_prompt(gates.norm, raw, number)

            guest.wait_for(phase, predicate, 115, prefer=predicate)
            # Reconfirm a fresh frame. The selected focus is Zenity's sole
            # masked field; never type into a shell or password-change page.
            guest.qmp.query("screendump", filename=str(guest.shot))
            if not any(predicate(live.scan_frame(guest.shot, mode) or "") for mode in (11, 6)):
                raise RuntimeError("Masked setup window changed; no typing")
            for char in password:
                guest.qmp.query("send-key", keys=[{"type": "qcode", "data": char}], **{"hold-time": 45})
                time.sleep(.075)
            guest.qmp.query("send-key", keys=[{"type": "qcode", "data": "ret"}], **{"hold-time": 100})
        phase = "oobe-local-completed"
        flags = observed.setdefault(phase, set())
        def predicate(raw):
            flags.update(prompt_signals(gates.norm, raw))
            return completed(gates.norm, raw)
        guest.wait_for(phase, predicate, 90, prefer=predicate)
        with (guest.out / f"{phase}.ppm").open("rb") as source:
            digest = hashlib.file_digest(source, "sha256").hexdigest()
        guest.click_label(phase, ("开始使用",), 0.35, press_seconds=.18)
        verdict = {}
        deadline = time.monotonic()+15
        while time.monotonic() < deadline:
            with b.open(errors="replace") as serial_stream:
                verdict = completion_checkpoint(serial_stream)
            if verdict.get("completion_ack") and verdict.get("marker_written"):
                break
            time.sleep(1)
        print("MING_QA_OOBE_COMPLETION " + json.dumps(verdict, sort_keys=True), flush=True)
        if not all(verdict.get(k) for k in ("admin_verified", "marker_written", "completion_ack", "fullname_verified")):
            raise RuntimeError("First-run screen observed but a completion checkpoint is missing")
        print("MING_QA_STOCK_OOBE " + json.dumps({
            "scope": "native setup of ephemeral local administrator in disposable offline VM",
            "checked_iso_sha256": native["checked_iso_sha256"], "frame_sha256": digest,
            "real_service": False, "guest_shell": False, "guest_mib": 4096,
        }), flush=True)
    except (RuntimeError, ValueError, OSError):
        # Do not relay QMP command errors or the last screenshot/OCR in this
        # password-specific phase. One attempt is enough per disposable boot.
        print("MING_QA_OOBE_MARKERS " + json.dumps({
            phase: sorted(flags) for phase, flags in observed.items()
        }, sort_keys=True), flush=True)
        raise RuntimeError("Native local administrator setup not fully observed; no credentials retained in logs") from None
    finally:
        del password
