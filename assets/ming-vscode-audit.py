#!/usr/bin/env python3
"""Isolated amd64 VS Code official index auditor; never adds or installs repositories."""
import argparse
import datetime as dt
import email.utils
import gzip
import hashlib
import io
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
from urllib.request import build_opener, HTTPRedirectHandler

BASE = "https://packages.microsoft.com/repos/code/"
KEY = Path(__file__).with_name("ming-vscode-official.asc")
KEY_HASH = "2fa9c05d591a1582a9aba276272478c262e95ad00acf60eaee1644d93941e3c6"
FINGERPRINT = "BC528686B50D79E339D3721CEB3E94ADBE1229CF"
INDEX = "main/binary-amd64/Packages.gz"
SIZE_CAP = 300 * 1024 * 1024
SHA = re.compile(r"[a-f0-9]{64}\Z")
VERSION = re.compile(r"\d+\.\d+\.\d+-\d+\Z")


class AuditError(Exception):
    pass


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        raise AuditError("拒绝软件包来源重定向。")


def open_https(path):
    return build_opener(NoRedirect()).open(BASE + path, timeout=15)


def read_https(path, cap, expected=None):
    with open_https(path) as response:
        data = response.read(cap + 1)
    if len(data) > cap or (expected is not None and len(data) != expected):
        raise AuditError("文件大小与索引不符。")
    return data


def fields(doc):
    return {f[0]: f[1].strip() for line in doc.splitlines()
            if not line.startswith((" ", "\t")) and ":" in line
            for f in (line.split(":", 1),)}


def release_index(release, now):
    info = fields(release)
    try:
        issued = email.utils.parsedate_to_datetime(info.get("Date", ""))
        expires = (email.utils.parsedate_to_datetime(info["Valid-Until"])
                   if info.get("Valid-Until") else None)
        if (now - issued > dt.timedelta(days=14) or issued - now > dt.timedelta(minutes=10)
                or (expires is not None and now > expires)):
            raise AuditError("签名的软件包索引已过期或日期异常。")
    except (TypeError, ValueError) as error:
        raise AuditError("发布索引缺少有效日期。") from error
    if info.get("Suite") != "stable" or "amd64" not in info.get("Architectures", "").split():
        raise AuditError("不是预期的 stable/amd64 发布索引。")
    section = re.search(r"^SHA256:\s*\n((?:[ \t]+[^\n]+\n)+)", release, re.M)
    if section is None:
        raise AuditError("发布索引不含 SHA-256 校验段。")
    matches = []
    for line in section[1].splitlines():
        parts = line.split()
        if len(parts) == 3 and parts[2] == INDEX:
            matches.append(parts)
    if len(matches) != 1 or not SHA.fullmatch(matches[0][0]) or not matches[0][1].isdigit():
        raise AuditError("无法核实 amd64 软件包索引的身份。")
    return matches[0][0], int(matches[0][1])


def package_listing(index, digest):
    if hashlib.sha256(index).hexdigest() != digest:
        raise AuditError("软件包索引 SHA-256 校验失败。")
    with gzip.GzipFile(fileobj=io.BytesIO(index)) as handle:
        raw = handle.read(8 * 1024 * 1024 + 1)
    if len(raw) > 8 * 1024 * 1024:
        raise AuditError("软件包索引太大。")
    manifests = []
    for paragraph in raw.decode().split("\n\n"):
        item = fields(paragraph)
        if item.get("Package") != "code" or item.get("Architecture") != "amd64":
            continue
        version = item.get("Version", "")
        if not VERSION.fullmatch(version):
            continue
        path = "pool/main/c/code/code_" + version + "_amd64.deb"
        size, installed = item.get("Size", ""), item.get("Installed-Size", "")
        if (item.get("Filename") != path or not SHA.fullmatch(item.get("SHA256", ""))
                or not size.isdigit() or not installed.isdigit()):
            raise AuditError("软件包记录与允许的签名渠道不符。")
        rank = tuple(map(int, re.split("[.-]", version)))
        manifests.append((rank, {"package": "code", "version": version, "architecture": "amd64",
                                 "url": BASE + path, "sha256": item["SHA256"], "download_bytes": int(size),
                                 "installed_kib": int(installed)}))
    if not manifests:
        raise AuditError("未发现符合规则的 VS Code amd64 正式版。")
    ranked = sorted(manifests, key=lambda row: row[0], reverse=True)
    if len(ranked) > 1 and ranked[0][0] == ranked[1][0]:
        raise AuditError("最高版本记录不唯一，未选择下载。")
    return ranked[0][1]


