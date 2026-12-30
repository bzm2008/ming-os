"""Pinned public release pairs. Network steps only run on the designated hosted CI branch."""
from contextlib import contextmanager
import base64
import hashlib
import http.client
import json
import os
from pathlib import Path
import re
import sys
from types import SimpleNamespace
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
sys.path.insert(0, str(ROOT / "apps/ming-compat"))
import portable_store27 as channel
sys.path.pop(0)

PINS = "a6065bb1a7f598efa11a5637a4a50bb43e180c17004eb6957f3ec0a9504beb14"
# Historical Saber reports bind PINS; a new independent review must not rekey them.
LOCALSEND_PINS = "81fc798c8aa39a7b5ba8e4534e278a10693f9527751464a88964532cf2ed08b0"
GHOST_DOWNLOADER_PINS = "802d2e53ebd5364913369f4cdb7f98539a4f97b877b03af311eedb8874a7c545"
READEST_PINS = "040dd8d56ad85895a02481363223a66c0a2e1fafe255defc588bd530fe67f73c"
MAIN_REF = "refs/heads/codex/ming-os-27-release"
READEST_QA_REF = "refs/heads/dot/ming-27-ecosystem18"
LABELS = ("previous", "current")
SCHEMA = "ming.portable-pair.v1"


class Refused(ValueError):
    pass


def require(ok, code):
    if not ok:
        raise Refused(code)


def catalog():
    raw = (HERE / "pins.json").read_bytes()
    require(hashlib.sha256(raw).hexdigest() == PINS, "pins-changed")
    original = json.loads(raw)
    extra = (HERE / "localsend.json").read_bytes()
    require(hashlib.sha256(extra).hexdigest() == LOCALSEND_PINS, "candidate-pins-changed")
    candidate = json.loads(extra)
    require(set(candidate) == {"localsend"} and "localsend" not in original, "candidate-overlap")
    ghost_raw = (HERE / "ghost-downloader.json").read_bytes()
    require(hashlib.sha256(ghost_raw).hexdigest() == GHOST_DOWNLOADER_PINS, "ghost-pins-changed")
    ghost = json.loads(ghost_raw)
    require(set(ghost) == {"ghost-downloader"} and "ghost-downloader" not in original,
            "ghost-candidate-overlap")
    readest_raw = (HERE / "readest.json").read_bytes()
    require(hashlib.sha256(readest_raw).hexdigest() == READEST_PINS, "readest-pins-changed")
    readest = json.loads(readest_raw)
    other = {**original, **candidate, **ghost}
    require(set(readest) == {"readest"} and "readest" not in other, "readest-overlap")
    return {**other, **readest}


def select(data):
    require(type(data) is dict and set(data) == {"schema", "brands", "run"}
            and data["schema"] == SCHEMA and isinstance(data["run"], str)
            and re.fullmatch(r"[a-z0-9-]{1,48}", data["run"]), "bad-request")
    brands = data["brands"]
    require(type(brands) is list and 1 <= len(brands) <= 3
            and all(type(b) is str and b in catalog() for b in brands)
            and len(brands) == len(set(brands)), "bad-selection")
    return brands


def select_for_ref(data, ref):
    brands = select(data)
    require((ref == MAIN_REF and "readest" not in brands) or
            (ref == READEST_QA_REF and brands == ["readest"]), "wrong-case-ref")
    return brands


def metadata(repo, pin, suffix, token):
    # No URL, repository, revision or filename from the event, network or job matrix.
    require(any(product["repository"] == repo and pin in (product["previous"], product["current"])
                for product in catalog().values()), "unknown-origin")
    require(suffix in (f"git/ref/tags/{pin['tag']}", f"git/tags/{pin['tag_object']}",
                       f"contents/{pin['license_file']}?ref={pin['commit']}", f"releases/{pin['release_id']}"),
            "unknown-endpoint")
    conn = http.client.HTTPSConnection("api.github.com", timeout=20)
    headers = {"Accept": "application/vnd.github+json", "User-Agent": "Ming-Static/27"}
    if token:
        headers["Authorization"] = "Bearer " + token
    try:
        conn.request("GET", f"/repos/{repo}/{suffix}", headers=headers)
        with conn.getresponse() as response:
            require(response.status == 200, "metadata-unavailable")
            data = response.read(2**20 + 1)
            require(len(data) <= 2**20, "metadata-size")
            return json.loads(data)
    finally:
        conn.close()


