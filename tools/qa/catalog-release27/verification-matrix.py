"""Read-only priority verification matrix for release review and bounded retries."""
import argparse
import json
from collections import Counter
from pathlib import Path

from summary import read

ROOT = Path(__file__).resolve().parent


def history_details(package, records):
    result = []
    for evidence in records:
        if evidence.get('mode') not in {'history', 'native-history'}:
            continue
        document = read(Path(evidence['summary']))
        item = next((row for row in document.get('results', []) if row.get('package') == package), {})
        steps = item.get('steps', {})
        prepare = steps.get('history-prepare', {})
        plan = prepare.get('history_preflight', {})
        result.append({'run_id': evidence.get('run_id'), 'summary': evidence.get('summary'),
                       'mode': evidence.get('mode'), 'snapshot': prepare.get('snapshot'),
                       'pin_targets': prepare.get('historical_pin_targets', []),
                       'older_version': prepare.get('historical_candidate', {}).get('version') or evidence.get('old_version'),
                       'current_version': evidence.get('current_version'),
                       'dependency_policy': prepare.get('historical_dependency_policy'),
                       'solver_exit_code': plan.get('exit_code'),
                       'solver_dependency_names': plan.get('solver_dependency_names', evidence.get('historical_dependency_failures', [])),
                       'planned_downgrades': plan.get('planned_downgrades', []),
                       'planned_removals': plan.get('planned_removals', []),
                       'history_status': prepare.get('history_status'), 'failure_stage': evidence.get('failure_stage'),
                       'backend_update_verified': evidence.get('backend_update_verified', False),
                       'full_upgrade_verified': evidence.get('historical_full_upgrade_passed', False)})
    return result


def recommended_history(package, row, attempts, native, snapshot):
    if row['full_historical_upgrade_verified']:
        return {'route': 'verified-history', 'next_zh': '完整历史升级已过；对应版本和证据无需重复。'}
    if package in native:
        ref = native[package]
        return {'route': 'approved-native-history-abi-group', 'snapshot': ref['snapshot'],
                'next_zh': '使用已授权同快照原生ABI旧根组，每个应用独立容器；必须真实旧→新且不得降级/移除已装包。'}
    if not snapshot.get(package, {}).get('historical_different_versions'):
        return {'route': 'no-known-different-official-version',
                'next_zh': '所核查官方历史点无已发现差异版本；当前版本正常检查，实际旧→新仍未证明。'}
    failed = next((entry for entry in reversed(attempts) if entry['solver_dependency_names']), None)
    if failed:
        if failed['dependency_policy'] == 'same-signed-snapshot-coexistence':
            return {'route': 'coexistence-preflight-failed', 'dependencies': failed['solver_dependency_names'],
                    'next_zh': '签名同快照旧库并存已试仍失败；当前安装独立验收，必要时评估原生旧ABI根。'}
        return {'route': 'try-same-signed-historical-libraries', 'dependencies': failed['solver_dependency_names'],
                'next_zh': '先尝试已授权同一签名快照低优先级安全并存；旧依赖拟替换已装包即停止。'}
    if row.get('signed_backend_upgrade_verified'):
        return {'route': 'backend-update-verified-ui-pending',
                'next_zh': '保留真实签名版本升级证据；优先当前直装，旧/新GUI完整功能证据仍待补。'}
    return {'route': 'history-target-not-completed',
            'next_zh': '有真实不同历史版本；仅在当前可用性确认后选择官方签名精确旧目标回归。'}


