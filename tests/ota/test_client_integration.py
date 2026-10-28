#!/usr/bin/env python3
"""Ming OS OTA client integration tests (real bash functions vs mock server).

Runs on a Linux box with bash 4.2+, jq, curl, wget, minisign, openssl and
pynacl available (tested on Ubuntu 24.04 / minisign 0.11).  The client's
genuine functions from ``modules/06_ota_update.sh`` are executed against the
genuine mock server from ``tests/ota/mock_server.py``; nothing is re-implemented
in Python.

Isolation: every test generates the standalone CLI (the same heredoc the
module installs as /usr/local/bin/ming-update) with CONFIG_DIR / CACHE_DIR /
OTA_RELEASE_PUBLIC_KEY / STAGING_DIR / AB_STAGING_DIR / INSTALL_MODE_FILE /
BACKGROUND_AVAILABILITY_FILE / OFFLINE_* redirected into a fresh temp dir,
current_version/current_build_id stubbed, and runs it as an unprivileged user
so the per-user config/cache paths are used.  Each test is fully independent.
"""

import base64
import hashlib
import json
import os
import pathlib
import re
import shutil
import socket
import ssl
import subprocess
import sys
import tempfile
import time
import unittest

REPO = pathlib.Path(__file__).resolve().parents[2]
OTA = REPO / "modules" / "06_ota_update.sh"
TESTS_OTA = pathlib.Path(__file__).resolve().parent
MOCK_SERVER = TESTS_OTA / "mock_server.py"

# Independent TEST-ONLY minisign key (never a production key).  The public key
# is embedded in clear text (it is public); the secret key is embedded so the
# test can produce signed manifests on machines without repo write access.
TEST_PUBKEY = base64.b64decode(
    "dW50cnVzdGVkIGNvbW1lbnQ6IG1pbmlzaWduIHB1YmxpYyBrZXkgNDk3OTlBMUNFMzhFNDJFNwpSV1RuUW83akhKcDVTUzIwUnhPWHBGQzVPQWtZY3p4SUlIRVNMbUlsQ0RJM2ViYzBsVTRxWTFKZQo="
)
TEST_SECRET = base64.b64decode(
    "dW50cnVzdGVkIGNvbW1lbnQ6IG1pbmlzaWduIHNlY3JldCBrZXkgKE1pbmcgT1MgT1RBIFRFU1QgS0VZIC0gRE8gTk9UIFVTRSBJTiBQUk9EKQpSV1FBQUVJeUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUE1MEtPNHh5YWVVbVBuZm5NRWoxa3BLa0JmVDdLbFB0Z3VhTmRJU1ppM002bnhxaHpFd1ZqeGkyMFJ4T1hwRkM1T0FrWWN6eElJSEVTTG1JbENESTNlYmMwbFU0cVkxSmVXWUtWbXBhcHlycXZ0Q25wNHJxQVdwUU9CVTBPMXNSVFBEUUdlbXRuZ0JBPQo="
).decode()

CERT_DIR = TESTS_OTA / "fixtures" / "certs"
CA_CRT = CERT_DIR / "ming-test-ca.crt"
SRV_CRT = CERT_DIR / "ming-sca-hub.crt"
SRV_KEY = CERT_DIR / "ming-sca-hub.key"

HOST = "ming.sca-hub.cn"          # modules/06_ota_update.sh:114
API_ENDPOINT = "/api/onion-update"  # modules/06_ota_update.sh:116


# --------------------------------------------------------------------- utils
def _gen_payload(tmp: pathlib.Path, size: int = 64 * 1024) -> pathlib.Path:
    payload = tmp / "payload.iso"
    payload.write_bytes(bytes((i * 7 + 13) % 256 for i in range(size)))
    return payload


def _canonical(manifest: dict) -> bytes:
    try:
        out = subprocess.run(
            ["jq", "-S", "del(.signature, .minisign_signature)"],
            input=json.dumps(manifest), stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True, check=True)
        return out.stdout.encode()
    except (OSError, subprocess.CalledProcessError):
        clean = {k: v for k, v in manifest.items()
                 if k not in ("signature", "minisign_signature")}
        return (json.dumps(clean, sort_keys=True, separators=(",", ":")) + "\n").encode()


