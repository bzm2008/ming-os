"""Optional in-guest Pinyin timing. Keeps the separate QMP endurance run intact."""
import hashlib
import json
import os
from pathlib import Path
import re
import sys
import time

from PIL import Image

import candidate_latency_guest as guest
from coordinates import box
import performance_beta2 as perf
import run
from update_fixture import appliance, require
from update_gui import color, ocr


PROGRAM = '/usr/lib/ming-os/candidate-latency.py'
ENTRY = '/etc/xdg/autostart/ming-qa-candidate.desktop'
ORIGINS = ((292, 99), (292, 137), (0, 0))
TARGET_US = 50000


def prepare(vm):
    source = Path(__file__).parent
    files = {
        guest.GUARD: (source / 'performance_agent.py').read_bytes(),
        PROGRAM: (source / 'candidate_latency_guest.py').read_bytes(),
        ENTRY: ('[Desktop Entry]\nType=Application\nOnlyShowIn=Ming;\n'
                'Name=Ming QA candidate timing\nExec=/usr/bin/python3 -IB ' + PROGRAM + '\n').encode()
    }
    with appliance(vm, False) as (g, _):
        require(g.realpath(str(guest.CACHE)) == str(guest.CACHE)
                and all(not g.exists(p) and not g.is_symlink(p)
                        for p in (*files, str(guest.REPORT), str(guest.PROOF))), 'unexpected fixture')
        for path, content in files.items():
            g.write(path, content)
            g.chmod(0o644, path)


def committed(image):
    # Match the same two regions of one window as input_gui. The second
    # label prevents a preedit of 网络 from passing as a committed query.
    def match(origin, rect, text, digest):
        region = box(origin, rect)
        return (hashlib.sha256(image.crop(region).tobytes()).hexdigest() == digest
                or text in ocr(image, region, 'chi_sim', 7, 5))

    for origin in ORIGINS:
        if (match(origin, (65, 62, 101, 96), '网络',
                  'c8b6a9e1d405c2f58711318ff44407fbbc6b061b4828ca6b5abd64e2d15eadf5')
                and match(origin, (80, 183, 163, 209), '网络与蓝牙',
                          '8e838e4acc69c94b8b33e0f07a6289c9e87292825f686e257f3425c88ea565d5')
                and color(image, box(origin, (42, 94, 268, 188)), (0, 119, 97), 2)[1] <= 780):
            return image.crop(box(origin, (42, 52, 268, 215)))
    return None


def stats(rows):
    require(isinstance(rows, list) and len(rows) == guest.ROUNDS
            and all(isinstance(r, list) and len(r) == 6
                    and all(type(n) is int and 0 <= n <= 32000000 for n in r)
                    and r[0] < r[1] < r[2] and r[3] < r[4] < r[5] for r in rows),
            'invalid candidate timing series')
    warm = rows[1:]
    values = [row[1] for row in warm]
    p95 = perf.percentile(values, .95)
    return dict(first_ms=rows[0][1]/1000, cold_n=1,
                cold_bounds_ms=[rows[0][0]/1000, rows[0][1]/1000],
                cold_p50_ms=rows[0][1]/1000, cold_p95_ms=rows[0][1]/1000,
                cold_scope='one first popup after session login, not a population estimate',
                warm_n=len(warm), warm_lower_p50_ms=perf.percentile([r[0] for r in warm], .50)/1000,
                p50_ms=perf.percentile(values, .50)/1000, p95_ms=p95/1000,
                max_ms=max(values)/1000, target_ms=TARGET_US/1000,
                warm_p95_by_target=p95 < TARGET_US,
                warm_seen_by_target=sum(v < TARGET_US for v in values),
                warm_unresolved_at_target=sum(lo < TARGET_US <= hi for lo, hi, *_ in warm),
                warm_last_miss_after_target=sum(lo >= TARGET_US for lo, *_ in warm),
                warm_lower_p95_ms=perf.percentile([r[0] for r in warm], .95)/1000,
                warm_interval_p95_ms=perf.percentile([b-a for a,b,*_ in warm], .95)/1000,
                dismissals=len(rows), warm_dismiss_p95_ms=perf.percentile([r[4] for r in warm], .95)/1000,
                columns_us=['last_miss_start', 'first_seen', 'confirmed',
                            'last_present_start', 'first_absent', 'absence_confirmed'],
                rows_first_then_warm=rows)


