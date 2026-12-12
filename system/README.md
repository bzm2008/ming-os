# Ming OS system services

`modules/09_ai_services.sh` installs both services into the image. They run as
the logged-in user through the session D-Bus and never as root. The module
installs executables in `/usr/local/lib/ming-os/`, D-Bus activation files in
`/usr/share/dbus-1/services/`, and user units in `/usr/lib/systemd/user/`.
Neither unit has `WantedBy=` and neither is enabled at boot. A D-Bus name
request activates its matching user unit (`SystemdService=`).

## ming-ai

Purpose: route online chat and optional JPEG image prompts through SiliconCloud;
it does not start or host local models.

- Bus name and interface: `os.ming.AI1`
- Object path: `/os/ming/AI1`
- `Chat(prompt: s, options: a{sv}) -> response: s`; options include `model`
  (default `Qwen/Qwen3.5-4B`), `max_tokens` (1024), `temperature` (0.7), and
  optional `image_data_url` (base64 JPEG; image model defaults to
  `Qwen/Qwen3-VL-8B-Instruct`).
- `CheckQuota() -> (remaining: i, limit: i)`; configure the process-local call
  limit with `MING_AI_QUOTA_LIMIT`, where `0` means unlimited. The counter resets
  when the service exits.
- `GetStatus() -> (connected: b, error_message: s)` reports the last API result.
- `Stream(prompt: s, options: a{sv}) -> stream_id: s` uses the same options
  and returns a UUID as a hex string without waiting for HTTP. Content arrives
  through `StreamDelta(stream_id: s, seq: u, delta: s)`. Each returned ID receives
  exactly one terminal signal, `StreamDone(stream_id: s, delta_count: u, char_count: u)`
  or `StreamError(stream_id: s, code: s, message: s)`.

Subscribe to the signals before calling `Stream` to avoid missing the first
chunk. A missing or unresolved key sends `StreamError` before the method
returns. Correlate any signals received before the reply by `stream_id`.
Sequence numbers start at 1 for each stream and increase by 1 for every delta.
If a stream is interrupted, the deltas already sent retain their sequence
numbers. On success, `delta_count` is the number of deltas and `char_count`
is the total number of Unicode code points in their text. Up to four streams
can run concurrently. A call over the limit raises a `code:quota:` D-Bus method error.

`Chat` still returns a single response string or raises a D-Bus error. Its
error message begins with `code:<enum>: ` followed by a human-readable message.
`StreamError` carries the code and human-readable message in separate fields.

| Code | Trigger |
| --- | --- |
| `offline` | Network unavailable, DNS failure, connection refused, or connection reset |
| `timeout` | Network timeout during connection or reading, or HTTP 408 |
| `auth` | HTTP 401 or 403, or missing or unresolved API credentials |
| `quota` | HTTP 429, local quota exhausted, or four streams already active |
| `server` | HTTP 5xx, unexpected non-200 responses outside 4xx, invalid response format, or SSE ending without a completion marker |
| `bad_request` | Empty prompt, invalid options, or other HTTP 4xx |

### API key

Key lookup order is `MING_SILICONFLOW_KEY` in the service environment,
`~/.config/ming/secrets.env` (`MING_SILICONFLOW_KEY=...`, file mode `0600`),
then `siliconflow.key` in `~/.baiwork/config.json`. The existing config schema is
not modified. If it contains `siliconflow.key_ref` but no earlier source resolves
the key, `Chat` returns an actionable error rather than issuing an empty or
unauthorized request.

The target machine's account provisioning or secret-enrollment step must write
the key to the user's `~/.config/ming/secrets.env` with mode `0600`, or provide
`MING_SILICONFLOW_KEY` in the user service manager environment. The image build
does not have the secret and does not write it. Currently there is no automatic
key enrollment/writer in this repository; the account owner or the trusted
provisioning operator must supply it. Never put the key in the image or commit
it to this repository.

Both methods use the same key lookup and share the local call quota. Stream
workers read SSE with `urllib` and `readline()` and dispatch chunks as they
arrive. `MingAI.idle()` and the GLib timer in `system/ming-ai/ming-ai` implement
the 5-minute idle timeout. Active streams keep the service running. The idle
countdown resumes once the last stream finishes.

### SCA for Ming Agent

`os.ming.AI1.InitializeSCA()` takes no arguments and starts a per-user HTTP/1
listener at `$XDG_RUNTIME_DIR/ming-ai/sca.sock`. The directory mode is `0700`
and the socket mode is `0600`. The image installs GNOME Keyring's session
Secret Service and `secret-tool`. Secret Service may prompt to create or unlock
the default keyring during device approval.

| Local request | Result |
| --- | --- |
| `GET /account` | `loggedIn` and optional `username`, `usage`, `models`, and `error` |
| `GET /account-state` | Local sign-in state and an opaque per-broker revision for detecting credential changes |
| `POST /login/start` | `deviceCode`, `userCode`, `verificationUrl`, `expiresIn`, and `interval` |
| `POST /login/poll` with `{"deviceCode":"…"}` | `status` of `pending`, `slow_down`, `approved`, `denied`, or `expired` |
| `POST /logout` | Clears the account's Secret Service entry and pending device login |
| `POST /v1/chat/completions` | OpenAI-compatible JSON or streaming SSE |

