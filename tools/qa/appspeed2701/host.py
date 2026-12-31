"""Run bounded, sequential installations on a single networkless KVM runner."""
import hashlib
import io
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import sys
import tempfile
import traceback
from unittest.mock import patch

from PIL import Image
import protocol

HERE = Path(__file__).resolve().parent
MEMORY = HERE.parent / "memory2701"
sys.path.insert(0, str(MEMORY))
import runner as lab
import contract
from protocol import check


def evidence(vm, g, complete):
    frames = {}
    user_report=lab.path_for(vm,contract.USER_REPORT)
    for name in (protocol.SNAPS if complete else (*protocol.SNAPS, "failure")):
        path = user_report.parent / ("speed-"+name+".png")
        if not complete and not g.is_file(str(path)):
            continue
        raw = lab.read(g, path, 8*1024**2)
        with Image.open(io.BytesIO(raw)) as im:
            check(im.format == "PNG" and im.mode == "RGB" and 220 <= im.width <= 2000 and 110 <= im.height <= 1400)
            tag = {"page": "one", "input": "typed", "second": "two", "restore": "two", "recover": "two"}.get(name)
            check(not tag or protocol.colored(im, tag))
            if name == "offline":
                check(protocol.refusal_heading(im), "unverified Firefox refusal page")
            # Strip metadata and retain just the synthetic owned client pixels.
            clean = Image.new("RGB", im.size)
            clean.paste(im)
        output = vm.evidence / (name+".png")
        clean.save(output)
        frames[name] = hashlib.sha256(output.read_bytes()).hexdigest()
    vm.report["frames"] = frames


def readback(vm, complete):
    with lab.appliance(vm, True) as (g, _):
        lab.verify_oobe(g,vm)
        user_report=lab.path_for(vm,contract.USER_REPORT)
        if vm.report["side"] == "trial":
            lab.browser_policy(vm, g, False)
        configs = [contract.inspect_policy(g, path, {})[1] for path in contract.POLICY_PATHS]
        check(configs[0] == configs[1])
        pref = json.loads(configs[0])["policies"]["Preferences"].get(contract.PRELAUNCH)
        check(pref in (None, {"Value": True, "Status": "default"}, {"Value": False, "Status": "default"}))
        vm.report.update(policy_sha256=hashlib.sha256(configs[0]).hexdigest(),
                         prelaunch_policy=pref, runtime_pref_direct_readback=False)
        if g.is_file(str(user_report)):
            data = json.loads(lab.read(g, user_report, 32768))
            vm.report["desktop"] = protocol.validate(data)
        lab.save(vm, "readback")
        evidence(vm, g, complete)
        lab.save(vm, "frames")
        check(complete and vm.report["desktop"]["passed"], "incomplete workload")
        vm.report["ui_complete"] = True
        vm.report["oobe_preserved"] = True
        samples = lab.read(g, contract.OUT/"samples.jsonl", 6*1024**2)
        raw = [json.loads(line) for line in samples.splitlines()]
        vm.report["sample_count"] = len(raw)
        lab.save(vm, "validate-census")
        rows = contract.validate_rows(raw, vm.memory)
        vm.report["samples"] = [
            dict(t_ms=r["t_ms"], duration_ms=r["sample_ms"], available_kib=r["mem_kib"]["MemAvailable"],
                 browser=r["groups"].get("browser"), tea=r["groups"].get("tea"),
                 browser_roles=r["browser_roles"], cpu=r["cpu"], psi_total_us=r["psi_total_us"])
            for r in rows]
        vm.report["owner_family"] = protocol.owner_family(data, {
            key: json.loads(lab.read(g, user_report.parent / ("owner-family-"+key+".json"), 8192))
            for key in protocol.MODES})
        lab.save(vm, "validated-census")
        try:
            vm.report["summary"] = protocol.summarize(data, rows, vm.report["owner_family"])
        except ValueError as exc:
            if str(exc) != "no complete application memory samples":
                raise
            # Never treat a partial PSS as the entire browser or Electron
            # process family. Preserve the verified UI result and collect
            # the other pinned installation before failing the pair.
            vm.report["coverage_gap"] = True
            lab.save(vm, "family-coverage")
            return
        vm.report.update(passed=True)
        lab.save(vm, "finished")


