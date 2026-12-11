#!/usr/bin/env python3
"""Test the real deployed client's schema and staging identity functions with jq."""
import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile

module = Path(sys.argv[1]).read_text()
client = module.split("<< 'OTACLI'\n", 1)[1].split("\nOTACLI", 1)[0]
names = ("validate_ota_manifest_schema", "manifest_apply_identity", "ota_release_key")
functions = "\n".join(re.search(rf"(?ms)^{name}\(\) \{{\n.*?^\}}", client)[0] for name in names)
base = {"available": True, "has_update": True, "update_type": "patch", "version": "26.4.3"}
with tempfile.TemporaryDirectory() as temp:
    path = Path(temp) / "manifest.json"
    for fields, expected in [({}, True), ({"ready": True}, True), ({"ready": False}, False),
                             ({"ready": "false"}, None), ({"ready": None}, None)]:
        path.write_text(json.dumps(base | fields))
        result = subprocess.run(["bash", "-eu", "-c", functions +
                                 '\nvalidate_ota_manifest_schema "$1" && manifest_apply_identity "$1"',
                                 "ota-gate", str(path)], check=False, capture_output=True, text=True, timeout=5)
        if expected is None:
            assert result.returncode != 0, "schema accepted a non-boolean readiness flag"
        else:
            assert result.returncode == 0, result.stderr
            assert json.loads(result.stdout)["ready"] is expected, f"wrong signed readiness on {fields}"
print("MING_QA_OTA_READY explicit_false_preserved=true cases=5 scope=functional_jq")
