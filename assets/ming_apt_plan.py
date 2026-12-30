"""Read-only, fail-closed preview for Ming's two DEB installation entry points.

Call preview twice: as the desktop user, then again inside the privileged
transaction on the staged archive / freshly resolved store target. Never take
an install command or a package list from the desktop. The digest describes a
plan, not authorization, provenance of a user-supplied DEB or a dpkg lock.
"""
import hashlib
import json
import os
from pathlib import Path
from urllib.parse import unquote
import re
import selectors
import signal
import stat
import subprocess
import sys
import time


_NAME = r"[a-z0-9][a-z0-9.+-]{1,159}"
_VERSION = r"[0-9][a-zA-Z0-9.+:~-]{0,239}"
_SHA = r"[0-9a-f]{64}"
_ARCHIVES = Path("/var/cache/apt/archives")
_LOCAL = Path("/usr/share/ming-os/packages")
_DEBIAN_KEY = "/usr/share/keyrings/debian-archive-keyring.gpg"
_LOCAL_KEY = "/usr/share/keyrings/ming-image-local.gpg"
_SUITES = ("trixie", "trixie-updates", "trixie-security")
_CORE = re.compile(
    r"^(?:apt|dpkg|sudo|systemd|udev|dbus|lightdm|polkitd|libc6|libc-bin|libapt-pkg"
    r"|libsystemd|libpam|linux-image|linux-headers|grub|shim|initramfs-tools|cryptsetup"
    r"|openssh|base-files|base-passwd|network-manager|debian-archive-keyring)(?:$|[-.0-9])")
_MESSAGES = {
    "invalid_target": "请重新选择有效的 DEB 文件或刷新商店版本。",
    "architecture": "软件包与系统架构不符，请选择 amd64 或通用版本。",
    "identity": "软件包内容或版本与所选项目不一致，请重新获取并检查。",
    "dpkg_broken": "系统存在未完成配置或已损坏的软件包，请先在“铭卫 · 电脑管家”中检查。",
    "maintenance_hold": "此安装包的维护流程可能影响其他账户的资料。请使用商店内已核对的 WPS 版本，不要覆盖已有目录。",
    "missing": "缺少可安装的依赖，请检查软件源并刷新索引后重试。",
    "conflict": "软件包存在冲突，请检查已安装版本或选择兼容版本。",
    "untrusted": "未找到可信签名来源，请检查系统软件源并刷新索引。",
    "protected": "安装会更改受保护的系统组件，请通过系统更新处理。",
    "held": "软件包已被保留，请先检查软件包管理策略。",
    "downgrade": "安装需要降级，已停止。请选择较新版本。",
    "upgrade": "安装会额外升级现有软件或更换来源，请先单独更新。",
    "remove": "安装需要移除现有软件，已停止。请选择兼容版本。",
    "already_installed": "该版本已经安装，无需重复安装。",
    "cache_invalid": "本机安装包校验失败，请检查缓存或修复本机软件源。",
    "busy": "其他软件管理任务正在执行，请稍后重试。",
    "limit": "依赖计划过大，已停止。请检查软件包和来源。",
    "timeout": "依赖检查超时，请检查磁盘和软件源后重试。",
    "unavailable": "无法读取系统软件包索引，请检查 APT 组件后重试。",
    "simulation": "无法确认安全的安装计划，请刷新索引或检查软件包。",
}


class _Refused(Exception):
    def __init__(self, code, name=""):
        self.code, self.name = code, name


def _failure(code, name=""):
    name = name if isinstance(name, str) and re.fullmatch(_NAME, name) else ""
    return dict(ok=False, code=code, message=(name + " · " if name else "") + _MESSAGES[code],
                problem_package=name, dependencies=[], download_bytes=0,
                installed_bytes=0, needs_network=False, digest="")


def _run(argv, timeout=15, limit=512 * 1024, worker=False):
    # Only the public wrapper creates a session. Killing that session also
    # terminates apt/dpkg children if libapt or a filesystem call hangs.
    env = {"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LC_ALL": "C", "LANG": "C",
           "DEBIAN_FRONTEND": "noninteractive"}
    expires = time.monotonic() + timeout
    with subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL if worker else subprocess.STDOUT,
                          cwd="/", env=env, start_new_session=worker) as proc:
        try:
            output = bytearray()
            with selectors.DefaultSelector() as selector:
                selector.register(proc.stdout, selectors.EVENT_READ)
                while True:
                    remaining = expires - time.monotonic()
                    if remaining <= 0 or not selector.select(remaining):
                        raise _Refused("timeout")
                    data = os.read(proc.stdout.fileno(), 65536)
                    if not data:
                        break
                    output.extend(data)
                    if len(output) > limit:
                        raise _Refused("limit")
            return proc.wait(timeout=max(0, expires - time.monotonic())), output.decode("utf-8", "replace")
        finally:
            if proc.poll() is None:
                try:
                    if worker:
                        os.killpg(proc.pid, signal.SIGKILL)
                    else:
                        proc.kill()
                except ProcessLookupError:
                    pass


