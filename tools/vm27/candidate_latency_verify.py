"""Offline check for per-tier candidate latency artifacts. Exit 1 on miss or uncertainty.

python3 -B tools/vm27/candidate_latency_verify.py PIN PATH-2048 PATH-4096
Use the pin retained at measurement time. Do not pool the two memory tiers.
"""
import hashlib
import json
from pathlib import Path
import re
import sys

from PIL import Image

import candidate_latency as lab
from update_fixture import require


def read(folder, name):
    return json.loads((folder/name).read_bytes())


def verify(folder, sha, digest, memory):
    build = read(folder, 'build.json')
    result = read(folder, 'candidate-latency.json')
    require(build['source_commit'] == result['source_commit'] == sha and
            build['iso_sha256'] == result['iso_sha256'] == digest and
            build['build_id'] == result['build_id'] and
            re.fullmatch('2700-rc3-'+sha[:12]+r'-[0-9]{8}T[0-9]{6}Z', build['build_id']) and
            re.fullmatch(r'[a-f0-9]{40}', sha) and re.fullmatch(r'[a-f0-9]{64}', digest) and
            build['version'] == '27.0.0-rc.3' and build['architecture'] == 'amd64' and
            build['profile'] == 'beta-candidate' and build['release_eligible'] is True and
            result['memory_mib'] == memory and result['schema'] == 3, 'mismatched candidate')
    for phase in ('live', 'installed', 'performance'):
        media = read(folder, phase + '-media.json')
        require(media['firmware'] == 'bios' and media['network'] == 'none' and
                media['memory_mib'] == memory and media['phase'] == phase, 'invalid VM')
        if phase != 'live':
            require(media['drives'] == [dict(name='disposable.qcow2', type='qcow2', readonly=False)],
                    'expected isolated installed system')
    require(result.get('passed') is True and result['first_shutdown']['guest_shutdown'] is True
            and result['committed_network'] is True and result['guest_stage'] == 'complete'
            and result['completed'] == lab.guest.ROUNDS and any(
                event['event'] == 'SHUTDOWN' and event['data'].get('guest') is True
                and event['data'].get('reason') == 'guest-shutdown'
                for event in read(folder, 'shutdown-events.json')), 'incomplete functional run')
    rows = result['candidate']['rows_first_then_warm']
    stats = lab.stats(rows)
    polling = lab.observations(rows, result['polling']['rows_first_then_warm'])
    with Image.open(folder/'candidate-first.png') as proof:
        require(proof.size == lab.guest.SIZE and proof.mode == 'RGB' and lab.guest.count(proof) > 780,
                'candidate highlight missing')
        x, y = lab.guest.choose_patch(proof)
        polling['patch_in_first_proof'] = [x, y, 44, 34]
    with Image.open(folder/'candidate-commit.png') as commit:
        require(commit.size == (226, 163) and commit.mode == 'RGB', 'missing query crop')
        commit.load()
    require(stats == result['candidate'] and polling == result['polling'], 'summary differs from raw evidence')
    # The 48th smallest upper and lower bounds each bound the true P95.
    lower, upper = (sorted(row[col] for row in rows[1:])[47] for col in (0, 1))
    verdict = 'pass' if upper < 50000 else 'miss' if lower >= 50000 else 'unresolved'
    require(verdict == result['latency_verdict'], 'inconsistent verdict')
    return dict(memory_mib=memory, verdict=verdict, cold_n=1, cold_bounds_ms=stats['cold_bounds_ms'],
                warm_n=stats['warm_n'], p50_bounds_ms=[stats['warm_lower_p50_ms'], stats['p50_ms']],
                p95_bounds_ms=[lower/1000, upper/1000], hit_p95_ms=polling['warm_hit_read_p95_ms'],
                interval_p95_ms=stats['warm_interval_p95_ms'], confirmed_p95_ms=polling['warm_full_confirmation_p95_ms'],
                by_target=stats['warm_seen_by_target'], unresolved=stats['warm_unresolved_at_target'],
                beyond=stats['warm_last_miss_after_target'], paired_map=polling['warm_map_notify'],
                diagnostics=result['diagnostics'],
                evidence_sha256=hashlib.sha256((folder/'candidate-latency.json').read_bytes()).hexdigest())


def main(pin, small, standard):
    run, sha, digest = pin.read_text().splitlines()[0].split()
    require(run.isdigit() and re.fullmatch(r'[a-f0-9]{40}', sha)
            and re.fullmatch(r'[a-f0-9]{64}', digest), 'invalid pin')
    tiers = [verify(folder, sha, digest, size) for folder, size in [(small, 2048), (standard, 4096)]]
    passed = all(t['verdict'] == 'pass' for t in tiers)
    print(json.dumps(dict(source_run=run, source_commit=sha, iso_sha256=digest,
                          measured_display='X11 root pixels', target='warm P95 < 50 ms',
                          passed=passed, tiers=tiers), indent=2))
    return 0 if passed else 1


if __name__ == '__main__':
    sys.exit(main(*map(Path, sys.argv[1:])))
