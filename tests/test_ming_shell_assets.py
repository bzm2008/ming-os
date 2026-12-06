import re
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
ASSETS = ROOT / "assets"
MODULES = ROOT / "modules"


def test_ming_argparse_is_required_and_installed():
    helper = ASSETS / "ming_argparse.py"
    assert helper.is_file() and helper.stat().st_size > 0

    desktop = (MODULES / "03_desktop.sh").read_text(encoding="utf-8")
    components = re.search(r"^install_ming_shell_components\(\) \{\n(.*?)^\}", desktop, re.M | re.S)
    assert components
    body = components[1]
    required = re.search(r"^\s*for asset in ([^;]+); do\n\s*if \[\[ ! -s \"\$\{asset_dir\}/\$\{asset\}\" \]\]", body, re.M)
    assert required and helper.name in required[1].split()
    installs = {line.strip() for line in body.splitlines()}
    assert 'install -m 0644 "${asset_dir}/ming_argparse.py" /usr/local/bin/ming_argparse.py' in installs
    assert 'install -m 0644 "${asset_dir}/ming_argparse.py" /usr/local/sbin/ming_argparse.py' in installs
    assert 'install -m 0644 "${asset_dir}/ming_argparse.py" "${lib_dir}/ming_argparse.py"' in installs


def test_ming_argparse_consumers_have_image_install_rules():
    sources = set()
    sbin_installs = set()
    for module in MODULES.glob("*.sh"):
        script = module.read_text(encoding="utf-8").replace("\\\n", " ")
        for rule in re.finditer(r'^[ \t]*install -m 0\d{3} "?([^"\s]+)"?[ \t]+"?([^"\s]+)', script, re.M):
            install, target = rule.groups()
            assets = []
            variable = re.fullmatch(r"\$\{(\w+)\}", install)
            if install.startswith(("${asset_dir}/", "/tmp/ming-build/assets/")):
                assets = [Path(install).name]
            elif variable:
                assets = re.findall(
                    rf'^\s*local {variable[1]}="?/tmp/ming-build/assets/([^"\s]+)', script, re.M,
                )
            sources.update(assets)
            targets = [target]
            if target == "${target}":
                loop = re.search(r"^[ \t]*for target in ([^\n;]+); do\n$", script[:rule.start()], re.M)
                targets = loop[1].split() if loop else []
            sbin_installs.update((asset, dest) for asset in assets for dest in targets if dest.startswith("/usr/local/sbin/"))

    consumers = {
        path.name for path in ASSETS.rglob("*.py")
        if re.search(r"^\s*from ming_argparse import\b", path.read_text(encoding="utf-8"), re.M)
    }
    assert consumers
    missing = consumers - sources
    assert not missing, f"Missing image install rules: {sorted(missing)}"

    required_sbin = {
        (f"{name}.py", f"/usr/local/sbin/{name}") for name in (
            "ming-account-control", "ming-install-mode", "ming-installer-verify", "ming-performance-policy",
            "ming-package-installer", "ming-security-control", "ming-ota-ab",
        )
    }
    covered_sbin = {(asset, dest) for asset, dest in sbin_installs if asset in consumers}
    missing = required_sbin - covered_sbin
    assert not missing, f"Missing sbin consumer install rules: {sorted(missing)}"
