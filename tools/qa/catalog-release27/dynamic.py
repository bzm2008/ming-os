"""Snapshot actual Debian signed APT DEP-11 identities used by the C04 provider."""
import apt
import hashlib
import json
from pathlib import Path
import subprocess
import yaml


def main():
    if not (Path('/.dockerenv').is_file() and Path('/etc/ming-catalog-release27-disposable').is_file()):
        raise RuntimeError('QA container required')
    cache = apt.Cache()
    packages = set()
    indices = []
    outputs = subprocess.check_output(
        ['apt-get', 'indextargets', '--format', '$(FILENAME)'], text=True).splitlines()
    for name in sorted(set(outputs)):
        path = Path(name)
        if '_dep11_Components-amd64.yml' not in path.name or not path.is_file():
            continue
        if not path.is_relative_to('/var/lib/apt/lists'):
            raise RuntimeError('unexpected index path')
        content = subprocess.check_output(['/usr/lib/apt/apt-helper', 'cat-file', name])
        indices.append({'filename': path.name, 'uncompressed_sha256': hashlib.sha256(content).hexdigest()})
        for item in yaml.load_all(content, Loader=yaml.CSafeLoader):
            if isinstance(item, dict) and item.get('Type') == 'desktop-application' and item.get('Package'):
                packages.add(item['Package'])
    if len(packages) < 1000 or not indices:
        raise RuntimeError('authenticated DEP-11 inventory too small; cannot establish the baseline')
    sources = {cache[name].candidate.source_name for name in packages
               if name in cache and cache[name].candidate}
    Path('/opt/catalog/dynamic.json').write_text(json.dumps({
        'packages': sorted(packages), 'source_packages': sorted(sources), 'indices': indices,
        'count': len(packages), 'scope': 'Debian 13 main signed APT DEP-11 current archive baseline',
    }) + '\n')


if __name__ == '__main__':
    main()