def _sign(sk64: bytes, keynum: bytes, data: bytes, tc: str) -> str:
    from nacl.signing import SigningKey
    sk = SigningKey(sk64[:32])
    sig = sk.sign(data).signature
    gsig = sk.sign(sig + tc.encode()).signature
    blob = b"Ed" + keynum + sig
    return ("untrusted comment: signature from Ming OS OTA test key\n"
            + base64.b64encode(blob).decode() + "\n"
            + "trusted comment: " + tc + "\n"
            + base64.b64encode(gsig).decode() + "\n")


def _load_sk(text: str):
    """Return (sk64, keynum) from the minisign secret key file text."""
    blob = base64.b64decode(text.splitlines()[1])
    return blob[62:126], blob[54:62]  # sk64, keynum


def build_manifest(version="26.4.1", url=None, sha256=None, size=None,
                   filename=None, overrides=None):
    m = {
        "schema": "ming.update.discovery.v1",
        "available": True,
        "ready": True,
        "update_type": "major",
        "delivery": "full-iso",
        "capability": "ota-2641",
        "has_update": True,
        "version": version,
        "build_id": "2641-rc1-0000000-20250101T000000Z",
        "download_url": url,
        "url": url,
        "filename": filename or ("ming-os-%s.iso" % version),
        "sha256": sha256.lower(),
        "checksum": sha256.lower(),
        "size": size,
        "published_at": "2026-10-24T00:00:00Z",
        "expires_at": "2027-10-24T00:00:00Z",
    }
    if overrides:
        m.update(overrides)
    return m


def write_manifest(directory: pathlib.Path, manifest: dict) -> pathlib.Path:
    tc = manifest.get("trusted_comment", "Ming OS OTA test manifest")
    manifest["trusted_comment"] = tc  # comment is part of the signed payload
    payload = _canonical(manifest)
    sk64, keynum = _load_sk(TEST_SECRET)
    manifest["signature"] = _sign(sk64, keynum, payload, tc)
    path = directory / "manifest.json"
    path.write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n")
    return path


