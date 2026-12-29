"""Private GitHub KVM. Real local predecessor install, Store update and clean offline relaunch."""
import json
import os
from pathlib import Path
import re
import shutil
import socket
import sys
import tempfile
import time
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
VM = ROOT / "tools/vm27"
BRANDS = HERE.parent / "brands27"
sys.path[:0] = [str(HERE), str(BRANDS), str(VM)]
import scope
import https_relay
import daily_guest as guest
import domestic_guest as base
import domestic_probe as lab
import vendor_probe as vendor
import vm_run as branded
import vm_evidence as evidence
from update_fixture import appliance, identity, require

PHASES = tuple(guest.STEPS)
DMI = "type=1,manufacturer=QEMU,product=MingQADaily,version="
save = vendor.save
UID_HOME = str(base.HOME)
INSTALL = ("resolving","downloading","verifying","awaiting_authorization","installing",
           "readback","refreshing","succeeded")
REMOVE = ("resolving","awaiting_authorization","installing","readback","refreshing","succeeded")


def ci():
    return (vendor.ci_only() and os.environ.get("GITHUB_REF") == scope.MEDIA["BRANCH"]
            and os.environ.get("RUNNER_ENVIRONMENT") == "github-hosted" and sys.flags.isolated
            and "GH_TOKEN" not in os.environ and "GITHUB_TOKEN" not in os.environ)


def endpoints():
    result = {}
    for host in scope.HOSTS:
        answers = socket.getaddrinfo(host, 443, socket.AF_INET, socket.SOCK_STREAM)
        addresses = [https_relay.public_address(a[4][0]) for a in answers]
        require(addresses, "public address")
        result[host] = addresses[0]
    return result


def nic(addresses, permit):
    require(tuple(addresses) == scope.HOSTS == https_relay.HOSTS, "origins")
    relay = HERE / "https_relay.py"
    require(relay.is_file() and relay.resolve() == relay and re.fullmatch(r"[/A-Za-z0-9_.-]+",str(relay)), "relay")
    opts = ["user", "id=dailylan", "restrict=on", "ipv6=off"]
    hosts = []
    for n,(host, ip) in enumerate(addresses.items(), start=100):
        https_relay.address(host, ip, str(permit))
        hosts.append(f"10.0.2.{n} {host}\n")
        opts.append(f"guestfwd=tcp:10.0.2.{n}:443-cmd:/usr/bin/python3 -IB {relay} {host} {ip} {permit}")
    return ["-netdev", ",".join(opts), "-device", "virtio-net-pci,netdev=dailylan,id=dailylink"], "".join(hosts)


def configure(vm, iso, args):
    # Called only by run.VM.boot('vendor-session') on the update boot.
    identity(vm)
    require(ci() and vm.phase == "new" and iso is None and vm.vendor_check in scope.REVIEWS
            and vm.flags == ["-S", "-smbios", DMI + "new"] and args.count("-nic") == 1
            and not any(k in args for k in ("-netdev","-net","-cdrom","-virtfs","-fsdev"))
            and not vm.permit.exists() and not vm.pending.exists(), "restricted boot")
    i = args.index("-nic")
    require(args[i+1] == "none", "previous network")
    args[i:i+2] = nic(vm.addresses, vm.permit)[0]


def phase_name(phase):
    return "vendor-session" if phase == "new" else phase


def bound(vm, phase):
    build = identity(vm)
    require(ci() and phase in ("installed", *PHASES) and vm.vendor_check in scope.REVIEWS
            and vm.size == (1280,800) and vm.memory == 4096 and vm.firmware == "bios"
            and not any(v for k,v in vars(vm).items() if k.endswith("_check") and k != "vendor_check")
            and not vm.extended and not vm.metrics and not vm.observe_display and build["build_id"] == vm.report["build_id"]
            and vm.call("query-kvm")["enabled"] is True and vm.permit == vm.work / "vendor-access", "machine")
    network = nic(vm.addresses, vm.permit)[0] if phase == "new" else ["-nic", "none"]
    flags = [] if phase == "installed" else ["-S","-smbios",DMI + phase]
    name = phase_name(phase)
    args = ["qemu-system-x86_64","-machine","q35,accel=kvm","-cpu","host","-m","4096","-smp","4",
            "-vga","std","-display","none",*network,"-no-reboot","-device","qemu-xhci","-device","usb-tablet",
            "-qmp",f"unix:{vm.monitor},server=on,wait=off","-drive",f"file={vm.disk},if=virtio,format=qcow2",
            "-serial",f"file:{vm.work}/{name}.serial",*flags,"-boot","order=c"]
    media = json.loads((vm.out / f"{name}-media.json").read_bytes())
    require(vm.proc.args == args and vm.flags == flags and media == dict(phase=name, firmware="bios", memory_mib=4096,
            network="restricted" if phase=="new" else "none",
            drives=[dict(name="disposable.qcow2", type="qcow2", readonly=False)])
            and json.loads((vm.out/"live-media.json").read_bytes())["network"] == "none"
            and json.loads((vm.out/"wizard.json").read_bytes())["blank_disk_only"] is True, "unexpected media")