def verify_source(repo, pin, token):
    def get(suffix):
        try:
            return metadata(repo, pin, suffix, token)
        except (OSError, http.client.HTTPException):
            # One fresh TLS connection for an interrupted read. No retry of
            # an HTTP rejection, untrusted redirect or mismatched evidence.
            return metadata(repo, pin, suffix, token)

    tag, commit, obj = pin["tag"], pin["commit"], pin["tag_object"]
    ref = get("git/ref/tags/" + tag)
    require(ref["ref"] == "refs/tags/" + tag and ref["object"]["sha"] == obj, "tag-moved")
    target = ref["object"]
    if obj != commit:
        require(target["type"] == "tag", "tag-type")
        annotated = get("git/tags/" + obj)
        require(annotated["sha"] == obj and annotated["tag"] == tag, "annotated-tag")
        target = annotated["object"]
    require(target["type"] == "commit" and target["sha"] == commit, "commit-mismatch")
    doc = get(f"contents/{pin['license_file']}?ref={commit}")
    require(doc["type"] == "file" and doc["path"] == pin["license_file"]
            and doc["encoding"] == "base64", "license-type")
    raw = base64.b64decode(doc["content"].replace("\n", ""), validate=True)
    require(len(raw) == doc["size"] == pin["license_size"]
            and hashlib.sha256(raw).hexdigest() == pin["license_sha256"], "license-changed")
    release = get("releases/" + str(pin["release_id"]))
    require(release["id"] == pin["release_id"] and release["tag_name"] == tag
            and release["draft"] is False and release["prerelease"] is False, "release-changed")
    assets = [a for a in release["assets"] if a["id"] == pin["asset_id"]]
    require(len(assets) == 1, "asset-id")
    asset = assets[0]
    require(asset["url"] == f"https://api.github.com/repos/{repo}/releases/assets/{pin['asset_id']}"
            and asset["browser_download_url"] == public_asset(repo, pin)
            and asset["state"] == "uploaded" and asset["name"] == pin["filename"]
            and asset["size"] == pin["size"] and asset["digest"] == "sha256:" + pin["sha256"],
            "asset-changed")


def public_asset(repo, pin):
    return f"https://github.com/{repo}/releases/download/{pin['tag']}/{pin['filename']}"


def browser_copy(repo, pin, out):
    """Static QA only, for unauthenticated REST rate limits. Not a product path."""
    path = public_asset(repo, pin)[len("https://github.com"):]
    with channel._get("github.com", path, "application/octet-stream") as reply:
        locations = reply.headers.get_all("Location", [])
        prefix = "https://" + channel.CDN
        require(reply.status == 302 and len(locations) == 1 and len(locations[0]) <= 8192
                and locations[0].startswith(prefix) and channel.CDN_PATH.fullmatch(locations[0][len(prefix):]),
                "unexpected-browser-redirect")
    with channel._get(channel.CDN, locations[0][len(prefix):], "application/octet-stream") as reply:
        require(reply.status == 200 and reply.headers.get_all("Content-Length") == [str(pin["size"])]
                and not any(k in reply.headers for k in ("Content-Encoding", "Transfer-Encoding", "Content-Range")),
                "unexpected-browser-response")
        remaining = pin["size"]
        while remaining:
            block = reply.read(min(remaining, 2**20))
            require(block, "short-download")
            remaining -= len(block)
            out.write(block)


def fetch(repo, pin, path, result):
    release = channel.Release(pin["tag"][1:], pin["tag"], pin["release_id"], pin["asset_id"],
                              pin["filename"], pin["size"], pin["sha256"])
    trace = result["anonymous_http"] = []
    original = channel._get

    @contextmanager
    def observe(host, route, accept):
        with original(host, route, accept) as response:
            trace.append({"host": host, "status": response.status,
                          "quota_exhausted": response.headers.get("X-RateLimit-Remaining") == "0"})
            yield response

    with path.open("x+b") as out:
        os.fchmod(out.fileno(), 0o400)
        try:
            # Observe only host/status. The actual store handles TLS, exact metadata,
            # the one allowed CDN hop, byte limits and the approved digest.
            with patch.object(channel, "_get", observe):
                channel._download(SimpleNamespace(repo=repo, current=release), out, None, None, lambda _: None)
            method = "anonymous-store"
        except channel.Problem:
            require(trace and trace[-1]["host"] == channel.API and trace[-1]["status"] == 403
                    and trace[-1]["quota_exhausted"] and not out.tell(), "store-download-failed")
            method = "anonymous-browser-only"
            browser_copy(repo, pin, out)
        require(out.tell() == pin["size"], "size")
        out.seek(0)
        digest = hashlib.sha256()
        for chunk in iter(lambda: out.read(2**20), b""):
            digest.update(chunk)
        require(digest.hexdigest() == pin["sha256"], "hash")
    result.update(download_verified=True, method=method, anonymous_store_verified=method == "anonymous-store")