def observations(rows, details):
    require(isinstance(details, list) and len(details) == len(rows)
            and all(isinstance(d, list) and len(d) == 5
                    and all(type(n) is int and 0 <= n <= 32000000 for n in d)
                    and r[0] <= d[0] <= d[1]+1 and d[1] < r[1]
                    and 0 < d[2] <= r[1] and 1 <= d[3] <= 4096
                    and (d[3] > 1 or d[0] == r[0] == 0) for r, d in zip(rows, details)),
            'invalid polling observations')
    warm = list(zip(rows[1:], details[1:]))
    mapped = [d[4] for _, d in warm if d[4] > 0]
    return dict(
        columns=['last_miss_end_us', 'first_hit_start_us', 'longest_poll_read_us',
                 'poll_count', 'paired_map_notify_us_or_zero'],
        rows_first_then_warm=details,
        warm_longest_poll_read_p95_ms=perf.percentile([d[2] for _, d in warm], .95)/1000,
        warm_final_miss_read_p95_ms=perf.percentile([d[0]-r[0] for r,d in warm], .95)/1000,
        warm_hit_read_p95_ms=perf.percentile([r[1]-d[1] for r,d in warm], .95)/1000,
        warm_gap_p95_ms=perf.percentile([max(0, d[1]-d[0]) for _,d in warm], .95)/1000,
        warm_full_confirmation_p95_ms=perf.percentile([r[2] for r,_ in warm], .95)/1000,
        warm_map_notify=dict(
            method='Receipt on independent X connection. Unique override-redirect popup covering '
                   'the measured patch, paired with unmap on Backspace. Does not establish visibility.',
            matched=len(mapped), missing_or_ambiguous=len(warm)-len(mapped),
            p50_ms=perf.percentile(mapped, .50)/1000 if mapped else None,
            p95_ms=perf.percentile(mapped, .95)/1000 if mapped else None))


def collect(vm, summary):
    def read(g, name, maximum):
        path = str(name)
        require(g.is_file(path) and g.realpath(path) == path and 0 < g.filesize(path) <= maximum,
                'missing or oversized guest result')
        return g.read_file(path)

    with appliance(vm, True) as (g, _):
        stage, rows, details, diag = json.loads(read(g, guest.REPORT, 16384))
        require(type(diag['memory_kib']) is int
                and (vm.memory-512)*1024 <= diag['memory_kib'] <= vm.memory*1024
                and type(diag['clock_ns']) is int and 0 < diag['clock_ns'] <= 1000000
                and isinstance(diag['graphics'], list) and len(diag['graphics']) <= 8
                and all(item in ('modeset(0)', 'vesa(0)', 'fbdev(0)', 'shadowfb', 'glamor initialized',
                                 'glamor initialization failed', 'llvmpipe', 'bochs')
                        for item in diag['graphics']), 'invalid guest diagnostics')
        summary['diagnostics'] = diag
        require(stage in ('x11', 'arm', 'baseline', 'show', 'dismiss', 'convert', 'complete')
                and isinstance(rows, list) and len(rows) <= guest.ROUNDS, 'invalid guest state')
        summary.update(guest_stage=stage, completed=len(rows))
        require(stage == 'complete', 'guest did not finish')
        summary['candidate'] = stats(rows)
        summary['polling'] = observations(rows, details)
        summary['latency_verdict'] = ('pass' if summary['candidate']['warm_p95_by_target']
                                      else 'miss' if summary['candidate']['warm_lower_p95_ms'] >= TARGET_US/1000
                                      else 'unresolved')
        raw = read(g, guest.PROOF, guest.SIZE[0] * guest.SIZE[1] * 3)
    proof = Image.frombytes('RGB', guest.SIZE, raw)
    require(any(color(proof, (0, y, 226, y+94), (0, 119, 97), 2)[1] > 780 for y in (0, 38)),
            'first X11 highlight not confirmed independently')
    x, y = guest.choose_patch(proof)
    require(color(proof, (x, y, x+44, y+34), (0, 119, 97), 2)[1] > 780,
            'unconfirmed calibrated patch')
    summary['polling']['patch_in_first_proof'] = [x, y, 44, 34]
    return proof


