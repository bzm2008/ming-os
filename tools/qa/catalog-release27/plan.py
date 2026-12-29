"""Select bounded shards, comparing each new channel to the exact C04 catalog."""
import argparse
from collections import defaultdict, deque
import hashlib
import json
from pathlib import Path
import subprocess

ROOT = Path(__file__).resolve().parents[3]
CATALOG = 'assets/ming-store-catalog'
BASELINE = '840c035ac465630abb3e45ed395cd2292239c8bb'
STANDARD = {'debian-apt', 'ming-official', 'vendor-official', 'wine-official'}


def channels():
    previous = []
    snapshot = ROOT / "catalog-baseline"
    reference = ROOT
    if snapshot.is_dir():
        head = subprocess.check_output(["git", "-C", str(snapshot), "rev-parse", "HEAD"],
                                       universal_newlines=True).strip()
        if head != BASELINE:
            raise RuntimeError("unrecognized catalog baseline")
        reference = snapshot
    for name in STANDARD:
        document = subprocess.check_output(['git', '-C', str(reference), 'show',
                                            f'{BASELINE}:{CATALOG}/{name}.json'], universal_newlines=True)
        previous.extend(json.loads(document)['applications'])
    old_names = {item['package_name'] for item in previous}
    old_ids = {item['app_id'] for item in previous}
    old_desktops = {entry for item in previous for entry in item.get('desktop_ids', [])}
    path = ROOT / CATALOG / 'debian-apt.json'
    selected = [item for item in json.loads(path.read_text())['applications']
                if item.get('catalog_round') == '27-release' and item.get('origin') == 'debian-main']
    for key in ('source_package', 'package_name', 'app_id'):
        if len({item[key] for item in selected}) != len(selected):
            raise RuntimeError(f'duplicate software identity: {key}')
    if len(selected) < 100:
        raise RuntimeError('catalog additions below target')
    batches = defaultdict(lambda: defaultdict(deque))
    for item in selected:
        if (item['package_name'] in old_names or item['app_id'] in old_ids
                or set(item['desktop_ids']) & old_desktops or len(item['desktop_ids']) != 1
                or item['architectures'] != ['amd64'] or item['version'] != 'candidate'
                or item['identity'] != {'type': 'apt-repository-signature', 'required': True}):
            raise RuntimeError(f'invalid new identity: {item["app_id"]}')
        batch = item.get('catalog_batch', 1)
        if type(batch) is not int or batch < 1:
            raise RuntimeError('invalid catalog batch')
        batches[batch][item['categories'][0]].append(item['package_name'])
    # Appending a new batch must not renumber previously assigned shards.
    result = []
    for batch in sorted(batches):
        groups = batches[batch]
        while any(groups.values()):
            for group in groups.values():
                if group:
                    result.append(group.popleft())
    return result


def targeted_packages(packages, requested):
    if (not isinstance(requested, list) or not 1 <= len(requested) <= 6
            or not all(isinstance(package, str) and package in packages for package in requested)
            or len(set(requested)) != len(requested)):
        raise ValueError('target batch requires one to six distinct catalog identities')
    wanted = set(requested)
    return [package for package in packages if package in wanted]


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--shard-size', type=int, default=6)
    parser.add_argument('--shard', type=int, default=0)
    parser.add_argument('--list', action='store_true')
    parser.add_argument('--mode', choices=['current', 'history', 'native-history'], default='current')
    parser.add_argument('--toolkit-scale', type=int, choices=[100, 200], default=100)
    parser.add_argument('--targets-json', help='A bounded JSON array of precise unresolved catalog package names')
    args = parser.parse_args()
    packages = channels()
    targeted = args.targets_json is not None
    if targeted:
        try:
            if not 0 <= args.shard <= 999 or not 1 <= args.shard_size <= 6:
                raise ValueError('targeted batch id or size is out of bounds')
            selected = targeted_packages(packages, json.loads(args.targets_json))
            if len(selected) > args.shard_size:
                raise ValueError('target batch size exceeds shard size')
        except (TypeError, ValueError) as error:
            parser.error(str(error))
    else:
        if not 1 <= args.shard_size <= 12 or not 0 <= args.shard < (len(packages) + args.shard_size - 1) // args.shard_size:
            parser.error('shard outside the bounded catalog plan')
        selected = packages[args.shard*args.shard_size:(args.shard+1)*args.shard_size]
    native_snapshot = None
    if args.mode == 'native-history':
        allowed = json.loads(Path(__file__).with_name('native-history-targets.json').read_text())
        if not 1 <= len(selected) <= 6 or not all(package in allowed for package in selected):
            parser.error('native historical base batches require one to six reviewed ABI targets')
        stamps = {allowed[package]['snapshot'] for package in selected}
        if len(stamps) != 1:
            parser.error('native historical base batch must share one exact snapshot')
        native_snapshot = stamps.pop()
    if args.list:
        print('\n'.join(selected))
    else:
        proof = json.loads(Path(__file__).with_name('c04-installed-review.json').read_text())
        identity = hashlib.sha256('\n'.join(sorted(packages)).encode()).hexdigest()
        matches_review = (proof.get('c04_source_commit') == BASELINE
                          and proof.get('catalog_candidate_count') == len(packages)
                          and proof.get('candidate_package_names_sha256') == identity
                          and proof.get('matching_already_installed_packages') == [])
        print(json.dumps({'total_candidates': len(packages), 'baseline': BASELINE, 'shard': args.shard,
                          'shard_size': args.shard_size, 'mode': args.mode, 'toolkit_scale_percent': args.toolkit_scale,
                          'c04_installed_readback_review_matches_catalog': matches_review,
                          'c04_installed_readback_sha256': proof.get('readback_sha256'),
                          'targeted': targeted, 'native_snapshot': native_snapshot, 'canonical_indices': [packages.index(package) for package in selected],
                          'packages': selected}))


if __name__ == '__main__':
    main()
