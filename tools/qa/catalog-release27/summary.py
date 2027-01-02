"""Collect actual stage evidence; absence or an interrupted stage never passes."""
import json
import re
from pathlib import Path
import sys


def read(path):
    try:
        if path.is_symlink():
            return {}
        value = json.loads(path.read_text())
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError):
        return {}


def launch_verified(report):
    launches = report.get('launches', [])
    return (report.get('passed') is True and report.get('offline') is True
            and report.get('ordinary_user') is True and isinstance(launches, list) and len(launches) == 2
            and all(isinstance(row, dict) and row.get('passed') is True and row.get('visible_primary_window') is True
                    and row.get('normal_window_close') is True and row.get('normal_application_exit') is True
                    and re.fullmatch('[0-9a-f]{64}', str(row.get('screenshot_sha256', ''))) for row in launches))


def summarize(root, plan):
    spark_review = read(Path(__file__).with_name('spark-listing-review.json'))
    existing_brands = spark_review.get('same_brand_existing_listings', {})
    brand_inventory_known = spark_review.get('schema') == 'ming.catalog.spark-presentation-review.v1'
    results = []
    for package in plan['packages']:
        directory = root / package
        history = read(directory / 'history-prepare.json')
        install = read(directory / 'install.json')
        initial = read(directory / 'initial.json')
        update = read(directory / 'update.json')
        post = read(directory / 'post-update.json')
        remove = read(directory / 'remove.json')
        update_status = update.get('update_status', 'not-tested')
        history_status = history.get('history_status', 'not-applicable' if plan.get('mode') not in {'history', 'native-history'} else 'not-tested')
        installed = (install.get('passed') is True and install.get('dpkg_audit_clean') is True
                     and install.get('download', {}).get('matches_signed_index') is True
                     and install.get('paused_download_preserved_dpkg') is True
                     and install.get('preflight_preserved_dpkg') is True)
        launched = launch_verified(initial)
        update_checked = (update.get('passed') is True and update.get('dpkg_audit_clean') is True
                          and update_status in {'updated', 'no-new-version'}
                          and update.get('same_version_rejection', {}).get('state') == 'candidate_not_newer')
        backend_update = (installed and update_checked and update_status == 'updated'
                          and update.get('download', {}).get('matches_signed_index') is True
                          and update.get('rejected_requests_preserved_dpkg') is True)
        actual_update = backend_update and launched and launch_verified(post)
        removed = (remove.get('passed') is True and remove.get('dpkg_audit_clean') is True
                   and remove.get('desktop_removed') is True and remove.get('user_data_preserved') is True)
        lifecycle_passed = (
            installed and launched and update_checked and (update_status == 'no-new-version' or actual_update)
            and removed and install.get('delta', {}).get('new_to_current_signed_dep11') is True)
        results.append({'package': package, 'channel_lifecycle_passed': lifecycle_passed,
                        'actual_update_passed': actual_update, 'backend_update_verified': backend_update, 'update_status': update_status,
                        'new_software_identity_passed': lifecycle_passed and brand_inventory_known and package not in existing_brands,
                        'preexisting_spark_presentation': existing_brands.get(package),
                        'history_status': history_status,
                        'steps': {'history-prepare': history, 'install': install, 'initial': initial, 'update': update,
                                  'post-update': post, 'remove': remove},
                        'runner': read(directory / 'runner.json')})
    return {'schema': 'ming.catalog.release27.lifecycle.v1', 'plan': plan, 'results': results,
            'scope': 'actual Ming Store backend with fixture authorization, signed Debian APT, disconnected private Xvfb desktop',
            'physical_hardware_tested': False, 'installed_ming_os_session_tested': False,
            'graphical_polkit_tested': False, 'specialized_app_features_tested': False,
            'full_ui_accessibility_tested': False, 'toolkit_scale_percent': plan.get('toolkit_scale_percent', 100),
            'spark_presentation_review_present': brand_inventory_known,
            'channel_lifecycle_passed_count': sum(row['channel_lifecycle_passed'] for row in results),
            'actual_update_passed_count': sum(row['actual_update_passed'] for row in results),
            'backend_update_verified_count': sum(row['backend_update_verified'] for row in results),
            'new_software_identity_passed_count': sum(row['new_software_identity_passed'] for row in results),
            'no_new_version_count': sum(row['update_status'] == 'no-new-version' for row in results),
            'no_known_older_version_count': sum(row['history_status'] == 'no-known-older-version' for row in results),
            'passed': all(row['channel_lifecycle_passed'] for row in results)}


if __name__ == '__main__':
    target = Path(sys.argv[1])
    plan = read(target / 'plan.json')
    summary = summarize(target, plan)
    (target / 'summary.json').write_text(json.dumps(summary, ensure_ascii=False, indent=2) + '\n')
    print(f"catalog lifecycle passed {summary['channel_lifecycle_passed_count']}/{len(summary['results'])}; "
          f"real updates {summary['actual_update_passed_count']}; no newer version {summary['no_new_version_count']}")
    raise SystemExit(0 if summary['passed'] else 1)
