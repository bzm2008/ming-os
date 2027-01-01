"""Bind the optional WebKitGTK cache to the candidate's own signed Debian indexes."""
from email.utils import parsedate_to_datetime
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time


ROOT = "libwebkit2gtk-4.1-0"
TARGETS = {"tiny-rdm": (ROOT,), "switchhosts": (ROOT, "libayatana-appindicator3-1")}
SUITES = ("trixie", "trixie-updates", "trixie-security")
KEYRING = "/usr/share/keyrings/debian-archive-keyring.gpg"
SHA = re.compile("[a-f0-9]{64}")
PKG = re.compile("[a-z0-9][a-z0-9+.-]{1,127}")
VER = re.compile("[A-Za-z0-9.+:~-]{1,140}")
LIMIT = 180 * 1024**2
LISTS = "/var/lib/apt/lists/"
CACHE = "/var/cache/apt/archives"
SUFFIX = "_main_binary-amd64_Packages"


def require(condition, name):
    if not condition:
        raise RuntimeError(name)


def sha(path):
    with path.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def prefix(suite):
    require(suite in SUITES, "suite")
    section = "security" if suite.endswith("-security") else "main"
    return "_etc_apt_ming27_auto-" + section + ".list_dists_" + suite


def inventory(raw):
    result = {}
    for rec in raw.decode("utf-8").split("\n\n"):
        fields = dict(line.split(": ", 1) for line in rec.splitlines()
                      if ": " in line and not line.startswith((" ", "\t")))
        if fields.get("Status") != "install ok installed":
            continue
        package = fields["Package"]
        require(package not in result and PKG.fullmatch(package) and VER.fullmatch(fields["Version"])
                and fields["Architecture"] in ("all", "amd64"), "baseline-package")
        result[package] = [fields["Version"], fields["Architecture"]]
    return result


