#!/usr/bin/env python3
"""End-to-end driver: real ming-greeter (GTK4) against mock-greetd.py.

Proves the P2-6 fix: greetd's auth_message types are all answered correctly.

For each --auth-flow (secret / visible / info / error / all):
  1. start mock-greetd.py with that flow,
  2. start the REAL ming-greeter with GREETD_SOCK pointing at it,
  3. drive the GUI with xdotool: select the user, type into whichever input is
     on screen (masked password or plaintext visible entry), press Enter/登录,
  4. assert from the mock's protocol log that
        - info/error were acknowledged with a BARE post_auth_message_response
          (has_response_field == false),
        - visible prompts got their answer posted back,
        - no "protocol_violation" line was recorded,
        - start_session carried a 3-element argv array.

Exit code 0 = all flows passed.

Usage:
    python3 tests/e2e-auth-flows.py --binary /path/to/ming-greeter \
        --mock tests/mock-greetd.py --display :64
"""


import argparse
import json
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import time

PASSWORD = "1234"


def default_greeter_user() -> str:
    """Mirror ming-greeter's load_users() default: the first uid in
    [1000, 65534) whose shell is not nologin/false.  The greeter pre-selects
    that account, so the driver must point the mock at the same name instead of
    poking the GTK dropdown."""
    try:
        with open("/etc/passwd", encoding="utf-8") as fh:
            for line in fh:
                f = line.rstrip("\n").split(":")
                if len(f) < 7:
                    continue
                try:
                    uid = int(f[2])
                except ValueError:
                    continue
                if not (uid == 0 or 1000 <= uid < 65534):
                    continue
                if "nologin" in f[6] or f[6] == "false":
                    continue
                if uid >= 1000:
                    return f[0]
    except OSError:
        pass
    return "root"
OTP = PASSWORD + "-otp"          # answer expected for the "all" flow's visible prompt


