import json
import os
import subprocess

from test_ming_agent_pi_config import ROOT


def test_local_pi_installation(tmp_path):
    cli = ROOT / "node_modules/.bin/pi"
    assert cli.is_file(), "Pi is missing. Run npm install in apps/ming-agent."
    assert cli.resolve().is_relative_to(ROOT / "node_modules")
    package = json.loads((ROOT / "package.json").read_text())
    expected_version = package["dependencies"]["@earendil-works/pi-coding-agent"]
    result = subprocess.run(
        [str(ROOT / "bin/pi"), "--version"],
        cwd=ROOT,
        env={**os.environ, "MING_AGENT_STATE_DIR": str(tmp_path / "state")},
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == expected_version
