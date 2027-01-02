"""Run the original ming-update client as a synthetic unprivileged user, check/download only."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys


HOME=Path("/home/discovery")
CACHE=HOME/".cache/ming-update"
CONFIG=HOME/".config/ming-update"
FIXED=Path("/exercise")
CLIENT=Path("/usr/local/bin/ming-update")
PUBLIC=Path("/etc/ming-update/ota-release.minisign.pub")
ARCHIVE=Path("/payload/target.iso")
PREFIX=8*1024**2
PROD="a6b66e6d1c7891479ac30e9ef79691a7b036f122421941b966c8295ddf91798a"


def check(ok,stage):
    if not ok:
        raise ValueError(stage)


def read(p):
    return json.loads(p.read_bytes())


def digest(p):
    with p.open("rb") as f:
        return hashlib.file_digest(f,"sha256").hexdigest()


def run(kind,command,success):
    check(command in ("check","download"),"operation")
    proc=subprocess.run([str(CLIENT),command],timeout=170,check=False,
        env={"PATH":"/exercise:/usr/local/bin:/usr/bin:/bin","HOME":str(HOME),"LC_ALL":"C.UTF-8",
             "MING_UPDATE_INBOX":"1","EXERCISE_CASE":kind},
        stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
    check((proc.returncode==0) is success and proc.returncode>=0,kind+"-"+command)


def channel(name):
    check(name in ("stable","preview"),"channel")
    meta=dict(update_server="https://ming.sca-hub.cn",api_endpoint="/api/onion-update",channel=name,
              auto_check=False,auto_download=False,verify_checksum=True,notify_enabled=False,download_retries=1)
    (CONFIG/"config.json").write_text(json.dumps(meta))


def exercise(scenario):
    check(__debug__ and sys.flags.isolated and sys.dont_write_bytecode and Path("/.dockerenv").is_file()
          and set(os.listdir("/sys/class/net"))=={"lo"} and os.getuid()==os.geteuid()==19481
          and Path.home()==HOME and not list(HOME.iterdir()) and os.statvfs("/").f_flag & os.ST_RDONLY,
          "container")
    pin=read(FIXED/"receipt.json")
    check(PUBLIC.stat().st_uid==0 and not PUBLIC.stat().st_mode&0o022 and digest(PUBLIC)!=PROD
          and digest(CLIENT)==pin["cli"] and digest(Path("/usr/lib/ming-os/ming_ota_mirrors.py"))==pin["mirror"]
          and ARCHIVE.is_file() and ARCHIVE.stat().st_size==pin["iso_size"] and os.statvfs(ARCHIVE).f_flag & os.ST_RDONLY,
          "sealed")
    current=Path("/etc/ming-version").read_text().strip()
    check(current=={"c04":"27.0.0-rc.3","same":"27.0.0","higher":"27.0.1"}[scenario],"baseline")
    report=dict(pin,scenario=scenario,source_version=current,production=False,install_tested=False,
                signed_with_test_key_only=True,unprivileged=True,network="none",transport="local byte replay",
                hardware_tested=False,real_account=False,production_key_replaced=False,passed=False)
    CONFIG.mkdir(mode=0o700,parents=True)
    check_result=CACHE/"check-result.json"
    manifest=CACHE/"update_info.json"
    checksum=CACHE/"checked-manifest.sha256"
    state=CONFIG/"state.json"
    target=CACHE/"ming-os-27.0.0-amd64.iso"
    partial=target.with_name(target.name+"."+pin["iso_sha256"]+".tmp")
    def unavailable():
        check(not manifest.exists() and not checksum.exists() and not target.exists() and not state.exists()
              and not read(check_result)["available"],"unexpected-offer")
    def available(kind):
        run(kind,"check",True)
        info=read(check_result)
        check(info["available"] and info["ready"] and info["source"]=="production" and info["version"]=="27.0.0"
              and manifest.read_bytes()==(FIXED/(kind+".json")).read_bytes()
              and checksum.read_text().strip()==digest(manifest)
              and not target.exists() and not partial.exists() and not state.exists(),"offer")
    if scenario=="c04":
        channel("stable")
        run("rc","check",False)
        unavailable()
        available("stable")
        report.update(stable_rejected_rc=True,stable_offered_final=True)
        channel("preview")
        for case in ("mismatch","changed","wrong-comment"):
            available("preview")
            run(case,"check",False)
            unavailable()
        report.update(channel_rejected=True,changed_content_rejected=True,changed_comment_rejected=True)
        available("preview")
        run("bad-object","download",False)
        check(int((HOME/"bad-object.event").read_text())==pin["iso_size"] and not state.exists()
              and not target.exists() and not partial.exists(),"bad-object-state")
        run("interrupt","download",False)
        check(int((HOME/"interrupt.event").read_text())==PREFIX and not state.exists()
              and not target.exists() and partial.stat().st_size==PREFIX,"partial-state")
        run("resume","download",True)
        saved=read(state)
        check(int((HOME/"resume.event").read_text())==pin["iso_size"] and not partial.exists()
              and target.is_file() and target.stat().st_size==pin["iso_size"]
              and digest(target)==pin["iso_sha256"]==saved["checksum"] and saved["status"]=="downloaded"
              and saved["version"]=="27.0.0" and saved["build_id"]==pin["build_id"]
              and saved["iso_path"]==str(target) and saved["download_source"]=="r2","receipt")
        report.update(preview_offered_final=True,bad_object_rejected=True,partial_bytes=PREFIX,
                      partial_not_installable=True,completed_bytes=target.stat().st_size,resume_verified=True,
                      downloaded_receipt=True,whole_iso_sha256=True)
    else:
        for label in ("preview","stable"):
            channel(label)
            run(label,"check",scenario=="same")
            unavailable()
        report["same_build_suppressed" if scenario=="same" else "downgrade_rejected"]=True
    check(not os.path.exists("/var/lib/ming-update/ab-staging") and not os.path.exists("/etc/ming-ota-slot"),"not-installable")
    report.update(passed=True)
    return report


if __name__=="__main__":
    print(json.dumps(exercise(sys.argv[1]),sort_keys=True))
