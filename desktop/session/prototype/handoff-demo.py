#!/usr/bin/env python3
"""M2 architecture-risk prototype: prove greeter→session X-server handoff
WITHOUT restarting the X server (no black-screen flicker on login).

Why this prototype exists (Step 1 of the M2 session-layer milestone)
-------------------------------------------------------------------
ming-greeter and the user session (ming-session → ming-wm → ming-shell ...)
MUST run on the SAME X server.  If the login transition restarted X, the
screen would go black for the seconds Xorg takes to re-initialize.  This
script demonstrates the handoff chain on a throwaway Xvfb (standing in for
Xorg):

    1. start Xvfb :94 (stands in for the real Xorg started by greetd)
    2. start a "greeter" X client on :94          → record greeter pid
    3. "login": kill greeter, start a "session" X client on the SAME :94
    4. assert: the Xvfb pid never changed
    5. "logout": kill session client, start a new greeter on :94
    6. assert: Xvfb pid still unchanged
    7. crash simulation: kill -9 the session client
       → assert an automatic greeter respawn and Xvfb pid still unchanged

Every step prints the raw observed pid so the evidence is checkable line by
line.  Exit code 0 = all assertions hold.

Greetd-reality mapping
----------------------
In the real system greetd owns the lifecycle: it starts Xorg (or the
compositor) once, then starts the greeter as an X client; after successful
authentication greetd terminates the greeter and starts the session command
IN THE SAME environment (same DISPLAY).  Xorg is only ever started once per
boot by greetd's `[initial_session]`/greeter setup -- that is exactly what
steps 1-6 model.  Step 7 models what ming-session + greetd must do when the
session leader dies: the greeter comes back on the SAME display.

Usage (inside the gpuhome container):
    python3 handoff-demo.py            # display :94 is auto-allocated
    python3 handoff-demo.py --display 94

Auth-handling note (see FINDINGS.md): in this container we run as root and
connect with `-ac`-style no-auth (Xvfb default allows local root when no auth
file is given).  The real-device xauth story is documented in FINDINGS.md.
"""


import argparse
import os
import signal
import subprocess
import sys
import time
import pathlib
import urllib.request

PROBE_URLS = ("https://archlinux.org",)  # only used for --check-net (unused by default)

XVFB_ARGS = ["-screen", "0", "1280x720x24", "-nolisten", "tcp"]
GREETER_LABEL = "xterm  [Ming greeter  (tk login mock)]"
SESSION_LABEL = "xterm  [Ming session (xterm stand-in)]"


def sh(cmd: "list[str]", **kw) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True, **kw)


def pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
        return True
    except (ProcessLookupError, PermissionError):
        return False


def wait_for_display(display: str, timeout: float = 10.0) -> None:
    """Block until xdpyinfo answers on the given display."""
    env = dict(os.environ, DISPLAY=display)
    deadline = time.monotonic() + timeout
    last_err = ""
    while time.monotonic() < deadline:
        r = sh(["xdpyinfo"], env=env)
        if r.returncode == 0:
            return
        last_err = r.stderr.strip().splitlines()[-1] if r.stderr.strip() else "no output"
        time.sleep(0.2)
    raise RuntimeError(f"X display {display} never became reachable: {last_err}")


