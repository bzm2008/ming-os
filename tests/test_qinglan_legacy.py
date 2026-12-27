"""Offline transition fixtures must not permit passwordless sign-in after rollback."""
import ast
from pathlib import Path
import subprocess

ROOT = Path(__file__).resolve().parents[1]
CODE = (ROOT/"tools/vm27/transition.py").read_text()
SCRIPTS = {node.targets[0].id:node.value.value for node in ast.parse(CODE).body
           if isinstance(node,ast.Assign) and isinstance(node.value,ast.Constant)}


def test_legacy_fixture_and_watcher():
    for k in ('DRIVER', 'OBSERVER', 'RETURN_CHECK'):
        subprocess.run(['bash','-n'], input=SCRIPTS[k].encode(),check=True)
    assert 'After=ming-autologin-setup.service' in SCRIPTS['UNIT']
    assert 'ConditionKernelCommandLine=boot=live' in SCRIPTS['DRIVER']
    assert 'gpasswd -d' in SCRIPTS['DRIVER'] and 'chpasswd' in SCRIPTS['DRIVER']
    assert 'assert not users.intersection' in CODE
    assert 'upgrade-welcome' not in CODE
    assert "no_welcome(vm,'upgraded')" in CODE and "no_welcome(vm,'confirmed-return')" in CODE
    assert 'PREVIOUS_OOBE_OPEN' in CODE
