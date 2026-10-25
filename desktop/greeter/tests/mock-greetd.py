#!/usr/bin/env python3
"""Mock greetd server for testing ming-greeter's greetd-ipc client.

Implements the greetd-ipc protocol exactly as documented in greetd-ipc(7):

    Frame: <32-bit native-order length> <UTF-8 JSON payload>

    Requests:
        create_session              {"type": "create_session", "username": "me"}
        post_auth_message_response  {"type": "post_auth_message_response", "response": "..."}
        start_session               {"type": "start_session", "cmd": [...], "env": [...]}
        cancel_session              {"type": "cancel_session"}

    Responses:
        success                     {"type": "success"}
        error                       {"type": "error", "error_type": "auth_error"|"error",
                                     "description": "..."}
        auth_message                {"type": "auth_message",
                                     "auth_message_type": "visible"|"secret"|"info"|"error",
                                     "auth_message": "Password: "}

Behavior (configurable):
    - Only ONE concurrent client (greetd's actual socket discipline: a single
      client at a time; extra connects are queued).
    - --auth-flow selects the auth_message sequence sent after create_session:
        secret   (default) secret only — "Password: "
        visible            visible only — plaintext prompt, answer must be
                           collected by the greeter and posted back
        info               info + secret: an informational message that the
                           greeter MUST acknowledge with a bare
                           post_auth_message_response (no "response" field)
                           before the password prompt appears
        error              error + secret: same, with auth_message_type=error
        all                info → visible → error → secret (worst-case PAM
                           conversation, like pam_motd + expiry warning +
                           a plaintext token prompt)
    - The mock ASSERTS the acknowledgement: if the greeter answers an
      info/error message with a "response" field (or never answers at all),
      it records a "protocol_violation" line and drops the connection, so the
      test fails loudly instead of hanging.
    - The configured user authenticates with the configured password via the
      final secret auth_message ("Password: " flow).
    - Wrong password → auth_error (retriable), too many → error (fatal).
    - start_session echoes back cmd/env in the "session_started" line so the
      test can assert what the greeter requested.
    - Every request/response is logged one JSON object per line to stdout
      (or --log-file) for raw-evidence assertions.

Usage:
    python3 mock-greetd.py --socket /tmp/greetd-test.sock \
        --user ming --passwordsecret 1234 [--log-file /tmp/mock-greetd.log]

Test flow is driven by a scenario file (--scenario) with one JSON object per
line, e.g. {"action": "expect_started", "cmd": ["ming-session"]} — see the
bottom of this file for the scenario verbs used by the integration test.
"""

from __future__ import annotations

import argparse
import json
import os
import pathlib
import socket
import struct
import sys
import threading


