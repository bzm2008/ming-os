"""Read-only publisher media preflight; no installation, execution or license acceptance."""
from pathlib import Path
import argparse, hashlib, json, os, re, subprocess, sys, tempfile

def cmd(*args):
    return subprocess.check_output(args, text=True)

def hash_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(4 * 1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()

def download(url, target, maxbytes, timeout):
    # Never pass through non-TLS protocol or allow unexpected redirects.
    subprocess.run(["curl", "--fail", "--silent", "--show-error", "--proto", "=https", "--tlsv1.2",
                    "--connect-timeout", "20", "--max-time", str(timeout), "--max-filesize", str(maxbytes),
                    "--output", str(target), url], check=True)

def main():
    a = argparse.ArgumentParser()
    a.add_argument("output", type=Path)
    args = a.parse_args()
    cfg = json.loads(Path(__file__).with_name("media.json").read_text())
    if cfg["stage"] != "media-preflight-only-no-install":
        raise RuntimeError("this code supports the read-only preflight only")
    if os.environ.get("GITHUB_REPOSITORY") != "bzm2008/ming-os" or os.environ.get("GITHUB_REF") != "refs/heads/dot/ming27-windows-benchmark":
        raise RuntimeError("wrong repository/branch")
    args.output.mkdir(parents=True, exist_ok=True)
    w = cfg["windows"]
    receipt = {"stage": cfg["stage"], "name": w["name"], "expected_sha256": w["sha256"],
               "expected_size_bytes": w["size_bytes"], "license_accepted": False, "guest_started": False,
               "host": cmd("lscpu"), "host_disk": cmd("df", "-B1", str(args.output))}
    def write():
        (args.output / "receipt.json").write_text(json.dumps(receipt, indent=2)+"\n")
    write()
    with tempfile.TemporaryDirectory(prefix="ltcs-media-preflight-", dir=str(args.output.parent)) as t:
        tmp = Path(t)
        sha_doc = tmp / "publisher-checksums.pdf"
        download(w["publisher_digest_document"], sha_doc, 256000, 60)
        receipt["publisher_digest_document_sha256"] = hash_file(sha_doc)
        if receipt["publisher_digest_document_sha256"] != w["publisher_digest_document_sha256"]:
            raise RuntimeError("publisher document changed")
        text = cmd("pdftotext", "-layout", str(sha_doc), "-")
        if not re.search(r"Enterprise L[ST]{2}C 2021 Eval EN-US DVD9", text) or w["sha256"].upper() not in text:
            raise RuntimeError("issuer document mismatch")
        receipt["publisher_document_match"] = True
        write()
        iso = tmp / "ltcs-eval.iso"
        download(w["source"], iso, w["size_bytes"], 1800)
        receipt["actual_size_bytes"] = iso.stat().st_size
        receipt["actual_sha256"] = hash_file(iso)
        write()
        if receipt["actual_size_bytes"] != w["size_bytes"] or receipt["actual_sha256"] != w["sha256"]:
            raise RuntimeError("strict publisher media hash mismatch")
        receipt["media_verified"] = True
        write()
        listing = cmd("7z", "l", "-slt", str(iso))
        paths = [line.removeprefix("Path = ") for line in listing.splitlines() if line.startswith("Path = ")]
        candidates = [p for p in paths if re.search(r"(?i)(?:license|eula|terms|eval)(?:[/\\]|[^/\\]*\.(?:rtf|txt|html?))", p)
                      and p.lower().endswith((".rtf",".txt",".htm",".html"))]
        relevant = [p for p in candidates if "en-us" in p.lower() and ("eval" in p.lower() or "enterprises" in p.lower())]
        if not relevant:
            relevant = [p for p in candidates if "en-us" in p.lower()]
        receipt["license_candidates"] = [{"path": p} for p in candidates if len(p) < 400]
        receipt["relevant_license_hashes"] = []
        for p in relevant:
            if len(p) > 400 or ".." in Path(p).parts:
                raise RuntimeError("unexpected archive path")
            raw = subprocess.check_output(["7z", "x", "-so", str(iso), p], stderr=subprocess.DEVNULL)
            if not 0 < len(raw) < 1000000:
                raise RuntimeError("unexpected EULA size")
            receipt["relevant_license_hashes"].append({"path":p,"size_bytes":len(raw),"sha256":hashlib.sha256(raw).hexdigest()})
        write()
        if not relevant:
            raise RuntimeError("no English evaluation license path on original ISO")
        receipt["complete"] = True
        write()
    print("Publisher media and license receipt verified; no installation or terms acceptance.")
if __name__ == "__main__":
    main()
