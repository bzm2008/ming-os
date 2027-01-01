"""Read public, explicitly pinned publisher metadata and DEBs on isolated CI.

No package is installed, executed, extracted to the host, or redistributed.
The official manifest is the reviewed input; source policy constrains what can
be requested even if a manifest is malformed.
"""
import argparse
import datetime
import email.utils
import gzip
import hashlib
import io
import json
import os
from pathlib import Path, PurePosixPath
import re
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request

HERE = Path(__file__).resolve().parent
MANIFEST = HERE / "productivity.json"
REQUEST = HERE / "pins-request"
REPOSITORY = "bzm2008/ming-os"
RELEASE_REF = "refs/heads/codex/ming-os-27-release"
MAX_METADATA = 4 * 1024**2
MAX_INDEX = 32 * 1024**2
MAX_PACKAGE = 512 * 1024**2
SHA256 = re.compile(r"[0-9a-f]{64}\Z")
FINGERPRINT = re.compile(r"[A-F0-9]{40}\Z")
VERSION = re.compile(r"[A-Za-z0-9:~+.-]{1,120}\Z")
RELATIVE = re.compile(r"[A-Za-z0-9._/+~-]{1,512}\Z")
KEY_MICROSOFT = "https://packages.microsoft.com/keys/microsoft.asc"
MICROSOFT_SHA = "2fa9c05d591a1582a9aba276272478c262e95ad00acf60eaee1644d93941e3c6"
MICROSOFT_FPR = "BC528686B50D79E339D3721CEB3E94ADBE1229CF"
KEY_ONLYOFFICE = "https://download.onlyoffice.com/GPG-KEY-ONLYOFFICE"
ONLYOFFICE_KEY_SHA = "35470c0db19bed875fff786a2d65a62cdb056459a2b3e12fd846be96178388e4"
GH_BINARY_HOSTS = {
    "github.com", "release-assets.githubusercontent.com",
    "objects.githubusercontent.com", "github-releases.githubusercontent.com",
}

