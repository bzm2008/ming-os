"""Fail-closed pin and guard checks. Optional synthetic transfer never imports a stager."""
import asyncio
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
VM = ROOT / "tools/vm27"
sys.path.insert(0, str(VM))
import beta_stage_pin as gate

PIN = "90000000000 " + "c"*40 + " " + "a"*64 + " 1800000000"
RECEIPT = dict(source_commit="c"*40, iso_sha256="a"*64, iso_size=1800000000, version=gate.NEW,
               architecture="amd64", profile="beta-candidate", release_eligible=True,
               xiahai_included=False, build_id="2700-rc3-cccccccccccc-20261228T120000Z")


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class BetaStageTests(unittest.TestCase):
    def test_pin(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "request"
            self.assertRaises(ValueError, gate.pins, path)
            for text in ("", PIN+"\n\n", gate.BASELINE, PIN+" ext", PIN.replace("1800000000", "5000"),
                         PIN.replace("a"*64, gate.BASELINE.split()[2]), PIN+"\n"+PIN):
                path.write_text(text)
                self.assertRaises(ValueError, gate.pins, path)
            path.write_text(PIN+"\n")
            self.assertEqual(gate.pins(path), (gate.BASELINE, PIN))
            link = path.with_suffix(".link")
            link.symlink_to(path)
            self.assertRaises(ValueError, gate.pins, link)

    def test_identity(self):
        self.assertEqual(gate.identity(RECEIPT, PIN)["run"], "90000000000")
        for field, invalid in dict(profile="vm-test", release_eligible=1, version=gate.OLD,
                                   iso_size=1800000000.0, iso_sha256="b"*64, architecture="arm64",
                                   source_commit="b"*40, xiahai_included=True, build_id=gate.OLD_BUILD).items():
            self.assertRaises(ValueError, gate.identity, dict(RECEIPT, **{field: invalid}), PIN)
        run, commit, digest, size = gate.BASELINE.split()
        source = dict(RECEIPT, source_commit=commit, iso_sha256=digest, iso_size=int(size), version=gate.OLD,
                      profile="vm-test", release_eligible=False, build_id=gate.OLD_BUILD)
        self.assertEqual(gate.identity(source, gate.BASELINE)["run"], run)
        self.assertRaises(ValueError, gate.identity, dict(source, profile="beta-candidate"), gate.BASELINE)

    def test_profile(self):
        info = gate.identity(RECEIPT, PIN)
        embedded = {k: v for k, v in RECEIPT.items() if k not in ("iso_size", "iso_sha256")}
        profile = dict(run=int(info["run"]), embedded=embedded, ota_public_key_sha256=gate.KEY_SHA,
                       qa_hooks_installed=False, compressed_readback=True, default_tls_pair_embedded=False,
                       machine_identity='first-installed-boot',
                       ship_authorized=False, production_signed=False)
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            (root/"sources").mkdir()
            inventory = json.dumps({"commit": info["source_commit"]}).encode()
            (root/"sources/manifest.json").write_bytes(inventory)
            profile["source_inventory_sha256"] = hashlib.sha256(inventory).hexdigest()
            (root/"sources/notices.tar.gz").write_bytes(b"notice fixture")
            profile["notice_archive_sha256"] = hashlib.sha256(b"notice fixture").hexdigest()
            (root/"index-check.json").write_text('{"security_candidates":0}')
            (root/"profile.json").write_text(json.dumps(profile))
            gate.provenance(root, info)
            for key, invalid in dict(run=1, embedded=dict(embedded, source_commit="0"*40),
                                     ota_public_key_sha256="0"*64, qa_hooks_installed=True,
                                     notice_archive_sha256="0"*64, default_tls_pair_embedded=True,
                                     compressed_readback=False, production_signed=True, ship_authorized=True).items():
                (root/"profile.json").write_text(json.dumps(dict(profile, **{key: invalid})))
                self.assertRaises(ValueError, gate.provenance, root, info)

    def test_guard(self):
        subprocess.run(["bash", "-n", gate.QA/"arm"], check=True)
        flow = (ROOT/".github/workflows/ming-27-beta-stage.yml").read_text()
        for text in ("paths: ['tools/qa/beta-stage27/request']", "branches: [codex/ming-os-27-rc3]",
                     "unshare --net", "env -i", "persist-credentials: false", "/beta-stage/report.json"):
            self.assertIn(text, flow)
        for text in ("workflow_dispatch", "pull_request", "secrets.", "contents: write", "actions: write"):
            self.assertNotIn(text, flow)
        self.assertEqual(hashlib.sha256((ROOT/"assets/trusted-keys/ota-release.minisign.pub")
                                        .read_bytes()).hexdigest(), gate.KEY_SHA)
        session = load("offline_qa", gate.QA/"session.py")
        self.assertNotIn("0.0.0.0", (gate.QA/"session.py").read_text())
        self.assertEqual(session.SOURCE.as_posix(), "/home/.ming-beta-qa/target.iso")
        self.assertEqual(str(session.KEY), gate.KEY)

    @unittest.skipUnless(importlib.util.find_spec("PIL"), "QEMU runner dependencies not installed")
    def test_observer(self):
        import beta_stage as vm
        session = load("offline_qa", gate.QA/"session.py")
        self.assertEqual(vm.ORDER, session.EVENTS)
        self.assertEqual(vm.ERRORS, session.ERRORS)
        self.assertEqual(vm.events(b"BETA_STAGE:challenge;garbage"), ["challenge"])
        self.assertRaises(AssertionError, vm.events, b"BETA_STAGE:unexpected;")
        for slot, profile in (("A", 'vm-test'), ("B", 'beta-candidate')):
            script = vm.observer(slot)
            self.assertIn('.profile=="'+profile+'"', script)
            self.assertEqual(vm.ARMED in script, slot == "A")
            subprocess.run(["bash", "-n"], input=script.encode(), check=True)

    @unittest.skipUnless(shutil.which("minisign") and shutil.which("jq"), "Minisign unavailable")
    def test_ephemeral_signing(self):
        manifest = load("policy", ROOT/"system/ming-ai/ming_beta_manifest.py")
        with tempfile.TemporaryDirectory() as tmp, patch.object(gate, "pins", return_value=(gate.BASELINE, PIN)):
            folder = Path(tmp).resolve()
            public, raw = gate.sign(folder, gate.identity(RECEIPT, PIN))
            self.assertEqual(list(folder.iterdir()), [folder/"test.pub"])
            policy = manifest.ReleasePolicy()
            policy.verifier, policy.jq, policy.key = shutil.which("minisign"), shutil.which("jq"), folder/"test.pub"
            self.assertEqual(policy.verify(raw, gate.OLD)["checksum"], RECEIPT["iso_sha256"])
            self.assertEqual(public, policy.key.read_bytes())
            data = json.loads(raw)
            data["size"] += 1
            self.assertRaises(manifest.Error, policy.verify, json.dumps(data).encode(), gate.OLD)
            self.assertRaises(manifest.Error, policy.verify, raw, gate.NEW)
            policy.key = ROOT / "assets/trusted-keys/ota-release.minisign.pub"
            self.assertRaises(manifest.Error, policy.verify, raw, gate.OLD)

    @unittest.skipUnless(shutil.which("minisign") and shutil.which("jq")
                         and importlib.util.find_spec("aiohttp") and sys.version_info >= (3, 11),
                         "local transport prerequisites unavailable")
    def test_transport_only(self):
        # Zero bytes are intentionally not an ISO. Nothing in this test calls
        # stage(), pkexec, a VM or any product write path outside scratch.
        with tempfile.TemporaryDirectory(dir='/tmp') as tmp:
            folder = Path(tmp).resolve()
            with patch.dict(os.environ, {"XDG_RUNTIME_DIR": str(folder)}), \
                    patch.object(sys, "path", [str(ROOT/"system/ming-ai"), *sys.path]):
                asyncio.run(check_transfer(folder))


async def check_transfer(folder):
    from aiohttp import web
    from ming_sca import ScaBroker
    from ming_beta_manifest import BASE, ORIGIN
    from ming_beta import BetaChannel, CHUNK
    session = load("transport_only", gate.QA/"session.py")
    client = load("qa_client", ROOT/"apps/ming-updates/beta.py")
    client.CLIENT = ROOT/"assets/ming_sca_settings.py"
    client.MARKER = folder/".cache/ming-os-beta/paired"
    seen = []
    session.mark = seen.append
    session.beta, session.BASE, session.ORIGIN, session.CHUNK, session.web = client, BASE, ORIGIN, CHUNK, web
    session.SOURCE = folder/"zeros.bin"
    with session.SOURCE.open("xb") as file:
        file.truncate(CHUNK*2+17)
    with session.SOURCE.open("rb") as file:
        digest = hashlib.file_digest(file, "sha256").hexdigest()
    doc = gate.manifest(dict(RECEIPT, iso_size=session.SOURCE.stat().st_size, iso_sha256=digest))
    secret, public, msg = folder/"key", folder/"key.pub", folder/"msg"
    msg.write_bytes(subprocess.check_output(["jq", "."], input=json.dumps(doc).encode(), timeout=6))
    for cmd in (["-G", "-W", "-p", public, "-s", secret],
                ["-S", "-s", secret, "-m", msg, "-t", doc["trusted_comment"]]):
        subprocess.run(["minisign", *cmd], check=True, timeout=8, stdout=subprocess.DEVNULL)
    doc["signature"] = msg.with_suffix(".minisig").read_text()
    site = session.Site(doc)
    server = web.Application()
    server.router.add_route("*", "/{tail:.*}", site.serve)
    runner = web.AppRunner(server, access_log=None)
    await runner.setup()
    try:
        await web.TCPSite(runner, "127.0.0.1", 0).start()
        (host, port), = runner.addresses
        assert host == "127.0.0.1"
        site.loopback = f"http://127.0.0.1:{port}"
        broker = ScaBroker(folder, keyring=session.Memory({"token": site.account}), request_upstream=site.route)
        broker.beta = BetaChannel(broker, session.Memory())
        broker.beta.home = folder
        broker.beta.version = lambda: gate.OLD
        policy = broker.beta.policy
        policy.key, policy.verifier, policy.jq = public, shutil.which("minisign"), shutil.which("jq")
        await broker.start()
        try:
            result = await asyncio.wait_for(session.transfer(site, broker, True), 55)
            assert result["ready"] and result["checksum"] == digest
            assert seen == list(session.EVENTS[1:10])
            assert (await session.call("confirm", digest))["status"] == "confirmed"
            assert (await session.call("unlink"))["confirmed"]
            assert not any(broker.beta.folder().iterdir())
        finally:
            await broker.close()
    finally:
        await runner.cleanup()
