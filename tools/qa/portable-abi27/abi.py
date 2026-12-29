"""Read-only Saber ABI audit. Only JSON leaves the unprivileged offline container."""
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import posixpath
import re
import stat
import subprocess
import sys
import tempfile

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
sys.path[:0] = [str(HERE.parent / "portable-vm27"), str(HERE.parent / "portable27")]
import portable_scope as scope
import inspect_pair as pair
from packages import bounded

require = scope.require
COMMIT = "092539f6a3904f67ba675ebd07f9fc729505e098"
ISO_SHA = "2249a3cb7b83e3553c7a62168330b3ee394f542722c0df8d0a7fcb85f747810b"
ISO_BYTES = 1873037312
ROOT_SHA = "f52e914ddac5dbc15df4aba6898432581c35e7521e6caf177d3a8445cad000e7"
RUN = 52569625288
VERSIONS = {"libc6": "2.41-12+deb13u6", "libstdc++6": "14.2.0-19", "libgcc-s1": "14.2.0-19"}
CORE = {"libc.so.6", "libm.so.6", "libstdc++.so.6", "libgcc_s.so.1", "ld-linux-x86-64.so.2"}
NAME = re.compile("[A-Za-z0-9_+.:-]{1,180}")
VERSION = re.compile(r"(GLIBC|GLIBCXX|CXXABI|GCC|GOMP|LIBATOMIC|QUADMATH)_([0-9]{1,5}(?:\.[0-9]{1,5}){0,4})")
MAX = 192 * 1024**2


def select(request):
    require(type(request) is dict and set(request) == {"app", "iso_run", "attempt"}
            and request["app"] == "saber" and type(request["iso_run"]) is int and request["iso_run"] == RUN
            and type(request["attempt"]) is int and 1 <= request["attempt"] <= 99, "request")


