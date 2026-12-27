"""Root setup only for the new installed offline lab disk."""
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys

ROOT = Path("/usr/local/lib/ming-qa-catalog-vm")
APPS = ("deepin-movie", "deepin-calculator", "deepin-album", "deepin-screen-recorder")


def require(ok):
    if not ok:
        raise RuntimeError("lab setup rejected")


def inventory(content):
    result = {}
    for record in content.decode("utf-8").split("\n\n"):
        fields = dict(line.split(": ", 1) for line in record.splitlines()
                      if not line.startswith((" ", "\t")) and ": " in line)
        if fields.get("Status") == "install ok installed":
            result[(fields["Package"], fields["Architecture"])] = fields["Version"]
    return result


def safe_run(args, capture=False):
    return subprocess.run(args, check=True, timeout=240, stdin=subprocess.DEVNULL,
                          stdout=subprocess.PIPE if capture else subprocess.DEVNULL,
                          stderr=subprocess.DEVNULL, universal_newlines=True,
                          env=dict(os.environ, LC_ALL="C", DEBIAN_FRONTEND="noninteractive"))


def main():
    report = {"passed": False, "stage": "identity"}
    try:
        sha = sys.argv[1]
        build = json.loads(Path("/etc/ming-os-build.json").read_text())
        require(os.geteuid() == 0 and Path(__file__).resolve() == ROOT / "install.py"
                and re.fullmatch("[0-9a-f]{40}", sha)
                and build["source_commit"] == sha and build["profile"] == "vm-test"
                and build["release_eligible"] is False and build["architecture"] == "amd64"
                and Path("/sys/class/dmi/id/product_name").read_text().strip() == "MingQAWorkspace"
                and Path("/sys/class/dmi/id/sys_vendor").read_text().strip() == "QEMU"
                and Path("/etc/ming-ota-slot").read_text().strip() == "A"
                and set(os.listdir("/sys/class/net")) == {"lo"}
                and not Path("/run/live/medium").exists())
        status = Path("/var/lib/dpkg/status")
        before = inventory(status.read_bytes())
        manifest = json.loads((ROOT / "manifest.json").read_text())
        require(before == inventory((ROOT / "status").read_bytes()))
        report["stage"] = "bundle"
        expected = {}
        files = []
        for row in manifest:
            name, arch, version = row["name"], row["architecture"], row["version"]
            require(arch in ("amd64", "all") and not any(k[0] == name for k in before))
            path = ROOT / "packages" / row["filename"]
            require(path.resolve() == path and path.is_file() and path.stat().st_uid == 0
                    and hashlib.sha256(path.read_bytes()).hexdigest() == row["sha256"])
            fields = safe_run(["dpkg-deb", "--showformat=${Package}\t${Architecture}\t${Version}",
                               "--show", str(path)], True).stdout.split("\t")
            require(fields == [name, arch, version] and name not in expected)
            expected[name] = (arch, version)
            files.append(str(path))
        require(all(app in expected for app in APPS))
        args = ["apt-get", "--no-download", "--no-install-recommends", "--no-remove", "--no-upgrade"]
        report["stage"] = "simulate"
        plan = safe_run(args + ["--simulate", "install"] + files, True).stdout
        names = {line.split()[1].split(":")[0] for line in plan.splitlines() if line.startswith("Inst ")}
        require(names == set(expected) and not any(line.startswith("Remv ") for line in plan.splitlines()))
        report["stage"] = "install"
        safe_run(args + ["-y", "install"] + files)
        after = inventory(status.read_bytes())
        require(all(after.get(key) == value for key, value in before.items())
                and all(after.get((name, arch)) == ver for name, (arch, ver) in expected.items()))
        report.update(passed=True, stage="installed", retained_count=len(before), added_count=len(expected))
    except (OSError, ValueError, KeyError, RuntimeError, subprocess.SubprocessError) as error:
        report["error_type"] = type(error).__name__
    (ROOT / "install-result.json").write_text(json.dumps(report) + "\n")
    os.chmod(ROOT / "install-result.json", 0o644)


if __name__ == "__main__":
    main()