def audit():
    with tempfile.TemporaryDirectory(prefix="ming-vscode-audit-") as tmp:
        tmp = Path(tmp)
        inrelease = tmp / "InRelease"
        key = tmp / "microsoft.asc"
        release = tmp / "Release"
        raw_key = KEY.read_bytes()
        if hashlib.sha256(raw_key).hexdigest() != KEY_HASH:
            raise AuditError("内置微软签名公钥校验失败。")
        key.write_bytes(raw_key)
        inrelease.write_bytes(read_https("dists/stable/InRelease", 1024 * 1024))
        proc = subprocess.run(
            ["/usr/bin/sqv", "--keyring", str(key), "--cleartext", "--output",
             str(release), str(inrelease)], timeout=12, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, universal_newlines=True)
        if proc.returncode or FINGERPRINT not in proc.stdout.splitlines():
            raise AuditError("微软发布索引不能通过固定公钥验签。")
        digest, size = release_index(release.read_text(), dt.datetime.now(dt.timezone.utc))
        index = read_https("dists/stable/" + INDEX, 2 * 1024 * 1024, size)
        return package_listing(index, digest)


def download(item, output):
    size = item["download_bytes"]
    if not 0 < size <= SIZE_CAP:
        raise AuditError("软件包超过 300 MiB 验收上限。")
    name = item["url"].rsplit("/", maxsplit=1)[-1]
    dest = output / name
    if dest.exists() or dest.is_symlink():
        raise AuditError("目标文件已存在，不覆盖。")
    handle, path = tempfile.mkstemp(prefix=".vscode-", dir=output)
    path = Path(path)
    try:
        hasher, total = hashlib.sha256(), 0
        with os.fdopen(handle, "wb") as artifact, open_https(item["url"][len(BASE):]) as response:
            while True:
                chunk = response.read(1024 * 1024)
                if not chunk:
                    break
                total += len(chunk)
                if total > size:
                    raise AuditError("软件包比签名索引声明的大小更大。")
                hasher.update(chunk)
                artifact.write(chunk)
        if total != size or hasher.hexdigest() != item["sha256"]:
            raise AuditError("软件包大小或 SHA-256 校验失败。")
        for field in ("Package", "Version", "Architecture"):
            value = subprocess.check_output(["/usr/bin/dpkg-deb", "-f", str(path), field],
                                            timeout=15, universal_newlines=True).strip()
            if value != item[field.lower()]:
                raise AuditError("DEB 元数据与签名索引不一致。")
        # Link only, so a concurrent creation of the output path is never overwritten.
        os.link(path, dest)
        return dest
    finally:
        path.unlink()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--download-to", type=Path, help="显式下载到已存在的目录；不安装")
    args = parser.parse_args()
    try:
        if os.geteuid() == 0:
            raise AuditError("请用普通账户运行审计，不需要系统权限。")
        result = audit()
        if args.download_to:
            result["local_verified_package"] = str(download(result, args.download_to))
        print(json.dumps(result, ensure_ascii=False))
        return 0
    except (AuditError, OSError, ValueError, subprocess.SubprocessError) as error:
        print(json.dumps({"error": str(error)}, ensure_ascii=False))
        return 2


if __name__ == "__main__":
    sys.exit(main())
