"""Read-only consolidation of separately archived actual catalog lifecycle shards."""
import argparse
from collections import defaultdict
import json
from pathlib import Path
import re

from plan import BASELINE, channels
from summary import launch_verified, read


def classify(row, mode):
    steps = row.get('steps', {})
    install = steps.get('install', {})
    update = steps.get('update', {})
    initial = steps.get('initial', {})
    post = steps.get('post-update', {})
    remove = steps.get('remove', {})
    history = steps.get('history-prepare', {})
    installed = (install.get('passed') is True and install.get('dpkg_audit_clean') is True
                 and install.get('download', {}).get('matches_signed_index') is True
                 and install.get('paused_download_preserved_dpkg') is True
                 and install.get('preflight_preserved_dpkg') is True
                 and install.get('delta', {}).get('new_to_current_signed_dep11') is True)
    update_checked = (update.get('passed') is True and update.get('dpkg_audit_clean') is True
                      and update.get('same_version_rejection', {}).get('state') == 'candidate_not_newer')
    backend_update = (installed and update_checked and update.get('update_status') == 'updated'
                      and update.get('download', {}).get('matches_signed_index') is True
                      and update.get('rejected_requests_preserved_dpkg') is True)
    removed = (remove.get('passed') is True and remove.get('dpkg_audit_clean') is True
               and remove.get('desktop_removed') is True and remove.get('user_data_preserved') is True)
    fresh = installed and launch_verified(initial)
    latest_version = update.get('candidate', {}).get('version')
    if not latest_version:
        latest_version = (history.get('current_signed_candidate', {}).get('version') if mode in {'history', 'native-history'}
                          else install.get('candidate', {}).get('version'))
    full_update = backend_update and fresh and launch_verified(post) and removed
    direct = (mode == 'current' and fresh and removed and update_checked
              and (update.get('update_status') == 'no-new-version' or full_update))
    historical = mode in {'history', 'native-history'} and full_update
    return {'mode': mode, 'current_version': latest_version or None,
            'observed_after_current_refresh': (update.get('refresh', {}).get('ok') is True
                                               and bool(update.get('candidate', {}).get('version'))),
            'current_direct_lifecycle_passed': direct,
            'historical_full_upgrade_passed': historical,
            'backend_update_verified': backend_update,
            'current_version_gui_after_update_passed': backend_update and launch_verified(post),
            'old_version': update.get('previous_version') if backend_update else None,
            'no_new_version': update_checked and update.get('update_status') == 'no-new-version',
            'failure_stage': row.get('runner', {}).get('stage'),
            'historical_dependency_failures': history.get('history_preflight', {}).get('solver_dependency_names', []),
            'old_start_failure': initial.get('failure') if mode in {'history', 'native-history'} else None,
            'failures': {stage: record.get('failure') for stage, record in steps.items() if record.get('failure')}}


def discover(roots):
    paths = set()
    for root in roots:
        if root.is_file() and root.name == 'summary.json':
            paths.add(root.resolve())
        elif root.is_dir():
            paths.update(path.resolve() for path in root.rglob('summary.json') if not path.is_symlink())
    return sorted(paths)


def run_number(path):
    for part in reversed(path.parts):
        if re.fullmatch('[0-9]{8,}', part):
            return int(part)
    return 0


