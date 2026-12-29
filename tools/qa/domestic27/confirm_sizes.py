"""Bind installed size and launcher to pre-reviewed publisher binaries, without execution."""
import json
import os
from pathlib import Path
import runpy
import sys
import tempfile

HERE = Path(__file__).resolve().parent
AUDIT = runpy.run_path(str(HERE/"audit.py"))
require = AUDIT['require']


def confirm(key, item, proof):
    require(item['app_id']==key and item['architecture']=='amd64' and item['format']=='deb'
            and not item.get('requires_explicit_license_acceptance_for_runtime')
            and item['releases'][0].get('source_license'), 'unknown terms or architecture')
    release = item['releases'][0]
    with tempfile.TemporaryDirectory(prefix='ming-recheck-') as temp:
        path = Path(temp) / 'package.deb'
        receipt = AUDIT['download'](release, path)
        meta = AUDIT['inspect_deb'](path)
        entry, = meta['desktop_entries']
        require(meta['package']==proof['package'] and meta['version']==proof['version']
                and entry['id']==proof['desktop'] and entry['Exec']==proof['exec']
                and '--no-sandbox' not in proof['exec'] and '--disable-seccomp' not in proof['exec'],
                'unverified installed identity')
        return dict(package=meta['package'], version=meta['version'], installed_bytes=meta['installed_bytes'],
                    desktop=entry['id'], download=receipt, prior_evidence=proof['digest'], size_source=meta['size_source'])


def main():
    require(__debug__ and sys.flags.isolated and os.getuid()==os.geteuid()!=0 and sys.platform=='linux'
            and os.environ.get('GITHUB_REPOSITORY')=='bzm2008/ming-os'
            and os.environ.get('GITHUB_REF')=='refs/heads/codex/ming-os-27-release'
            and os.environ.get('GITHUB_ACTIONS')=='true'
            and os.environ.get('RUNNER_ENVIRONMENT')=='github-hosted', 'disposable runner required')
    reviewed = json.loads((HERE/'deb-identities.json').read_bytes())['identities']
    data = json.loads((HERE/'releases.json').read_bytes())
    AUDIT['validate_manifest'](data)
    releases = {row['app_id']:row for row in data['applications']}
    requested = sys.argv[2:]
    require(1 <= len(requested)<=6 and len(set(requested))==len(requested)
            and all(key in reviewed for key in requested), 'unreviewed request')
    result = {}
    for key in requested:
        try:
            result[key] = confirm(key, releases[key], reviewed[key])
        except Exception as error:
            result[key] = dict(error=type(error).__name__)
    with Path(sys.argv[1]).open('x') as fp:
        json.dump(result,fp,sort_keys=True,indent=2)
    return int(any("error" in data for data in result.values()))


if __name__ == '__main__':
    raise SystemExit(main())
