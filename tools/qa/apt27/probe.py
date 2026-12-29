"""Read-only plan probe, only in a disposable amd64 Debian 13 CI container.

Run after apt-get update and installing python3-apt. Downloads one small
signed-index package to a temporary directory, stages a verified copy in an
empty archive slot, and restores that slot on exit. Never installs a DEB.
"""
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile


def load():
    module = Path(__file__).resolve().parents[3] / "assets/ming_apt_plan.py"
    spec = importlib.util.spec_from_file_location("ming_apt_plan", str(module))
    plan = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(plan)
    return plan


def require(check, label):
    if not check:
        raise RuntimeError(label)


def control(temp, relation, arch="all"):
    src = temp / "qa-root" / "DEBIAN"
    src.mkdir(parents=True, exist_ok=True)
    name = "ming-qa-preview"
    path = temp / "人工合成 local fixture.deb"
    (src / "control").write_text(
        "Package: %s\nVersion: 1.0\nArchitecture: %s\nInstalled-Size: 4\n"
        "Maintainer: QA <qa@example.invalid>\nDescription: QA only\n%s\n" % (name, arch, relation))
    subprocess.run(["dpkg-deb", "--build", str(src.parent), str(path)], check=True, timeout=12,
                   stdout=subprocess.DEVNULL)
    return path


def main():
    require(os.environ.get("MING_APT27_DISPOSABLE") == "1" and Path("/.dockerenv").exists()
            and os.geteuid() == 0 and "VERSION_CODENAME=trixie" in Path("/etc/os-release").read_text()
            and os.uname().machine == "x86_64", "requires explicit disposable trixie/amd64 Docker")
    import apt
    plan = load()
    cache = apt.Cache(memonly=True)
    before = hashlib.sha256(Path("/var/lib/dpkg/status").read_bytes()).digest()
    name = next(n for n in ("hello", "tree", "ed") if n in cache and cache[n].candidate and not cache[n].installed)
    pkg = cache[name].candidate
    target = name + "=" + pkg.version
    archive = Path("/var/cache/apt/archives") / ("%s_%s_%s.deb" % (name, pkg.version, pkg.architecture))
    require(not archive.exists() and not archive.is_symlink(), "archive slot must be empty")
    with tempfile.TemporaryDirectory(prefix="apt27-") as directory:
        temp = Path(directory)
        temp.chmod(0o755)
        file = control(temp, "Pre-Depends: " + name)

        def local(path=file):
            return plan.preview(path, "ming-qa-preview", "1.0", local=True)

        def success(result, stage):
            if not result["ok"]:
                print(stage, result["code"], result["message"], file=sys.stderr, flush=True)
                # Safe in this disposable CI fixture only. Surface python-apt API
                # mismatches, not user package output or production paths.
                if result["code"] == "unavailable":
                    if stage == "repository":
                        plan._worker(target, name, pkg.version, False)
                    else:
                        plan._worker(str(file), "ming-qa-preview", "1.0", True)
                if result["code"] in ("simulation", "identity"):
                    rc, output = plan._run(["/usr/bin/apt-get", "-s", "--no-remove", "--no-install-recommends",
                                            "install", target if stage == "repository" else str(file)])
                    print("simulation", rc, [line for line in output.splitlines()
                                              if line.startswith(("Inst ", "Conf "))][:6], file=sys.stderr)
            require(result["ok"], stage)

        remote = plan.preview(target, name, pkg.version)
        success(remote, "repository")
        require(remote["primary"]["sha256"] == pkg.record["SHA256"] and remote["needs_network"], "signed index")
        initial = local()
        success(initial, "pre-depends")
        require([d["name"] for d in initial["dependencies"]] == [name]
                and initial["primary"]["download_bytes"] == 0 and initial["download_bytes"] == pkg.size
                and initial["installed_bytes"] == 4096 + pkg.installed_size, "exact closure")
        copy = temp / "staged.deb"
        shutil.copyfile(str(file), str(copy))
        require(local(copy)["digest"] == initial["digest"], "staging changed digest")
        subprocess.run(["apt-get", "-o", "Acquire::Retries=1", "download", target],
                       cwd=str(temp), check=True, timeout=60, stdout=subprocess.DEVNULL)
        src = temp / archive.name
        require(hashlib.sha256(src.read_bytes()).hexdigest() == pkg.record["SHA256"], "archive hash")
        with archive.open("xb") as output:
            try:
                output.write(src.read_bytes())
                output.flush()
                cached = local()
                success(cached, "checked archive")
                require(cached["digest"] == initial["digest"] and not cached["needs_network"]
                        and cached["dependencies"][0]["cached"] and cached["download_bytes"] == 0,
                        "offline closure")
                output.seek(0)
                output.write(b"!")
                output.flush()
                require(local()["code"] == "cache_invalid", "corrupt cache")
            finally:
                archive.unlink()
        control(temp, "Depends: ming-qa-does-not-exist")
        missing = local()
        require(missing["code"] == "missing" and missing["problem_package"] == "ming-qa-does-not-exist",
                "unsatisfied Depends " + missing["code"])
        control(temp, "Conflicts: dpkg")
        conflict = local()
        require(conflict["code"] in ("conflict", "remove"), "conflicts " + conflict["code"])
        control(temp, "Depends: " + name, "arm64")
        require(local()["code"] == "architecture", "foreign architecture")
        require(before == hashlib.sha256(Path("/var/lib/dpkg/status").read_bytes()).digest(), "dpkg was modified")
        print(json.dumps(dict(ok=True, package=name, version=pkg.version, download=initial["download_bytes"],
                              digest=initial["digest"], tests=["trusted-repository", "pre-depends", "path-space",
                              "offline-cache", "corrupt-cache", "missing", "conflict", "wrong-arch", "dpkg-intact"])))
    cache.close()


if __name__ == "__main__":
    main()
