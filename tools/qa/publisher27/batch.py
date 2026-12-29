"""Publisher regression. Only inside the job-specific synthetic KVM."""
import base64
import hashlib
from io import BytesIO
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time

from PIL import Image
from groups import request, select, RUNTIMES
import ming_portal27
from pilot import Gtk, channel, command, event, install

fp = channel.fp
COMMIT = re.compile("[0-9a-f]{64}")
BLOCKED = re.compile(r"sign.?in|log.?in|registration|license|agreement|terms of (use|service)|eula|privacy policy|"
                     r"登录|协议|许可|注册|隐私政策|error|failed|exception|错误|崩溃", re.I)
ALIASES = {"io.gitlab.adhami3310.Converter": ["switcheroo"], "io.github.JakubMelka.Pdf4qt": ["pdf4qt"],
           "com.github.flxzt.rnote": ["rnote"], "io.github.faridjaff.StickyNotesCanvas": ["stickynotes"],
           "io.github.gimletlove.imagecompare": ["imagecompare"], "org.kde.qrca": ["qrca"],
           "org.triliumnotes.Trilium": ["trilium"], "io.github.archisman_panigrahi.QuickBib": ["quickbib"]}


def check(condition, message):
    if not condition:
        raise ValueError(message)


def before(app_id):
    return next(r for r in fp.list_apps() if r["app_id"] == app_id and r["origin"] == channel.REMOTE
                and r["ref"] == "app/" + app_id + "/x86_64/stable")


def message(exc):
    return f"{type(exc).__name__} {str(exc)[:260]}"


def history_runtime(app_id, runtime, now):
    if runtime == now["runtime"]:
        return now["runtime_commit"]
    # This opt-in is exclusively for preparing a test fixture. Use the actual
    # reviewed current app's standalone runtime stage. Never install the anchor.
    eligible = {
        "runtime/" + RUNTIMES["gnome51"]: ("runtime/" + RUNTIMES["gnome50"], "dev.geopjr.Collision"),
        "runtime/" + RUNTIMES["fd26"]: ("runtime/" + RUNTIMES["fd25"], "io.github.faridjaff.StickyNotesCanvas"),
    }
    check(json.loads(Path("batch-request.json").read_bytes()).get("preceding_runtime") is True
          and now["runtime"] in eligible, "old runtime differs")
    prior, anchor = eligible[now["runtime"]]
    check(prior == runtime and channel._entry(anchor)["runtime"] == runtime[8:], "unreviewed runtime")
    plan = channel.review(anchor)
    check(plan["runtime"] == runtime and plan["action"] in ("runtime", "install"), "runtime source")
    if plan["action"] == "runtime":
        receipt = install(anchor, ["runtime"])
        check(receipt["ref"] == runtime and receipt["commit"] == plan["target"]["commit"], "runtime changed")
    checked = channel.review(anchor)
    check(checked["action"] == "install" and checked["runtime"] == runtime, "fixture must not install anchor")
    event("historical_runtime", app_id=app_id, anchor=anchor, runtime=runtime, commit=checked["runtime_commit"])
    return checked["runtime_commit"]


def history(record):
    """Seed only reviewed signed ancestors in the disposable guest, never a user entry point."""
    app_id = record["app_id"]
    ref, commit, original = record["ref"], record["commit"], record["version"]
    now = channel.review(app_id)
    check(now["action"] == "current" and now["target"]["commit"] == commit, "latest moved")
    policy = lambda fields: sorted(v for v in fields if v[0] not in ("Application", "Build", "Environment")
                                   and not v[0].startswith("Extension "))
    policy_now = policy(now["target"]["metadata"])
    for depth in range(5):
        parent = command("flatpak", "remote-info", "--user", "--show-parent", "--commit=" + commit,
                         channel.REMOTE, ref)
        check(COMMIT.fullmatch(parent) and parent != commit, "no signed parent")
        meta = command("flatpak", "remote-info", "--user", "--show-metadata", "--commit=" + parent,
                       channel.REMOTE, ref)
        fields, runtime = fp.metadata_tuple(meta, ref)
        check(policy_now == policy(fields), "permission change on old release")
        approved_runtime = history_runtime(app_id, runtime, now)
        with fp.operation(90) as (flatpak, _, user, cancel):
            check(channel._source(user, cancel).get_name() == channel.REMOTE, "source")
            tx = fp.transaction(flatpak, user, cancel)
            tx.add_update(ref, None, parent)
            review = fp.Review(app_id, "isolated historical version", "flatpak", "", ref, parent, fields,
                               runtime, approved_runtime, channel.REMOTE, channel.URL)
            fp.checked_transaction(flatpak, user, cancel, tx, review, flatpak.TransactionOperationType.UPDATE,
                                   expected_old=commit)
        readback = before(app_id)
        check(readback["commit"] == parent, "ancestor readback")
        event("ancestor", app_id=app_id, depth=depth+1, commit=parent, version=readback["version"],
              current=record["commit"], current_version=original)
        if readback["version"] not in ("stable", original) and original != "stable":
            return
        commit = parent
    raise ValueError("No distinct version in first five parents")


