#!/usr/bin/env python3
"""Inspect the three publicly offered amd64 DEBs in an unprivileged CI job.

Network opt-in via direct invocation. Does not install, execute, extract to the
host, publish packages, follow redirects, or update the trusted Store catalog.
Only archive the JSON report. Review changed releases before updating pins.
"""
import argparse
import datetime
import hashlib
import json
import os
import pathlib
import re
import runpy
import subprocess
import tempfile
import time
import urllib.error
import urllib.request
import urllib.parse

CATALOG = pathlib.Path(__file__).resolve().parents[3] / "assets/ming-store-catalog/vendor-official.json"
# Sources checked 2026-12-27. Keep the audit inputs independent of the catalog.
# QQ: https://im.qq.com/index/#/linux uses the Linux.x64DownloadUrl.deb field in
# https://qq-web.cdn-go.cn/im.qq.com_new/latest/rainbow/pcConfig.json and issues
# a short-lived query per download. Never log or persist it in a CI artifact.
# Tencent Meeting link from the download page's web-service/query-download-info
# for channel 0300000000, linux, x86_64, decorators=["deb"]. MD5 is informational.
SOURCES = {
    "wechat": ("wechat", "https://dldir1v6.qq.com/weixin/Universal/Linux/WeChatLinux_x86_64.deb"),
    "qq": ("linuxqq", "https://qqdl.gtimg.cn/qqfile/QQNTV2/9.9.38/release/1f13231a/"
           "QQ_3.2.36_261216_amd64_01.deb"),
    "tencent-meeting": ("wemeet", "https://updatecdn.meeting.qq.com/cos/72e0e0023e1d1e6d4123fba28821aea1/"
                        "TencentMeeting_0300000000_3.26.10.401_x86_64_default.publish.officialwebsite.deb"),
}
LIMIT = 400 * 1024**2


def fetch(app, url, dest):
    # Exercise the exact vendor transport used on installed systems.
    core = runpy.run_path(str(CATALOG.parents[1] / "ming-store-core.py"))
    opener = core["vendor_opener"](app)
    req = urllib.request.Request(url, headers={"User-Agent": "Ming-Store/1"})
    start = time.monotonic()
    digest = hashlib.sha256()
    with opener(req, timeout=30) as source, dest.open("xb") as out:
        final = urllib.parse.urlsplit(source.geturl())
        if (source.status != 200 or final._replace(query="").geturl() != url
                or bool(final.query) != (app == "qq")):
            raise ValueError("unexpected_response")
        size = int(source.headers.get("Content-Length", 0))
        if not (0 < size <= LIMIT):
            raise ValueError("unbounded_download")
        for chunk in iter(lambda: source.read(256 * 1024), b""):
            if out.tell() + len(chunk) > size or time.monotonic() > start + 300:
                raise ValueError("transfer_limit")
            if out.tell() == 0 and not chunk.startswith(b"!<arch>\n"):
                raise ValueError("not_deb")
            digest.update(chunk)
            out.write(chunk)
        if out.tell() != size:
            raise ValueError("truncated_download")
    return {"sha256": digest.hexdigest(), "download_size": size}


def inspect(path):
    def dpkg(*args):
        return subprocess.run(["dpkg-deb", *args], env=dict(os.environ, LC_ALL="C"),
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=120,
                              check=True).stdout.decode("utf-8", "replace")

    fields = dict(line.split(": ", 1) for line in dpkg(
        "--field", str(path), "Package", "Version", "Architecture", "Depends", "Pre-Depends",
        "Installed-Size").splitlines() if ": " in line and not line.startswith(" "))
    listing = dpkg("--contents", str(path))
    desktop_ids = sorted(set(re.findall(
        r"\s\./usr/share/applications/([A-Za-z0-9_.+-]+\.desktop)$", listing, re.M)))
    return {"fields": fields, "desktop_ids": desktop_ids}


def matches(item, report):
    fields = report["fields"]
    return (report["url"] == item.get("download_url")
            and report["sha256"] == item["identity"].get("sha256")
            and report["download_size"] == item.get("download_size")
            and fields.get("Package") == item["package_name"]
            and fields.get("Version") == item.get("version")
            and fields.get("Architecture") == "amd64"
            and bool(set(report["desktop_ids"]).intersection(item.get("desktop_ids", []))))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=pathlib.Path)
    parser.add_argument("--app", choices=SOURCES, action="append")
    parser.add_argument("--require-pins", action="store_true",
                        help="also fail if a probed package does not match the shipped catalog")
    args = parser.parse_args()
    if os.geteuid() == 0:
        parser.error("use an unprivileged disposable Linux CI worker")
    catalog = {entry["app_id"]: entry for entry in json.loads(CATALOG.read_text())["applications"]}
    results = {}
    report = {"schema": "ming.store.vendor-probe.v1", "results": results,
              "utc": datetime.datetime.now(datetime.timezone.utc).isoformat(),
              "proof": "HTTPS and computed SHA256 only. No publisher signature, install or runtime test."}
    args.output.parent.mkdir(parents=True, exist_ok=True)
    for app in dict.fromkeys(args.app or SOURCES):
        package, url = SOURCES[app]
        row = results[app] = {"url": url, "ok": False}
        try:
            with tempfile.TemporaryDirectory(prefix="vendor27-") as directory:
                path = pathlib.Path(directory) / "candidate.deb"
                for attempt in range(1, 4):
                    row["attempts"] = attempt
                    try:
                        row.update(fetch(app, url, path))
                        break
                    except OSError as exc:
                        if attempt == 3 or getattr(exc, "code", None) in (401, 403, 404):
                            raise
                        path.unlink(missing_ok=True)
                        time.sleep(attempt)
                row.update(inspect(path))
                if row["fields"].get("Package") != package or row["fields"].get("Architecture") != "amd64":
                    raise ValueError("identity_mismatch")
                row["catalog_match"] = matches(catalog[app], row)
                row["ok"] = bool(row["desktop_ids"]) and (not args.require_pins or row["catalog_match"])
        except urllib.error.HTTPError as exc:
            row["error"] = "http_%d" % exc.code
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
            row["error"] = type(exc).__name__
        args.output.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n")
        print(app, json.dumps(row, ensure_ascii=False), flush=True)
    return int(not all(row["ok"] for row in results.values()))


if __name__ == "__main__":
    raise SystemExit(main())