def matrix(aggregate, catalog, inflight):
    entries = {item['package_name']: item for item in catalog['applications'] if item.get('origin') == 'debian-main'}
    native = read(ROOT / 'native-history-targets.json')
    snapshots = read(ROOT / 'snapshot-versions.json').get('packages', {})
    results = []
    for row in aggregate['results']:
        audience = row.get('audience_review', {})
        if not audience.get('priority'):
            continue
        package = row['package']
        entry = entries[package]
        records = row.get('evidence', [])
        attempts = history_details(package, records)
        current = [record for record in records if record.get('mode') == 'current']
        complete = [record for record in current if record.get('current_direct_lifecycle_passed')]
        history_ok = [record for record in records if record.get('historical_full_upgrade_passed')]
        current_status = '通过' if row['current_direct_lifecycle_verified'] else ('未通过或待复核' if current else '未试当前直装')
        if row['full_historical_upgrade_verified']:
            history_status = '完整旧→新通过'
        elif row['signed_backend_upgrade_verified']:
            history_status = '仅真实签名backend升级通过，完整GUI链待补'
        elif attempts:
            history_status = '历史待复核'
        else:
            history_status = '历史未试'
        hold = audience.get('container_priority') is False
        if row['new_debian_channel_verified']:
            next_action = ('保留已验证渠道；确认候选版本一致，正式ISO做代表性原生Store和桌面验收。'
                           if row['current_direct_lifecycle_verified'] else
                           '完整历史安装、实际升级、当前版本运行与移除已过；同一版本不重复历史链，正式ISO代表性验证当前直装入口。')
            release_rerun = False
            current_queue = 'complete'
        elif hold:
            next_action = audience.get('verification_route_reason', '单列原生验证路线。')
            release_rerun = True
            current_queue = 'hold'
        elif row['current_version_gui_after_update_verified']:
            next_action = '新版在升级后真实GUI已过；补当前签名源直接安装和完整生命周期。'
            release_rerun = True
            current_queue = 'current-gui-already-verified'
        elif any(e.get('failures', {}).get('initial') or e.get('failures', {}).get('post-update') for e in records):
            next_action = '有实际GUI失败证据；仅在对应通用/具体原因修复后精准当前重试。'
            release_rerun = True
            current_queue = 'current-diagnostic-retry'
        else:
            next_action = '优先当前完整签名三源直接下载安装、启动、更新检查与卸载；不以旧ABI失败代替当前结果。'
            release_rerun = True
            current_queue = 'current-ready'
        if package in inflight:
            next_action += ' 当前已有任务在途或待归档，暂勿重复安排。'
        results.append({'package': package, 'app_id': entry['app_id'], 'name': entry['name'],
                        'category': entry['categories'][0], 'audience_tier': audience.get('tier'),
                        'existing_spark_brand': bool(row.get('preexisting_spark_brand')),
                        'new_identity_complete': row['new_software_identity_verified'],
                        'new_debian_channel_complete': row['new_debian_channel_verified'],
                        'current_candidate_version': row.get('latest_observed_current_version'),
                        'current_direct_status_zh': current_status,
                        'current_direct_evidence_runs': [entry['run_id'] for entry in complete],
                        'genuine_historical_upgrade_status_zh': history_status,
                        'full_historical_upgrade_evidence_runs': [entry['run_id'] for entry in history_ok],
                        'no_new_version_observed': row.get('current_no_new_version_observed'),
                        'requires_app_specific_retest_before_release': release_rerun,
                        'installed_ming_representative_acceptance_still_required': True,
                        'current_queue': current_queue,
                        'in_flight_or_awaiting_archive': package in inflight,
                        'next_action_zh': next_action,
                        'recommended_history_route': recommended_history(package, row, attempts, native, snapshots),
                        'historical_attempts': attempts,
                        'all_evidence': records})
    queues = Counter(row['current_queue'] for row in results)
    groups = {}
    for key in ('current-gui-already-verified', 'current-ready', 'current-diagnostic-retry'):
        names = [row['package'] for row in results if row['current_queue'] == key and not row['in_flight_or_awaiting_archive']]
        groups[key] = [names[start:start+6] for start in range(0, len(names), 6)]
    return {'schema': 'ming.catalog.priority-verification-matrix.v1', 'baseline': aggregate['baseline'],
            'scope': 'all priority candidate identities and verified lifecycle records; container evidence is separate from installed candidate VM acceptance',
            'priority_candidate_count': len(results), 'priority_new_identity_complete_count': sum(row['new_identity_complete'] for row in results),
            'priority_full_upgrade_new_identity_count': sum(row['new_identity_complete'] and bool(row['full_historical_upgrade_evidence_runs']) for row in results),
            'queue_counts': dict(queues), 'idle_target_groups': groups, 'results': results}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--aggregate', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--inflight', type=Path, help='Optional live identity snapshot')
    args = parser.parse_args()
    aggregate = read(args.aggregate)
    catalog = read(ROOT.parents[2] / 'assets/ming-store-catalog/debian-apt.json')
    inflight = set(read(args.inflight).get('unverified_inflight_identities', [])) if args.inflight else set()
    result = matrix(aggregate, catalog, inflight)
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + '\n')
    print(json.dumps({key: value for key, value in result.items() if key != 'results'}, ensure_ascii=False))


if __name__ == '__main__':
    main()