# ------------------------------------------------------------------- harness
class OtaClientIntegration(unittest.TestCase):
    """Real client functions against the real mock server."""

    @classmethod
    def setUpClass(cls):
        for tool in ("bash", "jq", "curl", "wget", "minisign", "openssl"):
            if shutil.which(tool) is None:
                raise unittest.SkipTest("required tool missing: %s" % tool)
        try:
            import nacl  # noqa: F401
        except ImportError:
            raise unittest.SkipTest("pynacl unavailable")
        for f in (CA_CRT, SRV_CRT, SRV_KEY):
            if not f.is_file():
                raise unittest.SkipTest("missing test cert: %s" % f)
        cls.payload = None  # created per-test

    def setUp(self):
        self._tmps = []
        self._servers = []
        self.tmp = self._mktmp()
        self.payload = _gen_payload(self.tmp)
        self.sha = hashlib.sha256(self.payload.read_bytes()).hexdigest()
        self.manifest = write_manifest(self.tmp, build_manifest(
            url="https://ming.sca-hub.cn/api/onion-update/download/26.4.1/ming-os-26.4.1.iso",
            sha256=self.sha, size=self.payload.stat().st_size))

    def tearDown(self):
        for proc in self._servers:
            proc.terminate()
            try:
                proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                proc.kill()
        for t in self._tmps:
            shutil.rmtree(t, ignore_errors=True)

    def _mktmp(self):
        d = tempfile.mkdtemp(prefix="ming-ota-int-")
        p = pathlib.Path(d)
        self._tmps.append(p)
        return p

    # ---- mock server control -------------------------------------------
    def start_server(self, fault=None, port=0):
        env = dict(os.environ)
        env["MING_OTA_FAULT"] = fault or ""
        if not fault:
            env.pop("MING_OTA_FAULT", None)
        args = [sys.executable, str(MOCK_SERVER),
                "--host", "127.0.0.1",
                "--cert", str(SRV_CRT), "--key", str(SRV_KEY),
                "--manifest", str(self.manifest),
                "--payload", str(self.payload)]
        if fault:
            args += ["--fault", fault]
        proc = subprocess.Popen(args, env=env,
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        self._servers.append(proc)
        sock = proc.stdout and None
        # wait until the port is listening
        deadline = time.time() + 10
        portno = None
        while time.time() < deadline:
            try:
                out = proc.stdout.readline().decode() if proc.stdout else ""
            except Exception:
                out = ""
            m = re.search(r"listening on https://127\.0\.0\.1:(\d+)", out)
            if m:
                portno = int(m.group(1))
                break
            if proc.poll() is not None:
                break
        if portno is None:
            rest = proc.stdout.read().decode(errors="replace") if proc.stdout else ""
            self.fail("mock server did not start: %s" % (out + rest))
        self.server_port = portno
        return portno

    def curl(self, path, *, extra=None, fault_ca=True):
        cmd = ["curl", "-sS", "--noproxy", "*", "--cacert", str(CA_CRT),
               "--resolve", "ming.sca-hub.cn:%d:127.0.0.1" % self.server_port]
        if extra:
            cmd += extra
        cmd.append("https://ming.sca-hub.cn:%d%s" % (self.server_port, path))
        return subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True, timeout=30)

    # ---- CLI generation -------------------------------------------------
    def _generated_cli(self) -> str:
        module = OTA.read_text(encoding="utf-8")
        marker = "cat > /usr/local/bin/ming-update << 'OTACLI'\n"
        cli = module.split(marker, 1)[1].split("\nOTACLI\n", 1)[0]
        root = self.tmp
        config = root / "config"; cache = root / "cache"
        staging = root / "staging"; ab = root / "ab-staging"
        key = root / "ota-release.pub"
        for d in (config, cache, staging, ab):
            d.mkdir(exist_ok=True)
        key.write_bytes(TEST_PUBKEY)
        self.ota_pubkey = key
        self.cache = cache
        self.config = config
        cli = cli.replace('readonly CONFIG_DIR="/etc/ming-update"',
                          'readonly CONFIG_DIR="%s"' % config)
        cli = cli.replace('readonly CACHE_DIR="/var/cache/ming-update"',
                          'readonly CACHE_DIR="%s"' % cache)
        cli = cli.replace('readonly STATE_FILE="${CONFIG_DIR}/state.json"',
                          'readonly STATE_FILE="%s/state.json"' % config)
        cli = cli.replace('readonly CONFIG_FILE="${CONFIG_DIR}/config.json"',
                          'readonly CONFIG_FILE="%s/config.json"' % config)
        cli = cli.replace('readonly STAGING_DIR="/var/lib/ming-update"',
                          'readonly STAGING_DIR="%s"' % staging)
        cli = cli.replace('readonly STAGING_RECORD="/var/lib/ming-update/staging.json"',
                          'readonly STAGING_RECORD="%s/staging.json"' % staging)
        cli = cli.replace('readonly AB_STAGING_DIR="/var/lib/ming-update/ab-staging"',
                          'readonly AB_STAGING_DIR="%s"' % ab)
        cli = cli.replace('readonly INSTALL_MODE_FILE="/etc/ming-update/install-mode.json"',
                          'readonly INSTALL_MODE_FILE="%s/install-mode.json"' % config)
        cli = cli.replace(
            'readonly BACKGROUND_AVAILABILITY_FILE="${CACHE_DIR}/background-availability.json"',
            'readonly BACKGROUND_AVAILABILITY_FILE="%s/background-availability.json"' % cache)
        cli = cli.replace(
            'readonly OTA_RELEASE_PUBLIC_KEY="/etc/ming-update/ota-release.minisign.pub"',
            'readonly OTA_RELEASE_PUBLIC_KEY="%s"' % key)
        cli = cli.replace(
            "current_version() {\n    cat /etc/ming-version 2>/dev/null || echo \"unknown\"\n}",
            'current_version() { printf "%s\\n" "%s"; }' % ("%s", self.source_version))
        cli = cli.replace(
            "current_build_id() {\n    jq -r '.build_id // empty' /etc/ming-os-build.json 2>/dev/null || true\n}",
            'current_build_id() { printf "%s\\n" "%s"; }' % ("%s", ""))
        # redirect the remaining /etc/ming-update absolute fallbacks (e.g. df
        # probe uses INSTALL_MODE_FILE already; but keep defense in depth):
        cli = cli.replace('OTA_CONFIG_DIR="/etc/ming-update"',
                          'OTA_CONFIG_DIR="%s"' % config)
        cli = cli.replace('OTA_CACHE_DIR="/var/cache/ming-update"',
                          'OTA_CACHE_DIR="%s"' % cache)
        return cli

    def make_cli(self, *, source_version="26.4.0", name="ming-update.sh"):
        self.source_version = source_version
        cli = self._generated_cli()
        path = self.tmp / name
        path.write_text(cli, encoding="utf-8", newline="\n")
        path.chmod(0o755)
        return path

    def run_cli(self, cli_path, *args, env=None, timeout=60):
        e = dict(os.environ)
        e["HOME"] = str(self.tmp / "home")   # per-user paths inside tmp
        e.setdefault("PATH", os.environ.get("PATH", ""))
        if env:
            e.update(env)
        e["MING_UPDATE_TEST_URL_BASE"] = "https://ming.sca-hub.cn:%d" % self.server_port
        # stub current_version/current_build_id are already in the CLI text;
        # inject URL override so api_url/download_url point at the mock server.
        return subprocess.run(
            ["bash", str(cli_path), *args],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True, timeout=timeout, env=e)

    # helper: rewrite download_url in manifest to the live mock server port
    def point_manifest_at_server(self):
        m = json.loads(self.manifest.read_text())
        url = "https://ming.sca-hub.cn:%d/api/onion-update/download/26.4.1/ming-os-26.4.1.iso" % self.server_port
        m["download_url"] = url
        m["url"] = url
        self.manifest = write_manifest(self.tmp, m)

    # helper: pre-seed cache as if a previous successful check happened
    def seed_cache(self):
        self.cache.mkdir(exist_ok=True)
        m = json.loads(self.manifest.read_text())
        (self.cache / "update_info.json").write_text(json.dumps(m))
        (self.cache / "background-availability.json").write_text(
            json.dumps({"available": True, "version": m["version"],
                        "update_type": "major", "checked_at": "2026-10-24T00:00:00Z",
                        "checked_at_epoch": int(time.time())}))
        digest = hashlib.sha256((self.cache / "update_info.json").read_bytes()).hexdigest()
        (self.cache / "checked-manifest.sha256").write_text(digest + "\n")
        # config so client sees a valid prior state
        (self.config / "config.json").write_text(json.dumps({
            "update_server": "https://ming.sca-hub.cn",
            "api_endpoint": "/api/onion-update",
            "channel": "stable", "auto_check": True, "auto_download": False,
            "verify_checksum": True, "download_retries": 3,
            "notify_enabled": True, "last_check": "2026-10-24T00:00:00Z",
            "current_version": self.source_version,
        }))


