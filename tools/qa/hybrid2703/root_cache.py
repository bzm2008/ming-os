"""Exercise the generated pre-stage verifier with synthetic media, never boot or mount."""
from pathlib import Path
import hashlib
import json
import os
import socket
import subprocess
import sys
import tempfile


def check():
    if not (sys.flags.isolated and __debug__ and sys.platform == "linux" and os.geteuid() == 0
            and socket.if_nameindex() == [(1, "lo")] and os.environ.get("CI") == "true"
            and os.environ.get("GITHUB_REPOSITORY") == "bzm2008/ming-os"
            and os.environ.get("GITHUB_REF") == "refs/heads/codex/ming-os-27-0-3"):
        raise SystemExit("hosted, private network namespace only")
    root = Path(__file__).resolve().parents[3]
    cli = (root/"modules/06_ota_update.sh").read_text().split(
        "cat > /usr/local/bin/ming-update << 'OTACLI'\n", 1)[1].split("\nOTACLI\n", 1)[0]
    cli = cli.split('case "${1:-help}" in',1)[0]
    with tempfile.TemporaryDirectory(dir="/tmp") as scratch:
        lab = Path(scratch)
        cache, config, stage = lab/"cache", lab/"config", lab/"ab"
        cache.mkdir()
        cache.chmod(0o755)
        config.mkdir()
        private = lab/"sign.key"
        key = config/"ota-release.minisign.pub"
        def call(*cmd, data=None):
            return subprocess.run(cmd,input=data,stdout=subprocess.PIPE, stderr=subprocess.PIPE,timeout=12,check=True).stdout
        call("minisign","-G","-W","-p",key,"-s",private)
        original = b"temporary synthetic QA content\n" * 100000
        h = hashlib.sha256(original).hexdigest()
        file = cache/"ming-os-27.0.3-amd64.iso"
        file.write_bytes(original)
        file.chmod(0o600)
        document = dict(schema="ming.update.discovery.v1", channel="stable", ready=True,
            architecture="amd64", version="27.0.3", update_type="major", capability="transactional-slot-v1",
            build_id="2703-release-abcdef012345-20270102T000000Z", has_update=True, available=True,
            checksum=h, filename=file.name, size=len(original), delivery="iso", prerelease=False,
            download_url="https://downloads.sca-hub.cn/ota/"+h+".iso",trusted_comment="Ming OS OTA isolated disk fixture")
        message = lab/"test.json"
        message.write_bytes(call("jq",".",data=json.dumps(document).encode()))
        call("minisign","-S","-s",private,"-m",message,"-t",document["trusted_comment"])
        private.unlink()
        document["signature"]=(lab/"test.json.minisig").read_text()
        message.write_text(json.dumps(document))
        state = dict(document,iso_path=str(file),status="downloaded")
        state_path=config/"state.json"
        state_path.write_text(json.dumps(state))
        # Stop before any installer. Use the real jq schema and Minisign gates.
        cli = cli.replace("/etc/ming-update",str(config)).replace("/var/cache/ming-update",str(cache))
        cli = cli.replace("/var/lib/ming-update/ab-staging",str(stage))
        cli = cli.replace("/usr/lib/ming-os/ming_ota_mirrors.py",str(root/"assets/ming_ota_mirrors.py"))
        script=lab/"preflight"
        script.write_text(cli+r'''
current_version() { echo 27.0.2; }
current_build_id() { echo 2702-release-9bf7a20f919e-20270101T161358Z; }
fetch_authoritative_major_manifest() { cat "$HOME/test.json"; }
get_config() { echo stable; }
prepare_authoritative_ab_iso "$STATE_FILE"
''')
        def invoke(ok=True):
            result=subprocess.run(["bash",script],cwd=lab,env={"PATH":"/usr/bin:/bin","HOME":str(lab),"TMPDIR":str(lab)},
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE,timeout=20)
            if ok != (result.returncode==0):
                print("Unexpected result",result.returncode,result.stderr.decode()[-240:])
                raise AssertionError()
            return json.loads(result.stdout) if ok else None

        out=stage/file.name
        assert invoke()["iso_path"]==str(out)
        assert file.samefile(out) and out.stat().st_nlink==2 and out.stat().st_mode&0o777==0o600
        out.unlink()
        # An untrusted path cannot be hard linked, even on the same filesystem.
        personal=lab/file.name
        personal.write_bytes(original)
        personal.chmod(0o600)
        state_path.write_text(json.dumps(dict(state,iso_path=str(personal))))
        assert invoke()["iso_path"]==str(out)
        assert not personal.samefile(out) and out.read_bytes()==original
        out.unlink()
        state_path.write_text(json.dumps(state))
        file.write_bytes(b"X"+original[1:])
        invoke(False)
        assert not list(stage.iterdir()) and file.stat().st_nlink==1
        file.write_bytes(original)
        message.write_text(json.dumps(dict(document,size=len(original)-1)))
        invoke(False)
        assert not list(stage.iterdir()) and file.stat().st_nlink==1
        print(json.dumps(dict(passed=True,same_root_inode=True,separate_user_inode=True,
            file_bytes=len(original),damaged_iso_rejected=True,invalid_manifest_rejected=True,
            slot_written=False,production=False)))


if __name__ == "__main__":
    check()
