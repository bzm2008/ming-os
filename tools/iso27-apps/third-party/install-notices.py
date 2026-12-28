#!/usr/bin/env python3
"""Copy verified third-party notice bytes into an isolated, already installed npm tree."""
import base64
import hashlib
import json
import os
from pathlib import Path
import sys

HERE = Path(__file__).resolve().parent
ALLOWED = frozenset(("LICENSE", "LICENSE.md", "LICENSE.repository", "NOTICE.upstream",
                     "UPSTREAM-PACKAGE.json", "NPM-PACKAGE.json"))


def require(condition, message):
    if not condition:
        raise ValueError(message)


def regular(path):
    return path.is_file() and not path.is_symlink() and path.resolve(strict=True) == path


def read_json(path):
    require(regular(path), "missing or linked regular manifest")
    return json.loads(path.read_bytes())


def isolated_stage(agent):
    require(agent.is_absolute() and agent.is_dir() and agent.resolve(strict=True) == agent
            and agent.parts[-4:] == ("data", "usr", "lib", "ming-tea"),
            "expected an isolated package staging directory ending in data/usr/lib/ming-tea")
    require((agent / "node_modules").is_dir() and not (agent / "node_modules").is_symlink(),
            "npm must be installed before supplying notices")


def path_below(parent, relative):
    pieces = relative.split("/")
    require(pieces and all(part and part not in (".", "..") for part in pieces)
            and not relative.startswith("/"), "invalid dependent path")
    path = parent.joinpath(*pieces)
    require(path.is_absolute(), "invalid dependent path")
    return path


def source_bytes(row):
    location = path_below(HERE, row["file"])
    require(regular(location), "missing pinned notice material")
    raw = location.read_bytes()
    require(raw and len(raw) == row["bytes"] and hashlib.sha256(raw).hexdigest() == row["sha256"],
            "notice material differs from the source inventory")
    return raw


def plan(agent):
    isolated_stage(agent)
    lock = read_json(agent / "package-lock.json")
    manifest = read_json(HERE / "manifest.json")
    require(lock["lockfileVersion"] == 3 and manifest["schema"] == 1, "unexpected manifest schema")
    rows = manifest["packages"]
    review = []
    locations = set()
    copies = []
    for row in rows:
        name, version, license = row["name"], row["version"], row["license_declared"]
        identity = "%s@%s" % (name, version)
        relative = row["lock_path"]
        require(relative.startswith("node_modules/") and relative not in locations,
                "invalid or repeated package location: " + identity)
        locations.add(relative)
        pinned = lock["packages"][relative]
        digest = row["integrity"]
        require(digest.startswith("sha512-") and len(base64.b64decode(digest[7:],validate=True)) == 64
                and row["tarball_verified_sha512"] is True and pinned["integrity"] == digest
                and pinned["version"] == version and pinned["license"] == license,
                "lock integrity/version/license differs: " + identity)
        official = pinned["resolved"].replace("https://registry.npmmirror.com/", "https://registry.npmjs.org/",1)
        require(official == row["npm_archive"] and official.startswith("https://registry.npmjs.org/"),
                "lock artifact differs: " + identity)
        package = path_below(agent, relative)
        require(package.is_dir() and package.resolve(strict=True) == package,
                "unexpected package symlink or directory: " + identity)
        installed = read_json(package / "package.json")
        require(installed["name"] == name and installed["version"] == version and installed["license"] == license,
                "installed package identity differs: " + identity)
        names = [item["destination"] for item in row["files"]]
        require(len(names) == len(set(names)) and set(names) <= ALLOWED,
                "invalid notice names: " + identity)
        if row["requires_review"] is True:
            require({"NOTICE.upstream","UPSTREAM-PACKAGE.json","NPM-PACKAGE.json"} <= set(names)
                    and not set(names).intersection({"LICENSE","LICENSE.md"}),
                    "an unresolved package must preserve its original declarations: " + identity)
            review.append(identity)
        else:
            require(row["requires_review"] is False and bool(set(names).intersection({"LICENSE","LICENSE.md"})),
                    "missing complete verified license text: " + identity)
        for item in row["files"]:
            dest = package / item["destination"]
            raw = source_bytes(item)
            if os.path.lexists(dest):
                require(regular(dest) and dest.read_bytes() == raw,
                        "refusing to replace different upstream notice: " + identity + "/" + dest.name)
            copies.append((dest,raw))
    require(len(rows)==manifest["counts"]["packages"]==16 and
            len(review)==manifest["counts"]["requires_review"]==2 and
            len(rows)-len(review)==manifest["counts"]["full_license_text_provided"]==14,
            "unexpected notice inventory coverage")
    return copies,review


def install(agent, check=False):
    copies,review = plan(agent)
    existing = sum(dest.exists() for dest,_ in copies)
    if check:
        require(existing==len(copies),"some expected notice material has not been installed")
    else:
        for dest,raw in copies:
            if dest.exists():
                continue
            with dest.open("xb") as output:
                output.write(raw)
                os.fchmod(output.fileno(),0o644)
        # Verify the complete set again without accepting an overwritten notice.
        copies, review = plan(agent)
        require(all(dest.exists() for dest,_ in copies),"notice readback incomplete")
    return dict(packages_checked=16,files=len(copies),files_added=0 if check else len(copies)-existing,
                full_license_text_provided=14,requires_review=review,public_release_authorized=False)


if __name__ == "__main__":
    try:
        require(len(sys.argv) in (2,3) and (len(sys.argv)==2 or sys.argv[2]=="--check"),
                "usage: install-notices.py ABSOLUTE_STAGING_AGENT [--check]")
        print(json.dumps(install(Path(sys.argv[1]),len(sys.argv)==3),sort_keys=True))
    except (OSError,ValueError,KeyError,TypeError) as error:
        raise SystemExit(str(error)) from None