def fingerprint(packages):
    return hashlib.sha256(json.dumps(packages, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def extract(folder):
    ref = os.environ.get("GITHUB_REF")
    patch = ref in ("refs/heads/dot/2702-apps-20261231", "refs/heads/dot/2702-apps-accept-20270101",
                    "refs/heads/dot/2702-app-exact-validation-20270101")
    require(sys.platform == "linux" and os.geteuid() != 0 and os.environ.get("RUNNER_ENVIRONMENT") == "github-hosted"
            and os.environ.get("GITHUB_REPOSITORY") == "bzm2008/ming-os"
            and (ref == "refs/heads/codex/ming-os-27-release" or patch), "not-ci")
    media = folder / "media"
    build = json.loads((media / "build.json").read_bytes())
    if patch:
        require((build["source_commit"], build["iso_sha256"], build["iso_size"], build["version"]) ==
                ("5669ed59e2f33d0004cc076e3dfb1892e824be9c", "74a9bfc511672c4a1f457c110466296eb2d8fb400d71764c163d816ff2652d0a", 1860415488, "27.0.1"), "exact ecology ISO")
    iso = media / ("ming-os-27.0.1-amd64.iso" if patch else "ming-os-27.0.0-amd64.iso")
    require(iso.is_file() and not iso.is_symlink() and iso.stat().st_size == build["iso_size"]
            and build["profile"] == "release-candidate" and build["architecture"] == "amd64"
            and build["source_commit"] == os.environ["CANDIDATE_SHA"]
            and sha(iso) == build["iso_sha256"], "candidate")
    baseline = folder / "dependency-input"
    baseline.mkdir(mode=0o700)
    indexes = json.loads((media / "index-check.json").read_bytes())["indexes"]
    with tempfile.TemporaryDirectory(dir=folder) as temp:
        squash = Path(temp) / "root.squashfs"
        root = Path(temp) / "root"
        subprocess.run(["xorriso", "-osirrox", "on", "-indev", str(iso), "-extract",
                        "/live/filesystem.squashfs", str(squash)], timeout=115, check=True)
        wanted = ["var/lib/dpkg/status"] + [
            "var/lib/apt/lists/" + prefix(suite) + suffix for suite in SUITES
            for suffix in ("_InRelease", SUFFIX + "*")]
        subprocess.run(["unsquashfs", "-no-progress", "-no-xattrs", "-d", str(root), str(squash), *wanted],
                       timeout=90, check=True)
        for suite in SUITES:
            name = prefix(suite) + "_InRelease"
            require(indexes[suite]["verified"] is True and indexes[suite]["filename"] == name
                    and sha(root / "var/lib/apt/lists" / name) == indexes[suite]["sha256"], "index-binding")
        for item in [root / "var/lib/dpkg/status", *(root / "var/lib/apt/lists").iterdir()]:
            require(item.resolve() == item and item.is_file() and item.stat().st_size < LIMIT, "input")
            shutil.copyfile(item, baseline / item.name)
    (baseline / "iso").write_text(build["iso_sha256"])


def signed_index(raw, suite, now):
    # Called only after gpgv has authenticated the entire InRelease.
    fields = dict(re.findall(r"^(Origin|Codename|Architectures|Date|Valid-Until): (.+)$", raw, re.M))
    expiry = int(parsedate_to_datetime(fields["Valid-Until"]).timestamp()) if "Valid-Until" in fields else None
    require(fields["Origin"] == "Debian" and fields["Codename"] == suite and suite in SUITES
            and "amd64" in fields["Architectures"].split()
            and parsedate_to_datetime(fields["Date"]).timestamp() <= now + 600
            and ((suite == "trixie" and expiry is None) or (expiry is not None and expiry > now)), "index-validity")
    section, = re.findall(r"^SHA256:\n((?: [^\n]+\n)+)", raw, re.M)
    (digest, size), = re.findall(r"^ +([a-f0-9]{64}) +([0-9]+) +main/binary-amd64/Packages$", section, re.M)
    require(0 < int(size) < LIMIT, "index-size")
    return digest, int(size), expiry


def verify_lists(source, lists, sources):
    evidence = {}
    definitions = []
    for suite in SUITES:
        archive = "debian-security" if suite.endswith("-security") else "debian"
        definitions.append(f"deb [signed-by={KEYRING}] https://deb.debian.org/{archive} {suite} main\n")
        local = "deb.debian.org_" + archive + "_dists_" + suite
        release = source / (prefix(suite) + "_InRelease")
        subprocess.run(["gpgv", "--keyring", KEYRING, str(release)], check=True, timeout=15)
        digest, size, expiry = signed_index(release.read_text(), suite, time.time())
        index, = source.glob(prefix(suite) + SUFFIX + "*")
        require(index.name in [prefix(suite) + SUFFIX + s for s in ("", ".lz4", ".gz", ".xz", ".zst")], "index")
        shutil.copyfile(release, lists / (local + "_InRelease"))
        out = lists / (local + SUFFIX)
        with out.open("xb") as stream:
            subprocess.run(["/usr/lib/apt/apt-helper", "cat-file", str(index)], stdout=stream, check=True, timeout=45)
        require(out.stat().st_size == size and sha(out) == digest, "index-digest")
        evidence[suite] = dict(inrelease=sha(release), filename=index.name, packed_sha256=sha(index),
                               packages_sha256=digest, valid_until=expiry)
    sources.write_text("".join(definitions))
    return evidence


def planned(text, baseline, app="tiny-rdm"):
    require(not re.search(r"^(Remv|Purg) ", text, re.M), "removals")
    versions = {}
    for line in text.splitlines():
        if line.startswith("Inst "):
            hit = re.match(r"^Inst ([a-z0-9+.-]+)(?::amd64)? \(([^ )]+)", line)
            require(hit and hit[1] not in baseline and hit[1] not in versions and PKG.fullmatch(hit[1])
                    and VER.fullmatch(hit[2]), "non-additive")
            versions[hit[1]] = hit[2]
    require(app in TARGETS and set(TARGETS[app]) <= versions.keys() and len(versions) <= 64, "resolver-scope")
    return versions


def validate_archives(rows, baseline, app="tiny-rdm"):
    require(type(rows) is list and 1 <= len(rows) <= 64, "cache-count")
    names = set()
    for row in rows:
        name = row["package"]
        require(set(row) == {"package", "architecture", "version", "sha256", "size", "file"}
                and PKG.fullmatch(name) and name not in baseline and name not in names
                and VER.fullmatch(row["version"]) and row["architecture"] in ("amd64", "all")
                and SHA.fullmatch(row["sha256"]) and type(row["size"]) is int and 0 < row["size"] <= LIMIT,
                "cache-package")
        stem = name + "_" + row["version"].replace(":", "%3a") + "_" + row["architecture"] + ".deb"
        require(row["file"] == stem, "cache-filename")
        names.add(name)
    require(app in TARGETS and set(TARGETS[app]) <= names and sum(r["size"] for r in rows) <= LIMIT,
            "cache-scope")


def fetch(app):
    source, out = Path("/input"), Path("/output")
    require(sys.platform == "linux" and Path("/.dockerenv").exists() and os.geteuid() != 0
            and Path("/etc/debian_version").read_text().startswith("13.")
            and Path(KEYRING).is_file() and not list(out.iterdir()) and os.environ.get("LC_ALL") == "C",
            "container")
    packages = inventory((source / "status").read_bytes())
    require(app in TARGETS and len(packages) >= 1000 and not set(TARGETS[app]) & packages.keys(), "baseline")
    work = Path("/tmp/apt-qa")
    lists, sources = work / "lists", work / "debian.list"
    lists.mkdir(parents=True)
    (lists / "partial").mkdir()
    indexes = verify_lists(source, lists, sources)
    options = []
    for setting in (f"Dir::State::status={source}/status", f"Dir::State::lists={lists}/",
                    f"Dir::Etc::sourcelist={sources}", "Dir::Etc::sourceparts=-",
                    "Dir::Cache::pkgcache=", "Dir::Cache::srcpkgcache=", "Acquire::Retries=2",
                    "Acquire::https::AllowRedirect=false", "APT::Get::AllowUnauthenticated=false",
                    "Acquire::AllowInsecureRepositories=false"):
        options += ["-o", setting]
    # The resolver receives only fixed Debian package names. The vendor archive
    # is never mounted into this process or parsed in a networked guest.
    plan = subprocess.check_output(["apt-get", *options, "-s", "--no-install-recommends",
                                    "--no-remove", "install", *TARGETS[app]], universal_newlines=True, timeout=60)
    versions = planned(plan, packages, app)
    rows = []
    for name, version in sorted(versions.items()):
        record = subprocess.check_output(["apt-cache", *options, "show", name + "=" + version],
                                         universal_newlines=True, timeout=25)
        fields = dict(re.findall(r"^(Package|Version|Architecture|SHA256|Size|Filename): (.+)$", record, re.M))
        require(fields["Package"] == name and fields["Version"] == version
                and fields["Filename"].startswith(("pool/main/", "pool/updates/main/")), "non-main")
        arch = fields["Architecture"]
        rows.append(dict(package=name, version=version, architecture=arch, sha256=fields["SHA256"],
                         size=int(fields["Size"]), file=f"{name}_{version.replace(':', '%3a')}_{arch}.deb"))
    validate_archives(rows, packages, app)
    subprocess.run(["apt-get", *options, "download", *[f"{n}={v}" for n, v in sorted(versions.items())]],
                   cwd=out, check=True, timeout=250)
    for row in rows:
        path = out / row["file"]
        require(path.is_file() and path.resolve() == path and path.stat().st_size == row["size"]
                and sha(path) == row["sha256"], "archive-hash")
        fields = subprocess.check_output(["dpkg-deb", "--showformat=${Package}\t${Version}\t${Architecture}",
                                          "--show", str(path)], universal_newlines=True, timeout=15)
        require(fields.split("\t") == [row[k] for k in ("package", "version", "architecture")], "archive-fields")
    report = dict(app=app, requested=list(TARGETS[app]), iso_sha256=(source / "iso").read_text(), keyring_sha256=sha(Path(KEYRING)),
                  baseline_sha256=fingerprint(packages), package_count=len(packages),
                  indexes=indexes, archives=rows)
    with (out / "verified.json").open("x") as stream:
        json.dump(report, stream, indent=2)


if __name__ == "__main__":
    try:
        if len(sys.argv) == 3 and sys.argv[1] == "fetch" and sys.argv[2] in TARGETS:
            fetch(sys.argv[2])
        elif len(sys.argv) == 3 and sys.argv[1] == "extract":
            extract(Path(sys.argv[2]))
        else:
            raise ValueError("scope")
    except Exception as exc:
        print("Dependency preparation stopped:", type(exc).__name__,
              str(exc) if type(exc) is RuntimeError else "unverified", flush=True)
        raise SystemExit(1) from None