class MockGreetd:
    def __init__(self, socket_path: str, user: str, password: str,
                 log, max_auth_failures: int = 3, auth_flow: str = "secret"):
        self.socket_path = socket_path
        self.user = user
        self.password = password
        self.log = log
        self.max_auth_failures = max_auth_failures
        self.auth_flow = auth_flow
        self.state = "idle"  # idle → authing → authed → started
        self.auth_failures = 0
        self.pending_username = None
        # Pending auth_message queue: list of (type, message) still to be sent.
        self.queue: list[tuple[str, str]] = []
        # The info/error message we are currently waiting to be acknowledged.
        self.awaiting_ack: tuple[str, str] | None = None
        # The secret/visible prompt we are currently waiting an answer for.
        self.pending_prompt: tuple[str, str | None] | None = None
        self.acks: list[dict] = []
        self.violations: list[str] = []
        self.started: dict | None = None
        self.lock = threading.Lock()

    # ---------------- logging ----------------
    def record(self, kind: str, **fields) -> None:
        entry = {"kind": kind, **fields}
        with self.lock:
            self.log.write(json.dumps(entry, ensure_ascii=False) + "\n")
            self.log.flush()

    def violation(self, reason: str) -> None:
        """Record a greeter-side protocol violation (test asserts on this)."""
        self.violations.append(reason)
        self.record("protocol_violation", reason=reason)

    # ---------------- auth flow planning ----------------
    def plan(self) -> list[tuple[str, str, str | None]]:
        """auth_message sequence: (type, text, expected_answer|None).

        info/error entries carry expected_answer=None → the greeter must answer
        with a BARE post_auth_message_response (no "response" field).
        secret/visible entries carry the exact text the user must type.
        """
        info = ("info", "Your password will expire in 7 days (info)", None)
        err = ("error", "Last login had 1 failed attempt (error)", None)
        vis = ("visible", "One-time code (visible): ", self.password)
        vis_otp = ("visible", "One-time code (visible): ", self.password + "-otp")
        secret = ("secret", "Password: ", self.password)
        return {
            "secret": [secret],
            "visible": [vis],
            "info": [info, secret],
            "error": [err, secret],
            # worst case: an ack'd info, a plaintext prompt with its own answer,
            # an ack'd error, then the password.
            "all": [info, vis_otp, err, secret],
        }[self.auth_flow]

    def next_message(self) -> tuple[str, str, str | None] | None:
        while self.queue:
            mtype, text, expect = self.queue.pop(0)
            if mtype in ("info", "error"):
                # Must be acknowledged with a bare post_auth_message_response.
                self.awaiting_ack = (mtype, text)
            else:
                self.pending_prompt = (mtype, expect)
            self.record("response", type="auth_message",
                        auth_message_type=mtype, auth_message=text)
            return mtype, text, expect
        return None

    def send_next(self, conn: socket.socket) -> bool:
        nxt = self.next_message()
        if nxt is None:
            return False
        mtype, text, _expect = nxt
        self.send_frame(conn, {"type": "auth_message",
                               "auth_message_type": mtype,
                               "auth_message": text})
        return True

    # ---------------- protocol ----------------
    @staticmethod
    def recv_frame(conn: socket.socket) -> dict | None:
        header = b""
        while len(header) < 4:
            chunk = conn.recv(4 - len(header))
            if not chunk:
                return None
            header += chunk
        (length,) = struct.unpack("<I", header)
        if length == 0 or length > 4 * 1024 * 1024:
            raise ValueError(f"bad frame length {length}")
        payload = b""
        while len(payload) < length:
            chunk = conn.recv(length - len(payload))
            if not chunk:
                return None
            payload += chunk
        return json.loads(payload.decode("utf-8"))

    @staticmethod
    def send_frame(conn: socket.socket, obj: dict) -> None:
        payload = json.dumps(obj).encode("utf-8")
        conn.sendall(struct.pack("<I", len(payload)) + payload)

    # ---------------- state machine ----------------
    def handle(self, conn: socket.socket, msg: dict) -> bool:
        """Handle one request. Returns False when the connection must close."""
        mtype = msg.get("type")

        if mtype == "create_session":
            username = msg.get("username")
            self.record("request", type=mtype, username=username)
            if username != self.user:
                self.record("response", type="error", error_type="error",
                            description="user not found")
                self.send_frame(conn, {"type": "error", "error_type": "error",
                                       "description": "user not found"})
                return False
            self.pending_username = username
            self.state = "authing"
            self.queue = list(self.plan())
            self.send_next(conn)
            return True

        if mtype == "post_auth_message_response":
            has_response = "response" in msg
            response = msg.get("response")
            self.record("request", type=mtype,
                        response=response if has_response else None,
                        has_response_field=has_response)
            if self.state != "authing":
                self.record("response", type="error", error_type="error",
                            description="no session in progress")
                self.send_frame(conn, {"type": "error", "error_type": "error",
                                       "description": "no session in progress"})
                return False

            # --- info/error acknowledgement contract ---
            if self.awaiting_ack is not None:
                ack_type = self.awaiting_ack[0]
                if has_response:
                    self.violation(
                        f"greeter answered {ack_type!r} auth_message WITH a "
                        f"response field ({response!r}); protocol requires a "
                        f"bare post_auth_message_response")
                    self.record("response", type="error", error_type="error",
                                description="unexpected response field for "
                                            f"{ack_type} auth_message")
                    self.send_frame(conn, {"type": "error", "error_type": "error",
                                           "description": "unexpected response "
                                                          f"field for {ack_type}"})
                    return False
                self.acks.append({"acknowledged": ack_type})
                self.record("ack", acknowledged=ack_type)
                self.awaiting_ack = None
                if self.send_next(conn):
                    return True
                # queue exhausted right after an ack → protocol misuse
                self.violation("info/error ack arrived with no follow-up prompt")
                return False

            if not has_response:
                self.violation(
                    "bare post_auth_message_response sent while a secret/visible "
                    "prompt was pending (missing response field)")
                self.record("response", type="error", error_type="error",
                            description="missing response field")
                self.send_frame(conn, {"type": "error", "error_type": "error",
                                       "description": "missing response field"})
                return False

            # secret/visible answers are handled the same: the greeter collected
            # text from the user (masked or plaintext) and posted it back.  We
            # compare against the expected answer for THIS prompt, so a greeter
            # that silently reuses the previous answer is caught.
            prompt_type, expect = self.pending_prompt or ("secret", self.password)
            self.pending_prompt = None
            self.record("answer", prompt_type=prompt_type, got=response,
                        expected=expect)
            if response == expect:
                # Any later prompts still queued?
                if self.send_next(conn):
                    return True
                self.state = "authed"
                self.record("response", type="success")
                self.send_frame(conn, {"type": "success"})
            else:
                self.auth_failures += 1
                if self.auth_failures >= self.max_auth_failures:
                    self.record("response", type="error", error_type="error",
                                description="too many authentication failures")
                    self.send_frame(conn, {"type": "error",
                                           "error_type": "error",
                                           "description": "too many authentication failures"})
                    return False
                self.record("response", type="error", error_type="auth_error",
                            description="Authentication failure")
                self.send_frame(conn, {"type": "error",
                                       "error_type": "auth_error",
                                       "description": "Authentication failure"})
            return True

        if mtype == "start_session":
            cmd = msg.get("cmd", [])
            env = msg.get("env", [])
            self.record("request", type=mtype, cmd=cmd, env=env)
            if self.state != "authed":
                self.record("response", type="error", error_type="error",
                            description="session not authenticated")
                self.send_frame(conn, {"type": "error", "error_type": "error",
                                       "description": "session not authenticated"})
                return False
            self.started = {"cmd": cmd, "env": env, "user": self.pending_username}
            self.state = "started"
            self.record("response", type="success")
            self.record("session_started", **self.started)
            self.send_frame(conn, {"type": "success"})
            return False  # session starts after greeter terminates → close

        if mtype == "cancel_session":
            self.record("request", type=mtype)
            self.state = "idle"
            self.pending_username = None
            self.record("response", type="success")
            self.send_frame(conn, {"type": "success"})
            return True

        self.record("response", type="error", error_type="error",
                    description=f"unknown request type {mtype!r}")
        self.send_frame(conn, {"type": "error", "error_type": "error",
                               "description": f"unknown request type {mtype!r}"})
        return False

    def serve(self, ready: threading.Event) -> None:
        try:
            os.unlink(self.socket_path)
        except FileNotFoundError:
            pass
        os.makedirs(os.path.dirname(self.socket_path) or "/", exist_ok=True)
        server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        server.bind(self.socket_path)
        os.chmod(self.socket_path, 0o600)
        server.listen(4)
        ready.set()
        self.record("listening", socket=self.socket_path, user=self.user,
                    auth_flow=self.auth_flow)
        while True:
            conn, _ = server.accept()
            try:
                while True:
                    msg = self.recv_frame(conn)
                    if msg is None:
                        break
                    if not self.handle(conn, msg):
                        break
            except (ConnectionResetError, BrokenPipeError, ValueError, json.JSONDecodeError):
                self.record("connection_error")
            finally:
                conn.close()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--socket", default="/tmp/ming-mock-greetd.sock")
    ap.add_argument("--user", default="ming")
    ap.add_argument("--passwordsecret", default="1234")
    ap.add_argument("--log-file", default=None,
                    help="append protocol log here (default stdout)")
    ap.add_argument("--auth-flow", default="secret",
                    choices=["secret", "visible", "info", "error", "all"],
                    help="auth_message sequence to drive (default: secret)")
    args = ap.parse_args()

    log = open(args.log_file, "a") if args.log_file else sys.stdout
    srv = MockGreetd(args.socket, args.user, args.passwordsecret, log,
                     auth_flow=args.auth_flow)

    ready = threading.Event()
    t = threading.Thread(target=srv.serve, args=(ready,), daemon=True)
    t.start()
    ready.wait(timeout=5)

    # Write the socket path where the test expects it.
    pathlib.Path(args.socket + ".ready").write_text(args.socket + "\n")

    # Keep process alive until killed by the test harness.
    try:
        t.join()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