def boot(vm, phase):
    require(not any(os.path.lexists(p) for p in (vm.permit,vm.pending)), "leftover permit")
    vm.phase = phase
    vm.flags = ["-S", "-smbios", DMI + phase]
    with patch.object(vendor, "configure", configure):
        vm.boot(phase_name(phase))
    bound(vm, phase)
    require(not vm.call("query-status")["running"], "unpaused")
    if phase == "new":
        vm.call("set_link",name="dailylink",up=False)
    vm.call("blockdev-add", **{"node-name":"prior", "driver":"raw", "read-only":True,
                              "file":{"driver":"file","filename":str(vm.medium),"read-only":True}})
    vm.call("device_add", driver="usb-storage", drive="prior", id="priorinput", serial="DailyOld27")
    drives = [r["inserted"] for r in vm.call("query-block") if "inserted" in r]
    require(len(drives)==2 and sum(d["file"] == str(vm.disk) and d["drv"] == "qcow2" and not d["ro"] for d in drives)==1
            and sum(d["file"] == str(vm.medium) and d["drv"] == "raw" and d["ro"] is True
                    and d["image"]["virtual-size"] == vm.medium.stat().st_size for d in drives)==1, "input medium")
    vm.report[phase].update(readonly_input=True, network="restricted" if phase == "new" else "none")
    vm.call("cont")


def prepare(vm):
    guest.configure()
    vm.cache = None
    lab.prepare(vm)
    with appliance(vm, False) as (g, _):
        require(not g.exists("/etc/apt/sources.list.d/ming-qa-update.list"), "no synthetic sources")
        scripts = [HERE / "daily_guest.py", BRANDS / "vm_guest.py"]
        # Current brands27 imports its chooser at module load, even though
        # these two cases never invoke a WPS handoff.
        if hasattr(guest.local, "picker"):
            scripts.append(BRANDS.parent / "wps27/picker.py")
        for path in scripts:
            dest = str(base.ROOT / path.name)
            require(not g.exists(dest) and not g.is_symlink(dest), "occupied fixture")
            g.write(dest, path.read_bytes())
            g.chmod(0o644,dest)
            require(g.read_file(dest) == path.read_bytes() and g.statns(dest)["st_uid"] == 0, "fixture")
        require(vm.report["catalog_present"], "no vendor entry")
        candidates = json.loads(g.read_file(base.CATALOG))["applications"]
        matching = [item for item in candidates if base.reviewed_removal_entry(item, vm.plan)]
        require(len(matching) == 1 and matching[0]["download_url"] == vm.plan["url"]
                and matching[0]["download_size"] == vm.plan["new"]["size"], "changed publisher")
        old = g.read_file("/etc/hosts")
        require(not any(n.encode() in old for n in scope.HOSTS) and g.realpath("/etc/hosts") == "/etc/hosts", "hosts")
        g.write("/etc/hosts", old+("\n"+nic(vm.addresses,vm.permit)[1]).encode())
        vm.initial = lab.DEPS["inventory"](g.read_file(branded.DPKG))
        vm.protected = branded.protected(vm,g)
        vm.sensitive = branded.sensitive_inventory(g)
        vm.report["initial_set_sha256"] = lab.DEPS["fingerprint"](vm.initial)
        vm.logs = evidence.snapshot(g)
        vm.user_id = g.statns(UID_HOME)["st_uid"]
        require(1000 <= vm.user_id < 60000 and not g.exists(str(base.MARKER)) and not g.is_symlink(str(base.MARKER))
                and not profile(g, vm), "not pristine")