def prepare(app_id):
    plan = channel.review(app_id)
    stages = {"source": ["source", "runtime", "install"], "runtime": ["runtime", "install"],
              "install": ["install"]}[plan["action"]]
    record = install(app_id, stages)
    try:
        history(record)
    except Exception as exc:
        event("unavailable", app_id=app_id, reason=message(exc))
    return before(app_id)


def marker(app_id):
    return Path.home() / ".var/app" / app_id / "data/ming-cohort-fixture.txt"


def persistence(app_id, create=False):
    portal = ming_portal27.Portal()
    try:
        if create:
            portal.change(app_id, "notifications", "deny")
            portal.change(app_id, "camera", "deny")
        for key in ("notifications", "camera"):
            check(portal.get(app_id, key) == ("no",), "lost " + key + " policy")
    finally:
        portal.close()
    file = marker(app_id)
    data = ("Synthetic persistent data for " + app_id).encode()
    if create:
        file.parent.mkdir(parents=True, exist_ok=True)
        with file.open("xb") as stream:
            stream.write(data)
        file.chmod(0o600)
    check(file.is_file() and not file.is_symlink() and file.stat().st_uid == os.getuid()
          and file.stat().st_mode & 0o777 == 0o600 and file.read_bytes() == data, "data or mode changed")
    return hashlib.sha256(data).hexdigest()


def process_list():
    return command("flatpak", "ps", "--columns=application").splitlines()


def find_window(app_id):
    item = channel._entry(app_id)
    normalize = lambda value: re.sub("[^a-z0-9]", "", value.lower())
    expected = [normalize(app_id.split(".")[-1]), normalize(item["name"]), *ALIASES.get(app_id, [])]
    client_list = command("xprop", "-root", "_NET_CLIENT_LIST_STACKING")
    for window in reversed(re.findall(r"0x[0-9a-fA-F]+", client_list)):
        ident = command("xprop", "-id", window, "WM_CLASS")
        if not any(token and token in normalize(ident) for token in expected):
            continue
        try:
            title = command("xdotool", "getwindowname", window)
        except subprocess.CalledProcessError:
            # Ignore destroyed helper windows; require a named live target.
            continue
        check(not BLOCKED.search(title), "manual agreement, error or sign-in window")
        geo = command("xdotool", "getwindowgeometry", "--shell", window)
        values = dict(row.split("=", 1) for row in geo.splitlines() if "=" in row)
        x, y, w, h = [int(values[k]) for k in ("X", "Y", "WIDTH", "HEIGHT")]
        w, h = min(1280, x + w) - max(0, x), min(800, y + h) - max(0, y)
        if w > 150 and h > 80 and "IsViewable" in command("xwininfo", "-id", window):
            return window, ident[:160], (max(x, 0), max(y, 0), w, h)


def capture(geometry, preview, *, diagnostic=False):
    with tempfile.TemporaryDirectory() as directory:
        file = Path(directory) / "window.png"
        command("scrot", "-a", ",".join(map(str, geometry)), str(file))
        with Image.open(file) as image:
            image = image.convert("RGB")
            # Exclude the outer frame and title bar when checking for blank content.
            inside = image.crop((8, 45, image.width-8, image.height-8)).convert("L")
            if not diagnostic:
                check(inside.entropy() > 0.05 and sum(n > 0 for n in inside.histogram()) > 12, "blank content")
            evidence = {"image_sha256": hashlib.sha256(file.read_bytes()).hexdigest(),
                        "content_entropy": round(inside.entropy(), 3)}
            if preview:
                image.thumbnail((520, 340))
                data = BytesIO()
                image.save(data, format="PNG")
                evidence["preview"] = base64.b64encode(data.getvalue()).decode()
            return evidence


def close(app_id, window):
    check(app_id in process_list(), "premature exit")
    for key in ["ctrl+q", "alt+F4"]:
        if app_id not in process_list():
            return
        command("xdotool", "windowactivate", "--sync", window, "key", key)
        for _ in range(20):
            if app_id not in process_list():
                return
            time.sleep(0.2)
    raise RuntimeError("no normal exit")


def diagnose_display(app_id, phase):
    # Never treat a diagnostic launch as acceptance. The ordinary launcher must
    # still independently yield a visible, correctly attributed window.
    windows = re.findall(r"0x[0-9a-fA-F]+", command("xprop", "-root", "_NET_CLIENT_LIST_STACKING"))
    classes = []
    for handle in windows[:10]:
        try:
            classes.append(command("xprop", "-id", handle, "WM_CLASS")[:140])
        except subprocess.CalledProcessError:
            pass
    running = app_id in process_list()
    event("display_diagnostic", app_id=app_id, phase=phase, running=running, classes=classes)
    if not running and phase == "large":
        with tempfile.TemporaryFile() as output:
            process = subprocess.Popen(["flatpak", "run", "--user", app_id], stdout=subprocess.DEVNULL,
                                       stdin=subprocess.DEVNULL, stderr=output)
            try:
                process.wait(5)
            except subprocess.TimeoutExpired:
                subprocess.run(["flatpak", "kill", app_id], timeout=8, check=False)
                process.wait(5)
            output.seek(0)
            lines = output.read(16384).decode("utf-8", "replace").splitlines()
            diagnostics = [line[:200] for line in lines if re.search(
                r"error|failed|egl|opengl|qt|mesa|loader|missing|xcb|runtime|module|fatal|not found", line, re.I)]
            event("launch_diagnostic", app_id=app_id, phase=phase, status=process.returncode, errors=diagnostics[:8])