# Official key URLs and independently published fingerprints, where available.
POLICY = {
    "edge": {
        "repo": "https://packages.microsoft.com/repos/edge-stable",
        "distribution": "dists/stable",
        "index": "main/binary-amd64/Packages.gz",
        "package": "microsoft-edge-stable",
        "key": KEY_MICROSOFT,
        "key_sha": MICROSOFT_SHA,
        "fingerprint": MICROSOFT_FPR,
        "key_reference": "https://learn.microsoft.com/en-us/linux/packages",
        "launchers": ("microsoft-edge.desktop", "microsoft-edge-stable.desktop"),
        "license_reference": "https://explore.microsoft.com/en-us/edge/download",
        "license_scope": "Publisher download page states Edge license terms apply to download; manual request by authorized reviewer is required. Read-only public APT retrieval; no interactive acceptance, installation, launch or redistribution.",
    },
    "vscode": {
        "repo": "https://packages.microsoft.com/repos/code",
        "distribution": "dists/stable",
        "index": "main/binary-amd64/Packages.gz",
        "package": "code",
        "key": KEY_MICROSOFT,
        "key_sha": MICROSOFT_SHA,
        "fingerprint": MICROSOFT_FPR,
        "key_reference": "https://learn.microsoft.com/en-us/linux/packages",
        "launchers": ("com.microsoft.VSCode.desktop",),
        "license_reference": "https://code.visualstudio.com/license",
        "license_scope": "Microsoft product license, distinct from the MIT source tree; no installation or acceptance.",
    },
    "typora": {
        "repo": "https://downloads.typora.io",
        "distribution": "linux",
        "index": "Packages.gz",
        "package": "typora",
        "key": "https://downloads.typora.io/typora.gpg",
        "key_sha": "06bbbb3681896a3961dd8630594a92773e8f1aa750aa2e5398fe536e2529dd2e",
        "fingerprint": None,
        "key_reference": "https://support.typora.io/Typora-on-Linux/",
        "launchers": ("typora.desktop",),
        "license_reference": "https://support.typora.io/License-Agreement/",
        "license_scope": "Publisher EULA covers download and use; manual request by authorized reviewer is required. Public APT source only; no interactive acceptance, launch, activation or purchase.",
    },
    "onlyoffice": {
        "repo": "https://download.onlyoffice.com/repo/debian",
        "distribution": "dists/squeeze",
        "index": "main/binary-amd64/Packages.gz",
        "package": "onlyoffice-desktopeditors",
        "key": KEY_ONLYOFFICE,
        "key_sha": ONLYOFFICE_KEY_SHA,
        "fingerprint": None,
        "key_reference": "https://helpcenter.onlyoffice.com/docs/installation/community/linux/installing/install-ubuntu",
        "launchers": ("onlyoffice-desktopeditors.desktop",),
        "github": "ONLYOFFICE/DesktopEditors",
        "source_license": "AGPL-3.0",
        "source_license_sha256": "3a9b4b6ab698d668dcedcda1c2da598f4ca9789a0d8b4aefb90e00e2cb425040",
        "license_reference": "https://github.com/ONLYOFFICE/DesktopEditors",
        "license_scope": "Upstream source AGPL-3.0; binary and all additional licensed components need separate compliance review; no redistribution.",
    },
    "siyuan": {
        "package": "siyuan",
        "launchers": ("org.b3log.siyuan.desktop",),
        "github": "siyuan-note/siyuan",
        "source_license": "AGPL-3.0",
        "source_license_sha256": "4df3c306dddaaf4baffdff5ca820cc679ac8cd6dc263c6a74517783e42fa7a3b",
        "license_reference": "https://github.com/siyuan-note/siyuan",
        "license_scope": "Upstream source AGPL-3.0; no redistribution, execution, sync or paid-service activation.",
    },
    "esearch": {
        "package": "esearch",
        "launchers": ("e-search.desktop",),
        "github": "xushengfeng/eSearch",
        # Exact stable releases; eSearch does not prefix tags with "v".
        "tags": ("15.8.0", "15.7.1"),
        "source_license": "GPL-3.0",
        "source_license_sha256": "3972dc9744f6499f0f9b2dbf76696f2ae7ad8af9b23dde66d6af86c9dfb36986",
        "license_reference": "https://github.com/xushengfeng/eSearch",
        "license_scope": "Upstream source GPL-3.0. Package, bundled OCR models and third-party licensing and screen permissions require review; static only, no screen access or redistribution.",
    },
    "cherrystudio": {
        "package": "cherrystudio",
        "launchers": ("cherrystudio.desktop", "CherryStudio.desktop", "cherry-studio.desktop"),
        "github": "CherryHQ/cherry-studio",
        "tags": ("v2.2.12", "v2.2.11"),
        "source_license": "AGPL-3.0",
        "source_license_sha256": "0d96a4ff68ad6d4b6f1f30f713b18d5184912ba8dd389f86aa7710db079abcb0",
        "license_reference": "https://github.com/CherryHQ/cherry-studio",
        "license_scope": "Upstream source AGPL-3.0; DEB control License is unknown, bundled runtimes and separate terms require review. No account, model, paid service, tool execution, installation or redistribution.",
    },
    "obsidian": {
        "package": "obsidian",
        "launchers": ("md.obsidian.Obsidian.desktop",),
        "github": "obsidianmd/obsidian-releases",
        "license_reference": "https://obsidian.md/license",
        "license_scope": "Publisher permits free local use; no binary redistribution, account, sync, launch or disabled sandbox.",
    },
}
LABELS = ("current", "previous")


class AuditError(ValueError):
    """A stable reason code, safe to put in a public report."""


def require(condition, reason):
    if not condition:
        raise AuditError(reason)


def safe_url(value, hosts, allow_query=False):
    require(isinstance(value, str) and 0 < len(value) <= 4096
            and all(33 <= ord(ch) <= 126 for ch in value)
            and "\\" not in value, "invalid-url")
    p = urllib.parse.urlsplit(value)
    try:
        port = p.port
    except ValueError as exc:
        raise AuditError("invalid-url") from exc
    require(p.scheme == "https" and p.hostname in hosts and port in (None, 443)
            and not p.username and not p.password and not p.fragment
            and (allow_query or not p.query), "invalid-url")
    return p