def profile(g, vm):
    # Only genuine, generated config files from this disposable user's app.
    # Keep paths and fingerprints in host memory, never export them.
    root = UID_HOME + "/.config"
    require(g.is_dir(root) and g.realpath(root) == root, "profile parent")
    tracked = {}
    for name in g.ls(root):
        if re.sub(r"[ _-]", "", name.casefold()) != vm.plan["app"]:
            continue
        path = root + "/" + name
        require(g.is_dir(path) and g.realpath(path) == path, "profile path")
        entries = g.find(path)
        require(len(entries) < 5000, "profile size")
        for entry in sorted(entries):
            entry = entry.lstrip("/")
            if not (entry.lower().endswith((".json",".ini",".conf",".yaml",".yml")) or
                    Path(entry).name in ("Preferences","Local State","Secure Preferences")):
                continue
            if any(t in entry.lower() for t in ("cookie","token","cache","log","crash","session","lock",
                                                 "credential","password","secret")):
                continue
            file = path + "/" + entry
            if not g.is_file(file) or g.realpath(file) != file:
                continue
            info = g.statns(file)
            if not 0 < info["st_size"] <= 2*1024**2:
                continue
            require(info["st_uid"] == vm.user_id and info["st_nlink"] == 1, "profile ownership")
            tracked[file] = (info["st_uid"],info["st_gid"],info["st_mode"],info["st_size"],g.checksum("sha256",file))
            require(len(tracked) <= 64, "profile count")
    return tracked


def auth(vm, phase, secret):
    row = vm.report[phase]
    seq = list(guest.STEPS[phase])
    expected = seq[:seq.index("authorization")+1]
    bound(vm, phase)
    require(phase in ("old","new","remove") and vm.phase == phase and row["events"] == expected
            and not row.get("submitted") and re.fullmatch("[abcdefghjkmnpqrstuvwx23456789]{20}",secret)
            and not vm.permit.exists() and not vm.pending.exists(), "invalid challenge")
    row["submitted"] = True
    if phase == "new":
        # DHCP on the isolated subnet; every guestfwd denies until PKEXEC has
        # accepted and claimed this one app's update request.
        vm.call("set_link",name="dailylink",up=True)
    for key in [*secret,"ret"]:
        require(lab.records(vm, phase_name(phase)) == expected, "changed challenge")
        if phase == "new" and key == "ret":
            vm.pending.touch(exist_ok=False,mode=0o600)
        vm.key(key)


def grant(vm):
    row = vm.report["new"]
    bound(vm, "new")
    require(vm.phase == "new" and row["submitted"] and row["events"] == list(guest.STEPS["new"][:6])
            and row["events"][-1] == "claimed" and vm.pending.is_file() and not vm.permit.exists(), "network gate")
    vm.stats.touch(mode=0o600,exist_ok=False)
    ready = vm.permit.with_suffix(".ready")
    with ready.open("x") as out:
        os.fchmod(out.fileno(),0o600)
        out.write("".join(f"{key} {value}\n" for key,value in vm.addresses.items()))
    ready.rename(vm.permit)
    vm.pending.unlink()
    row["enabled_after_claim"] = True


def disconnect(vm):
    vm.pending.unlink(missing_ok=True)
    vm.permit.unlink(missing_ok=True)
    if vm.phase == "new" and not vm.report["new"].get("link_down") and vm.proc.poll() is None:
        vm.call("set_link",name="dailylink",up=False)
        vm.report["new"]["link_down"] = True


def observe(vm, phase, secret):
    row = vm.report[phase]
    for expected in guest.STEPS[phase]:
        deadline = time.monotonic() + {"downloaded":375,"transaction":285}.get(expected,120)
        previous = time.monotonic()
        while True:
            vm.alive()
            require(time.monotonic() < deadline, "event timeout")
            events = lab.records(vm, phase_name(phase))
            n = len(row["events"])
            require(events[:n] == row["events"], "event mismatch")
            if len(events) > n:
                event = events[n]
                if event != expected:
                    row["failure"] = event if event in base.ERRORS else "unrecognized"
                    return False
                if event == "authorization":
                    require(len(events) == n+1 and time.monotonic()-previous < 1, "stale challenge")
                row["events"].append(event)
                if event == "authorization":
                    auth(vm, phase, secret)
                elif event == "claimed":
                    grant(vm)
                elif event == "downloaded":
                    disconnect(vm)
                save(vm, phase+"-"+event)
                break
            previous = time.monotonic()
            time.sleep(.09)
    return True


