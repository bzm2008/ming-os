"""Root setup only for the new installed offline lab disk."""
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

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



APT_ERRORS = {
    "unmet_dependencies": r"unmet dependencies|depends:.*but|held broken packages",
    "package_not_found": r"unable to locate package|no installation candidate|version .* was not found",
    "unsupported_local_file": r"unsupported file|could not open file|invalid archive|not a debian format archive",
    "download_disabled": r"unable to fetch|failed to fetch|download is disabled",
    "lock_unavailable": r"could not get lock|unable to acquire.*lock|another process using it",
    "solver_conflict": r"conflicts:|breaks:|pkgproblemresolver|unable to correct problems",
    "held_or_downgrade": r"held packages|downgraded|downgrade",
    "permission_or_directory": r"permission denied|no such file or directory|directory .* missing",
    "authentication_rejected": r"unauthenticated|not signed|signature.*invalid",
    "dpkg_error": r"dpkg.*error|sub-process.*error|dpkg was interrupted",
    "configuration_error": r"configuration file|malformed entry|conflicting values",
}


def apt_run(args, report, simulate):
    verb = "simulate" if simulate else "install"
    mode = ["--simulate"] if simulate else ["-y"]
    result = subprocess.run(
        args[:1] + mode + args[1:], stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True,
        timeout=240,
        env=dict(os.environ, LC_ALL="C", DEBIAN_FRONTEND="noninteractive"),
    )
    # Store no command output, package-maintainer output or arbitrary strings.
    message = (result.stdout + "\n" + result.stderr).lower()
    report[verb + "_exit_code"] = result.returncode
    report[verb + "_error_categories"] = [
        name for name, pattern in APT_ERRORS.items() if re.search(pattern, message)
    ]
    if result.returncode != 0:
        if not report[verb + "_error_categories"]:
            report[verb + "_error_categories"] = ["other_apt_error"]
        raise RuntimeError("offline apt failed")
    return result.stdout


def verify_plan(plan, expected, before, report):
    installs = {}
    malformed = 0
    for line in plan.splitlines():
        if not line.startswith("Inst "):
            continue
        # APT emits Inst <name> [old] (<candidate> ... [architecture]).
        match = re.match(r"^Inst ([a-z0-9][a-z0-9+.-]*)(?::[a-z0-9-]+)?(?: \[[^]]+\])? \(([^ ]+)", line)
        if match is None or match.group(1) in installs:
            malformed += 1
            continue
        installs[match.group(1)] = match.group(2).rstrip(")")
    installed_names = {name for name, _arch in before}
    report.update(
        expected_new_packages=len(expected),
        planned_new_packages=len(installs),
        planned_missing_packages=len(set(expected) - set(installs)),
        planned_unexpected_packages=len(set(installs) - set(expected)),
        planned_existing_packages=len(set(installs) & installed_names),
        planned_wrong_versions=sum(installs[name] != expected[name][1] for name in set(installs) & set(expected)),
        planned_removals=sum(line.startswith("Remv ") for line in plan.splitlines()),
        planned_malformed_installs=malformed,
    )
    require(all(report[key] == 0 for key in (
        "planned_missing_packages", "planned_unexpected_packages", "planned_existing_packages",
        "planned_wrong_versions", "planned_removals", "planned_malformed_installs",
    )))
    report["plan_exact"] = True


def offline_apt(files, expected, before, report):
    # No index from the installed OS can participate. The verified absolute
    # .deb files provide the candidates, and the real installed dpkg status
    # remains the authoritative state. APT may copy a local file to its cache;
    # the private VM has no network and the source and list directories are empty.
    with tempfile.TemporaryDirectory(prefix="ming-qa-catalog-apt-") as temporary:
        root = Path(temporary)
        root.chmod(0o755)
        for directory in ("sources", "lists", "archives", "preferences"):
            (root / directory).mkdir(mode=0o755)
        (root / "empty.list").touch()
        (root / "empty.pref").touch()
        args = ["apt-get", "--no-install-recommends", "--no-remove", "--no-upgrade",
                "-o", "Dir::Etc::sourcelist=" + str(root / "empty.list"),
                "-o", "Dir::Etc::sourceparts=" + str(root / "sources"),
                "-o", "Dir::Etc::preferences=" + str(root / "empty.pref"),
                "-o", "Dir::Etc::preferencesparts=" + str(root / "preferences"),
                "-o", "Dir::State::lists=" + str(root / "lists"),
                "-o", "Dir::State::status=/var/lib/dpkg/status",
                "-o", "Dir::Cache::archives=" + str(root / "archives"),
                "-o", "Dir::Cache::pkgcache=", "-o", "Dir::Cache::srcpkgcache=",
                "-o", "Acquire::AllowInsecureRepositories=false",
                "-o", "APT::Get::AllowUnauthenticated=false",
                "-o", "APT::Get::AllowDowngrades=false",
                "-o", "APT::Get::AllowChangeHeldPackages=false",
                "install"] + files
        report["stage"] = "simulate"
        plan = apt_run(args, report, True)
        verify_plan(plan, expected, before, report)
        report["stage"] = "install"
        apt_run(args, report, False)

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
        offline_apt(files, expected, before, report)
        after = inventory(status.read_bytes())
        report["actual_existing_changed"] = sum(after.get(key) != version for key, version in before.items())
        report["actual_new_packages"] = len(set(after) - set(before))
        report["actual_expected_missing"] = sum(
            after.get((name, arch)) != ver for name, (arch, ver) in expected.items()
        )
        require(report["actual_existing_changed"] == 0
                and report["actual_new_packages"] == len(expected)
                and report["actual_expected_missing"] == 0)
        report.update(passed=True, stage="installed", retained_count=len(before), added_count=len(expected))
    except (OSError, ValueError, KeyError, RuntimeError, subprocess.SubprocessError) as error:
        report["error_type"] = type(error).__name__
    (ROOT / "install-result.json").write_text(json.dumps(report) + "\n")
    os.chmod(ROOT / "install-result.json", 0o644)


if __name__ == "__main__":
    main()