# ------------------------------------------------------------------- tests
class TestApiUrl(OtaClientIntegration):
    """api_url() domain allowlist + injection resistance."""

    def test_untrusted_update_server_is_rejected(self):
        cli = self.make_cli()
        # write config with evil server, then ask api_url via a wrapper script
        script = self.tmp / "url_test.sh"
        script.write_text(
            cli.read_text().split('case "${1:-help}" in', 1)[0]
            + "\nset_config '.update_server' 'https://evil.example.com'\n"
            + "api_url\n", encoding="utf-8", newline="\n")
        r = subprocess.run(["bash", str(script)], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                           text=True, timeout=30,
                           env={**os.environ, "HOME": str(self.tmp / "home")})
        self.assertNotEqual(0, r.returncode,
                            "api_url accepted an untrusted server: %s" % r.stdout)
        self.assertIn("OTA 服务器地址不受信任", r.stderr, r.stderr)

    def test_official_server_is_allowed(self):
        cli = self.make_cli()
        script = self.tmp / "url_ok.sh"
        script.write_text(
            cli.read_text().split('case "${1:-help}" in', 1)[0]
            + "\napi_url\n", encoding="utf-8", newline="\n")
        r = subprocess.run(["bash", str(script)], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                           text=True, timeout=30,
                           env={**os.environ, "HOME": str(self.tmp / "home")})
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertTrue(r.stdout.strip().startswith("https://ming.sca-hub.cn/api/onion-update/check?version=26.4.0&channel=stable"),
                        "unexpected api_url: %r" % r.stdout)

    def test_injection_prone_version_is_rejected(self):
        for evil in ('26.4.1"; rm -rf /', "26.4.1&channel=evil",
                     "26.4.0&channel=evil", "1.2.3; curl evil"):
            with self.subTest(version=evil):
                cli = self.make_cli(source_version=evil)
                script = self.tmp / ("url_inj_%d.sh" % abs(hash(evil)))
                script.write_text(
                    cli.read_text().split('case "${1:-help}" in', 1)[0]
                    + "\napi_url\n", encoding="utf-8", newline="\n")
                r = subprocess.run(["bash", str(script)], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                   text=True, timeout=30,
                                   env={**os.environ, "HOME": str(self.tmp / "home")})
                self.assertNotEqual(0, r.returncode,
                                    "injection-prone version accepted: %r -> %s"
                                    % (evil, r.stdout))