def relative_path(value):
    require(isinstance(value, str) and RELATIVE.fullmatch(value), "unsafe-index-path")
    p = PurePosixPath(value)
    require(not p.is_absolute() and ".." not in p.parts and "%" not in value,
            "unsafe-index-path")
    return str(p)


class RedirectPolicy(urllib.request.HTTPRedirectHandler):
    def __init__(self, original, hosts, github=False):
        self.original = original
        self.hosts = hosts
        self.github = github
        self.hops = 0

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        require(self.github and self.hops < 2, "redirect-denied")
        require(req.get_header("Authorization") is None, "redirect-denied")
        old = safe_url(req.full_url, self.hosts, allow_query=True)
        new = safe_url(newurl, self.hosts, allow_query=True)
        require(old.hostname in GH_BINARY_HOSTS and new.hostname != "github.com",
                "redirect-denied")
        self.hops += 1
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def github_tag_allowed(policy, tag):
    if "tags" in policy:
        return isinstance(tag, str) and tag in policy["tags"]
    return isinstance(tag, str) and bool(re.fullmatch(r"v\d+(?:\.\d+){1,3}", tag))


def request_headers(url):
    parts = urllib.parse.urlsplit(url)
    host = parts.hostname
    headers = {
        "Accept": "application/vnd.github+json" if host == "api.github.com" else "*/*",
        "User-Agent": "Ming-OS-27-static-review/1",
        "Accept-Encoding": "identity",
    }
    if host == "api.github.com":
        safe_url(url, {"api.github.com"})
        approved = any(
            parts.path.startswith(f"/repos/{policy['github']}/releases/tags/")
            and github_tag_allowed(policy, parts.path[len(f"/repos/{policy['github']}/releases/tags/"):])
            for policy in POLICY.values() if "github" in policy
        )
        require(approved, "github-metadata-route")
        token = os.environ.get("DAILY27_GITHUB_API_TOKEN", "")
        if token:
            # Only the job's short-lived GitHub API credential is eligible.
            # The local host, raw source and binary CDN never receive it.
            guarded_runner()
            require(token.isascii() and token.isprintable() and len(token) <= 4096,
                    "github-api-token-format")
            headers["Authorization"] = "Bearer " + token
    return headers


def open_url(url, github=False):
    host = urllib.parse.urlsplit(url).hostname
    hosts = GH_BINARY_HOSTS if github else {host}
    safe_url(url, hosts)
    opener = urllib.request.build_opener(RedirectPolicy(url, hosts, github))
    request = urllib.request.Request(url, headers=request_headers(url))
    response = opener.open(request, timeout=25)
    try:
        require(response.status == 200, "http-status")
        final = safe_url(response.geturl(), hosts, allow_query=github)
        require(github or response.geturl() == url, "redirect-denied")
        require(not github or final.hostname in GH_BINARY_HOSTS, "redirect-denied")
    except Exception:
        response.close()
        raise
    return response


def small(url, limit=MAX_METADATA):
    for attempt in range(2):
        try:
            with open_url(url) as response:
                content = response.read(limit + 1)
            require(len(content) <= limit, "metadata-size")
            return content
        except urllib.error.URLError as error:
            if attempt or not transient(error):
                raise
            time.sleep(1)


def transient(error):
    return (not isinstance(error, urllib.error.HTTPError)
            or error.code in (500, 502, 503, 504))


def request_names(path=REQUEST):
    require(path.is_file() and not path.is_symlink() and path.stat().st_size <= 4096,
            "request-invalid")
    value = json.loads(path.read_text())
    require(type(value) is dict, "request-invalid")
    names = value.get("brands")
    require(set(value) == {"brands"} and type(names) is list
            and 1 <= len(names) <= len(POLICY)
            and all(isinstance(item, str) and item in POLICY for item in names)
            and len(set(names)) == len(names), "request-invalid")
    return names


def github_rows(entry, policy):
    rows = entry.get("github")
    require(type(rows) is list and len(rows) == 2, "manifest-versions")
    for row in rows:
        tag, url = row["version"], row["url"]
        require(github_tag_allowed(policy, tag), "manifest-version")
        safe_url(url, {"github.com"})
        prefix = f"https://github.com/{policy['github']}/releases/download/{tag}/"
        require(url.startswith(prefix) and url.rsplit("/", 1)[1].endswith(".deb")
                and re.fullmatch(r"[A-Za-z0-9._+-]+\.deb", url.rsplit("/", 1)[1])
                and type(row["asset_id"]) is int and row["asset_id"] > 0,
                "manifest-url")
    return rows