def metrics(vm):
    result = {k:{} for k in scope.HOSTS}
    if vm.stats.is_file():
        require(vm.stats.stat().st_size <= 16384, "invalid count")
        for line in vm.stats.read_bytes().splitlines():
            host,_,event = line.decode("ascii").partition(" ")
            require(host in result and event in https_relay.LABELS, "metrics")
            result[host][event] = result[host].get(event,0)+1
    return result


def journal(rows, app, uid, final):
    subset = [r for r in rows if r.get("provider") == "vendor-official" and r.get("app_id") == app]
    expected = {"update":INSTALL}
    if final:
        expected["remove"] = REMOVE
    if len(rows) != len(subset) or [r.get("state") for r in subset] != [s for v in expected.values() for s in v]:
        return False
    ids = set()
    for action, sequence in expected.items():
        batch = [r for r in subset if r.get("action") == action]
        if [r.get("state") for r in batch] != list(sequence):
            return False
        key = batch[0].get("request_id")
        if not re.fullmatch("[0-9a-f]{32}", key or "") or key in ids:
            return False
        if any(r.get("uid") != uid or r.get("request_id") != key for r in batch):
            return False
        ids.add(key)
    return True


def accepted(phase, row):
    data = row["guest"]
    if (row.get("events") != list(guest.STEPS[phase]) or not row.get("readonly_input")
            or data.get("outcome") != "done" or not all(data.get(k) is True for k in
                ("input_verified","media_readonly","exact_provider","audit_clean","marker_retained","staging_clean"))
            or not all(row.get(k) is True for k in ("marker","exact_packages","policy_unchanged","profile_verified",
                                                   "dpkg_verified","files_verified"))):
        return False
    if phase != "reopen":
        if not row.get("submitted") or not all(data.get(k) is True for k in ("store_journal","authenticated","package_readback")):
            return False
    if phase in ("old","reopen"):
        try:
            base.entry_checks(data, row["app"])
        except (RuntimeError, KeyError):
            return False
        if not (row["network"] == "none" and data.get("offline") is True and data.get("entry_verified") is True
                and data.get("window_stable") is True and data.get("exited_after_close") is True
                and data.get("sandbox_disabled") is False and data.get("renderer_restricted") is True
                and data.get("renderer_count", 0) > 0 and data["renderer_count"] == data.get("no_new_privs")
                == data.get("filtered") and data.get("renderer_unreadable") == 0
                and 180 <= data.get("width",0) <= 4096 and 100 <= data.get("height",0) <= 4096
                and 0 < data.get("process_count",0) < 512):
            return False
        if phase == "old":
            return (data.get("apt_actions") == 2 and data.get("apt_only_target") is True
                    and all(data.get(k) is True for k in ("request_digest","uid_verified","cached_stage",
                        "preview_matches","approval_exact","ui_plan_matches","state_matches")))
        return data.get("cold_reopen") is True and not row.get("submitted") and row.get("root_journal")
    if not (data.get("request_bound") is True and data.get("profile_retained") is True
            and 0 < data.get("profile_files",0) <= 64 and row.get("root_journal") is True):
        return False
    if phase == "new":
        counts = row.get("transfers",{})
        return (row["network"] == "restricted" and row.get("enabled_after_claim") is True and row.get("link_down") is True
                and all(counts.get(h,{}).get("received",0)>0 for h in scope.HOSTS)
                and counts[scope.HOSTS[1]].get("bulk",0)>0
                and all(data.get(k) is True for k in ("updates_page","localized_card","update_clicked","vendor_notice",
                    "version_changed","disconnected","previous_launcher_verified","no_app_while_downloading")))
    return (phase == "remove" and row["network"] == "none" and data.get("removed") is True
            and data.get("catalog_hit") is True and data.get("apt_actions") == 1 and data.get("apt_only_target") is True)


def disk_action(lines, plan, phase):
    package = plan["package"]+":amd64"
    old, new = plan["old"]["version"], plan["new"]["version"]
    expected = {"old":("install", package, "<none>", old), "new":("upgrade", package, old, new),
                "remove":("remove", package, new, "<none>")}
    actions = []
    for line in lines.splitlines():
        parts = line.decode("ascii","ignore").split()
        if len(parts) >= 4 and parts[2] in ("install","remove","upgrade","purge","disappear"):
            actions.append(tuple(parts[2:]))
    return actions == ([] if phase == "reopen" else [expected[phase]])


