"""One-shot user session observer installed only after a normal first desktop and reboot."""
import json
import os
from pathlib import Path
import pwd
import re
import runpy
import subprocess
import sys
import time
import traceback

PROGRAM = "/usr/local/lib/ming-qa-enroll.py"
AUTOSTART = "/etc/xdg/autostart/ming-qa-enroll.desktop"
HOME = Path("/home/ming")
TEST_FILE = HOME / "QA-2702.txt"
CONTENTS = "可丢弃的本机资料 · 27.0.2\n".encode()
REQUEST = HOME / ".config/ming-os/request-owner-setup"
OUTPUT = HOME / ".cache/ming-qa-enroll"
READY = (619, 647)
BUTTON_SCRIPT = "/usr/local/lib/ming-qa-settings-button.py"
ACTION = "org.freedesktop.policykit.exec"


def check(condition):
    if not condition:
        raise RuntimeError("session gate failed")


def invoke(*args, stdin=b"", expected=0):
    result = subprocess.run(args, input=stdin, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                            timeout=12)
    check(result.returncode == expected)
    return result.stdout.strip()


def ready(sha):
    check(sys.flags.isolated and __debug__ and sys.platform == "linux"
          and os.getuid() == os.geteuid() == 1000 and pwd.getpwuid(1000).pw_name == "ming"
          and Path(__file__).resolve(strict=True) == Path(PROGRAM) and Path.home() == HOME
          and HOME.resolve(strict=True) == HOME and HOME.stat().st_uid == 1000
          and os.environ.get("DBUS_SESSION_BUS_ADDRESS") and re.fullmatch(r":[0-9]+(?:\.0)?", os.getenv("DISPLAY", ""))
          and os.listdir("/sys/class/net") == ["lo"] and "boot=live" not in Path("/proc/cmdline").read_text().split()
          and Path("/etc/ming-ota-slot").read_text().strip() == "A")
    dmi = Path("/sys/class/dmi/id")
    check([(dmi / k).read_text().strip() for k in ("sys_vendor", "product_name", "product_version")] ==
          ["QEMU", "Ming2702QA", "enroll"])
    build = json.loads(Path("/etc/ming-os-build.json").read_bytes())
    check(re.fullmatch("[a-f0-9]{40}", sha) and build["source_commit"] == sha
          and build["version"] == "27.0.2" and build["architecture"] == "amd64"
          and invoke("/usr/bin/systemd-detect-virt", "--vm") in (b"kvm", b"qemu"))
    check(OUTPUT.parent.resolve(strict=True) == OUTPUT.parent
          and json.loads((HOME / ".config/ming/settings.json").read_bytes())["oobe"]["completed"] is True)
    OUTPUT.mkdir(mode=0o700)


def run_session():
    import dbus
    bus = dbus.SystemBus()
    login = "org.freedesktop.login1"
    manager = bus.get_object(login, "/org/freedesktop/login1")
    path = dbus.Interface(manager, login + ".Manager").GetSessionByPID(dbus.UInt32(os.getpid()), timeout=5)
    state = dbus.Interface(bus.get_object(login, path), "org.freedesktop.DBus.Properties").GetAll(
        login + ".Session", timeout=5)
    check(state["User"][0] == 1000 and state["Seat"][0] == "seat0" and state["Type"] == "x11"
          and state["Class"] == "user" and state["Active"] and not state["Remote"]
          and state["Service"] == "ming-deferred")
    wait_pointer(READY)


def wait_pointer(point):
    from Xlib.display import Display
    conn = Display()
    try:
        root = conn.screen().root
        deadline = time.monotonic() + 140
        while time.monotonic() < deadline:
            geometry = root.get_geometry()
            pointer = root.query_pointer()
            if ((geometry.width, geometry.height) == (1280, 800)
                    and abs(pointer.root_x - point[0]) <= 1 and abs(pointer.root_y - point[1]) <= 1):
                return
            time.sleep(.25)
        raise TimeoutError()
    finally:
        conn.close()


def no_polkit_grant():
    # Explicit D-Bus result rather than interpreting a missing authentication
    # agent, tool startup error or a timeout as a negative authorization.
    import dbus
    bus = dbus.SystemBus()
    subject = ("system-bus-name", {"name": dbus.String(bus.get_unique_name(), variant_level=1)})
    peer = bus.get_object("org.freedesktop.PolicyKit1", "/org/freedesktop/PolicyKit1/Authority")
    allowed, _, _ = dbus.Interface(peer, "org.freedesktop.PolicyKit1.Authority").CheckAuthorization(
        subject, ACTION, dbus.Dictionary({}, signature="ss"), dbus.UInt32(0), "", timeout=8)
    check(not allowed)