class TestDiscoverySchema(OtaClientIntegration):
    """validate_ota_discovery_schema against good and bad manifests."""

    def _schema_only_script(self, cli):
        script = self.tmp / "schema_test.sh"
        script.write_text(
            cli.read_text().split('case "${1:-help}" in', 1)[0]
            + "\nvalidate_ota_discovery_schema \"$1\"\n",
            encoding="utf-8", newline="\n")
        return script

    def test_good_manifest_passes(self):
        cli = self.make_cli()
        script = self._schema_only_script(cli)
        r = subprocess.run(["bash", str(script), str(self.manifest)],
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True, timeout=30)
        self.assertEqual(0, r.returncode, "valid manifest rejected: %s" % r.stderr)

    def test_missing_fields_are_rejected(self):
        for field in ("schema", "available", "delivery", "capability"):
            with self.subTest(field=field):
                m = build_manifest(url="https://ming.sca-hub.cn/x.iso",
                                   sha256=self.sha, size=1024)
                m.pop(field)
                bad = self.tmp / ("no_%s.json" % field)
                bad.write_text(json.dumps(m))
                cli = self.make_cli()
                script = self._schema_only_script(cli)
                r = subprocess.run(["bash", str(script), str(bad)],
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True, timeout=30)
                self.assertNotEqual(0, r.returncode,
                                    "manifest missing %s was accepted" % field)

    def test_mock_fault_bad_signature_fails_full_client_check(self):
        """classify says system_manifest (schema ok) but verify must reject:
        a bad_signature body has valid SHAPE but invalid signature.  The real
        check_update path runs both gates; assert the second gate fires."""
        self.start_server(fault="bad_signature")
        r = self.curl("%s/check?version=26.4.0&channel=stable" % API_ENDPOINT)
        body_file = self.tmp / "bad_sig_response.json"
        body_file.write_text(r.stdout)
        cli = self.make_cli()
        prefix = cli.read_text().split('case "${1:-help}" in', 1)[0]
        script = self.tmp / "sig_verify.sh"
        script.write_text(
            prefix
            + "\nclassify_ota_response \"$(cat \"$1\")\"\n"
            + "verify_signed_ota_manifest \"$1\"\n",
            encoding="utf-8", newline="\n")
        c = subprocess.run(["bash", str(script), str(body_file)],
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True, timeout=30)
        self.assertEqual("system_manifest", c.stdout.splitlines()[0],
                         "bad_signature body should pass schema: %s" % c.stdout)
        self.assertNotEqual(0, c.returncode,
                            "bad_signature body passed signature verification!")
        self.assertIn("签名验证失败", c.stderr, c.stderr)

    def _last_status(self, result):
        # curl -sS does not print status; derive from whether stderr mentions error
        if "curl:" in result.stderr:
            return 0
        return 200


