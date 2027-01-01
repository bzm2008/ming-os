"""Exercise Store's real request, digest review and APT helper as separate users."""
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys

APPS = {
    "kdenlive": "org.kde.kdenlive.desktop",
    "librecad": "librecad.desktop",
    "thonny": "org.thonny.Thonny.desktop",
}
ASSETS = Path("/code/assets")
PROOF = Path("/proof")
HOME = Path("/home/creator-lab")
APPDIR = Path("/usr/share/applications")
UID = 1100
RUNTIME = f"/run/user/{UID}"


def require(value, detail):
    if not value:
        raise RuntimeError(detail)


def load_store():
    spec = importlib.util.spec_from_file_location("ming_creator_store", ASSETS / "ming-store.py")
    store = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(store)
    return store


def run(*args):
    return subprocess.check_output(args, text=True).strip()


def shared_apt_files():
    roots = (Path("/etc/apt/sources.list.d"), Path("/etc/apt/trusted.gpg.d"),
             Path("/usr/share/keyrings"))
    return {str(path): hashlib.sha256(path.read_bytes()).hexdigest()
            for root in roots for path in root.iterdir() if path.is_file()}


def client(action, app):
    require(os.getuid() == UID and Path("/.dockerenv").is_file(), "disposable user required")
    s = load_store().StoreController()
    request = s.create_transaction(action, "debian-apt", app)
    print(json.dumps(request))


def server(action, app, approve=True):
    request = json.loads(run("runuser", "-u", "creator-lab", "--", "env",
                             f"XDG_RUNTIME_DIR={RUNTIME}", sys.executable, "-IB",
                             __file__, "client", action, app))
    require(request["uid"] == UID and request["app_id"] == app, "wrong Store request owner or app")
    packet_summary = []

    def progress(_event):
        pass

    def confirm(packet):
        primary = packet["primary"]
        require(primary["name"] == app and primary["version"] == request["expected_version"],
                "unexpected package in approval")
        require(primary["source"].startswith("Debian"), "unexpected archive in approval")
        require(all(p["source"].startswith("Debian") for p in packet["dependencies"]),
                "non-Debian dependency")
        packet_summary.append({"dependency_count": len(packet["dependencies"]),
                               "download_bytes": packet["download_bytes"],
                               "installed_bytes": packet["installed_bytes"],
                               "source": primary["source"]})
        return approve

    progress.confirm_dependencies = confirm
    result = load_store().StoreController._stream_transaction(
        ["env", f"PKEXEC_UID={UID}", sys.executable, "-IB",
         str(ASSETS / "ming-store-control.py"), action, request["request_id"]], progress)
    value = json.loads(result.stdout)
    if approve:
        require(result.returncode == 0 and value["state"] == "succeeded", (app, value))
        require(value["installed_state"]["installed"] == (action == "install"), (app, value))
        if action == "install":
            require(len(packet_summary) == 1, (app, "missing real dependency approval"))
            require(value["installed_state"]["version"] == request["expected_version"], (app, value))
    else:
        require(result.returncode != 0 and value["state"] == "authorization_cancelled"
                and len(packet_summary) == 1, (app, "cancelled review", value))
    return dict(version=request["expected_version"], receipt=value, review=packet_summary)


def steam_status():
    s = load_store().StoreController()
    apt = s.catalog.registry.get("debian-apt")
    item = apt.resolve("steam-installer")
    safe, detail = apt.install_plan("steam-installer")[:2]
    require(not safe and "32 位" in detail, (safe, detail))
    require(run("dpkg", "--print-foreign-architectures") == "", "Steam changed foreign architecture")
    return dict(package=item["package_name"], trusted_candidate=item["resolved_version"],
                installed=False, expected_blocker=detail, no_i386_added=True)


def service(action):
    require(os.getuid() == 0 and Path("/.dockerenv").is_file() and HOME.is_dir(),
            "requires the dedicated disposable Debian runner")
    result = PROOF / f"{action}.json"
    payload = {"action": action, "apps": {}, "complete": False}
    old_trust = shared_apt_files()
    try:
        if action == "install":
            payload["steam"] = steam_status()
            payload["cancel"] = server("install", "thonny", approve=False)
            require(subprocess.run(["dpkg-query", "-W", "thonny"], capture_output=True).returncode != 0,
                    "cancelled package unexpectedly installed")
        else:
            require((PROOF / "desktop.json").is_file(), "GUI phase missing")
            payload["preserved_home_sha256"] = {str(f.relative_to(HOME)): hashlib.sha256(f.read_bytes()).hexdigest()
                                                  for f in (HOME / "proof.py", HOME / "drawing.dxf")}
        installed = json.loads((PROOF / "install.json").read_text())["apps"] if action == "remove" else {}
        for app, desktop in APPS.items():
            if action == "remove" and not installed.get(app, {}).get("receipt", {}).get("ok"):
                continue
            path = APPDIR / desktop
            try:
                row = server(action, app)
            except RuntimeError as error:
                payload["apps"][app] = {"error": str(error)}
                continue
            payload["apps"][app] = row
            if action == "install":
                require(path.is_file() and not path.is_symlink() and path.stat().st_uid == 0
                        and not path.stat().st_mode & 0o022, (app, "unsafe desktop file"))
                require(run("dpkg-query", "-S", str(path)).split(":")[0] == app, (app, "desktop ownership"))
                row["desktop_sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
                row["license_sha256"] = hashlib.sha256((Path("/usr/share/doc") / app / "copyright").read_bytes()).hexdigest()
            else:
                require(not path.exists(), (app, "desktop entry not removed"))
        require(shared_apt_files() == old_trust, "unexpected APT trust/source mutation")
        payload["apt_trust_unchanged"] = True
        if action == "remove":
            for name, digest in payload["preserved_home_sha256"].items():
                require(hashlib.sha256((HOME / name).read_bytes()).hexdigest() == digest, (name, "user file changed"))
        payload["complete"] = len(payload["apps"]) == len(APPS) and all(
            row.get("receipt", {}).get("ok") for row in payload["apps"].values())
    finally:
        result.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n")


if __name__ == "__main__":
    if len(sys.argv) == 4 and sys.argv[1] == "client" and sys.argv[2] in ("install", "remove") and sys.argv[3] in APPS:
        client(sys.argv[2], sys.argv[3])
    elif len(sys.argv) == 2 and sys.argv[1] in ("install", "remove"):
        service(sys.argv[1])
    else:
        sys.exit(2)
