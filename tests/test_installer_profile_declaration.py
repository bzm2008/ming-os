import pathlib
import re
import shutil
import subprocess
import tempfile
import unittest


ROOT = pathlib.Path(__file__).resolve().parents[1]
BASE = ROOT / "modules" / "01_base.sh"


class InstallerProfileDeclarationTests(unittest.TestCase):
    def test_managed_profile_directory_runs_under_bash_u(self):
        source = BASE.read_text(encoding="utf-8")
        identity = source.split(
            "cat > /usr/local/sbin/ming-fix-installed-identity", 1
        )[1].split("\nMINGIDENTITY", 1)[0]
        match = re.search(
            r"copy_managed_profile_directory\(\) \{.*?\n\}", identity, re.S
        )
        self.assertIsNotNone(match, "fixer heredoc function was not found")
        function = match.group(0)
        bash = shutil.which("bash")
        self.assertIsNotNone(bash, "bash is required for this regression test")

        harness = f"""\
set -u
profile_source_is_safe() {{ return 0; }}
is_managed_profile_file() {{ return 0; }}
copy_profile_file() {{ return 0; }}
{function}
root="$(mktemp -d)"
trap 'rm -rf "$root"' EXIT
mkdir -p "$root/Desktop"
printf '%s\\n' '[Desktop Entry]' > "$root/Desktop/ming.desktop"
copy_managed_profile_directory "$root" Desktop
printf 'REGRESSION_OK\\n'
"""
        result = subprocess.run(
            [bash, "-u", "-c", harness],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True,
            check=False,
        )
        self.assertEqual(
            0,
            result.returncode,
            result.stdout + result.stderr,
        )
        self.assertIn("REGRESSION_OK", result.stdout)
        self.assertNotIn("unbound variable", result.stderr)


if __name__ == "__main__":
    unittest.main()
