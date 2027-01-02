#!/usr/bin/env python3
"""Privileged Ming OS account password control."""

import argparse
from ming_argparse import add_required_subparsers
import json
import os
import pathlib
import re
import stat
import subprocess
import sys
import tempfile

try:
    import pwd
except ImportError:  # Windows contract tests
    pwd = None


USER_PATTERN = re.compile(r"[a-z_][a-z0-9_-]{0,31}\Z")


def run_command(command, input_text=None):
    try:
        result = subprocess.run(
            command, input=input_text, stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True,
            errors="replace", timeout=15)
        return result.returncode, result.stdout.strip(), result.stderr.strip()
    except Exception as exc:
        return 1, "", str(exc)


def validate_user(user, lookup=None):
    if not USER_PATTERN.fullmatch(user or "") or user == "root":
        raise ValueError("invalid account")
    if lookup is not None:
        try:
            lookup(user)
        except (KeyError, TypeError, ValueError):
            raise ValueError("unknown account")
    return user


def caller_may_change(user, environ=None, uid_lookup=None):
    environ = os.environ if environ is None else environ
    pkexec_uid = environ.get("PKEXEC_UID")
    if not pkexec_uid:
        return False
    uid_lookup = uid_lookup or (pwd.getpwuid if pwd is not None else None)
    if uid_lookup is None:
        return False
    try:
        caller_uid = int(pkexec_uid)
        account = uid_lookup(caller_uid)
        return caller_uid >= 1000 and account.pw_uid == caller_uid and account.pw_name == user
    except (KeyError, TypeError, ValueError):
        return False


def password_status(user, runner=run_command):
    validate_user(user)
    rc, output, error = runner(["passwd", "-S", user])
    fields = output.split()
    code = fields[1] if rc == 0 and len(fields) >= 2 else ""
    return {
        "ok": rc == 0,
        "user": user,
        "password_set": code == "P",
        "password_locked": code in {"L", "LK"},
        "status": code or "unknown",
        "error": "" if rc == 0 else (error or "unable to read account status"),
    }


def _apply_passwordless_unlock_group(user, passwordless, runner=run_command):
    """Keep screen-saver authentication aligned with the account password.

    Debian desktop PAM stacks commonly use ``nopasswdlogin`` as an explicit
    bypass.  Automatic LightDM login remains controlled by the separate
    ``autologin`` group, so setting a password must remove this bypass while
    clearing a password may restore it.  A failed group mutation is accepted
    only when an ``id`` readback proves the requested state already holds.
    """
    action = "-a" if passwordless else "-d"
    rc, _output, error = runner(["gpasswd", action, user, "nopasswdlogin"])
    if rc == 0:
        return True, ""
    membership_rc, membership, membership_error = runner(["id", "-nG", user])
    if membership_rc == 0:
        members = set(membership.split())
        already_applied = ("nopasswdlogin" in members) == passwordless
        if already_applied:
            return True, ""
    return False, error or membership_error or "cannot update screen-saver authentication policy"


def oobe_marker_for_user(user):
    if pwd is None:
        return None
    try:
        return pathlib.Path(pwd.getpwnam(user).pw_dir) / ".config" / "ming-os" / "oobe-account-done"
    except KeyError:
        return None


def _safe_directory(path, expected_uid):
    info = path.lstat()
    return bool(
        stat.S_ISDIR(info.st_mode) and not stat.S_ISLNK(info.st_mode)
        and info.st_uid == expected_uid
        and (os.name == "nt" or not info.st_mode & 0o022))


