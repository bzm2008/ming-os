"""Snapshot actual Debian signed APT DEP-11 identities used by the C04 provider."""
import apt
import gc
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import time

import psutil
import yaml


def main():
    # BuildKit does not expose /.dockerenv during a Docker RUN layer. The
    # root-owned fixture sentinel and exact installed script distinguish this
    # read-only build-time index probe from runtime package mutations.
    if not (os.geteuid() == 0 and Path(__file__).resolve() == Path('/opt/catalog/dynamic.py')
            and Path('/etc/ming-catalog-release27-disposable').is_file()):
        raise RuntimeError('disposable fixture build required')
    process = psutil.Process()
    baseline_pss = process.memory_full_info().pss
    started = time.monotonic()
    cache = apt.Cache()
    cold_open_seconds = time.monotonic() - started
    spec = importlib.util.spec_from_file_location('storecore', '/opt/catalog/ming-store-core.py')
    core = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(core)
    provider = core.DebianAptProvider('/usr/share/ming-os/store/catalog', appstream_paths=())
    additions = [item for item in provider.refresh_catalog() if item.get('origin') == 'debian-main']
    started = time.monotonic()
    trusted = 0
    for item in additions:
        package = cache[item['package_name']].candidate if item['package_name'] in cache else None
        if package and provider._debian_main_candidate(item, package.version, cache):
            trusted += 1
    batch_lookup_seconds = time.monotonic() - started
    after_lookup_pss = process.memory_full_info().pss
    repeated_seconds = []
    for item in additions[:3]:
        started = time.monotonic()
        separate = apt.Cache()
        package = separate[item['package_name']].candidate
        provider._debian_main_candidate(item, package.version, separate)
        repeated_seconds.append(round(time.monotonic() - started, 4))
        separate.close()
    benchmark = {'cold_cache_open_seconds': round(cold_open_seconds, 4),
                 'batch_lookup_seconds': round(batch_lookup_seconds, 4),
                 'batch_count': len(additions), 'trusted_candidates': trusted,
                 'repeated_cache_open_and_lookup_seconds': repeated_seconds,
                 'pss_baseline_bytes': baseline_pss, 'pss_after_batch_bytes': after_lookup_pss}
    print(json.dumps({'apt_candidate_benchmark': benchmark}), flush=True)
    if trusted == 0:
        raise RuntimeError('actual python-apt candidate trust API rejected every managed Debian entry')
    # Measure both cache paths before parsing the large DEP-11 YAML. Otherwise
    # its allocations obscure the APT cache's memory footprint.
    cache.close()
    gc.collect()
    benchmark['pss_after_direct_cache_close_bytes'] = process.memory_full_info().pss
    started = time.monotonic()
    batched = provider.trusted_debian_main_versions(additions)
    benchmark['product_batch_open_lookup_close_seconds'] = round(time.monotonic() - started, 4)
    benchmark['product_batch_trusted_candidates'] = len(batched)
    gc.collect()
    benchmark['pss_after_product_batch_close_bytes'] = process.memory_full_info().pss
    print(json.dumps({'apt_candidate_benchmark_complete': benchmark}), flush=True)
    if len(batched) != trusted:
        raise RuntimeError('batched Store candidate verification differs from direct APT trust results')
    packages = set()
    indices = []
    outputs = subprocess.check_output(
        ['apt-get', 'indextargets', '--format', '$(FILENAME)'], universal_newlines=True).splitlines()
    for name in sorted(set(outputs)):
        path = Path(name)
        if '_dep11_Components-amd64.yml' not in path.name or not path.is_file():
            continue
        try:
            path.resolve().relative_to('/var/lib/apt/lists')
        except ValueError:
            raise RuntimeError('unexpected index path')
        content = subprocess.check_output(['/usr/lib/apt/apt-helper', 'cat-file', name])
        indices.append({'filename': path.name, 'uncompressed_sha256': hashlib.sha256(content).hexdigest()})
        for item in yaml.load_all(content, Loader=yaml.CSafeLoader):
            if isinstance(item, dict) and item.get('Type') == 'desktop-application' and item.get('Package'):
                packages.add(item['Package'])
    if len(packages) < 1000 or not indices:
        raise RuntimeError('authenticated DEP-11 inventory too small; cannot establish the baseline')
    cache = apt.Cache()
    sources = {cache[name].candidate.source_name for name in packages
               if name in cache and cache[name].candidate}
    cache.close()
    Path('/opt/catalog/dynamic.json').write_text(json.dumps({
        'packages': sorted(packages), 'source_packages': sorted(sources), 'indices': indices,
        'count': len(packages), 'apt_candidate_benchmark': benchmark, 'scope': 'Debian 13 main signed APT DEP-11 current archive baseline',
    }) + '\n')


if __name__ == '__main__':
    main()