def exercise(vm, secret):
    build = perf.check_vm(vm, 'installed', candidate_latency=True)
    require(vm.performance_check == 'short' and perf.visible(perf.frame(vm))
            and re.fullmatch('[abcdefghjkmnpqrstuvwx23456789]{20}', secret),
            'expected a disposable QA desktop')
    summary = dict(schema=3, memory_mib=vm.memory, passed=False, source_commit=build['source_commit'],
                   iso_sha256=build['iso_sha256'], build_id=build['build_id'],
                   guest=f'offline installed KVM, BIOS, {vm.memory//1024} GiB, 4 vCPU, std VGA, 1280x800',
                   method='Guest monotonic XTEST w press to first matching XGetImage return. '
                          'Cold 226x132 calibrates warm 44x34 patch. Same >780 threshold. '
                          'Independent 226x132 confirmation and Backspace reset for each. '
                          'Warm nearest-rank percentiles exclude cold. Bounds are last miss start '
                          'and first hit completion. No QMP in timed path. Pass indicates functional '
                          'completion only. Retain separate QMP and full-area results for comparison.')
    try:
        summary['first_shutdown'] = perf.shutdown(vm)
        prepare(vm)
        vm.boot('performance')
        perf.check_vm(vm, 'performance', candidate_latency=True)
        perf.login(vm, secret)
        time.sleep(3)
        vm.key('meta_l+spc')
        vm.wait('search', perf.LABELS['search'], 22, 1)
        vm.key('ctrl+spc')
        # No guest control socket or QMP frame polling while XTEST runs.
        # Leave headroom beyond the bounded 32-second guest measurement.
        time.sleep(42)
        result = committed(perf.frame(vm))
        summary['committed_network'] = result is not None
        vm.key('esc')
        time.sleep(1)
        perf.check_vm(vm, 'performance', candidate_latency=True)
        # The performance helper consumes its own temporary evidence. Retain
        # the final guest power event for independent offline verification.
        run.normal_power(vm, 'shutdown')
        proof = collect(vm, summary)
        require(result is not None, 'missing committed 网络 and matching local result')
        proof.save(vm.out / 'candidate-first.png')
        result.save(vm.out / 'candidate-commit.png')
        summary['passed'] = True
        sample = summary['candidate']
        print('Guest X11 candidate (ms)', {k: sample[k] for k in (
            'first_ms', 'warm_n', 'p50_ms', 'p95_ms', 'warm_p95_by_target')}, flush=True)
    finally:
        (vm.out / 'candidate-latency.json').write_text(json.dumps(summary, indent=2))


if __name__ == '__main__':
    require(os.environ.get('GITHUB_ACTIONS') == os.environ.get('CI') == 'true'
            and len(sys.argv) == 3, 'offline CI runner only')
    # Select this one post-install callback only in this standalone process.
    # run.main still owns ISO verification, installation, login, and cleanup.
    memory = os.environ.get('MING_QA_CANDIDATE_MIB')
    require(memory in ('2048', '4096'), 'expected candidate-only memory selection')
    sys.argv.extend(['bios', '--memory', memory, '--performance-check', 'short'])
    perf.exercise = exercise
    run.main()