def apt_rows(entry, policy):
    apt = entry.get("apt")
    root = policy["repo"]
    base = f"{root}/{policy['distribution']}"
    require(apt["repo_root"] == root
            and apt["inrelease_url"] == f"{base}/InRelease"
            and apt["packages_index_url"] == f"{base}/{policy['index']}",
            "manifest-source")
    if entry["app_id"] != "onlyoffice":
        require(apt["publisher_key_url"] == policy["key"]
                and apt["key_file_sha256_observed"] == policy["key_sha"]
                and apt["official_key_fingerprint"] == policy["fingerprint"],
                "manifest-key")
    rows = apt["versions"]
    require(type(rows) is list and len(rows) == 2, "manifest-versions")
    for row in rows:
        url = row["url"]
        safe_url(url, {urllib.parse.urlsplit(root).hostname})
        require(url.startswith(root + "/"), "manifest-url")
        path = relative_path(url[len(root)+1:])
        # Every reviewed object is a binary DEB for one known package and arch.
        package = policy["package"]
        name = PurePosixPath(path).name
        require(name.startswith(package + "_") and name.endswith("_amd64.deb"),
                "manifest-url")
    return rows


def candidates(name, manifest=MANIFEST):
    require(name in POLICY, "unknown-brand")
    policy = POLICY[name]
    doc = json.loads(manifest.read_text())
    require(doc["schema"] == "ming.catalog.productivity-publisher-review.v1", "manifest-schema")
    entries = [entry for entry in doc["applications"] if entry["app_id"] == name]
    require(len(entries) == 1, "manifest-brand")
    entry = entries[0]
    require(entry["new_application_count"] == 0
            and entry["install_or_upgrade_verified_this_task"] is False,
            "manifest-claims")
    rows = apt_rows(entry, policy) if "repo" in policy else github_rows(entry, policy)
    if "repo" in policy and "github" in policy:
        crosscheck = github_rows(entry, policy)
        for apt, gh in zip(rows, crosscheck):
            require(apt["sha256"] == gh["sha256"] and apt["bytes"] == gh["bytes"],
                    "manifest-crosscheck")
    else:
        crosscheck = rows if "github" in policy else []
    for row in rows:
        require(VERSION.fullmatch(row["version"])
                and row["architecture"] == "amd64"
                and type(row["bytes"]) is int and 0 < row["bytes"] <= MAX_PACKAGE
                and SHA256.fullmatch(row["sha256"]), "manifest-identity")
    require(rows[0]["version"] != rows[1]["version"]
            and rows[0]["sha256"] != rows[1]["sha256"], "manifest-versions")
    return rows, crosscheck


def primary_fingerprints(output):
    primary = []
    next_fpr = False
    for line in output.decode("utf-8").splitlines():
        fields = line.split(":")
        if fields[0] == "pub":
            next_fpr = True
        elif fields[0] == "sub":
            next_fpr = False
        elif fields[0] == "fpr" and next_fpr:
            require(len(fields) > 9 and FINGERPRINT.fullmatch(fields[9]), "key-fingerprint")
            primary.append(fields[9])
            next_fpr = False
    require(primary and len(set(primary)) == len(primary), "key-fingerprint")
    return primary


def signature_status(output, allowed):
    signers = []
    denied = {"BADSIG", "ERRSIG", "NO_PUBKEY", "EXPSIG", "EXPKEYSIG",
              "REVKEYSIG", "KEYEXPIRED", "SIGEXPIRED", "KEYREVOKED"}
    for line in output.decode("ascii", "replace").splitlines():
        parts = line.split()
        if len(parts) < 2 or parts[0] != "[GNUPG:]":
            continue
        require(parts[1] not in denied, "gpg-rejected")
        if parts[1] == "VALIDSIG":
            require(len(parts) in (11, 12)
                    and FINGERPRINT.fullmatch(parts[2])
                    and parts[9] in ("8", "9", "10"), "gpg-signature")
            primary = parts[11] if len(parts) == 12 else parts[2]
            require(FINGERPRINT.fullmatch(primary) and primary in allowed,
                    "gpg-signer")
            signers.append({"signature_fingerprint": parts[2], "primary_fingerprint": primary,
                            "hash_algorithm": parts[9]})
    require(bool(signers), "gpg-signature")
    return signers