def _archive(path, name, expected=None, size=None):
    """Never trust the name/length of a cached file, even for offline previews."""
    code = "cache_invalid" if expected else "invalid_target"
    try:
        fd = os.open(str(path), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        if expected:
            return None
        raise _Refused(code, name)
    except OSError:
        raise _Refused(code, name)
    with os.fdopen(fd, "rb") as stream:
        before = os.fstat(fd)
        if (not stat.S_ISREG(before.st_mode) or not 0 < before.st_size <= 8 * 1024**3
                or expected and (before.st_uid != 0 or before.st_mode & 0o022 or before.st_size != size)):
            raise _Refused(code, name)
        digest = hashlib.sha256()
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
        after = os.fstat(fd)
        if (after.st_ctime_ns != before.st_ctime_ns or after.st_size != before.st_size
                or expected and digest.hexdigest() != expected):
            raise _Refused(code, name)
        return digest.hexdigest(), before.st_size


def _validate(target, package, version, local):
    if (type(local) is not bool or not isinstance(target, str) or not isinstance(package, str)
            or not isinstance(version, str) or not re.fullmatch(_NAME, package)
            or not re.fullmatch(_VERSION, version) or package.endswith(("+", "-"))):
        raise _Refused("invalid_target")
    if local:
        if (not target.startswith("/") or not target.endswith(".deb") or len(target) > 4096
                or not target.isprintable() or os.path.normpath(target) != target):
            raise _Refused("invalid_target", package)
    elif target != package + "=" + version:
        raise _Refused("invalid_target", package)


def _critical(name, record):
    return (_CORE.match(name) or record.get("Priority") in ("required", "important")
            or any(record.get(key, "").lower() == "yes" for key in ("Essential", "Protected")))


def _local_info(target, name, version):
    sha, size = _archive(target, name)
    fields = ("Package", "Version", "Architecture", "Installed-Size", "Essential", "Protected",
              "Priority", "Replaces")
    fmt = "\\t".join("${%s}" % field for field in fields)
    rc, result = _run(["/usr/bin/dpkg-deb", "--show", "--showformat=" + fmt, target], limit=16384)
    items = result.split("\t")
    if rc or len(items) != len(fields) or items[:2] != [name, version]:
        raise _Refused("identity", name)
    if items[2] not in ("amd64", "all"):
        raise _Refused("architecture", name)
    record = dict(zip(fields, items))
    if _critical(name, record):
        raise _Refused("protected", name)
    if items[3] and not re.fullmatch(r"[0-9]{1,12}", items[3]):
        raise _Refused("identity", name)
    # Some vendor packages omit Installed-Size. Mark such sizes explicitly.
    return dict(name=name, version=version, architecture=items[2], source="本地 DEB（不提供仓库签名保证）",
                sha256=sha, archive_bytes=size, download_bytes=0, cached=False,
                installed_bytes=int(items[3] or 0) * 1024, size_known=bool(items[3])), items[7]


def _simulation_error(output, package):
    issue = re.search(r"\b(Pre-?Depends|Depends|Conflicts|Breaks):\s+(" + _NAME + r")(?=[:\s]|$)", output)
    if issue:
        raise _Refused("conflict" if issue[1] in ("Conflicts", "Breaks") else "missing", issue[2])
    lowered = output.lower()
    for needle, code in (("could not get lock", "busy"), ("held packages", "held"),
                         ("removed", "remove"), ("conflict", "conflict"),
                         ("unable to locate", "missing"), ("not installable", "missing"),
                         ("not found", "missing"), ("no installation candidate", "missing"),
                         ("unmet dependencies", "missing")):
        if needle in lowered:
            raise _Refused(code, package)
    raise _Refused("simulation", package)


_ACTION = re.compile(
    r"^(Inst|Conf) (" + _NAME + r")(?::([a-z0-9-]+))?(?: \[(" + _VERSION +
    r")\])? \((" + _VERSION + r") ([^\n]*) \[([a-z0-9-]+)\]\)(?:\s+\[.*\])?\s*$")


def _actions(output, package, version, local, verified_equivalent=None):
    install, configure = {}, {}
    for line in output.splitlines():
        if line.startswith(("Remv ", "Purg ")):
            raise _Refused("remove", line.split()[1].split(":")[0])
        if not line.startswith(("Inst ", "Conf ")):
            continue
        match = _ACTION.fullmatch(line)
        if not match:
            raise _Refused("simulation", package)
        action, name, suffix, old, new, origin, arch = match.groups()
        if suffix not in (None, "amd64", "all") or arch not in ("amd64", "all"):
            raise _Refused("architecture", name)
        changes = install if action == "Inst" else configure
        if name in changes:
            raise _Refused("simulation", name)
        if local and name == package and origin != "local-deb":
            # apt may coalesce a local archive with the exact package from
            # its signed index. Neither a similar version nor the printed
            # source label is proof. Require byte-for-byte equivalence.
            if (new != version or verified_equivalent is None or
                    not verified_equivalent(arch)):
                raise _Refused("identity", name)
        changes[name] = (new, arch, old)
    if len(install) > 512:
        raise _Refused("limit", package)
    if (package not in install or install[package][0] != version
            or {k: v[:2] for k, v in install.items()} != {k: v[:2] for k, v in configure.items()}):
        raise _Refused("simulation", package)
    return install


def _source_rows(apt_pkg, root=Path("/etc/apt")):
    """Check the actual key scope too: Origin.trusted alone accepts trusted=yes."""
    for path in [root / "sources.list"] + sorted((root / "sources.list.d").iterdir()):
        if path.suffix not in (".list", ".sources") or not path.is_file():
            continue
        if path.suffix == ".sources":
            # Standard Debian images annotate URIs with snapshot comments.
            body = "\n".join(line for line in path.read_text(encoding="utf-8").splitlines()
                             if not line.lstrip().startswith("#"))
            for paragraph in re.split(r"\n[ \t]*\n", body):
                if not paragraph.strip():
                    continue
                stanza = apt_pkg.TagSection(paragraph.strip() + "\n")
                if ("deb" not in stanza.get("Types", "").split()
                        or stanza.get("Enabled", "yes").lower() == "no"):
                    continue
                allowed = {"types", "uris", "suites", "components", "architectures",
                           "signed-by", "enabled"}
                key = stanza.get("Signed-By") if all(k.lower() in allowed for k in stanza.keys()) else None
                for uri in stanza.get("URIs", "").split():
                    for suite in stanza.get("Suites", "").split():
                        yield uri.rstrip("/"), suite, key
        else:
            for line in path.read_text(encoding="utf-8").splitlines():
                match = re.match(r"^\s*deb\s+(?:\[([^\]]*)\]\s*)?(\S+)\s+(\S+)", line)
                if match:
                    opts, uri, suite = match.groups()
                    options = [x for x in (opts or "").split() if not x.startswith("arch=")]
                    key = options[0][10:] if len(options) == 1 and options[0].startswith("signed-by=") else None
                    yield uri.rstrip("/"), suite, key


def _approved(uri, suite, key):
    if uri == "file:" + str(_LOCAL):
        return suite == "./" and key == _LOCAL_KEY
    # Trixie can name the *same* system keyring with .pgp in deb822.
    # A path suffix alone must never establish that identity.
    if key == "/usr/share/keyrings/debian-archive-keyring.pgp":
        try:
            if os.path.samefile(key, _DEBIAN_KEY):
                key = _DEBIAN_KEY
        except OSError:
            return False
    if key != _DEBIAN_KEY or suite not in _SUITES:
        return False
    security = suite == "trixie-security"
    if re.fullmatch(r"mirror\+file:/etc/apt/ming27/(?:auto|debian|tuna|ustc|aliyun)-"
                    + ("security" if security else "main") + r"\.list", uri):
        return True
    host = r"(?:deb|security)\.debian\.org/debian-security" if security else r"deb\.debian\.org/debian"
    return bool(re.fullmatch("https?://" + host, uri))


def _origin(candidate, rows, name):
    origins = [o for o in candidate.origins if o.archive != "now"]
    urls = list(candidate.uris)
    if not origins or not urls or len(urls) != len(origins):
        raise _Refused("untrusted", name)
    tags = set()
    for origin, url in zip(origins, urls):
        local = origin.origin == origin.label == "Ming OS Image"
        suite = "./" if local else origin.codename
        if origin.trusted is not True or not (local or (
                origin.origin == "Debian" and origin.label in ("Debian", "Debian-Security")
                and origin.component == "main" and suite in _SUITES)):
            raise _Refused("untrusted", name)
        # Never match a trusted base by prefix only. A third-party repository
        # may be nested under the same host and even claim Debian's codename.
        relative = candidate.filename
        if relative.startswith("./"):
            relative = relative[2:]
        if not relative or relative.startswith("/") or ".." in relative.split("/"):
            raise _Refused("untrusted", name)
        matches = [(base, key) for base, dist, key in rows
                   if suite == dist and url.startswith(base + "/")
                   and unquote(url[len(base) + 1:]) in (relative, "./" + relative)]
        if not matches or any(not _approved(base, suite, key) for base, key in matches):
            raise _Refused("untrusted", name)
        tags.add("Ming OS 内置签名仓库" if local else "Debian %s main" % suite)
    return " / ".join(sorted(tags))


def _candidate(pkg, name, version, arch, rows):
    candidate = pkg.candidate if pkg else None
    if not candidate or not candidate.downloadable or candidate.version != version:
        raise _Refused("missing", name)
    if candidate.architecture != arch:
        raise _Refused("architecture", name)
    if _critical(name, candidate.record):
        raise _Refused("protected", name)
    source = _origin(candidate, rows, name)
    sha = candidate.record.get("SHA256", "")
    size = candidate.size
    if not re.fullmatch(_SHA, sha) or size <= 0:
        raise _Refused("untrusted", name)
    filename = "%s_%s_%s.deb" % (name, version.replace(":", "%3a"), arch)
    cached = bool(_archive(_ARCHIVES / filename, name, sha, size))
    local = source == "Ming OS 内置签名仓库"
    if local and not cached:
        leaf = candidate.filename
        if not re.fullmatch(r"(?:\./)?[A-Za-z0-9_.+%:~-]+\.deb", leaf) or not _archive(_LOCAL / leaf, name, sha, size):
            raise _Refused("cache_invalid", name)
    return dict(name=name, version=version, architecture=arch, source=source,
                sha256=sha, archive_bytes=size, cached=cached, download_bytes=0 if cached or local else size,
                installed_bytes=candidate.installed_size, size_known="Installed-Size" in candidate.record)


def _plan(primary, dependencies):
    dependencies.sort(key=lambda item: item["name"])
    packages = [primary] + dependencies
    identity = [{k: v for k, v in row.items() if k not in ("cached", "download_bytes")} for row in packages]
    digest = hashlib.sha256(json.dumps(identity, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    download = sum(item["download_bytes"] for item in packages)
    return dict(ok=True, code="ok", message="已检查依赖和安装来源。", digest=digest,
                primary=primary, dependencies=dependencies, download_bytes=download,
                installed_bytes=sum(item["installed_bytes"] for item in packages),
                size_known=all(item["size_known"] for item in packages), needs_network=download > 0)


def _check_config(config, package):
    # Read the same paths APT will use. Do not claim the normal archive slot
    # can satisfy an offline install when the active configuration redirects it.
    if (any(config.find_b(key, False) for key in (
            "APT::Get::AllowUnauthenticated", "APT::Get::force-yes",
            "Acquire::AllowInsecureRepositories", "Acquire::AllowWeakRepositories",
            "Acquire::AllowDowngradeToInsecureRepositories"))
            or config.find_file("Dir::Etc::sourcelist") != "/etc/apt/sources.list"
            or config.find_dir("Dir::Etc::sourceparts").rstrip("/") != "/etc/apt/sources.list.d"
            or config.find_dir("Dir::Cache::archives").rstrip("/") != str(_ARCHIVES)):
        raise _Refused("untrusted", package)


def _resolve(target, package, version, local, cache, apt_pkg):
    if apt_pkg.config.find("APT::Architecture") != "amd64":
        raise _Refused("architecture", package)
    rc, audit = _run(["/usr/bin/dpkg", "--audit"], limit=65536)
    if rc or audit.strip() or cache.broken_count:
        raise _Refused("dpkg_broken")
    if local:
        primary, replaces = _local_info(target, package, version)
        if package == "wps-office" and (version != "12.1.2.30327.AK.preread.sw"
                or primary.get("architecture") != "amd64" or primary.get("archive_bytes") != 574534378
                or primary.get("sha256") != "7b3b25acb55f66471981e2884990c235013feb097214e833815eb6cc19e988be"):
            raise _Refused("maintenance_hold", package)
        for group in apt_pkg.parse_depends(replaces) if replaces else ():
            for name, _, _ in group:
                if name != package and name in cache and cache[name].installed:
                    raise _Refused("conflict", name)
    if package in cache and cache[package].installed:
        old = cache[package].installed
        order = apt_pkg.version_compare(version, old.version)
        if package == "wps-office" and order > 0:
            raise _Refused("maintenance_hold", package)
        if order <= 0:
            raise _Refused("downgrade" if order < 0 else "already_installed", package)
    if package == "wps-office" and not local:
        raise _Refused("maintenance_hold", package)
    rc, output = _run(["/usr/bin/apt-get", "-s", "--no-remove", "--no-install-recommends",
                       "-o", "Dir::Cache::pkgcache=", "-o", "Dir::Cache::srcpkgcache=",
                       "-o", "APT::Color=0", "install", target], timeout=28)
    if rc:
        _simulation_error(output, package)
    rows = []
    matching = {}

    def authenticated_rows():
        if not rows:
            _check_config(apt_pkg.config, package)
            rows.extend(_source_rows(apt_pkg))
        return rows

    def identical(arch):
        if not local or package not in cache or arch != primary["architecture"]:
            return False
        if arch not in matching:
            signed = _candidate(cache[package], package, version, arch, authenticated_rows())
            matching[arch] = all(signed[key] == primary[key] for key in
                                 ("name","version","architecture","sha256","archive_bytes"))
        return matching[arch]

    changes = _actions(output, package, version, local, identical)
    if not local or len(changes) > 1:
        authenticated_rows()
    dependencies = []
    for name, (new, arch, previous) in changes.items():
        if name == "wps-office" and name != package:
            raise _Refused("maintenance_hold", name)
        pkg = cache[name] if name in cache else None
        if pkg and pkg._pkg.selected_state == apt_pkg.SELSTATE_HOLD:
            raise _Refused("held", name)
        old = pkg.installed if pkg else None
        if previous != (old.version if old else None):
            raise _Refused("identity", name)
        if local and name == package:
            entry = primary
            if entry["architecture"] != arch:
                raise _Refused("architecture", name)
        else:
            entry = _candidate(pkg, name, new, arch, rows)
        entry["previous_version"] = previous
        if old:
            if _critical(name, old.record):
                raise _Refused("protected", name)
            if apt_pkg.version_compare(new, old.version) <= 0:
                raise _Refused("downgrade", name)
            if old.architecture != arch:
                raise _Refused("architecture", name)
            if name != package:
                if (old.section != "libs" or pkg.candidate.section != "libs"
                        or old.source_name != pkg.candidate.source_name
                        or _origin(old, rows, name) != entry["source"]):
                    raise _Refused("upgrade", name)
            elif local and (name.startswith("ming-") or any(o.archive != "now" for o in old.origins)):
                raise _Refused("upgrade", name)
            entry["installed_bytes"] -= old.installed_size
        if name == package:
            primary = entry
        else:
            dependencies.append(entry)
    return _plan(primary, dependencies)


def _worker(target, package, version, local):
    _validate(target, package, version, local)
    import apt
    import apt_pkg
    cache = apt.Cache(memonly=True)
    try:
        return _resolve(target, package, version, local, cache, apt_pkg)
    finally:
        cache.close()


def preview(target, package, version, *, local=False):
    """Return a JSON-safe plan or a localized, non-sensitive refusal, never raw APT output."""
    try:
        if local:
            target = os.fspath(target)
        _validate(target, package, version, local)
        rc, output = _run(["/usr/bin/python3", "-IB", os.path.abspath(__file__),
                           "local" if local else "repository", target, package, version],
                          timeout=55, limit=1024 * 1024, worker=True)
        if not rc:
            return json.loads(output)
    except _Refused as exc:
        return _failure(exc.code, exc.name)
    except subprocess.TimeoutExpired:
        return _failure("timeout")
    except (OSError, ValueError, TypeError):
        pass
    return _failure("unavailable")


if __name__ == "__main__":
    try:
        if len(sys.argv) != 5 or sys.argv[1] not in ("local", "repository"):
            raise _Refused("invalid_target")
        result = _worker(*sys.argv[2:], local=sys.argv[1] == "local")
    except _Refused as exc:
        result = _failure(exc.code, exc.name)
    except subprocess.TimeoutExpired:
        result = _failure("timeout")
    except Exception:
        result = _failure("unavailable")
    print(json.dumps(result, ensure_ascii=True, separators=(",", ":")))