def inspect(vm, phase, done):
    row, plan = vm.report[phase], vm.plan
    version = "old" if phase == "old" else "new"
    with appliance(vm, True) as (g, _):
        status = g.read_file(branded.DPKG)
        actual = lab.DEPS["inventory"](status)
        expected = dict(vm.initial)
        if phase != "remove":
            expected[plan["package"]] = [plan[version]["version"], "amd64"]
        row.update(exact_packages=actual == expected, installed_set_sha256=lab.DEPS["fingerprint"](actual),
                   added=len(actual.keys()-vm.initial.keys()), removed=len(vm.initial.keys()-actual.keys()),
                   modified=sum(actual.get(k) != v for k,v in vm.initial.items()))
        row["disk_evidence"] = evidence.diagnose(g, vm.logs, dict(plan, old=plan[version]), status)
        log_delta = evidence.appended(g, vm.logs, "dpkg")
        row["dpkg_verified"] = log_delta is not None and disk_action(log_delta, plan, phase)
        vm.logs = evidence.snapshot(g)
        row["policy_unchanged"] = branded.protected(vm,g) == vm.protected
        current = branded.sensitive_inventory(g)
        row["changed"] = {key:value != vm.sensitive[key] for key,value in current.items()}
        row["policy_unchanged"] &= not any(row["changed"].values())
        path = str(base.result(phase))
        if g.is_file(path) and g.realpath(path) == path and g.statns(path)["st_uid"] == vm.user_id and 2 < g.filesize(path) < 8192:
            row["guest"] = lab.checked(json.loads(g.read_file(path)))
        mark = str(base.MARKER)
        row["marker"] = (g.is_file(mark) and g.realpath(mark) == mark and g.statns(mark)["st_uid"] == vm.user_id
                         and g.statns(mark)["st_mode"] & 0o7777 == 0o600 and g.statns(mark)["st_nlink"] == 1
                         and g.filesize(mark) == len(base.CONTENT) and g.read_file(mark) == base.CONTENT)
        state = profile(g, vm)
        row["profile_files"] = len(state)
        if phase in ("old","reopen"):
            # Opening a newer build can legitimately migrate its own profile.
            # Compare exact bytes across the transaction before a first launch.
            row["profile_verified"] = bool(state)
            if phase == "reopen":
                row["old_profile_files_still_present"] = len(state.keys() & vm.before_profile.keys())
                row["profile_verified"] &= row["old_profile_files_still_present"] > 0
            vm.before_profile = state
        else:
            row["profile_verified"] = bool(state and vm.before_profile == state)
        if phase == "new":
            row["transfers"] = metrics(vm)
        for key in ("desktop","program"):
            meta = row["disk_evidence"][key]
            if phase == "remove":
                matched = not meta["present"] and not g.is_symlink(plan["new"]["payload"][key]["path"])
            else:
                matched = all(meta.get(k) is True for k in ("canonical","owned_by_root","mode_safe","digest_matches"))
                matched &= key == "desktop" or meta["executable"]
            row[key+"_verified"] = matched
        row["files_verified"] = (row["desktop_verified"] and row["program_verified"]
                                 and row["disk_evidence"]["root_staging_left"] == 0)
        if phase != "old":
            log = "/var/log/ming-store-transactions.jsonl"
            if g.is_file(log) and g.realpath(log)==log and g.statns(log)["st_uid"] == 0 and g.filesize(log) < 1024**2:
                events = [json.loads(line) for line in g.read_file(log).splitlines() if line]
                row["root_journal"] = journal(events, plan["app"], vm.user_id, phase == "remove")
        row["passed"] = bool(done and row.get("guest") and accepted(phase,row))
        save(vm, phase+"-disk-readback")
        require(row["passed"], "evidence incomplete")


def exercise(vm, secret):
    import run
    import owner_probe
    bound(vm,"installed")
    save(vm,"first-shutdown")
    run.normal_power(vm, "shutdown")
    vm.addresses = endpoints()
    save(vm,"prepare")
    prepare(vm)
    for phase in PHASES:
        row = vm.report[phase] = dict(app=vm.plan["app"],events=[])
        save(vm,phase+"-boot")
        boot(vm,phase)
        done = False
        try:
            save(vm,phase+"-login")
            owner_probe.login(vm, secret)
            save(vm,phase+"-awaiting-session")
            done = observe(vm, phase, secret)
        except (TimeoutError,RuntimeError):
            row["failure"] = "timeout-or-identity"
        finally:
            disconnect(vm)
            if phase == "new":
                row["transfers"] = metrics(vm)
            save(vm,phase+"-powerdown")
        time.sleep(1)
        vm.call("system_powerdown")
        require(vm.proc.wait(timeout=145) == 0, "powerdown")
        vm.stream.close()
        vm.sock.close()
        inspect(vm,phase,done)
    vm.report.update(passed=all(vm.report[p]["passed"] for p in PHASES),
                     store_update_verified=True, offline_reopen_verified=True, profile_preserved=True,
                     uninstall_verified=True)
    save(vm,"verified")


