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
from urllib.parse import urlsplit


def load():
    module = Path(__file__).resolve().parents[3] / "assets/ming_apt_plan.py"
    spec = importlib.util.spec_from_file_location("ming_apt_plan", str(module))
    plan = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(plan)
    return plan


def require(check, label):
    if not check:
        raise RuntimeError(label)


def control(temp, relation, arch="all", name="ming-qa-preview"):
    src = temp / "qa-root" / "DEBIAN"
    src.mkdir(parents=True, exist_ok=True)
    path = temp / "人工合成 local fixture.deb"
    (src / "control").write_text(
        "Package: %s\nVersion: 1.0\nArchitecture: %s\nInstalled-Size: 4\n"
        "Maintainer: QA <qa@example.invalid>\nDescription: QA only\n%s\n" % (name, arch, relation))
    subprocess.run(["dpkg-deb", "--build", str(src.parent), str(path)], check=True, timeout=12,
                   stdout=subprocess.DEVNULL)
    return path


def trust_report(plan, pkg):
    """Only fixed labels, booleans and counts. Never emit URIs or raw APT output."""
    import apt_pkg
    config = apt_pkg.config
    rows = list(plan._source_rows(apt_pkg))
    uris = list(pkg.uris)
    report = dict(
        list_path=config.find_file("Dir::Etc::sourcelist") == "/etc/apt/sources.list",
        parts_path=config.find_dir("Dir::Etc::sourceparts").rstrip("/") == "/etc/apt/sources.list.d",
        archive_path=config.find_dir("Dir::Cache::archives").rstrip("/") == str(plan._ARCHIVES),
        archive_sha256=bool(plan.re.fullmatch(plan._SHA, pkg.record.get("SHA256", ""))),
        archive_size=pkg.size > 0,
        source_count=len(rows),
        keyring_gpg=sum(key == plan._DEBIAN_KEY for _, _, key in rows),
        keyring_pgp=sum(key == "/usr/share/keyrings/debian-archive-keyring.pgp" for _, _, key in rows),
        keyring_missing=sum(key is None for _, _, key in rows),
        accepted_sources=sum(plan._approved(*row) for row in rows),
        origins=[dict(trusted=o.trusted is True, debian=o.origin == "Debian",
                      label=o.label in ("Debian", "Debian-Security"),
                      suite=o.codename in plan._SUITES, component=o.component == "main")
                 for o in pkg.origins[:5]],
        archives=[dict(scheme=urlsplit(uri).scheme if urlsplit(uri).scheme in (
            "http", "https", "file", "mirror+file") else "other",
            official=urlsplit(uri).hostname in ("deb.debian.org", "security.debian.org"),
            base_match=any(uri.startswith(base + "/") for base, _, _ in rows),
            exact_match=any(uri == base + "/" + pkg.filename for base, _, _ in rows)) for uri in uris[:5]])
    for label, fn, args in [("configuration", plan._check_config, (config, "hello")),
                            ("source", plan._origin, (pkg, rows, "hello"))]:
        try:
            fn(*args)
            report[label] = True
        except plan._Refused:
            report[label] = False
    print(json.dumps(report, sort_keys=True), file=sys.stderr, flush=True)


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

        file.chmod(0o644)

        def ordinary():
            # Exercise the same worker without inherited root or supplementary groups.
            def unprivileged():
                os.setgroups([])
                os.setgid(65534)
                os.setuid(65534)

            proc = subprocess.run(["/usr/bin/python3", "-IB", plan.__file__, "local",
                                   str(file), "ming-qa-preview", "1.0"],
                                  preexec_fn=unprivileged, stdin=subprocess.DEVNULL,
                                  stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=55,
                                  cwd="/", env={"LC_ALL": "C", "PATH": "/usr/sbin:/usr/bin:/sbin:/bin"})
            require(proc.returncode == 0, "ordinary worker failed")
            return json.loads(proc.stdout)

        def local(path=file):
            return plan.preview(path, "ming-qa-preview", "1.0", local=True)

        def success(result, stage):
            if not result["ok"]:
                print(stage, result["code"], result["message"], file=sys.stderr, flush=True)
                # Safe in this disposable CI fixture only. Surface python-apt API
                # mismatches, not user package output or production paths.
                if result["code"] == "untrusted":
                    trust_report(plan, pkg)
                if result["code"] == "unavailable":
                    if stage == "repository":
                        plan._worker(target, name, pkg.version, False)
                    else:
                        plan._worker(str(file), "ming-qa-preview", "1.0", True)
                if result["code"] in ("simulation", "identity"):
                    rc, output = plan._run(["/usr/bin/apt-get", "-s", "--no-remove", "--no-install-recommends",
                                            "install", target if stage == "repository" else str(file)])
                    print("simulation", rc, [dict(parsed=bool(plan._ACTION.fullmatch(line)),
                                                  local=" local-deb " in line, all_arch="[all]" in line)
                                              for line in output.splitlines()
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
        copy.chmod(0o600)
        staged = local(copy)
        user = ordinary()
        success(user, "ordinary pre-depends")
        require(staged["digest"] == initial["digest"] == user["digest"] and user["needs_network"],
                "staging changed digest")
        subprocess.run(["apt-get", "-o", "Acquire::Retries=1", "download", target],
                       cwd=str(temp), check=True, timeout=60, stdout=subprocess.DEVNULL)
        src = temp / archive.name
        require(hashlib.sha256(src.read_bytes()).hexdigest() == pkg.record["SHA256"], "archive hash")
        with archive.open("xb") as output:
            try:
                archive.chmod(0o644)
                original = src.read_bytes()
                output.write(original)
                output.flush()
                cached = local()
                success(cached, "checked archive")
                require(cached["digest"] == initial["digest"] and not cached["needs_network"]
                        and cached["dependencies"][0]["cached"] and cached["download_bytes"] == 0,
                        "offline closure")
                user_cached = ordinary()
                success(user_cached, "ordinary checked archive")
                require(user_cached["digest"] == cached["digest"] and not user_cached["needs_network"],
                        "ordinary cache differs")
                archive.chmod(0o600)
                require(ordinary()["code"] == "cache_invalid" and local()["digest"] == cached["digest"],
                        "restricted archive must not be trusted without reading")
                archive.chmod(0o644)
                # A DEB already starts with '!<arch>'. Flip a payload bit,
                # leave size and magic intact, and prove the mutation happened.
                output.seek(-1, os.SEEK_END)
                output.write(bytes([original[-1] ^ 1]))
                output.flush()
                require(archive.stat().st_size == len(original)
                        and hashlib.sha256(archive.read_bytes()).hexdigest() != pkg.record["SHA256"],
                        "cache mutation failed")
                rejected = local()
                require(rejected["code"] == "cache_invalid", "corrupt cache " + rejected["code"])
                require(ordinary()["code"] == "cache_invalid", "ordinary corrupt cache")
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
        # Two publisher control archives contain a legacy mixed-case Package.
        # Observe Debian's actual readers before deciding whether to admit it.
        raw="Ming-QA-Case-Check"
        mixed=control(temp, "", name=raw)
        fields=subprocess.check_output(["dpkg-deb","--field",str(mixed),"Package","Version","Architecture"],
                                       timeout=12,universal_newlines=True).splitlines()
        show=subprocess.check_output(["dpkg-deb","--show","--showformat=$""{Package}",str(mixed)],
                                     timeout=12,universal_newlines=True)
        name_field,=[field.partition(":")[2].strip() for field in fields if field.startswith("Package:")]
        require(name_field in (raw,raw.lower()) and show in (raw,raw.lower()),"unknown name")
        normalized=plan.preview(mixed,raw.lower(),"1.0",local=True)
        observed=dict(archive_input=raw,field=name_field,show=show,
                      resolver=normalized["code"],raw_accepted=plan.preview(mixed,raw,"1.0",local=True)["ok"])
        print("Synthetic mixed-case identity",json.dumps(observed),file=sys.stderr)
        require(observed["raw_accepted"] is False,"unverified package admitted")
        require(before == hashlib.sha256(Path("/var/lib/dpkg/status").read_bytes()).digest(), "dpkg was modified")
        print(json.dumps(dict(ok=True, package=name, version=pkg.version, download=initial["download_bytes"],
                              digest=initial["digest"], mixed_case=observed, tests=["trusted-repository", "pre-depends", "path-space",
                              "offline-cache", "corrupt-cache", "missing", "conflict", "wrong-arch", "dpkg-intact",
                              "ordinary-root-digest", "ordinary-cache", "unreadable-cache", "ordinary-corrupt","mixed-case-readback"])))
    cache.close()


if __name__ == "__main__":
    main()