def empty_polkit_pam_denied():
    # The actual installed policy's PAM stack, as the same local test UID.
    # Supply a single empty response only. No agent, prompt text, logging,
    # privilege request, system password or alternate user is involved.
    import ctypes as c
    check(any(Path(path, "polkit-1").is_file() for path in ("/etc/pam.d", "/usr/lib/pam.d")))
    pam = c.CDLL("libpam.so.0")
    libc = c.CDLL(None)
    libc.calloc.argtypes, libc.calloc.restype = [c.c_size_t, c.c_size_t], c.c_void_p
    libc.strdup.argtypes, libc.strdup.restype = [c.c_char_p], c.c_void_p

    class Message(c.Structure):
        _fields_ = [("style", c.c_int), ("message", c.c_void_p)]

    class Response(c.Structure):
        _fields_ = [("reply", c.c_void_p), ("result", c.c_int)]

    callback = c.CFUNCTYPE(c.c_int, c.c_int, c.POINTER(c.POINTER(Message)),
                           c.POINTER(c.POINTER(Response)), c.c_void_p)
    answered = []

    @callback
    def respond(count, questions, output, data):
        if count != 1 or not questions or not questions[0] or not output:
            return 19  # PAM_CONV_ERR
        style = questions[0].contents.style
        if style not in (1, 3, 4) or (style == 1 and answered):
            return 19
        answer = c.cast(libc.calloc(1, c.sizeof(Response)), c.POINTER(Response))
        if not answer:
            return 5
        if style == 1:  # PAM_PROMPT_ECHO_OFF
            answer[0].reply = libc.strdup(b"")
            answered.append(True)
        output[0] = answer
        return 0

    class Conversation(c.Structure):
        _fields_ = [("callback", callback), ("data", c.c_void_p)]

    conversation = Conversation(respond, None)
    handle = c.c_void_p()
    pam.pam_start.argtypes = (c.c_char_p, c.c_char_p, c.POINTER(Conversation), c.POINTER(c.c_void_p))
    pam.pam_authenticate.argtypes = pam.pam_end.argtypes = (c.c_void_p, c.c_int)
    check(pam.pam_start(b"polkit-1", b"ming", c.byref(conversation), c.byref(handle)) == 0)
    result = 4
    try:
        result = pam.pam_authenticate(handle, 0)
        check(answered == [True] and result == 7)  # PAM_AUTH_ERR only
    finally:
        check(pam.pam_end(handle, result) == 0)


def deferred():
    # The installed user's actual policy, never an injected polkit agent or
    # root process. These operations must be denied, including empty input.
    check(not os.path.lexists(REQUEST) and not os.path.lexists(TEST_FILE))
    invoke("/usr/bin/sudo", "-kn", "--", "/usr/bin/true", expected=1)
    invoke("/usr/bin/sudo", "-kS", "-p", "", "--", "/usr/bin/true", stdin=b"\n", expected=1)
    check(invoke("/usr/bin/pkaction", "--action-id", ACTION) == ACTION.encode())
    no_polkit_grant()
    empty_polkit_pam_denied()
    for binary in ("/usr/sbin/sshd", "/usr/sbin/xrdp", "/usr/sbin/dropbear"):
        check(not os.path.lexists(binary))
    with TEST_FILE.open("xb") as stream:
        stream.write(CONTENTS)
        stream.flush()
        os.fsync(stream.fileno())


def main(sha):
    os.umask(0o077)
    ready(sha)
    try:
        run_session()
        deferred()
        with (OUTPUT / "deferred").open("xb") as stream:
            stream.write(b"checked\n")
            stream.flush()
            os.fsync(stream.fileno())
        controls = runpy.run_path(BUTTON_SCRIPT)
        def note(stage):
            check(stage in controls["STAGES"])
            with (OUTPUT / "stage-tmp").open("x") as stream:
                stream.write(stage)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(OUTPUT / "stage-tmp", OUTPUT / "stage")
        note("launch")
        proc = subprocess.Popen(["/usr/local/bin/ming-settings", "--page", "account"],
                                env={**os.environ, "GTK_A11Y": "atspi"}, stdin=subprocess.DEVNULL,
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        note("release")
        wait_pointer(controls["GO"])
        check(not os.path.lexists(REQUEST))
        controls["drive"](proc, note)
    except Exception as error:
        lines = [f.lineno for f in traceback.extract_tb(error.__traceback__) if f.filename == PROGRAM]
        with (OUTPUT / "error").open("x") as stream:
            json.dump(lines[-4:], stream)
        raise


if __name__ == "__main__":
    try:
        main(sys.argv[1])
    except Exception:
        raise SystemExit(1) from None
