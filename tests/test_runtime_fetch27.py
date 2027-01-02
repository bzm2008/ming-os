"""Exercise only the download retry state machine with simulated package output."""
from pathlib import Path
import subprocess

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize("problem,stop_after,expected,installs", [
    ("Broken pipe",1,0,1),
    ("Connection timed out",3,1,0),
    ("Hash Sum mismatch",1,1,0),
    ("Broken pipe; invalid signature",1,1,0),
    ("Certificate verification failed",1,1,0),
    ("unmet dependencies",1,1,0),
    ("",0,0,1)])
def test_retry_only_transient_fetches(tmp_path,problem,stop_after,expected,installs):
    source = (ROOT/"tools/iso27-apps/install").read_text()
    routine = source[source.index("fetch_runtime_libraries()"):source.index("\nfetch_runtime_libraries ca-certificates")]
    assert "--allow-unauthenticated" not in routine and "--fix-missing" not in routine
    command = (r'''set -euo pipefail
work=$1
message=$2
failures=$3
mock_pause() { :; }
mock_apt() {
    printf '%s\n' "$*" >>"$work/calls"
    if [[ "$*" == *--download-only* ]] && (( $(wc -l < "$work/calls")<=failures )); then
        printf '%s\n' "$message"
        return 100
    fi
}
''' + routine.replace("apt-get ", "mock_apt ").replace("sleep ", "mock_pause ") +
               '\nfetch_runtime_libraries liba libb\n')
    result = subprocess.run(["bash","-c",command,"mock",str(tmp_path),problem,str(stop_after)],
                            stdout=subprocess.PIPE,stderr=subprocess.PIPE,timeout=6)
    calls = (tmp_path/"calls").read_text().splitlines()
    assert result.returncode == expected
    assert all(line.endswith("install liba libb") for line in calls)
    assert sum("--no-download" in line for line in calls) == installs
    assert sum("--download-only" in line for line in calls) == (stop_after+1 if installs else stop_after)