def _marker_context(user, marker_path=None, expected_uid=None):
    identity = None
    if pwd is not None:
        try:
            identity = pwd.getpwnam(user)
        except KeyError:
            identity = None
    marker = pathlib.Path(marker_path) if marker_path is not None else oobe_marker_for_user(user)
    if marker is None:
        return None
    if expected_uid is None:
        expected_uid = identity.pw_uid if identity is not None else marker.parent.stat().st_uid
    directories = [marker.parent]
    if marker_path is None and identity is not None:
        home = pathlib.Path(identity.pw_dir)
        directories = [home, home / ".config", marker.parent]
    if not all(_safe_directory(path, expected_uid) for path in directories):
        raise OSError("unsafe marker directory")
    parent_info = marker.parent.lstat()
    parent_fd = None
    if os.name != "nt":
        directory_flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(
            os, "O_NOFOLLOW", 0)
        parent_fd = os.open(marker.parent, directory_flags)
        opened_parent = os.fstat(parent_fd)
        if (opened_parent.st_ino != parent_info.st_ino
                or opened_parent.st_dev != parent_info.st_dev):
            os.close(parent_fd)
            raise OSError("marker directory changed while opening")
        try:
            marker_info = os.stat(marker.name, dir_fd=parent_fd, follow_symlinks=False)
        except OSError:
            os.close(parent_fd)
            raise
    else:
        marker_info = marker.lstat()
    if (stat.S_ISLNK(marker_info.st_mode) or not stat.S_ISREG(marker_info.st_mode)
            or marker_info.st_uid != expected_uid
            or (os.name != "nt" and marker_info.st_mode & 0o022)):
        if parent_fd is not None:
            os.close(parent_fd)
        raise OSError("unsafe marker file")
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    try:
        descriptor = os.open(
            marker.name if parent_fd is not None else marker, flags,
            **({"dir_fd": parent_fd} if parent_fd is not None else {}))
        with os.fdopen(descriptor, "r", encoding="utf-8") as handle:
            opened_info = os.fstat(handle.fileno())
            if (opened_info.st_ino != marker_info.st_ino
                    or opened_info.st_dev != marker_info.st_dev):
                raise OSError("marker changed while opening")
            value = handle.read(128).strip()
    finally:
        if parent_fd is not None:
            os.close(parent_fd)
    return marker, marker_info, expected_uid, parent_info, value


def _replace_marker_state(user, replacement, marker_path=None, expected_uid=None,
                          require_skipped=False):
    context = _marker_context(user, marker_path, expected_uid)
    if context is None:
        return True
    marker, marker_info, _uid, parent_info, marker_value = context
    if marker_value == replacement:
        return True
    if marker_value != "skipped":
        return not require_skipped
    marker = pathlib.Path(marker_path) if marker_path is not None else oobe_marker_for_user(user)
    temporary = None
    parent_fd = None
    temporary_name = None
    try:
        if os.name != "nt":
            directory_flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(
                os, "O_NOFOLLOW", 0)
            parent_fd = os.open(marker.parent, directory_flags)
            opened_parent = os.fstat(parent_fd)
            if (opened_parent.st_ino != parent_info.st_ino
                    or opened_parent.st_dev != parent_info.st_dev):
                return False
        temporary_directory = (
            "/proc/self/fd/%d" % parent_fd if parent_fd is not None else str(marker.parent))
        descriptor, temporary_name = tempfile.mkstemp(
            prefix=".oobe-account-done.", dir=temporary_directory)
        temporary = pathlib.Path(temporary_name)
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            handle.write(replacement + "\n")
            handle.flush()
            os.fsync(handle.fileno())
            os.fchmod(handle.fileno(), marker_info.st_mode & 0o777)
            if hasattr(os, "fchown"):
                os.fchown(handle.fileno(), marker_info.st_uid, marker_info.st_gid)
        current_parent = marker.parent.lstat()
        if (current_parent.st_ino != parent_info.st_ino
                or current_parent.st_dev != parent_info.st_dev):
            return False
        current_marker = (
            os.stat(marker.name, dir_fd=parent_fd, follow_symlinks=False)
            if parent_fd is not None else marker.lstat())
        if (current_marker.st_ino != marker_info.st_ino
                or current_marker.st_dev != marker_info.st_dev):
            return False
        if parent_fd is not None:
            os.replace(
                temporary.name, marker.name, src_dir_fd=parent_fd, dst_dir_fd=parent_fd)
        else:
            os.replace(temporary, marker)
        temporary = None
        if parent_fd is not None:
            os.fsync(parent_fd)
            descriptor = os.open(marker.name, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0),
                                 dir_fd=parent_fd)
            with os.fdopen(descriptor, "r", encoding="utf-8") as handle:
                return handle.read(128).strip() == replacement
        return marker.read_text(encoding="utf-8").strip() == replacement
    except FileNotFoundError:
        return False
    except OSError:
        return False
    finally:
        if temporary is not None:
            try:
                if parent_fd is not None:
                    os.unlink(temporary.name, dir_fd=parent_fd)
                else:
                    temporary.unlink()
            except OSError:
                pass
        if parent_fd is not None:
            os.close(parent_fd)