Ming Settings opens the verification URL on Ming OS. Ming Tea and Papyrus read
the shared account through the broker. On other desktop systems Ming Tea opens
its own verification URL. The broker
uses `https://sca-hub.cn` for device authorization and model requests. It stores
the JWT in Secret Service and sends it only to the authenticated SCA endpoints.
`getAccount()` reports expired credentials explicitly. With an unexpired
credential and an unavailable network, it can return cached account metadata
from the running broker. Local conversation history remains available offline.

The Pi provider exposes `POST /v1/chat/completions` on a random IPv4 loopback port
and authenticates requests with a fresh local bearer. Each completion has a
broker-generated `X-Request-ID` that is also sent upstream as
`metadata.request_id` and `Idempotency-Key`. Disconnecting closes the upstream
request. An interrupted stream keeps any delivered chunks and ends as a transport
error. The broker accepts up to four concurrent model requests, with a 2 MiB
request limit, a 16 MiB response limit, and a 120-second upstream deadline.

## ming-sentinel

Purpose: make permission decisions in a service process separate from requesting
applications, and stop for user approval when policy says `ask`.

- Bus name and interface: `os.ming.Sentinel1`
- Object path: `/os/ming/Sentinel1`
- `RequestPermission(operation: s, details: a{sv}) -> (approved: b,
  modified_args: a{sv})`; the GTK4 dialog is used first, with zenity fallback.
  Unavailable, closed, or timed-out prompts deny by default.
- `SetPolicy(scope: s, operation: s, action: s) -> success: b`; scopes are
  `once`, `session`, `task`, `timed`, `forever`; actions are `allow`, `deny`,
  `ask`. `*` can be used as an operation wildcard.

GTK4 shows an operation-specific summary when the request supplies these fields.

| Operation | Payload fields |
| --- | --- |
| `file.write` | `path`, `content` (UTF-8 text or bytes), or supplied `bytes` and `sha256` metadata |
| `file.delete` | `path`, `is_directory` (`is_dir` also accepted), optional `entry_count` |
| `bash.exec` and `command.*` | `command`, `cwd` |
| `net.*` | `domain` (or `host`), `sni`, `has_body` (or `body` to infer presence) |

Known operations expose the JSON editor under **高级 · 编辑审批参数**. Other
operations open the editor directly. Approved edits return the complete edited
object in `modified_args`. Approval without changes returns an empty dictionary.
Zenity supports allow-once and deny. The file summaries use request metadata
and do not inspect the target filesystem.

Policies and audit events share `~/.config/ming/sentinel.db`. Timed policies
currently last one hour. Session and task policies are in-memory. Task grants
currently have no task lifecycle or reset D-Bus method.

Set `snooze_seconds` to a positive integer in `RequestPermission` details to
offer **稍后再问**. Selecting it returns
`(false, {"snoozed_until": <Unix epoch seconds>})` and writes a `snooze` audit
event. Until that time, matching requests return the same deadline without
opening the dialog. Matching uses the operation and a digest of the arguments
excluding `snooze_seconds`. On the next matching request after expiry, Sentinel
applies the current policy and prompts again if it requires approval.
Expiry is checked on request. List active entries with
`/usr/local/lib/ming-os/ming-sentinel --snoozed` and remove an entry by ID with
`/usr/local/lib/ming-os/ming-sentinel --unsnooze ID`.

Use `/usr/local/lib/ming-os/ming-sentinel --audit --limit 20` to read recent
events as JSON, newest first. The default limit is 50. Each event includes a
Unix timestamp, operation, decision, scope, sender UID when available, and a
SHA-256 digest of the details. Modified decisions hash the original and edited
arguments together. The CLI opens SQLite read-only and returns an empty array
before the first audit is recorded.

## Tests

The focused tests mock SiliconCloud requests and cover stream signals, `Chat`
compatibility, key resolution, approval fields, audit querying, and snooze
expiry and revocation. They run without credentials or a session bus.

```sh
python3 -m venv /tmp/ming-os-test-venv
/tmp/ming-os-test-venv/bin/python -m pip install pytest
/tmp/ming-os-test-venv/bin/python -m pytest tests/test_ming_ai_dbus.py tests/test_ming_sentinel_dbus.py -v
```

Actual D-Bus activation and GTK display behavior still require Debian 13, the
`python3-dbus` package, GTK4 introspection bindings, zenity fallback, and an
active graphical user session.

Run the SCA fixtures with Python 3.11 or newer, pytest, aiohttp, and Node.js.
They use a temporary Unix socket, a fake HTTP upstream, and an in-memory keyring.

```sh
python3 -m pytest -q tests/test_ming_sca.py
node --test tests/ming_sca_client.test.mjs
```
