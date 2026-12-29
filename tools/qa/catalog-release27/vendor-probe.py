"""Bounded, unprivileged official DEB discovery. Never execute or publish binaries."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import time
import urllib.parse
import urllib.request

SOURCES = {
    'xmind': {
        'homepage': 'https://xmind.com/download',
        'entry': 'https://xmind.app/zen/download/linux_deb/',
        'artifact': 'https://dl3.xmind.app/Xmind-for-Linux-amd64bit-27.02.04042-202612282018.deb',
        'bytes': 243676418, 'existing_spark_listing': False,
    },
    'utools': {
        'homepage': 'https://www.u-tools.cn/download/',
        'entry': 'https://open.u-tools.cn/download/utools_8.1.1_amd64.deb',
        'artifact': 'https://res.u-tools.cn/release/utools_8.1.1_amd64.deb',
        'bytes': 93625264, 'existing_spark_listing': True,
    },
}


def valid_artifact(url, source):
    candidate = urllib.parse.urlsplit(url)
    fixed = urllib.parse.urlsplit(source['artifact'])
    return (candidate.scheme == 'https' and candidate.username is None and candidate.password is None
            and not candidate.fragment and candidate._replace(query='') == fixed
            and (not candidate.query if not source['existing_spark_listing'] else len(candidate.query) <= 4096))


class KnownOfficialRedirect(urllib.request.HTTPRedirectHandler):
    def __init__(self, source):
        self.source = source

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if req.full_url != self.source['entry'] or not valid_artifact(newurl, self.source):
            raise RuntimeError('vendor release URL changed; review required')
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def stream(source, target):
    opener = urllib.request.build_opener(KnownOfficialRedirect(source))
    request = urllib.request.Request(source['entry'], headers={'User-Agent': 'Ming-Store-Review/1'})
    digest = hashlib.sha256()
    started = time.monotonic()
    with opener.open(request, timeout=30) as response, target.open('xb') as output:
        if response.status != 200 or not valid_artifact(response.geturl(), source):
            raise RuntimeError('official artifact identity mismatch')
        size = int(response.headers.get('Content-Length', 0))
        if size != source['bytes'] or size <= 0 or size > 400*1024**2:
            raise RuntimeError('official published artifact size changed')
        for chunk in iter(lambda: response.read(1024*1024), b''):
            if output.tell() == 0 and not chunk.startswith(b'!<arch>\n'):
                raise RuntimeError('source did not deliver a Debian archive')
            if output.tell() + len(chunk) > size or time.monotonic() - started > 300:
                raise RuntimeError('vendor transfer limit exceeded')
            digest.update(chunk)
            output.write(chunk)
        if output.tell() != size:
            raise RuntimeError('vendor download truncated')
    return digest.hexdigest()


def inspect(path):
    fields = subprocess.check_output(['dpkg-deb', '--showformat=${Package}\t${Version}\t${Architecture}\t${Installed-Size}',
                                      '--show', str(path)], universal_newlines=True, timeout=30).split('\t')
    if len(fields) != 4 or not re.fullmatch(r'[a-z0-9][a-z0-9+.-]+', fields[0]) or fields[2] != 'amd64':
        raise RuntimeError('vendor DEB package identity invalid')
    contents = subprocess.check_output(['dpkg-deb', '--contents', str(path)], timeout=120, universal_newlines=True)
    desktop_ids = sorted(set(re.findall(r'\s\./usr/share/applications/([A-Za-z0-9_.+-]+\.desktop)$', contents, re.M)))
    if not fields[1] or not desktop_ids:
        raise RuntimeError('vendor DEB lacks exact version or desktop entry')
    return {'package': fields[0], 'version': fields[1], 'architecture': fields[2],
            'installed_size_kib': int(fields[3]), 'desktop_ids': desktop_ids}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--app', choices=SOURCES, required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    if (os.geteuid() == 0 or os.environ.get('GITHUB_ACTIONS') != 'true'
            or os.environ.get('RUNNER_ENVIRONMENT') != 'github-hosted'
            or os.environ.get('GITHUB_REPOSITORY') != 'bzm2008/ming-os'
            or os.environ.get('GITHUB_REF') != 'refs/heads/codex/ming-os-27-release'):
        parser.error('unprivileged isolated repository CI worker required')
    source = SOURCES[args.app]
    report = {'app_id': args.app, **source, 'passed': False,
              'publisher_signature_verified': False, 'installed': False, 'runtime_tested': False}
    try:
        with tempfile.TemporaryDirectory(prefix='ming-release-vendor-') as directory:
            package = Path(directory) / 'official.deb'
            report['computed_sha256'] = stream(source, package)
            report['identity'] = inspect(package)
            report['passed'] = True
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
        report['failure'] = str(error) if type(error) is RuntimeError else type(error).__name__
    args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n')
    return 0 if report['passed'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