def run_gpg(args, cwd):
    result = subprocess.run(args, cwd=cwd, stdout=subprocess.PIPE,
                            stderr=subprocess.DEVNULL, timeout=30, check=False,
                            env={"PATH": os.defpath, "LANG": "C.UTF-8"})
    require(result.returncode == 0 and len(result.stdout) <= 256*1024,
            "gpg-rejected")
    return result.stdout


def verify_release(policy, key, inrelease):
    require(hashlib.sha256(key).hexdigest() == policy["key_sha"], "key-file-changed")
    with tempfile.TemporaryDirectory(prefix="ming-pgp-") as tmp:
        root = Path(tmp)
        home = root / "home"
        home.mkdir(mode=0o700)
        key_file = root / "publisher.key"
        key_file.write_bytes(key)
        in_file = root / "InRelease"
        in_file.write_bytes(inrelease)
        signed = root / "release.txt"
        ring = root / "publisher.gpg"
        base = ["gpg", "--no-options", "--homedir", str(home), "--batch", "--no-tty",
                "--no-auto-key-retrieve"]
        listed = run_gpg([*base, "--with-colons", "--show-keys", "--fingerprint", str(key_file)], root)
        primary = primary_fingerprints(listed)
        known = policy["fingerprint"]
        require((known in primary if known else len(primary) == 1), "key-fingerprint")
        chosen = known or primary[0]
        run_gpg([*base, "--import", str(key_file)], root)
        exported = run_gpg([*base, "--export", chosen], root)
        require(bool(exported), "key-export")
        ring.write_bytes(exported)
        status = run_gpg(["gpgv", "--homedir", str(home), "--keyring", str(ring),
                          "--status-fd", "1", "--output", str(signed), str(in_file)], root)
        signatures = signature_status(status, {chosen})
        require(signed.is_file() and signed.stat().st_size <= 128*1024, "release-size")
        return signed.read_bytes(), {
            "signature_verified": True,
            "signatures": signatures,
            "published_fingerprint_independently_documented": known is not None,
            "publisher_key_file_sha256": policy["key_sha"],
            "key_reference": policy["key_reference"],
            "key_trust_scope": ("official-documented-fingerprint-and-pinned-key"
                                if known else "official-published-https-key-pinned-file-only"),
            "actual_primary_fingerprint": chosen,
        }


def paragraphs(data):
    output = []
    for stanza in data.decode("utf-8").split("\n\n"):
        fields = {}
        for line in stanza.splitlines():
            if not line or line[0].isspace():
                continue
            if ": " not in line:
                continue
            name, value = line.split(": ", 1)
            require(name not in fields, "index-duplicate-field")
            fields[name] = value
        if fields:
            output.append(fields)
    return output


def signed_index(release, policy, now=None):
    text = release.decode("utf-8")
    headers = paragraphs(release)
    require(bool(headers), "release-format")
    fields = headers[0]
    suite = policy["distribution"].split("/")[-1]
    if suite != "linux":
        require(suite in (fields.get("Suite"), fields.get("Codename")), "release-suite")
    now = now or datetime.datetime.now(datetime.timezone.utc)
    try:
        date = email.utils.parsedate_to_datetime(fields["Date"])
        require(date.tzinfo is not None and date <= now + datetime.timedelta(hours=48),
                "release-date")
        valid = fields.get("Valid-Until")
        if valid:
            until = email.utils.parsedate_to_datetime(valid)
            require(until.tzinfo is not None and until >= now, "release-expired")
    except (KeyError, TypeError, ValueError) as exc:
        if isinstance(exc, AuditError):
            raise
        raise AuditError("release-date") from exc
    seen = []
    section = False
    for line in text.splitlines():
        if line == "SHA256:":
            section = True
            continue
        if line and not line[0].isspace():
            section = False
        if section:
            value = line.split()
            if len(value) == 3 and value[2] in (policy["index"], "./"+policy["index"]):
                require(SHA256.fullmatch(value[0]) and value[1].isdigit(), "release-index")
                seen.append((value[0], int(value[1])))
    require(len(seen) == 1 and 0 < seen[0][1] <= MAX_METADATA, "release-index")
    return seen[0], {"date": date.isoformat(), "valid_until_declared": bool(valid),
                     "valid_until": valid}