def digest(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def retrieve(directory):
    # No CI credentials in this step. Both official URLs are immutable inputs
    # from the two earlier, digest-bound metadata and static inspections.
    require(sys.platform == "linux" and sys.flags.isolated and sys.dont_write_bytecode
            and os.getuid() == os.geteuid() != 0 and os.environ.get("GITHUB_ACTIONS") == "true"
            and os.environ.get("RUNNER_ENVIRONMENT") == "github-hosted"
            and os.environ.get("GITHUB_REPOSITORY") == "bzm2008/ming-os"
            and os.environ.get("GITHUB_REF") == scope.BRANCH
            and directory.resolve(strict=True) == directory and not directory.stat().st_mode & 0o077
            and directory.stat().st_uid == os.getuid() and not list(directory.iterdir()), "ci-only")
    plan = scope.plan("fuse", COMMIT)
    for key in ("old", "new"):
        pin = plan[key]
        dest = directory / (key + ".AppImage")
        with dest.open("xb") as stream:
            os.fchmod(stream.fileno(), 0o400)
            scope.static.browser_copy(plan["repository"], pin, stream)
        require(dest.stat().st_size == pin["size"] and digest(dest) == pin["sha256"], "asset-digest")


def maxima(versions):
    # Version names have numeric components. Never infer a symbol ceiling
    # from a package version or lexicographic ordering.
    result = {}
    for name in versions:
        match = VERSION.fullmatch(name)
        if match:
            family, value = match.groups()
            result[family] = max(tuple(map(int, value.split("."))), result.get(family, ()))
    return {k: k + "_" + ".".join(map(str, result[k])) for k in sorted(result)}


def parse_readelf(text):
    needed, exports, imports, weak, search = [], set(), {}, {}, []
    section = source = soname = None
    for line in text.splitlines():
        dynamic = re.search(r"\((NEEDED|SONAME|RPATH|RUNPATH)\).*?\[([^\]]+)\]", line)
        if dynamic:
            kind, value = dynamic.groups()
            if kind in ("RPATH", "RUNPATH"):
                for item in value.split(":"):
                    search.append([kind, item if re.fullmatch(r"\$\{?ORIGIN\}?(/[a-zA-Z0-9_.+-]+)*", item)
                                   else "other"])
            else:
                require(NAME.fullmatch(value), "library-name")
                if kind == "NEEDED":
                    needed.append(value)
                else:
                    soname = value
        if line.startswith("Version "):
            section = ("needs" if line.startswith("Version needs section") else
                       "defines" if line.startswith("Version definition section") else None)
            source = None
        if section == "needs" and "File:" in line:
            source = line.split("File:", 1)[1].split()[0]
            require(NAME.fullmatch(source), "version-provider")
        if section and "Name:" in line:
            name = line.split("Name:", 1)[1].split()[0]
            require(NAME.fullmatch(name), "version-name")
            if section == "defines":
                exports.add(name)
            else:
                require(source, "orphan-version")
                table = weak if re.search(r"Flags:\s*WEAK\b", line) else imports
                table.setdefault(source, set()).add(name)
    require(len(needed) <= 512 and len(exports) <= 5000 and len(search) <= 128, "elf-limit")
    return dict(soname=soname, needed=sorted(set(needed)), search=search,
                imports={lib: sorted(tags) for lib, tags in imports.items()},
                weak={lib: sorted(tags) for lib, tags in weak.items()}, exports=sorted(exports),
                requires_max=maxima(tag for tags in imports.values() for tag in tags),
                provides_max=maxima(exports))


def elf(path, data):
    require(data[:4] == b"\x7fELF" and 52 <= len(data) <= MAX, "elf-size")
    require(data[4] in (1, 2) and data[5] in (1, 2), "elf-header")
    machine = int.from_bytes(data[18:20], "little" if data[5] == 1 else "big")
    # Fixed random temporary filename on a noexec tmpfs. Neither embedded
    # member paths nor program arguments are passed to the dynamic linker.
    with tempfile.NamedTemporaryFile(dir="/tmp") as f:
        f.write(data)
        f.flush()
        raw = bounded(["/usr/bin/readelf", "-W", "-h", "-d", "-V", f.name], limit=32 * 1024**2, seconds=30)
    require(raw.startswith(b"ELF Header:"), "unreadable-elf")
    row = parse_readelf(raw.decode("utf-8", "replace"))
    return dict(row, path=path, sha256=hashlib.sha256(data).hexdigest(), machine=machine,
                bits=32 if data[4] == 1 else 64, sectionless=b"No section" in raw)


def listing(path, offset, audit):
    args = ["/usr/bin/unsquashfs", "-processors", "1", "-offset", str(offset), "-no-progress", "-no-wildcards"]
    raw = bounded(args + ["-lln", str(path)], limit=64 * 1024**2, seconds=120)
    entries = audit.parse_listing(raw)

    def read(name):
        entry = entries[name]
        require(entry.mode[0] == "-" and entry.size <= MAX and not name.startswith("-"), "member")
        data = bounded(args + ["-cat", str(path), name], limit=entry.size, seconds=60)
        require(len(data) == entry.size, "member-length")
        return data

    return entries, read


def scan_image(path, pin, audit, installer):
    info = path.lstat()
    require(stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid() and info.st_nlink == 1
            and stat.S_IMODE(info.st_mode) == 0o400 and info.st_size == pin["size"]
            and digest(path) == pin["sha256"], "pin")
    offset, runtime = pair.image_offset(installer, path)
    require(len(runtime) == offset, "runtime-incomplete")
    entries, read = listing(path, offset, audit)
    main = pair.resolve(entries, "AppRun")[0]
    require(main == "usr/bin/saber" and len(entries) <= 2000, "entry")
    records = [elf("@runtime", runtime)]
    members = [k for k, v in entries.items() if v.mode[0] == "-"]
    require(sum(entries[k].size for k in members) <= 2**30, "archive-size")
    for name in sorted(members):
        data = read(name)
        if data[:4] == b"\x7fELF":
            require(name.isprintable() and len(name) <= 512, "unsafe-member")
            records.append(elf(name, data))
    root, = [row for row in records if row["path"] == main]
    require(root["sha256"] == pin["executable_sha256"] and root["machine"] == 62, "app-run")
    return dict(pin=pin, main=main, regular_members_checked=len(members), elf_count=len(records),
                objects=records, main_requires_max=root["requires_max"],
                package_requires_max=maxima(v for r in records for v in r["requires_max"].values()))


def root_path(entries, path):
    for _ in range(20):
        if path.startswith(("lib/", "lib64/")):
            path = "usr/" + path
        entry = entries.get(path)
        require(entry is not None, "missing-target")
        if entry.mode.startswith("-"):
            return path
        require(entry.mode.startswith("l"), "provider-type")
        path = posixpath.normpath(posixpath.join(posixpath.dirname(path), entry.link)).lstrip("/")
        require(not path.startswith("../"), "unsafe-link")
    raise scope.static.Refused("link-depth")


def providers(root, libraries, audit):
    entries, read = listing(root, 0, audit)
    status = read("var/lib/dpkg/status").decode()
    packages = {}
    for block in status.split("\n\n"):
        fields = dict(re.findall(r"^(Package|Status|Version|Architecture): (.+)$", block, re.M))
        name = fields.get("Package")
        if name in VERSIONS and fields.get("Architecture") == "amd64" and fields.get("Status") == "install ok installed":
            packages[name] = fields["Version"]
    require(packages == VERSIONS, "base-package-drift")
    files = {}
    for prefix in ("usr/lib/x86_64-linux-gnu/", "usr/lib/", "usr/lib64/"):
        for library in sorted(libraries | CORE):
            name = prefix + library
            if name not in entries:
                continue
            real = root_path(entries, name)
            if real not in files:
                row = elf(real, read(real))
                require(row["machine"] == 62 and row["bits"] == 64, "provider-arch")
                files[real] = {k: row[k] for k in ("path", "sha256", "soname", "exports", "provides_max")}
                files[real]["aliases"] = []
            files[real]["aliases"].append(library)
    require(CORE <= {lib for row in files.values() for lib in row["aliases"]}, "core-incomplete")
    names = {lib for row in files.values() for lib in row["aliases"]}
    other = {}
    for path in entries:
        basename = path.rsplit("/", 1)[-1]
        if basename in libraries and basename not in names:
            other.setdefault(basename, []).append(path)
    return dict(packages=packages, providers=list(files.values()), nonstandard_paths=other)


def dependencies(obj):
    return set(obj["needed"]) | set(obj["imports"]) | set(obj["weak"])


def compare(image, system):
    bundled, baseline = {}, {}
    for obj in image["objects"]:
        if obj["machine"] != 62 or obj["bits"] != 64:
            continue
        for lib in (obj["soname"], PurePosixPath(obj["path"]).name):
            if lib:
                bundled.setdefault(lib, {})[obj["path"]] = set(obj["exports"])
    for row in system["providers"]:
        for lib in row["aliases"]:
            baseline.setdefault(lib, {})[row["path"]] = set(row["exports"])
    gaps = []
    for obj in image["objects"]:
        for lib in sorted(dependencies(obj)):
            tags = set(obj["imports"].get(lib, ()))
            local, distro = bundled.get(lib, {}), baseline.get(lib, {})
            if not local and not distro:
                gaps.append(dict(object=obj["path"], library=lib, issue="no-provider-in-checked-paths",
                                 required=sorted(tags), weak_only=lib not in obj["needed"] and not tags))
                continue
            missing_app = {p: sorted(tags - defs) for p, defs in local.items() if tags - defs}
            missing_os = {p: sorted(tags - defs) for p, defs in distro.items() if tags - defs}
            if missing_app or missing_os:
                possible = any(tags <= defs for defs in [*local.values(), *distro.values()])
                gaps.append(dict(object=obj["path"], library=lib,
                                 issue="provider-choice" if possible else "versions-not-provided",
                                 missing_from_os=missing_os, missing_from_app=missing_app))
    return gaps


def scan():
    pair.guard()
    require(os.statvfs("/media").f_flag & os.ST_RDONLY and os.statvfs("/tmp").f_flag & os.ST_NOEXEC,
            "isolated-tmpfs")
    plan = scope.plan("fuse", COMMIT)
    audit = pair.module("portable_squash", ROOT / "tools/qa/beta-audit27/audit.py")
    installer = pair.module("portable_installer", ROOT / "assets/ming-appimage-installer.py")
    iso = Path("/media/ming-os-27.0.0-amd64.iso")
    require(iso.is_file() and not iso.is_symlink() and iso.stat().st_size == ISO_BYTES and digest(iso) == ISO_SHA,
            "candidate")
    report = dict(schema="ming.portable-abi27.v1", iso_run=RUN, source_commit=COMMIT, iso_sha256=ISO_SHA,
                  rootfs_sha256=ROOT_SHA, complete=False, static_only=True, execution_verified=False,
                  approved=False, signed_repo_remedy_verified=False, stages={})
    with tempfile.TemporaryDirectory(dir="/tmp") as tmp:
        root = Path(tmp) / "candidate.squashfs"
        subprocess.run(["/usr/bin/xorriso", "-osirrox", "on", "-indev", str(iso),
                        "-extract", "/live/filesystem.squashfs", str(root)], timeout=150, check=True,
                       stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        require(root.is_file() and not root.is_symlink() and digest(root) == ROOT_SHA, "rootfs")
        for stage in ("old", "new"):
            try:
                report["stages"][stage] = scan_image(Path("/packets") / (stage + ".AppImage"),
                                                      plan[stage], audit, installer)
            except Exception as exc:
                report["stages"][stage] = {"error": str(exc) if isinstance(exc, scope.static.Refused)
                                           else type(exc).__name__}
        libs = {lib for item in report["stages"].values() for obj in item.get("objects", [])
                for lib in dependencies(obj)}
        system = report["candidate"] = providers(root, libs, audit)
        for item in report["stages"].values():
            if "objects" in item:
                item["gaps"] = compare(item, system)
        report["complete"] = all("gaps" in obj for obj in report["stages"].values())
    print(json.dumps(report, sort_keys=True, separators=(",", ":")))


if __name__ == "__main__":
    try:
        if sys.argv[1:] == ["scan"]:
            scan()
        else:
            path = HERE / "request.json"
            require(path.resolve(strict=True) == path and path.stat().st_size <= 256, "request")
            select(json.loads(path.read_bytes()))
            if len(sys.argv) == 3 and sys.argv[1] == "retrieve":
                retrieve(Path(sys.argv[2]))
            else:
                require(sys.argv[1:] == ["select"], "bad-command")
    except Exception as exc:
        print("ABI audit stopped:", str(exc) if isinstance(exc, scope.static.Refused) else type(exc).__name__,
              file=sys.stderr)
        sys.exit(1)
