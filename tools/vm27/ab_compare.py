"""Paired host summary. Never infer an improvement from missing or dissimilar observations."""
import math
from statistics import median


COUNTERS = ('total_kib', 'available_kib', 'swap_kib', 'cpu_ticks', 'busy_ticks', 'processes',
            'rss_sum_kib', 'fds', 'unreadable_fds')
METRICS = ('mapped_ms', 'paint_ms', 'response_low_ms', 'response_ms', 'pss_kib', 'cpu_ms',
           'read_bytes', 'write_bytes', 'gpu_busy_pct')


def statistic(values):
    result = {'n': len(values), 'median': median(values)}
    if len(values) >= 20:
        result['p95'] = sorted(values)[math.ceil(.95 * len(values)) - 1]
    return result


def eligible(row, field):
    if field == "paint_ms" and "terminal_input_upper_ms" in row:
        return False  # Terminal proof includes a keyboard sequence, not a first-frame timing.
    if row.get('stage') != 'closed' or field not in row:
        return False
    if field in ('read_bytes', 'write_bytes') and row.get('io_missing', 1):
        return False
    if field == 'pss_kib' and (row.get('pss_missing', 1) or not row[field]):
        return False
    # Reused owners may have children from previous launches and cumulative counters.
    return not (field in ('cpu_ms', 'read_bytes', 'write_bytes') and row['reused'])


def comparable(rows, field):
    if not rows or not all(eligible(row, field) for row in rows):
        return False
    return len({(row['reused'], bool(row['resident_before'])) for row in rows}) == 1


def idle(data):
    """Screen idle, 10–30 seconds after the session is ready. Includes observer overhead."""
    a, b = (dict(zip(COUNTERS, data[key])) for key in ('initial', 'idle'))
    total = b['cpu_ticks'] - a['cpu_ticks']
    busy = b['busy_ticks'] - a['busy_ticks']
    if total <= 0 or not 0 <= busy <= total or not 20000 <= data['idle_ms'] <= 30000:
        raise ValueError('unexpected idle interval')
    return dict(busy_pct=round(100*busy/total, 3), elapsed_ms=data['idle_ms'],
                available_kib=b['available_kib'], swap_kib=b['swap_kib'], processes=b['processes'],
                rss_sum_kib=b['rss_sum_kib'], fds=b['fds'], unreadable_fds=b['unreadable_fds'])


def session(before, after):
    result = {}
    for key in ('idle', 'disk'):
        a, b = before.get(key, {}), after.get(key, {})
        result[key] = {metric: b[metric] - a[metric] for metric in sorted(a.keys() & b.keys())}
    for key in ('start_services', 'idle_services', 'end_services'):
        a, b = before['results'].get(key, {}), after['results'].get(key, {})
        result[key] = {'not_seen_on_both': sorted(a.keys() ^ b.keys()), 'delta': {}}
        for name in sorted(a.keys() & b.keys()):
            result[key]['delta'][name] = dict(zip(before['service_fields'],
                                                   [y-x for x, y in zip(a[name], b[name])]))
    return result


def compare(before, after):
    if (before['side'] != 'baseline' or after['side'] != 'candidate'
            or any(before[key] != after[key] for key in ('pair', 'mode', 'memory_mib', 'graphics', 'network'))
            or before['iso_sha256'] == after['iso_sha256'] or before['source_commit'] == after['source_commit']):
        raise ValueError('not the same runner and profile or not distinct images')
    result = {'pair': before['pair'], 'memory_mib': before['memory_mib'], 'mode': before['mode'],
              'baseline_sha256': before['iso_sha256'], 'candidate_sha256': after['iso_sha256'],
              'complete_launch_coverage': before['launch_passed'] and after['launch_passed'],
              'method': 'candidate minus baseline, medians of all corresponding observations; '
                        'no inferential significance, no cache flush, fixed A then B order',
              'session_deltas': session(before, after), 'apps': {}}
    a, b = (side['results']['apps'] for side in (before, after))
    for name in sorted(set(a) | set(b)):
        app = result['apps'][name] = {}
        for phase, indexes in (('first', slice(0, 1)), ('reopen', slice(1, None))):
            left, right = a.get(name, [])[indexes], b.get(name, [])[indexes]
            if not left and not right:
                continue
            group = app[phase] = {'compared': {}, 'unresolved': []}
            for key in METRICS:
                unverified = key.startswith('response') and any(
                    (name == 'search' and not (row.get('search_m') or row.get('search_ocr'))) or
                    (name == 'store' and not row.get('scroll_px')) for row in left + right)
                if len(left) != len(right) or unverified or not comparable(left + right, key):
                    group['unresolved'].append(key)
                    continue
                x, y = (statistic([row[key] for row in side]) for side in (left, right))
                group['compared'][key] = {'baseline': x, 'candidate': y, 'delta': y['median'] - x['median']}
    return result


def endurance(rows):
    """One-hour fixed schedule of 100 opens. Compare quiet windows after closing the application."""
    if (len(rows) != 100 or rows[-1][0] < 3600000
            or any(not 28000 <= b[0]-a[0] <= 44000 for a, b in zip(rows, rows[1:]))):
        raise ValueError('incomplete or stalled hour')
    values = [dict(zip(COUNTERS, row[1:])) for row in rows]
    total = values[-1]['cpu_ticks'] - values[0]['cpu_ticks']
    busy = values[-1]['busy_ticks'] - values[0]['busy_ticks']
    if not 0 <= busy <= total or not total:
        raise ValueError('invalid CPU interval')
    report = {'busy_pct': round(100*busy/total, 3), 'rounds': len(rows), 'duration_ms': rows[-1][0],
              'growth_alerts': [], 'quiet': {}}
    for key, limit in (('available_kib', -192*1024), ('swap_kib', 128*1024), ('processes', 8),
                       ('rss_sum_kib', 192*1024), ('fds', 96)):
        series = [row[key] for row in values]
        first, last = median(series[:10]), median(series[-10:])
        report['quiet'][key] = dict(first10=first, last10=last, delta=last-first, low=min(series), peak=max(series))
        if (last-first > limit if limit > 0 else last-first < limit):
            report['growth_alerts'].append(key)
    return report