def indexed_packages(compressed, policy, rows):
    with gzip.GzipFile(fileobj=io.BytesIO(compressed)) as stream:
        body = stream.read(MAX_INDEX+1)
    require(len(body) <= MAX_INDEX, "index-expansion")
    records = paragraphs(body)
    result = []
    for expected in rows:
        selected = [row for row in records
                    if row.get("Package") == policy["package"]
                    and row.get("Version") == expected["version"]
                    and row.get("Architecture") == "amd64"]
        require(len(selected) == 1, "index-package-missing")
        found = selected[0]
        path = relative_path(found.get("Filename"))
        require(policy["repo"] + "/" + path == expected["url"]
                and found.get("SHA256") == expected["sha256"]
                and found.get("Size") == str(expected["bytes"]), "index-package-identity")
        result.append({"package": policy["package"], "version": expected["version"],
                       "size": expected["bytes"], "sha256": expected["sha256"],
                       "architecture": "amd64"})
    return result


def apt_proof(policy, rows, read=small):
    base = f"{policy['repo']}/{policy['distribution']}"
    release_url = base + "/InRelease"
    signed = read(release_url, 128*1024)
    key = read(policy["key"], 128*1024)
    release, proof = verify_release(policy, key, signed)
    expected, dates = signed_index(release, policy)
    encoded = read(base + "/" + policy["index"], MAX_METADATA)
    require((hashlib.sha256(encoded).hexdigest(), len(encoded)) == expected,
            "index-sha256")
    pinned = indexed_packages(encoded, policy, rows)
    return {**proof, **dates, "index_sha256": expected[0], "index_bytes": expected[1],
            "inrelease_sha256": hashlib.sha256(signed).hexdigest(), "packages": pinned}


def github_proof(policy, rows, read=small):
    proofs = []
    repo = policy["github"]
    for row in rows:
        tag = row["version"]
        url = f"https://api.github.com/repos/{repo}/releases/tags/{tag}"
        value = json.loads(read(url, 512*1024))
        require(value["tag_name"] == tag and value["draft"] is False
                and value["prerelease"] is False, "github-release")
        assets = [asset for asset in value["assets"] if asset["id"] == row["asset_id"]]
        require(len(assets) == 1, "github-asset")
        asset = assets[0]
        require(asset["browser_download_url"] == row["url"]
                and asset["name"] == row["url"].rsplit("/", 1)[-1]
                and asset["size"] == row["bytes"]
                and asset["digest"] == "sha256:" + row["sha256"], "github-identity")
        proof = {"tag": tag, "asset_id": row["asset_id"], "size": row["bytes"],
                 "sha256": row["sha256"], "publisher_release_digest_verified": True,
                 "independent_signature_verified": False}
        if policy.get("source_license"):
            license_url = f"https://raw.githubusercontent.com/{repo}/{tag}/LICENSE"
            data = read(license_url, 128*1024)
            digest = hashlib.sha256(data).hexdigest()
            header = {
                "AGPL-3.0": b"GNU AFFERO GENERAL PUBLIC LICENSE",
                "GPL-3.0": b"GNU GENERAL PUBLIC LICENSE",
            }.get(policy["source_license"])
            require(header is not None and digest == policy["source_license_sha256"]
                    and header in data[:256] and b"Version 3" in data[:256],
                    "source-license")
            proof["source_license"] = {
                "declared": policy["source_license"],
                "url": license_url,
                "sha256": digest,
                "complete_binary_licensing_verified": False,
            }
        proofs.append(proof)
    return proofs