def main(folder, app):
    import owner_probe
    import run
    from update_gui import ocr

    require(ci() and folder.is_dir(), "CI only")
    selection = scope.request(HERE / "request.json")
    require(app in selection["apps"], "brand not selected")
    number, sha, digest, length = selection["image"].split()
    media = folder / "media"
    iso = run.verified_iso(media)
    build = json.loads((media / "build.json").read_bytes())
    require(build["iso_size"] == int(length) and build["xiahai_included"] is False, "length")
    report = owner_probe.candidate(" ".join((number, sha, digest)),build,os.environ["CANDIDATE_SHA"])
    audit = scope.validate(json.loads((folder / "objects/audit.json").read_bytes()), app)
    plan = scope.plan(app)
    plan["commit"] = sha
    medium = folder / "objects/prior.iso"
    require(medium.is_file() and medium.resolve() == medium and medium.stat().st_nlink == 1
            and base.digest(medium) == audit["media_sha256"], "read-only input")
    report.update(app=app, package=plan["package"], versions=[plan[s]["version"] for s in ("old","new")],
                  title=guest.TITLES[app], hashes=[plan[s]["sha256"] for s in ("old","new")],
                  static_run=scope.STATIC_RUN, static_sha256=scope.REVIEWS[app], medium_sha256=audit["media_sha256"],
                  network="restricted update only; no network device on offline boots",
                  qa_source=os.environ["GITHUB_SHA"], attempt=selection["attempt"], profile=build["profile"],
                  previous_install="ming-store --local-deb", update="Ming Store updates page",
                  publisher_signature_verified=False, agreement_accepted=False, real_accounts=False,
                  business_features_tested=False, store_update_verified=False)

    class PrivateVM(run.VM):
        def wait(self, name, pattern, timeout=100, interval=3):
            if name not in ("greeter", "welcome"):
                return super().wait(name,pattern,timeout,interval)
            end = time.monotonic() + timeout
            while time.monotonic() < end:
                time.sleep(.9)
                image = owner_probe.frame(self)
                if name == "greeter":
                    if owner_probe.empty_login(image):
                        return "mingtester"
                elif re.search(pattern,ocr(image,(0,0,*image.size),mode=11,scale=1)):
                    return "欢迎使用MingOS"
            raise TimeoutError()

    require(branded.available_mib() >= 4096 + 768, "runner memory reserve")
    with tempfile.TemporaryDirectory(prefix="ming27-",dir="/tmp") as tmp:
        work = Path(tmp)
        out = work / "private"
        out.mkdir(mode=0o700)
        shutil.copyfile(media / "build.json",out / "build.json")
        vm = PrivateVM(work,out,"bios",4096)
        vm.vendor_check = app
        vm.metrics = vm.extended = vm.interaction_check = vm.observe_display = False
        vm.report, vm.plan, vm.medium = report, plan, medium
        vm.source = ROOT / "pinned-daily-source"
        vm.report_path = folder / "daily-report.json"
        vm.permit = work / "vendor-access"
        vm.pending = work / "vendor-access.pending"
        vm.stats = work / "vendor-access.stats"
        try:
            save(vm,"clean-install")
            # Only the host QA dispatch changes. Guest Store and authorization
            # programs are verified against the pinned source, never replaced.
            with patch.object(vendor,"exercise_vendor",exercise):
                run.exercise(vm,iso,1)
            require(vm.report["passed"], "unverified cycle")
        finally:
            vm.permit.unlink(missing_ok=True)
            vm.pending.unlink(missing_ok=True)
            vm.stop()
            save(vm,vm.report["stage"])


if __name__ == "__main__":
    try:
        main(Path(sys.argv[1]).resolve(), sys.argv[2])
    except Exception as exc:
        print("Daily Store observation stopped:", type(exc).__name__, flush=True)
        raise SystemExit(1) from None