def aggregate(roots, excluded=()):
    expected = channels()
    if any(package not in expected for package in excluded):
        raise ValueError('unknown excluded catalog package')
    expected_set = set(expected)
    reviews = read(Path(__file__).with_name('spark-listing-review.json'))
    previous_brands = reviews.get('same_brand_existing_listings', {})
    audience = read(Path(__file__).with_name('catalog-audience-review.json')).get('applications', {})
    by_package = defaultdict(list)
    ignored = []
    for path in discover(roots):
        obj = read(path)
        if obj.get('schema') != 'ming.catalog.release27.lifecycle.v1':
            continue
        plan = obj.get('plan', {})
        if plan.get('baseline') != BASELINE:
            ignored.append({'summary': str(path), 'reason': 'baseline-mismatch'})
            continue
        mode = plan.get('mode', 'current')
        if mode not in {'current', 'history', 'native-history'} or plan.get('toolkit_scale_percent', 100) != 100:
            ignored.append({'summary': str(path), 'reason': 'separate-toolkit-comparison-or-lane'})
            continue
        rows = obj.get('results', [])
        plan_packages = plan.get('packages', [])
        if (not isinstance(rows, list) or not isinstance(plan_packages, list)
                or sorted(row.get('package', '') for row in rows) != sorted(plan_packages)
                or len(set(plan_packages)) != len(plan_packages)):
            ignored.append({'summary': str(path), 'reason': 'incomplete-or-repeated-shard-identities'})
            continue
        for row in rows:
            package = row['package']
            if package not in expected_set:
                ignored.append({'summary': str(path), 'reason': 'unknown-candidate', 'package': package})
                continue
            record = classify(row, mode)
            record['summary'] = str(path)
            record['run_id'] = run_number(path)
            by_package[package].append(record)
    results = []
    for package in expected:
        records = sorted(by_package[package], key=lambda row: (row['run_id'], row['summary']))
        verified = [row for row in records if row['current_direct_lifecycle_passed'] or row['historical_full_upgrade_passed']]
        # Compare only the latest observed candidates from a completed signed
        # current-source refresh. A failure during a historical old ABI setup
        # does not invalidate a current direct installation or upgrade proof.
        observed = [row for row in records if row['observed_after_current_refresh'] and row['current_version']]
        observed_version = observed[-1]['current_version'] if observed else None
        current = [row for row in verified if observed_version is None or row['current_version'] == observed_version]
        most_recent_success = current[-1] if current else None
        later_direct_failures = [row for row in records if most_recent_success and row['mode'] == 'current'
                                 and row['run_id'] > most_recent_success['run_id']
                                 and row['observed_after_current_refresh'] and row['current_version'] == observed_version
                                 and not row['current_direct_lifecycle_passed']]
        usable = bool(current) and not later_direct_failures
        classification = audience.get(package, {'tier': 'unclassified', 'priority': False})
        results.append({'package': package, 'audience_review': classification, 'new_debian_channel_verified': usable,
                        'new_software_identity_verified': (usable and reviews.get('schema') == 'ming.catalog.spark-presentation-review.v1'
                                                           and package not in previous_brands),
                        'preexisting_spark_brand': previous_brands.get(package),
                        'latest_observed_current_version': observed_version,
                        'current_direct_lifecycle_verified': any(row['current_direct_lifecycle_passed'] for row in current),
                        'full_historical_upgrade_verified': any(row['historical_full_upgrade_passed'] for row in current),
                        'signed_backend_upgrade_verified': any(row['backend_update_verified'] for row in records),
                        'current_version_gui_after_update_verified': any(row['current_version_gui_after_update_passed']
                                                                        for row in records),
                        'current_no_new_version_observed': any(row['no_new_version'] for row in records),
                        'later_direct_lifecycle_failure': bool(later_direct_failures),
                        'evidence': records})
    retry = [row['package'] for row in results if not row['new_debian_channel_verified'] and row['package'] not in excluded]
    batches = [retry[start:start+6] for start in range(0, len(retry), 6)]
    priority_retry = [package for package in retry if audience.get(package, {}).get('priority') is True
                      and audience.get(package, {}).get('container_priority') is not False]
    priority_batches = [priority_retry[start:start+6] for start in range(0, len(priority_retry), 6)]
    ready, post_update_gui, diagnostic = [], [], []
    for row in results:
        if row['package'] not in priority_retry:
            continue
        if row['current_version_gui_after_update_verified']:
            post_update_gui.append(row['package'])
        elif any(attempt['failures'].get('initial') or attempt['failures'].get('post-update')
                 for attempt in row['evidence']):
            diagnostic.append(row['package'])
        else:
            ready.append(row['package'])
    verified_by_tier = defaultdict(int)
    for row in results:
        if row['new_software_identity_verified']:
            verified_by_tier[row['audience_review']['tier']] += 1
    return {'schema': 'ming.catalog.release27.aggregate.v1', 'baseline': BASELINE,
            'next_current_target_batches': batches, 'priority_current_target_batches': priority_batches,
            'priority_current_gui_already_seen_batches': [post_update_gui[start:start+6] for start in range(0, len(post_update_gui), 6)],
            'priority_current_ready_batches': [ready[start:start+6] for start in range(0, len(ready), 6)],
            'priority_current_diagnostic_retry_batches': [diagnostic[start:start+6] for start in range(0, len(diagnostic), 6)],
            'blocked_or_special_verification_routes': [{'package': package, 'route': audience[package]['verification_route'],
                                                         'reason': audience[package]['verification_route_reason']}
                                                        for package in retry if audience.get(package, {}).get('container_priority') is False],
            'targeted_retry_excluded': list(excluded), 'verified_by_audience_tier': dict(verified_by_tier),
            'scope': 'verified archived 100% toolkit lifecycle and history shards; separate from official vendor VM tests',
            'candidate_count': len(results), 'attempted_identity_count': sum(bool(row['evidence']) for row in results),
            'new_debian_channel_verified_count': sum(row['new_debian_channel_verified'] for row in results),
            'new_software_identity_verified_count': sum(row['new_software_identity_verified'] for row in results),
            'priority_new_identity_verified_count': sum(row['new_software_identity_verified'] and row['audience_review']['priority'] for row in results),
            'current_direct_lifecycle_verified_count': sum(row['current_direct_lifecycle_verified'] for row in results),
            'full_historical_upgrade_verified_count': sum(row['full_historical_upgrade_verified'] for row in results),
            'new_identity_full_historical_upgrade_verified_count': sum(row['new_software_identity_verified'] and row['full_historical_upgrade_verified'] for row in results),
            'priority_new_identity_full_historical_upgrade_verified_count': sum(row['new_software_identity_verified'] and row['full_historical_upgrade_verified'] and row['audience_review']['priority'] for row in results),
            'new_identity_current_direct_lifecycle_verified_count': sum(row['new_software_identity_verified'] and row['current_direct_lifecycle_verified'] for row in results),
            'signed_backend_upgrade_verified_count': sum(row['signed_backend_upgrade_verified'] for row in results),
            'new_identity_signed_backend_upgrade_verified_count': sum(row['signed_backend_upgrade_verified'] and row['preexisting_spark_brand'] is None and reviews.get('schema') == 'ming.catalog.spark-presentation-review.v1' for row in results),
            'priority_new_identity_signed_backend_upgrade_verified_count': sum(row['signed_backend_upgrade_verified'] and row['preexisting_spark_brand'] is None and row['audience_review']['priority'] and reviews.get('schema') == 'ming.catalog.spark-presentation-review.v1' for row in results),
            'current_no_new_version_observed_count': sum(row['current_no_new_version_observed'] for row in results),
            'later_direct_lifecycle_failure_count': sum(row['later_direct_lifecycle_failure'] for row in results),
            'results': results, 'ignored_shards_or_identities': ignored}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('roots', nargs='+', type=Path, help='Archived shard summary files and/or parent folders')
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--exclude', action='append', default=[], help='Already scheduled or deliberately held package identity')
    args = parser.parse_args()
    result = aggregate(args.roots, args.exclude)
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + '\n')
    print(json.dumps({key: value for key, value in result.items() if key.endswith('_count')}, ensure_ascii=False))


if __name__ == '__main__':
    main()