def offline(app_id, phase):
    record = before(app_id)
    digest = persistence(app_id)
    for attempt in range(1 if phase == "old" else 2):
        # Flatpak unregisters a just-terminated instance asynchronously.
        for _ in range(25):
            if not process_list():
                break
            time.sleep(0.2)
        check(not process_list(), "stale process")
        started = time.monotonic()
        fp.launch_app(record)
        for _ in range(90):
            try:
                view = find_window(app_id)
                if view and app_id in process_list():
                    break
            except subprocess.CalledProcessError:
                pass
            time.sleep(0.2)
        else:
            diagnose_display(app_id, phase)
            raise RuntimeError("no matching visible application window")
        elapsed = int(1000*(time.monotonic()-started))
        for wait in (1.25, 2.0, 4.0):
            time.sleep(wait)
            window, ident, geometry = find_window(app_id)
            try:
                evidence = capture(geometry, attempt == 0)
            except ValueError as exc:
                if str(exc) != "blank content":
                    raise
                continue
            break
        else:
            # Keep the empty-launch failure and its pixels, separately from
            # any file-association diagnostics. Never award a window pass.
            event("blank_window", app_id=app_id, phase=phase, geometry=geometry,
                  **capture(geometry, True, diagnostic=True))
            close(app_id, window)
            raise ValueError("blank content")
        evidence["ms_to_content_probe"] = int(1000*(time.monotonic()-started))
        close(app_id, window)
        check(digest == persistence(app_id), "state changed after exit")
        event("window", app_id=app_id, phase=phase, ordinal=attempt+1, commit=record["commit"],
              version=record["version"], wm_class=ident, geometry=geometry, ms_to_window=elapsed,
              normal_exit=True, offline=True, data=digest, camera="no", notifications="no", **evidence)
    if phase == "small":
        fp.remove_app(record)
        check(not any(r["app_id"] == app_id for r in fp.list_apps()), "removal failed")
        check(hashlib.sha256(marker(app_id).read_bytes()).hexdigest() == digest, "user file lost")
        event("removed", app_id=app_id, preserved=digest)


def main(group, phase):
    check(__debug__ and os.getuid() == 1000 and os.uname().nodename == "publisher-lab"
          and Path("/proc/1/cmdline").read_bytes().find(b"/init") >= 0
          and Path.cwd() == Path("/lab") and Path.home() == Path("/home/testuser"), "CI fixture only")
    options = json.loads(Path("batch-request.json").read_bytes())
    selected = request(options)
    apps = select(group, selected[group])
    network = phase in ("prepare", "upgrade")
    if not network:
        check(os.listdir("/sys/class/net") == ["lo"] and not command("ip", "-o", "route", "show"), "network")
    Gtk.init()
    memory = int(Path("/proc/meminfo").read_text().split()[1])
    event("phase", phase=phase, group=group, apps=apps, ram_kib=memory, network=network,
          flatpak=command("flatpak", "--version"))
    if phase == "prepare":
        check(not fp.list_apps(), "dirty fixture")
    for app_id in apps:
        try:
            if phase == "prepare":
                record = prepare(app_id)
                event("seeded", app_id=app_id, record=record, digest=persistence(app_id, create=True))
            elif phase == "upgrade":
                old = before(app_id)
                digest = persistence(app_id)
                plan = channel.review(app_id)
                new = install(app_id, ["update"]) if plan["action"] == "update" else old
                check(persistence(app_id) == digest and channel.review(app_id)["action"] == "current", "update")
                event("upgrade_readback", app_id=app_id, old=old, new=new, data=digest, camera="no", notifications="no")
            else:
                try:
                    offline(app_id, phase)
                except ValueError as exc:
                    if (str(exc) != "blank content" or phase != "large" or not options.get("tasks")
                            or app_id != "io.github.gimletlove.imagecompare" or process_list()):
                        raise
                    event("failure", app_id=app_id, phase=phase, reason="blank launch without input files")
                if phase == "large" and options.get("tasks"):
                    from local_tasks import exercise
                    try:
                        exercise(app_id, find_window, capture, close)
                    except Exception as exc:
                        try:
                            proof = capture((0, 0, 1280, 800), True, diagnostic=True)
                        except Exception:
                            proof = {}
                        event("task_failed", app_id=app_id, reason=message(exc), **proof)
                        if app_id in process_list():
                            subprocess.run(["flatpak", "kill", app_id], timeout=8, check=False)
        except Exception as exc:
            event("failure", app_id=app_id, phase=phase, reason=message(exc))
            if not network and app_id in process_list():
                subprocess.run(["flatpak", "kill", app_id], timeout=8, check=False)
    event("phase_done", phase=phase)


if __name__ == "__main__":
    main(*sys.argv[1:])