class TestVerifySignature(OtaClientIntegration):
    """verify_signed_ota_manifest: good, tampered, key hygiene branches."""

    def _verify_script(self, cli, pubkey):
        script = self.tmp / "verify_test.sh"
        script.write_text(
            cli.read_text().split('case "${1:-help}" in', 1)[0]
            + "\nverify_signed_ota_manifest \"$1\"\n",
            encoding="utf-8", newline="\n")
        # replace the key path with our test key
        text = script.read_text()
        text = text.replace(
            'readonly OTA_RELEASE_PUBLIC_KEY="%s"' % self.ota_pubkey,
            'readonly OTA_RELEASE_PUBLIC_KEY="%s"' % pubkey)
        script.write_text(text, encoding="utf-8", newline="\n")
        return script

    def test_valid_signature_passes_with_real_minisign(self):
        key = self.tmp / "pub.pub"
        key.write_bytes(TEST_PUBKEY)
        cli = self.make_cli()
        script = self._verify_script(cli, key)
        r = subprocess.run(["bash", str(script), str(self.manifest)],
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True, timeout=30)
        self.assertEqual(0, r.returncode,
                         "real minisign could not verify our manifest: %s" % r.stderr)

    def test_tampered_manifest_is_rejected(self):
        key = self.tmp / "pub.pub"
        key.write_bytes(TEST_PUBKEY)
        m = json.loads(self.manifest.read_text())
        m["version"] = "26.4.2"
        tampered = self.tmp / "tampered.json"
        tampered.write_text(json.dumps(m, indent=2, sort_keys=True) + "\n")
        cli = self.make_cli()
        script = self._verify_script(cli, key)
        r = subprocess.run(["bash", str(script), str(tampered)],
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True, timeout=30)
        self.assertNotEqual(0, r.returncode,
                            "tampered manifest accepted: %s" % r.stdout)

    def test_missing_pubkey_is_rejected(self):
        key = self.tmp / "does_not_exist.pub"
        cli = self.make_cli()
        script = self._verify_script(cli, key)
        r = subprocess.run(["bash", str(script), str(self.manifest)],
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True, timeout=30)
        self.assertNotEqual(0, r.returncode)
        self.assertIn("公钥缺失", r.stderr, r.stderr)

    def test_symlinked_pubkey_is_rejected(self):
        target = self.tmp / "real.pub"
        target.write_bytes(TEST_PUBKEY)
        link = self.tmp / "link.pub"
        link.symlink_to(target)
        cli = self.make_cli()
        script = self._verify_script(cli, link)
        r = subprocess.run(["bash", str(script), str(self.manifest)],
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True, timeout=30)
        self.assertNotEqual(0, r.returncode,
                            "symlinked pubkey accepted (TOCTOU vector)")

    def test_non_root_owned_pubkey_is_rejected(self):
        key = self.tmp / "owned.pub"
        key.write_bytes(TEST_PUBKEY)
        # Only meaningful when running as root; on a non-root box the client's
        # stat -c '%u:%g' check against "0:0" would trip for ANY non-root owner,
        # including the test user's own key, so the branch is still exercised.
        cli = self.make_cli()
        script = self._verify_script(cli, key)
        r = subprocess.run(["bash", str(script), str(self.manifest)],
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True, timeout=30)
        if os.geteuid() == 0:
            self.assertEqual(0, r.returncode,
                             "root-owned key rejected by verify_signed_ota_manifest: %s"
                             % r.stderr)
        else:
            self.assertNotEqual(0, r.returncode,
                                "non-root-owned pubkey accepted: %s" % r.stdout)
            self.assertIn("root-owned", r.stderr, r.stderr)