def measure(folder, side, pin, memory, firmware, pair, retry):
    number, commit, digest, size = pin
    media = folder / ("speed-baseline" if side == "baseline" else "speed-candidate")
    build = json.loads((media/"build.json").read_bytes())
    profile = json.loads((media/"profile.json").read_bytes())
    check((commit, digest, size) == (build["source_commit"], build["iso_sha256"], build["iso_size"])
          and profile["run"] == int(number) and build["profile"] == "release-candidate"
          and build["version"] == ("27.0.0" if side == "baseline" else "27.0.1"))
    os.environ["CANDIDATE_SHA"] = commit
    iso = lab.run.verified_iso(media)
    with tempfile.TemporaryDirectory(prefix="ming27-", dir="/tmp") as directory:
        work = Path(directory)
        private = work / "private"
        private.mkdir(mode=0o700)
        shutil.copyfile(media / "build.json", private / "build.json")
        vm = lab.run.VM(work, private, firmware, memory)
        vm.ab_check = "memory2701"
        vm.metrics = vm.extended = vm.interaction_check = vm.observe_display = False
        vm.performance_check = None
        vm.evidence = folder / "speed-results" / side
        vm.evidence.mkdir(parents=True)
        vm.report = dict(schema=1, pair=pair, retry=retry, side=side, memory_mib=memory, firmware=firmware,
                         experiment=contract.PRELAUNCH_TRIALS[-1] if side=="trial" else "pinned-iso",
                         vcpus=4, graphics="std VGA", resolution=[1280, 800], network="none",
                         iso_run=number, iso_size=size, source_commit=commit, iso_sha256=digest,
                         build_id=build["build_id"], version=build["version"],
                         qa_commit=os.environ["GITHUB_SHA"], qa_run=os.environ["GITHUB_RUN_ID"],
                         cold="first launch since measured login; caches unchanged", passed=False)
        try:
            lab.save(vm, "install")
            # Reuse the guarded memory harness, its real user login, original
            # read-only sampler and normal shutdown. Supply a different desktop
            # workload and inspect its own output, never the memory A/B reports.
            payload = work/"fixture"
            payload.mkdir()
            for name in ("contract.py", "sampler.py"):
                shutil.copyfile(MEMORY/name, payload/name)
            for name in ("desktop.py", "protocol.py"):
                shutil.copyfile(HERE/name, payload/name)
            with patch.object(lab, "HERE", payload), patch.object(lab, "LOCAL", [*lab.LOCAL, "protocol.py"]), \
                    patch.object(lab, "readback", readback), patch.object(lab.ab_probe, "exercise_apps", lab.exercise):
                lab.run.exercise(vm, iso, 1)
            check(vm.report["passed"] or (vm.report.get("coverage_gap") and vm.report.get("ui_complete")))
            return vm.report
        except Exception as exc:
            vm.report.update(failure=type(exc).__name__, passed=False,
                  failure_lines=[(Path(f.filename).name, f.lineno) for f in traceback.extract_tb(exc.__traceback__)[-6:]])
            lab.save(vm, vm.report["stage"])
            raise
        finally:
            vm.stop()


def main(folder, memory, firmware):
    check(lab.ci_only() and folder == Path("/home/runner/work/_temp") and folder.resolve() == folder
          and (memory, firmware) in ((2048, "bios"), (4096, "uefi"))
          and os.environ.get("LIBGUESTFS_BACKEND") == "direct"
          and re.fullmatch("[a-f0-9]{40}", os.environ["GITHUB_SHA"]))
    independent = os.environ.get("MING_APPSPEED_PAIR")=="1"
    request = HERE/("pair-request" if independent else "request")
    check(request.resolve() == request and request.stat().st_size < 180)
    raw, retry = protocol.split_request(request.read_bytes().decode("ascii"))
    pins = contract.request(raw)
    check(tuple(pins) == ("baseline", "candidate"))
    pair = secrets.token_hex(8)
    result = {}
    for side, pin in pins.items():
        result[side] = measure(folder, side, pin, memory, firmware, pair, retry)
    check(all(report["passed"] for report in result.values()), "incomplete family coverage")
    candidate = result["candidate"]
    if not independent and candidate["prelaunch_policy"] != {"Value": False, "Status": "default"}:
        trial = result["trial"] = measure(folder, "trial", pins["candidate"], memory, firmware, pair, retry)
        check(trial["prelaunch_trial"]["original_policy_sha256"] == candidate["policy_sha256"]
              and trial["prelaunch_trial"]["measured_policy_sha256"] == trial["policy_sha256"]
              and trial["policy_sha256"] != candidate["policy_sha256"]
              and trial["prelaunch_policy"] == {"Value": False, "Status": "default"}
              and trial["iso_sha256"] == candidate["iso_sha256"])
    report = dict(pair=pair, retry=retry, memory_mib=memory, firmware=firmware, pinned_pair_only=independent,
                  passes={key: {field:r[field] for field in ("iso_sha256","version","prelaunch_policy","summary")}
                          for key, r in result.items()}, passed=True)
    (folder/"speed-results/paired.json").write_text(json.dumps(report, indent=2)+"\n")


if __name__ == "__main__":
    try:
        main(Path(sys.argv[1]), int(sys.argv[2]), sys.argv[3])
    except Exception as exc:
        print("Application QA stopped:", type(exc).__name__, flush=True)
        raise SystemExit(1) from None