def retire_skipped_marker(user, marker_path=None, expected_uid=None):
    try:
        return _replace_marker_state(
            user, "configured", marker_path=marker_path, expected_uid=expected_uid)
    except FileNotFoundError:
        # A first-time password setup has no skipped marker to retire.
        return True
    except OSError:
        return False


def set_password(user, password, runner=run_command, marker_path=None):
    validate_user(user)
    password = (password or "").rstrip("\r\n")
    if not password or "\n" in password or "\r" in password or len(password) > 1024:
        return {"ok": False, "error": "password must be non-empty", "user": user}
    rc, _output, error = runner(["chpasswd"], "%s:%s\n" % (user, password))
    password = ""
    if rc != 0:
        return {"ok": False, "error": error or "password update failed", "user": user}
    group_ok, group_error = _apply_passwordless_unlock_group(user, False, runner=runner)
    if not group_ok:
        return {
            "ok": False,
            "error": "password updated but screen-saver password policy could not be enabled: " + group_error,
            "user": user,
        }
    status = password_status(user, runner=runner)
    status["ok"] = status["ok"] and status["password_set"]
    if not status["ok"] and not status["error"]:
        status["error"] = "password readback did not confirm the update"
    if status["ok"] and not retire_skipped_marker(user, marker_path=marker_path):
        status["ok"] = False
        status["error"] = "password updated but skipped OOBE marker could not be retired"
    return status


def clear_password(user, runner=run_command):
    validate_user(user)
    rc, _output, error = runner(["passwd", "-d", user])
    if rc != 0:
        return {"ok": False, "error": error or "password clear failed", "user": user}
    group_ok, group_error = _apply_passwordless_unlock_group(user, True, runner=runner)
    if not group_ok:
        return {
            "ok": False,
            "error": "password cleared but passwordless screen-saver policy could not be restored: " + group_error,
            "user": user,
        }
    status = password_status(user, runner=runner)
    status["ok"] = status["ok"] and not status["password_set"]
    if not status["ok"] and not status["error"]:
        status["error"] = "password readback did not confirm passwordless state"
    return status


def migrate_skipped(user, runner=run_command, marker_path=None, expected_uid=None):
    validate_user(user)
    try:
        context = _marker_context(user, marker_path, expected_uid)
    except (FileNotFoundError, OSError) as exc:
        return {"ok": False, "migrated": False, "user": user,
                "error": str(exc) or "unsafe OOBE marker"}
    if context is None:
        return {"ok": True, "migrated": False, "user": user, "error": ""}
    marker, _info, uid, _parent, value = context
    if value == "migrated-passwordless":
        return {"ok": True, "migrated": False, "user": user, "error": ""}
    if value != "skipped":
        return {"ok": False, "migrated": False, "user": user,
                "error": "OOBE marker is not skipped"}
    result = clear_password(user, runner=runner)
    if not result["ok"]:
        result["migrated"] = False
        return result
    try:
        replaced = _replace_marker_state(
            user, "migrated-passwordless", marker_path=marker_path,
            expected_uid=uid, require_skipped=True)
    except OSError:
        replaced = False
    if not replaced:
        return {"ok": False, "migrated": False, "user": user,
                "error": "password cleared but OOBE marker migration failed"}
    return {"ok": True, "migrated": True, "user": user, "error": ""}