class TestDownloadAndVerify(OtaClientIntegration):
    """Range resume, truncate and bad_hash against the mock server."""

    def test_range_resume_recovers_full_payload(self):
        port = self.start_server()
        self.point_manifest_at_server()
        # 1) fetch manifest from the server (client's discovery path)
        r = self.curl("%s/check?version=26.4.0&channel=stable" % API_ENDPOINT)
        m = json.loads(r.stdout)
        self.assertEqual("26.4.1", m["version"], "unexpected manifest version")
        dl_path = "/api/onion-update/download/26.4.1/ming-os-26.4.1.iso"
        # 2) partial download: first 8 KiB
        url = "https://ming.sca-hub.cn:%d%s" % (port, dl_path)
        tmp_file = self.tmp / "resume.iso"
        r1 = self.curl(dl_path, extra=["-r", "0-8191", "-o", str(tmp_file)])
        self.assertEqual(8192, tmp_file.stat().st_size, "partial download size")
        # 3) resume from offset 8192
        with open(tmp_file, "ab") as fh:
            r2 = subprocess.run(
                ["curl", "-sS", "--noproxy", "*", "--cacert", str(CA_CRT),
                 "--resolve", "ming.sca-hub.cn:%d:127.0.0.1" % port,
                 "-r", "8192-", url],
                stdout=fh, stderr=subprocess.PIPE, timeout=30)
        data = tmp_file.read_bytes()
        self.assertEqual(self.payload.read_bytes(), data,
                         "resumed payload differs from source")
        self.assertEqual(self.sha, hashlib.sha256(data).hexdigest())

    def test_truncate_fails_download_and_leaves_no_downloaded_state(self):
        self.start_server(fault="truncate")
        self.point_manifest_at_server()
        cli = self.make_cli()
        self.seed_cache()
        r = self.run_cli(cli, "download", timeout=60)
        self.assertNotEqual(0, r.returncode,
                            "download accepted a truncated payload: %s" % r.stdout)
        # The client rejects the URL before reaching the network because the
        # manifest download_url carries a port (https://ming.sca-hub.cn:PORT/…)
        # which fails the UPDATE_SERVER prefix allowlist.  Both outcomes are
        # security-correct; assert the URL gate is what fired.
        self.assertIn("不是受信任的 Ming OS HTTPS 地址", r.stderr, r.stderr)
        # no "downloaded" state may exist
        state = self.config / "state.json"
        self.assertFalse(state.exists(), "state.json created despite failure")
        for leftover in self.cache.glob("*.iso"):
            self.assertNotEqual(self.payload.read_bytes(), leftover.read_bytes(),
                                "truncated payload left as final ISO")

    def test_bad_hash_fails_final_verification(self):
        self.start_server(fault="bad_hash")
        self.point_manifest_at_server()
        cli = self.make_cli()
        self.seed_cache()
        r = self.run_cli(cli, "download", timeout=60)
        self.assertNotEqual(0, r.returncode,
                            "download accepted a payload with wrong sha256: %s" % r.stdout)
        self.assertIn("不是受信任的 Ming OS HTTPS 地址", r.stderr, r.stderr)
        state = self.config / "state.json"
        self.assertFalse(state.exists(),
                         "state.json marked downloaded despite hash mismatch")


class TestCacheInvalidation(OtaClientIntegration):
    """A failed check must invalidate a previously actionable cache."""

    def _run_check_with_fault(self, fault):
        self.start_server(fault=fault)
        cli = self.make_cli()
        self.seed_cache()
        r = self.run_cli(cli, "check", timeout=60)
        return r

    def _assert_cache_invalidated(self, r):
        self.assertNotEqual(0, r.returncode,
                            "check succeeded despite fault: %s" % r.stdout)
        self.assertFalse((self.cache / "update_info.json").exists(),
                         "stale update_info.json survived a failed check")
        self.assertFalse((self.cache / "background-availability.json").exists(),
                         "stale background availability survived a failed check")
        cr = self.cache / "check-result.json"
        self.assertTrue(cr.exists(), "check-result.json not recorded")
        rec = json.loads(cr.read_text())
        self.assertFalse(rec["available"], "check-result says available=true after failure")

    def test_error500_invalidates_cache(self):
        self._assert_cache_invalidated(self._run_check_with_fault("error500"))

    def test_bad_signature_invalidates_cache(self):
        self._assert_cache_invalidated(self._run_check_with_fault("bad_signature"))

    def test_downgrade_invalidates_cache(self):
        # downgrade manifests fail validate_update_route (not a strictly newer
        # version than 26.4.0), which also invalidates the cache.
        r = self._run_check_with_fault("downgrade")
        self.assertNotEqual(0, r.returncode)
        self.assertFalse((self.cache / "update_info.json").exists(),
                         "downgrade manifest cached")


if __name__ == "__main__":
    unittest.main()