class Runner:
    def __init__(self, binary: str, mock: str, display: str, keep: bool = False):
        self.binary = binary
        self.mock = mock
        self.display = display
        self.keep = keep
        self.tmp = tempfile.mkdtemp(prefix="greeter-e2e-")

    # ---------------- helpers ----------------
    def env(self) -> dict:
        e = dict(os.environ)
        e["DISPLAY"] = self.display
        e["GDK_BACKEND"] = "x11"
        e["HOME"] = os.environ.get("HOME", "/root")
        e["XDG_RUNTIME_DIR"] = e.get("XDG_RUNTIME_DIR", "/tmp/runtime-root")
        return e

    def wait_socket(self, path: str, timeout: float = 10.0) -> bool:
        deadline = time.time() + timeout
        while time.time() < deadline:
            if os.path.exists(path):
                return True
            time.sleep(0.05)
        return False

    def log_lines(self, path: str) -> "list[dict]":
        if not os.path.exists(path):
            return []
        out = []
        for line in pathlib.Path(path).read_text().splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                out.append(json.loads(line))
            except json.JSONDecodeError:
                out.append({"kind": "unparsed", "raw": line})
        return out

    def xdo(self, *args: str, timeout: float = 10) -> subprocess.CompletedProcess:
        return subprocess.run(["xdotool", *args], env=self.env(),
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True, timeout=timeout)

    def find_window(self, name: str = "Ming OS", timeout: float = 15.0) -> "str | None":
        deadline = time.time() + timeout
        while time.time() < deadline:
            r = self.xdo("search", "--name", name)
            if r.returncode == 0 and r.stdout.strip():
                return r.stdout.split()[0]
            time.sleep(0.2)
        return None

    # ---------------- one flow ----------------
    def run_flow(self, flow: str) -> dict:
        sock = os.path.join(self.tmp, f"mock-{flow}.sock")
        log = os.path.join(self.tmp, f"mock-{flow}.log")
        greeter_log = os.path.join(self.tmp, f"greeter-{flow}.log")
        for p in (sock, log):
            if os.path.exists(p):
                os.unlink(p)

        user = default_greeter_user()
        mock = subprocess.Popen(
            [sys.executable, self.mock, "--socket", sock, "--user", user,
             "--passwordsecret", PASSWORD, "--log-file", log,
             "--auth-flow", flow],
            env=self.env(), stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        result = {"flow": flow, "ok": False, "errors": [], "log": log,
                  "greeter_log": greeter_log, "user": user}
        try:
            if not self.wait_socket(sock, 10):
                result["errors"].append("mock greetd socket never appeared")
                return result

            env = self.env()
            env["GREETD_SOCK"] = sock
            gerr = open(greeter_log, "wb")
            greeter = subprocess.Popen([self.binary], env=env,
                                       stdout=gerr, stderr=subprocess.STDOUT)
            try:
                wid = self.find_window("Ming OS", 15)
                if wid is None:
                    result["errors"].append("greeter window not found on display")
                    return result
                result["wid"] = wid
                self.xdo("windowactivate", "--sync", wid)

                # Drive the GUI prompt by prompt: after each auth_message that
                # needs input (secret/visible) type the answer for THAT prompt
                # and press Enter.  info/error need no keystroke (the greeter
                # acknowledges them by itself).
                def answer_for(prompt_type: str) -> str:
                    if prompt_type == "visible" and flow == "all":
                        return OTP
                    return PASSWORD

                time.sleep(1.0)
                # The greeter requires a non-empty password before it will even
                # connect, so seed the first keystroke.
                self.xdo("type", "--delay", "25", PASSWORD)
                self.xdo("key", "Return")

                seen_prompts = 0
                deadline = time.time() + 40
                while time.time() < deadline:
                    lines = self.log_lines(log)
                    if any(l.get("kind") == "session_started" for l in lines):
                        break
                    prompts = [l for l in lines if l.get("kind") == "response"
                               and l.get("type") == "auth_message"
                               and l.get("auth_message_type") in ("secret", "visible")]
                    if len(prompts) > seen_prompts:
                        seen_prompts = len(prompts)
                        pt = prompts[-1]["auth_message_type"]
                        time.sleep(0.35)  # let GTK switch the visible entry
                        self.xdo("type", "--delay", "25", answer_for(pt))
                        self.xdo("key", "Return")
                    time.sleep(0.2)

                # The greeter quits itself after a successful start_session.
                try:
                    greeter.wait(timeout=15)
                except subprocess.TimeoutExpired:
                    result["errors"].append("greeter did not exit after start_session")
            finally:
                if greeter.poll() is None:
                    greeter.terminate()
                    try:
                        greeter.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        greeter.kill()
                gerr.close()
        finally:
            mock.terminate()
            try:
                mock.wait(timeout=5)
            except subprocess.TimeoutExpired:
                mock.kill()

        # ---------------- assertions on the mock's raw log ----------------
        lines = self.log_lines(log)
        result["log_lines"] = lines

        violations = [l for l in lines if l.get("kind") == "protocol_violation"]
        if violations:
            result["errors"].append(f"protocol violations: {violations}")

        acks = [l for l in lines if l.get("kind") == "ack"]
        expect_acks = {"info": 1, "error": 1, "all": 2}.get(flow, 0)
        if len(acks) != expect_acks:
            result["errors"].append(
                f"expected {expect_acks} info/error ack(s), got {len(acks)}")

        # Every ack must have arrived WITHOUT a response field.
        for l in lines:
            if l.get("kind") == "request" and l.get("type") == "post_auth_message_response":
                pass  # has_response_field checked below
        acks_with_field = [
            l for l in lines
            if l.get("kind") == "ack" and l.get("has_response_field") is True]
        if acks_with_field:
            result["errors"].append("ack carried a response field")

        # visible prompts must have been answered with the OTP text.
        answers_log = [l for l in lines if l.get("kind") == "answer"]
        if flow in ("visible", "all"):
            vis = [a for a in answers_log if a.get("prompt_type") == "visible"]
            if not vis:
                result["errors"].append("no answer recorded for the visible prompt")
            else:
                got = vis[-1].get("got")
                want = PASSWORD if flow == "visible" else OTP
                if got != want:
                    result["errors"].append(
                        f"visible answer mismatch: got {got!r} want {want!r}")

        started = [l for l in lines if l.get("kind") == "session_started"]
        if not started:
            result["errors"].append("start_session never reached the mock")
        else:
            cmd = started[-1].get("cmd") or []
            result["cmd"] = cmd
            # argv must be SEPARATED: ["ming-session", "--session=X"].
            # The bug was ["ming-session", "ming-session --session=X"], i.e. the
            # whole command line smuggled into argv[1] as a single argument.
            if len(cmd) != 2:
                result["errors"].append(
                    f"cmd argv has {len(cmd)} element(s), want 2: {cmd}")
            elif cmd[0] != "ming-session":
                result["errors"].append(f"argv[0] is not the program name: {cmd}")
            elif not cmd[1].startswith("--session="):
                result["errors"].append(f"argv[1] is not --session=...: {cmd}")
            elif " " in cmd[1]:
                result["errors"].append(
                    f"argv[1] looks like a whole command line, not one argument: {cmd}")
            elif cmd[1] != "--session=" + result.get("session", "ming-session"):
                result["errors"].append(f"argv[1] session name mismatch: {cmd}")

        result["ok"] = not result["errors"]
        return result

    def cleanup(self) -> None:
        if not self.keep:
            shutil.rmtree(self.tmp, ignore_errors=True)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--binary", required=True)
    ap.add_argument("--mock", required=True)
    ap.add_argument("--display", default=":64")
    ap.add_argument("--flows", default="secret,visible,info,error,all")
    ap.add_argument("--keep", action="store_true",
                    help="keep temp dir (logs) instead of deleting it")
    args = ap.parse_args()

    runner = Runner(args.binary, args.mock, args.display, keep=args.keep)
    failures = 0
    try:
        for flow in args.flows.split(","):
            flow = flow.strip()
            if not flow:
                continue
            res = runner.run_flow(flow)
            print(f"\n===== flow={flow}  {'PASS' if res['ok'] else 'FAIL'} =====")
            for l in res.get("log_lines", []):
                if l.get("kind") in ("request", "ack", "answer", "session_started",
                                     "protocol_violation"):
                    print("  " + json.dumps(l, ensure_ascii=False))
            if res.get("cmd") is not None:
                print(f"  cmd argv = {json.dumps(res['cmd'])}")
            for e in res["errors"]:
                print(f"  ERROR: {e}")
            if not res["ok"]:
                failures += 1
                print(f"  logs kept: {res['log']} {res['greeter_log']}")
    finally:
        if failures:
            print(f"\n(e2e temp dir kept for inspection: {runner.tmp})")
        else:
            runner.cleanup()

    print(f"\nE2E RESULT: {'ALL FLOWS PASS' if failures == 0 else f'{failures} flow(s) FAILED'}")
    return 0 if failures == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