def build_parser():
    parser = argparse.ArgumentParser(prog="ming-account-control")
    sub = add_required_subparsers(parser, "action")
    for action in ("status", "set-password", "clear-password", "migrate-skipped"):
        command = sub.add_parser(action)
        command.add_argument("--user", required=True)
        if action == "status":
            command.add_argument("--json", action="store_true")
    return parser


def legacy_release(path="/etc/ming-release"):
    """Only an identified pre-27 desktop can use the legacy migration entry."""
    try:
        records = pathlib.Path(path).read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeError):
        return False
    versions = [s.split("=", 1)[1].strip('"') for s in records if s.startswith("VERSION_ID=")]
    return len(versions) == 1 and bool(re.fullmatch(r"26(?:[.][0-9]+){1,2}(?:-[a-z0-9.]+)?", versions[0]))


def revoke_recovery_binding(user):
    """Invalidate root-only shared online grant before replacing credentials.

    This is called only from the authenticated root entry point. No site or
    network call; offline recovery-code storage remains independent.
    """
    if user != "ming":
        return
    path = pathlib.Path("/home/.ming-first-run/scallion-recovery-v1.json")
    if not os.path.lexists(path):
        return
    parent = path.parent.lstat()
    record = path.lstat()
    if (path.parent.resolve(strict=True) != path.parent or not stat.S_ISDIR(parent.st_mode)
            or parent.st_uid != 0 or parent.st_mode & 0o022
            or not stat.S_ISREG(record.st_mode) or record.st_uid != 0
            or record.st_nlink != 1 or stat.S_IMODE(record.st_mode) != 0o600):
        raise ValueError("无法安全撤销旧的账户恢复绑定。")
    path.unlink()
    fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def main(argv=None, stdin=None, stdout=None):
    args = build_parser().parse_args(argv)
    stdout = stdout or sys.stdout
    try:
        if args.action == "status":
            result = password_status(args.user)
        else:
            if os.geteuid() != 0:
                result = {"ok": False, "error": "authorization required"}
            elif not caller_may_change(args.user):
                result = {"ok": False, "error": "account does not match the active caller"}
            elif args.action in ("clear-password", "migrate-skipped") and not legacy_release():
                result = {"ok": False, "error": "当前系统不支持取消本机密码保护。"}
            elif args.action == "clear-password":
                result = clear_password(args.user)
            elif args.action == "migrate-skipped":
                result = migrate_skipped(args.user)
            else:
                source = stdin or sys.stdin
                secret = source.readline(1026)
                if secret.endswith("\n"):
                    secret = secret[:-1]
                if not legacy_release() and (len(secret) < 8 or len(secret.encode("utf-8")) > 511
                                              or ":" in secret or not secret.isprintable()):
                    result = {"ok": False, "error": "不符合本机密码要求。"}
                else:
                    # Serialize with the optional owner-recovery helper on
                    # real installations. Legacy/no-binding paths are unchanged.
                    optional_binding = pathlib.Path("/home/.ming-first-run/scallion-recovery-v1.json")
                    optional_pin = pathlib.Path("/etc/ming-update/scallion-recovery-pin.json")
                    if args.user == "ming" and (os.path.lexists(optional_binding) or optional_pin.is_file()):
                        import fcntl
                        with open("/run/ming-enroll-2702.lock", "ab") as lock:
                            fcntl.flock(lock, fcntl.LOCK_EX)
                            revoke_recovery_binding(args.user)
                            result = set_password(args.user, secret)
                    else:
                        result = set_password(args.user, secret)
                secret = ""
    except ValueError as exc:
        result = {"ok": False, "error": str(exc)}
    print(json.dumps(result, ensure_ascii=False, sort_keys=True), file=stdout)
    return 0 if result.get("ok") else 2


if __name__ == "__main__":
    raise SystemExit(main())