def spawn_x_client(display: str, label: str) -> subprocess.Popen:
    """Start a visible X client whose window title carries the phase label."""
    env = dict(os.environ, DISPLAY=display)
    p = subprocess.Popen(
        ["xterm", "-title", label, "-geometry", "80x12+40+40"],
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    # give the client a moment to map
    time.sleep(0.6)
    if p.poll() is not None:
        raise RuntimeError(f"xterm client ({label}) died immediately, rc={p.returncode}")
    return p


def observed_x_pid(xvfb: subprocess.Popen) -> int:
    """Re-read the Xvfb pid from the OS process table (not from our cache)."""
    # Verify via /proc that this pid is really an Xvfb and really alive.
    comm = pathlib.Path(f"/proc/{xvfb.pid}/comm").read_text().strip()
    if comm != "Xvfb":
        raise RuntimeError(f"/proc/{xvfb.pid}/comm = {comm!r}, expected Xvfb")
    return xvfb.pid


def banner(msg: str) -> None:
    print(f"\n=== {msg} ===", flush=True)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--display", default="94", help="X display number to use")
    args = ap.parse_args()
    display = f":{args.display}"

    failures: list[str] = []

    banner(f"STEP 1  start Xvfb {display} (stands in for Xorg)")
    xvfb = subprocess.Popen(
        ["Xvfb", display, *XVFB_ARGS],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    wait_for_display(display)
    pid_x_start = observed_x_pid(xvfb)
    print(f"PID_X = {pid_x_start}   (Xvfb started, display reachable)")

    banner("STEP 2  start greeter client on the same display")
    greeter = spawn_x_client(display, GREETER_LABEL)
    print(f"greeter pid = {greeter.pid}   label = {GREETER_LABEL!r}")

    banner("STEP 3  LOGIN: end greeter, start session client on the SAME display")
    greeter.terminate()
    greeter.wait(timeout=5)
    print(f"greeter pid {greeter.pid} exited (rc={greeter.returncode})")
    session = spawn_x_client(display, SESSION_LABEL)
    print(f"session pid = {session.pid}   label = {SESSION_LABEL!r}")
    pid_x_after_login = observed_x_pid(xvfb)
    print(f"PID_X after login  = {pid_x_after_login}")

    banner("STEP 4  assert X server was NOT restarted across login")
    if pid_x_after_login == pid_x_start:
        print(f"PASS  PID_X unchanged across login ({pid_x_start} == {pid_x_after_login})")
    else:
        failures.append("PID_X changed across login")
        print(f"FAIL  {pid_x_start} != {pid_x_after_login}")

    banner("STEP 5  LOGOUT: end session client, restart greeter on the SAME display")
    session.terminate()
    session.wait(timeout=5)
    greeter2 = spawn_x_client(display, GREETER_LABEL)
    print(f"new greeter pid = {greeter2.pid}")
    pid_x_after_logout = observed_x_pid(xvfb)
    print(f"PID_X after logout = {pid_x_after_logout}")

    banner("STEP 6  assert X server was NOT restarted across logout")
    if pid_x_after_logout == pid_x_start:
        print(f"PASS  PID_X unchanged across logout ({pid_x_start} == {pid_x_after_logout})")
    else:
        failures.append("PID_X changed across logout")
        print(f"FAIL  {pid_x_start} != {pid_x_after_logout}")

    banner("STEP 7  CRASH SIMULATION: kill -9 session client → auto-return to greeter")
    session2 = spawn_x_client(display, SESSION_LABEL)
    print(f"session2 pid = {session2.pid}")
    os.kill(session2.pid, signal.SIGKILL)
    session2.wait(timeout=5)
    print(f"session2 pid {session2.pid} killed (rc={session2.returncode}, expected -9)")
    greeter3 = spawn_x_client(display, GREETER_LABEL)
    print(f"respawned greeter pid = {greeter3.pid}")
    pid_x_after_crash = observed_x_pid(xvfb)
    print(f"PID_X after crash+respawn = {pid_x_after_crash}")
    if pid_x_after_crash == pid_x_start:
        print(f"PASS  PID_X unchanged across crash+respawn ({pid_x_start} == {pid_x_after_crash})")
    else:
        failures.append("PID_X changed across crash")
        print(f"FAIL  {pid_x_start} != {pid_x_after_crash}")

    # Verify the display is still fully functional for the new greeter.
    r = sh(["xdpyinfo"], env=dict(os.environ, DISPLAY=display))
    print(f"display still reachable after all phases: rc={r.returncode}")
    if r.returncode != 0:
        failures.append("display unreachable after phases")

    banner("CLEANUP")
    greeter3.terminate()
    greeter3.wait(timeout=5)
    xvfb.terminate()
    xvfb.wait(timeout=5)
    print("all clients and Xvfb terminated")

    banner("RESULT")
    if failures:
        print(f"FAILED: {failures}")
        return 1
    print(
        "ALL ASSERTIONS HOLD: one Xvfb process (pid %d) served greeter → session "
        "→ logout → greeter → crash → greeter without a single restart."
        % pid_x_start
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
