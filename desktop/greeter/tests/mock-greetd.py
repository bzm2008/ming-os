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
    - The configured user authenticates with the configured password via a
      secret auth_message ("Password: " flow).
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
                 log, max_auth_failures: int = 3):
        self.socket_path = socket_path
        self.user = user
        self.password = password
        self.log = log
        self.max_auth_failures = max_auth_failures
        self.state = "idle"  # idle → authing → started
        self.auth_failures = 0
        self.pending_username = None
        self.started: dict | None = None
        self.lock = threading.Lock()

    # ---------------- logging ----------------
    def record(self, kind: str, **fields) -> None:
        entry = {"kind": kind, **fields}
        with self.lock:
            self.log.write(json.dumps(entry, ensure_ascii=False) + "\n")
            self.log.flush()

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
            self.record("response", type="auth_message",
                        auth_message_type="secret", auth_message="Password: ")
            self.send_frame(conn, {"type": "auth_message",
                                   "auth_message_type": "secret",
                                   "auth_message": "Password: "})
            return True

        if mtype == "post_auth_message_response":
            response = msg.get("response")
            self.record("request", type=mtype,
                        response=response if response else None)
            if self.state != "authing":
                self.record("response", type="error", error_type="error",
                            description="no session in progress")
                self.send_frame(conn, {"type": "error", "error_type": "error",
                                       "description": "no session in progress"})
                return False
            if response == self.password:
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
        self.record("listening", socket=self.socket_path, user=self.user)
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
    args = ap.parse_args()

    log = open(args.log_file, "a") if args.log_file else sys.stdout
    srv = MockGreetd(args.socket, args.user, args.passwordsecret, log)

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