def run(stage, brand, folder, commit, token=None):
    group = catalog()[brand]
    manifest = {"localsend": LOCALSEND_PINS, "ghost-downloader": GHOST_DOWNLOADER_PINS,
                "readest": READEST_PINS}.get(brand, PINS)
    repo = group["repository"]
    file = folder / "report.json"
    if stage == "source":
        report = dict(schema=SCHEMA, brand=brand, commit=commit, manifest_sha256=manifest, repository=repo,
                      source_license=group["license"], scope=group["scope"], publisher_docs=group["publisher_docs"],
                      static_only=True, installed=False, launched=False, upgrade_tested=False, new_application_count=0,
                      binary_license_cleared=False, publisher_signature_verified=False, release_approved=False,
                      versions={k: {"pin": group[k], "source_verified": False, "download_verified": False,
                                    "anonymous_store_verified": False, "inspected": False} for k in LABELS})
    else:
        report = json.loads(file.read_bytes())
        require(report["brand"] == brand and report["commit"] == commit and report["manifest_sha256"] == manifest,
                "wrong-report")
    if brand == "ghost-downloader":
        report["source_review"] = group["source_review"]
    for label in LABELS:
        pin = group[label]
        result = report["versions"][label]
        require(result["pin"] == pin, "wrong-pin")
        try:
            if stage == "source":
                verify_source(repo, pin, token)
                result.update(source_verified=True, source_url=f"https://github.com/{repo}/tree/{pin['commit']}",
                              license_url=f"https://github.com/{repo}/blob/{pin['commit']}/{pin['license_file']}",
                              asset_url=public_asset(repo, pin))
            elif stage == "fetch" and result["source_verified"]:
                require(not token, "credential-in-fetch")
                fetch(repo, pin, folder / "packets" / (label + ".AppImage"), result)
            elif stage == "finish" and result["download_verified"]:
                raw = (folder / "inspection.json").read_bytes()
                require(len(raw) < 131072, "oversized-inspection")
                row = json.loads(raw)[label]
                require(row["sha256"] == pin["sha256"] and row["brand"] == brand, "inspection-identity")
                if row.get("inspected") is not True:
                    reason = row.get("reason", "")
                    raise Refused(reason if re.fullmatch("[a-zA-Z-]{1,50}", reason) else "unreadable-image")
                require(row["type"] == "AppImage-2" and row["architecture"] == "amd64"
                        and row["runtime_sandbox_verified"] is row["service_activity_verified"] is False
                        and row["startup_chain_verified"] is False and row["desktop"] and row["programs"]
                        and any(p["path"] == row["app_run"] for p in row["programs"]),
                        "incomplete-static-inspection")
                result.update(inspected=True, analysis={k: row[k] for k in (
                    "type", "architecture", "offset", "runtime_signals", "entries", "app_run", "desktop",
                    "programs", "service_or_sandbox_paths", "service_or_sandbox_count", "review_flags",
                    "sandbox", "runtime_sandbox_verified", "service_activity_verified", "startup_chain_verified")})
        except Refused as exc:
            result["error"] = str(exc)
        except Exception:
            # Never archive exceptions, URLs with queries or HTTP bodies.
            result["error"] = stage + "-unavailable"
    rows = list(report["versions"].values())
    report.update(stage=stage, pair_inspected=all(r["inspected"] for r in rows),
                  pair_anonymous_store_verified=all(r["anonymous_store_verified"] for r in rows))
    file.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n")
    if stage == "finish":
        require(report["pair_inspected"] and report["pair_anonymous_store_verified"], "pair-not-verified")


def main():
    env = os.environ
    ref = env.get("GITHUB_REF")
    require(env.get("GITHUB_ACTIONS") == "true" and env.get("RUNNER_ENVIRONMENT") == "github-hosted"
            and env.get("GITHUB_REPOSITORY") == "bzm2008/ming-os"
            and ref in (MAIN_REF, READEST_QA_REF)
            and re.fullmatch("[0-9a-f]{40}", env.get("GITHUB_SHA", "")) and os.geteuid() != 0, "wrong-runner")
    request = HERE / ("readest-request.json" if ref == READEST_QA_REF else "request.json")
    require(request.resolve(strict=True) == request and request.stat().st_size <= 1024, "bad-request")
    brands = select_for_ref(json.loads(request.read_bytes()), ref)
    if sys.argv[1:] == ["select"]:
        print("brands=" + json.dumps(brands))
        return
    stage, brand = sys.argv[1:]
    require(stage in ("source", "fetch", "finish") and brand in brands, "bad-stage")
    folder = Path(env["RUNNER_TEMP"]) / "portable27"
    require(folder.resolve(strict=True) == folder and folder.stat().st_uid == os.geteuid()
            and not folder.stat().st_mode & 0o077, "bad-work-area")
    run(stage, brand, folder, env["GITHUB_SHA"], env.pop("PORTABLE_METADATA_TOKEN", None))


if __name__ == "__main__":
    try:
        main()
    except Exception:
        sys.exit("Portable pair check incomplete. Inspect the sanitized review JSON.")