def download(row, target, github=False):
    guarded_runner()
    require(not target.exists() and not target.is_symlink(), "target-occupied")
    digest = hashlib.sha256()
    expected = row["bytes"]
    started = time.monotonic()
    try:
        with open_url(row["url"], github=github) as source, target.open("xb") as out:
            header = source.headers.get("Content-Length")
            require(not header or header.isdigit() and int(header) == expected, "package-length")
            size = 0
            while True:
                content = source.read(256*1024)
                if not content:
                    break
                require(time.monotonic()-started < 360 and size+len(content) <= expected,
                        "package-limit")
                if size == 0:
                    require(content.startswith(b"!<arch>\n"), "package-format")
                out.write(content)
                digest.update(content)
                size += len(content)
        require(size == expected and digest.hexdigest() == row["sha256"], "package-integrity")
        return {"size": size, "sha256": digest.hexdigest(), "download_verified": True}
    except Exception:
        if target.is_file() and not target.is_symlink():
            target.unlink()
        raise


def guarded_runner(brand=None):
    require(sys.platform.startswith("linux") and os.getuid() != 0
            and os.environ.get("GITHUB_ACTIONS") == "true"
            and os.environ.get("RUNNER_ENVIRONMENT") == "github-hosted"
            and os.environ.get("GITHUB_REPOSITORY") == REPOSITORY
            and (os.environ.get("GITHUB_REF") == RELEASE_REF or
                 (os.environ.get("GITHUB_REF") == "refs/heads/dot/2702-app-exact-validation-20270101" and brand in (None, "siyuan")))
            and re.fullmatch(r"[0-9a-f]{40}", os.environ.get("GITHUB_SHA", "")),
            "ci-only")


def failure_code(error):
    result = {"type": type(error).__name__}
    if isinstance(error, AuditError):
        result["reason"] = str(error)
    if isinstance(error, urllib.error.HTTPError):
        result["http_status"] = error.code
    return result


def retrieve(name, packets, report_path):
    guarded_runner(name)
    policy = POLICY[name]
    require(packets.is_dir() and not packets.is_symlink()
            and report_path.parent.is_dir() and not report_path.exists(), "target-occupied")
    report = {
        "schema": "ming.daily-pins.static.v1", "app": name,
        "source_commit": os.environ.get("GITHUB_SHA", ""),
        "static_only": True, "installed": False, "launched": False, "upgrade_tested": False,
        "release_approved": False, "new_application_count": 0, "stage": "manifest",
        "license": {"reference": policy["license_reference"], "scope": policy["license_scope"],
                    "interactive_terms_acceptance_performed": False,
                    "redistribution_allowed_by_review": False},
        "versions": [],
    }
    try:
        rows, crosscheck = candidates(name)
        report["stage"] = "publisher-metadata"
        if "repo" in policy:
            report["apt"] = apt_proof(policy, rows)
        if "github" in policy:
            report["github"] = github_proof(policy, crosscheck)
        report["stage"] = "bytes"
        for label, row in zip(LABELS, rows):
            item = {"label": label, "version": row["version"], "download_verified": False}
            report["versions"].append(item)
            target = packets / (label + ".deb")
            for attempt in range(2):
                item["download_attempts"] = attempt + 1
                try:
                    item.update(download(row, target, github="repo" not in policy))
                    break
                except Exception as error:
                    if (attempt == 0 and isinstance(error, urllib.error.URLError)
                            and transient(error)):
                        time.sleep(1)
                        continue
                    item["failure"] = failure_code(error)
                    break
        if all(item["download_verified"] for item in report["versions"]):
            report["stage"] = "retrieved"
        else:
            report["stage"] = "partial-retrieval"
            report["failure"] = {"type": "AuditError", "reason": "pair-download-incomplete"}
    except Exception as error:
        report["failure"] = failure_code(error)
    report_path.write_text(json.dumps(report, indent=2) + "\n")
    print(name, report["stage"], "failed" if "failure" in report else "ok")
    return int("failure" in report)


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    sub = ap.add_subparsers(dest="action", required=True)
    sub.add_parser("select")
    fetch = sub.add_parser("retrieve")
    fetch.add_argument("brand", choices=POLICY)
    fetch.add_argument("packets", type=Path)
    fetch.add_argument("report", type=Path)
    args = ap.parse_args()
    if args.action == "select":
        names = request_names()
        for name in names:
            candidates(name)
        print("list=" + json.dumps(names))
        return 0
    return retrieve(args.brand, args.packets, args.report)


if __name__ == "__main__":
    raise SystemExit(main())
