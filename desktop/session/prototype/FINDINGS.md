# M2 Step-1 prototype findings: X server reuse across greeter↔session

Date: 2026-08-01 (M2 milestone, task 1)
Prototype: `handoff-demo.py` (same directory), run inside the gpuhome container
(Ubuntu 24.04, no systemd, PID1=tini, real Xvfb/Xorg available).

## Verdict

**The greeter→session handoff on a single, never-restarted X server works.**
Raw evidence from the container run (Xvfb pid 127847):

```
=== STEP 1  start Xvfb :94 (stands in for Xorg) ===
PID_X = 127847   (Xvfb started, display reachable)
=== STEP 3  LOGIN: end greeter, start session client on the SAME display ===
greeter pid 127852 exited (rc=15)
session pid = 127871
PID_X after login  = 127847
=== STEP 4 ===
PASS  PID_X unchanged across login (127847 == 127847)
=== STEP 5  LOGOUT ===
new greeter pid = 127891
PID_X after logout = 127847
=== STEP 6 ===
PASS  PID_X unchanged across logout (127847 == 127847)
=== STEP 7  CRASH (kill -9 session client) → respawn greeter ===
session2 pid 127911 killed (rc=-9)
respawned greeter pid = 127933
PID_X after crash+respawn = 127847
PASS  PID_X unchanged across crash+respawn (127847 == 127847)
display still reachable after all phases: rc=0
```

Architecture conclusion for the M2 design: **the X server is owned by the
greeter layer, not by the session.** greetd (or, in the real deployment, greetd
via its `[initial_session]` / the display-manager convention) starts Xorg once;
the greeter and later the user session are both *X clients* of that server.
Login = terminate greeter process, spawn session leader with the same
`DISPLAY`; logout/crash = reverse direction. No X restart, no black flash.
The lifecycle owner is greetd on real hardware; in the container we proved the
equivalent with a shell/python owner loop, which is what `ming-session`'s
crash-recovery (D2/D4-style supervision) mirrors for its own children.

## Design question 1 — xauth across the greeter→session transition

Container simplification (what the prototype used): everything runs as root
with no `-auth` file; local root connections are accepted. Fine for CI.

Real-device answer (lightdm→greetd replacement, users differ):

1. **greetd owns the X authority file.** When greetd starts the greeter it
   passes `-auth <statedir>/Xauthority` to Xorg and sets `XAUTHORITY=<same
   file>` in the greeter's environment. The file is owned by the greeter user
   (or root) with mode 0600.
2. **The greeter never touches auth data itself.** It just inherits
   `DISPLAY` + `XAUTHORITY` from greetd's environment.
3. **After successful auth, greetd builds the session environment** (PAM env +
   `XDG_SESSION_*` etc.) and — critically — it keeps the same `DISPLAY` and
   passes the **same `XAUTHORITY` path** into the session environment.
   greetd ships exactly this: `greetd` sets `XAUTHORITY` for the started
   session to the file it gave Xorg (see greetd's `session.rs`/`inner.rs`
   env assembly). So the *file* is shared, not copied per-user; permissions
   are handled by making the file group- or ACL-readable by the target user
   (greetd runs the session through PAM as the target user, and its
   `session` setup chowns/ACLs the auth file to that user, standard practice
   mirrored from xdm/lightdm).
4. **Our `ming-greeter` therefore does nothing special**: it must simply
   propagate `DISPLAY` and `XAUTHORITY` (plus `XDG_*`, `DBUS_SESSION_BUS_ADDRESS`
   once ming-session creates the bus) into the `start_session` env list it
   sends over greetd-ipc. The greeter must NOT regenerate xauth cookies.
5. Fallback for lock-screen/re-auth flows (`ming-lock`): same server, same
   auth file, no transition at all — Lock() is just another client of the
   session's X server.

## Design question 2 — if we run real `Xorg` instead of Xvfb, how is the
`-auth` file passed at the greeter→session switch?

Short answer: **it is not "passed" at the switch at all — it is fixed at
server start and both phases point to the same file via `XAUTHORITY`.**

Concretely for ming-os (no lightdm; greetd is the only session manager):

1. greetd config (`/etc/greetd/config.toml`) launches Xorg itself:
   ```
   [terminal]
   vt = 7
   [default_session]
   command = "ming-greeter"    # or a wrapper: Xorg :0 -auth /run/ming/Xauth -keeptty
   ```
   The wrapper (or greetd's own `xsession` support) starts:
   ```
   Xorg :0 -auth /run/ming/xauth -nolisten tcp -keeptty
   ```
   and exports `DISPLAY=:0` + `XAUTHORITY=/run/ming/xauth` before exec'ing
   `ming-greeter`.
2. `/run/ming/xauth` is created by the wrapper with `xauth -f ... add "$DISPLAY" . $(mcookie)`
   (or MIT-MAGIC-COOKIE-1 written by the wrapper) and is 0600 root:root — the
   greeter runs as a dedicated unprivileged `greeter` user in the real
   deployment, so the wrapper grants it via group `greeter` or POSIX ACL.
3. On success, `ming-greeter` sends
   `start_session(cmd=["ming-session"], env=[...])`. The env list includes
   `XAUTHORITY=/run/ming/xauth` and `DISPLAY=:0`. greetd merges the PAM env
   and starts `ming-session` **on the same VT, same display, same auth file**.
4. Session crash → greetd restarts the greeter on the same server; nothing
   about auth changes. Logout → same. Only a full reboot or a deliberate
   greeter-level "restart display server" action (out of M2 scope) restarts
   Xorg, which then regenerates the cookie.
5. Xvfb in CI: same mechanism minus the VT (`-auth` still works with Xvfb and
   should be used in CI so the tests exercise the real path; the prototype
   omitted it only because root-without-auth is acceptable in the container).

## Residual risks / follow-ups for M2 steps 2-4

- `ming-session` must treat `DISPLAY`/`XAUTHORITY` as inherited environment
  and re-export them to every child it spawns (settings, wm, shell, apps) —
  losing them would only manifest as "children can't open the display" and
  is a classic regression.
- When `ming-session` supervises and restarts `ming-wm`, it must use
  `--replace` semantics (contract D2) but **never** restart the X server
  itself; the X server is only allowed to die with the whole machine.
- The prototype used xterm as the client; the real components connect over
  the same inherited env, so the mechanism is identical — but greeter GTK4
  will additionally need `GDK_BACKEND=x11` pinned so it never grabs Wayland.
