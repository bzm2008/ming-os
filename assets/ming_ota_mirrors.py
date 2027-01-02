"""Bounded release downloads for signed Ming OS ISO manifests."""
import concurrent.futures
import hashlib
import ipaddress
import socket
import ssl
import stat
import threading
import time
from urllib.request import getproxies
import http.client
import json
import os
import re
import sys
from pathlib import Path
from urllib.parse import urlsplit

PREFIX = 'https://github.com/bzm2008/ming-os/releases/download/'
ASSET = re.compile(re.escape(PREFIX) + r'([a-zA-Z0-9][a-zA-Z0-9._-]{0,180})/(ming-os-[a-zA-Z0-9._-]+\.iso)(\.part[0-9]{3})?')
GITEE_REPOS = ('bai-sca/ming-os-updates', 'bai-sca/ming-os-updates-2', 'bai-sca/ming-os-updates-3')
GITEE_PREFIX = f'https://gitee.com/{GITEE_REPOS[0]}/releases/download/'
GITEE_ASSET = re.compile(
    r'https://gitee\.com/(?:' + '|'.join(map(re.escape, GITEE_REPOS)) + r')/releases/download/'
    r'([a-zA-Z0-9][a-zA-Z0-9._-]{0,180})/(ming-os-[a-zA-Z0-9._-]+\.iso)(\.part[0-9]{3})'
)
R2_PREFIX = 'https://downloads.sca-hub.cn/'
PRODUCTION = (R2_PREFIX, 'https://ming.sca-hub.cn/')
BLOCK = 1024 * 1024


def validate_parts(parts, filename, size, source='github'):
    if not isinstance(parts, list) or not 1 <= len(parts) <= 32:
        raise ValueError('invalid part count')
    total = 0
    tag = None
    for index, part in enumerate(parts, 1):
        match = (GITEE_ASSET if source == 'gitee' else ASSET).fullmatch(part['url'])
        suffix = f'.part{index:03d}' if source == 'gitee' or len(parts) > 1 else None
        if not match or match[2] != filename or match[3] != suffix or (tag and match[1] != tag):
            raise ValueError('unexpected release asset')
        tag = match[1]
        limit = 100000000 if source == 'gitee' else 2**31 - 1
        if type(part['size']) is not int or not 0 < part['size'] <= limit:
            raise ValueError('invalid part size')
        if not re.fullmatch('[0-9a-fA-F]{64}', part['sha256']):
            raise ValueError('invalid part hash')
        total += part['size']
    if type(size) is not int or size <= 0 or (total > size if source == 'gitee' else total != size):
        raise ValueError('part sizes do not match ISO')


def validate_manifest(doc):
    name = doc.get('filename') or doc.get('iso_name') or f"ming-os-{doc.get('version') or doc['latest_version']}.iso"
    mirrors = doc.get('download_mirrors', [])
    if not isinstance(mirrors, list) or len(mirrors) > 8:
        raise ValueError('invalid mirrors')
    if 'github_parts' in doc:
        validate_parts(doc['github_parts'], name, doc['size'])
    if 'gitee_parts' in doc:
        validate_parts(doc['gitee_parts'], name, doc['size'], 'gitee')
    urls = [doc[key] for key in ('download_url', 'url') if doc.get(key) is not None]
    if not urls:
        raise ValueError('missing ISO URL')
    urls.extend(mirrors)
    for url in urls:
        if not isinstance(url, str) or re.search(r'[\s\x00-\x1f\x7f@#\\]', url):
            raise ValueError('invalid URL')
        if not url.startswith(PRODUCTION):
            match = ASSET.fullmatch(url)
            if not match or match[2] != name or match[3]:
                raise ValueError('untrusted ISO mirror')
    return list(dict.fromkeys(urls))


def request(url, offset):
    parsed = urlsplit(url)
    conn = http.client.HTTPSConnection(parsed.netloc, timeout=30)
    path = parsed.path + ('?' + parsed.query if parsed.query else '')
    headers = {'User-Agent': 'Ming-OS-OTA', 'Connection': 'close'}
    if offset:
        headers['Range'] = f'bytes={offset}-'
    conn.request('GET', path, headers=headers)
    return conn.getresponse()


def open_asset(url, offset, size):
    gitee = GITEE_ASSET.fullmatch(url)
    if not gitee and not ASSET.fullmatch(url):
        raise ValueError('unexpected release URL')
    if gitee and offset:
        raise ValueError('Gitee byte ranges are unsupported')
    response = request(url, offset)
    if gitee and response.status in (301, 302, 303, 307, 308):
        repository = url.split('/releases/download/', 1)[0]
        filename = re.escape(gitee[2] + gitee[3])
        # Only the observed two-hop chain is allowed. The attachment must
        # belong to the original repository and both hops keep the filename.
        destinations = (
            re.escape(repository) + r'/attach_files/[0-9]+/download/' + filename,
            r'https://foruda\.gitee\.com/attach_file/[0-9]+/' + filename
            + r'(?:\?[^\s\x00-\x1f\x7f#\\]*)?',
        )
        for destination in destinations:
            location = response.headers.get('Location', '')
            status = response.status
            response.close()
            if status != 302 or not re.fullmatch(destination, location):
                raise ValueError('unexpected Gitee redirect')
            response = request(location, 0)
    elif not gitee and response.status in (301, 302, 303, 307, 308):
        location = response.headers.get('Location', '')
        response.close()
        if not re.fullmatch(r'https://release-assets\.githubusercontent\.com/[^\s#\\]+', location):
            raise ValueError('unexpected GitHub redirect')
        response = request(location, offset)
    if (response.status != (206 if offset else 200)
            or response.headers.get('Content-Length') != str(size - offset)
            or (offset and response.headers.get('Content-Range') != f'bytes {offset}-{size-1}/{size}')):
        response.close()
        raise ValueError('invalid release response or byte range')
    return response


def download_parts(parts, target, iso_size=None):
    # Keep one checksum-bound partial file, including across mirror changes.
    transferred = False
    fd = os.open(target, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, 'r+b') as output:
        start = 0
        for part in parts:
            size = part['size']
            digest = hashlib.sha256()
            offset = 0
            while offset < size:
                chunk = output.read(min(BLOCK, size - offset))
                if not chunk:
                    break
                digest.update(chunk)
                offset += len(chunk)
            if offset == size and digest.hexdigest() == part['sha256'].lower():
                start += size
                continue
            # Repair a bad complete cache once. Gitee also restarts incomplete
            # parts because it cannot serve byte ranges. Keep later cached data.
            if offset == size or GITEE_ASSET.fullmatch(part['url']):
                output.seek(start)
                offset = 0
                digest = hashlib.sha256()
            while True:
                request_offset = offset
                with open_asset(part['url'], offset, size) as response:
                    while offset < size:
                        chunk = response.read(min(BLOCK, size - offset))
                        if not chunk:
                            raise OSError('short release response')
                        transferred = True
                        output.write(chunk)
                        digest.update(chunk)
                        offset += len(chunk)
                if digest.hexdigest() == part['sha256'].lower():
                    break
                if not request_offset or not ASSET.fullmatch(part['url']):
                    if os.fstat(output.fileno()).st_size <= start + size:
                        output.truncate(start)
                    raise ValueError('part checksum mismatch')
                # A resumed GitHub part may contain a corrupt cached prefix.
                # Restart once. The next request has offset zero and cannot retry.
                output.seek(start)
                offset = 0
                digest = hashlib.sha256()
            start += size
        # Legacy two-argument GitHub calls imply full coverage. An explicit
        # signed size also identifies complete Gitee coverage.
        if iso_size is None and parts and all(ASSET.fullmatch(part['url']) for part in parts):
            iso_size = start
        if start == iso_size:
            output.truncate(start)
    return transferred


HOST = "downloads.sca-hub.cn"
PROBE_START = 65536
PROBE_BYTES = 1024 * 1024
PROBE_SECONDS = 8
CHUNK_BYTES = 16 * 1024 * 1024
CHUNK_SECONDS = 75
MIN_ACCEL_BYTES = 32 * 1024 * 1024
MAX_ROUTES = 2
MAX_ISO_BYTES = 8 * 1024 * 1024 * 1024
READ_BYTES = 64 * 1024
STRONG_ETAG = re.compile(r'^"[!-~]+"$')
HEX64 = re.compile(r'^[a-f0-9]{64}$')

class RangeError(Exception):
    """Transport or ordinary inconsistent range; a verified standby can be tried."""
class PolicyError(Exception):
    """Untrusted identity, denial, or local safety stop; no alternate routes."""

class Target:
    def __init__(self, url, size, sha256, etag=None):
        u=urlsplit(url)
        if u.scheme != 'https' or not u.hostname or u.username or u.password or u.query or u.fragment:
            raise PolicyError('HTTPS literal origin URL only; no credentials, query or fragment')
        if type(size) is not int or size <= PROBE_START:
            raise PolicyError('size must be an exact integer > 65536')
        if not isinstance(sha256,str) or not HEX64.fullmatch(sha256):
            raise PolicyError('provide independent lowercase release SHA-256')
        if etag is not None and not valid_etag(etag):
            raise PolicyError('strong ETag required if supplied')
        self.url=url; self.hostname=u.hostname; self.port=u.port or 443
        self.path=u.path or '/'; self.size=size; self.sha256=sha256; self.etag=etag

def valid_etag(s):
    return isinstance(s,str) and STRONG_ETAG.fullmatch(s) and s.count('"')==2

def public_target(url, size, sha256, etag=None):
    t=Target(url,size,sha256,etag)
    # Scope is this public ISO host only. No arbitrary IP mapping or proxy endpoints.
    # Exact digest on immutable OTA path, or published friendly stable ISO filename.
    ota = t.path == '/ota/%s.iso'%sha256
    stable = bool(re.fullmatch(r'/ming-os-[A-Za-z0-9._-]+\.iso',t.path))
    if t.size>MAX_ISO_BYTES:
        raise PolicyError('ISO exceeds 8GiB prototype ceiling')
    if t.hostname != HOST or t.port != 443 or not (ota or stable):
        raise PolicyError('only verified public Ming OS ISO URLs on %s are supported'%HOST)
    return t

class Sample:
    def __init__(self,data,etag,seconds):
        self.data=data; self.etag=etag; self.seconds=max(0.001,seconds)
    @property
    def bps(self): return len(self.data)/self.seconds

class Route:
    def __init__(self,ip,bps):
        self.ip=ip; self.bps=float(bps)

def current_public_ipv4():
    # Resolve this exact hostname using current OS DNS. Do not sweep/expand CF IP space.
    eps = socket.getaddrinfo(HOST,443,socket.AF_INET,socket.SOCK_STREAM)
    values=[]
    for ep in eps:
        s=ep[4][0]; address=ipaddress.ip_address(s)
        if (address.version == 4 and address.is_global and not address.is_multicast
                and not address.is_reserved and s not in values):
            values.append(s)
    if not values: raise RangeError('no public DNS IPv4 candidates for '+HOST)
    return values[:MAX_ROUTES]

class PinnedTLS(http.client.HTTPSConnection):
    """Connect to an IP from the current DNS answer, with the original server hostname."""
    def __init__(self,target,ip,timeout,ctx):
        super().__init__(target.hostname,target.port,timeout=timeout,context=ctx)
        self.ip=ip; self.original_context=ctx; self.wire=None
    def connect(self):
        raw=socket.create_connection((self.ip,self.port),self.timeout)
        try:
            # No insecure context or hostname override. CF's cert sees the original DNS name.
            self.sock=self.original_context.wrap_socket(raw,server_hostname=self.host)
            self.wire=self.sock
        except BaseException:
            raw.close(); raise

def _remaining(deadline, wire=None):
    left=deadline-time.monotonic()
    if left<=0: raise RangeError('bounded range deadline exceeded')
    if wire is not None:
        wire.settimeout(left)
    return left

def _one_header(response,key,required=True):
    values=[v.strip() for k,v in response.getheaders() if k.lower()==key.lower()]
    if len(values)!=1:
        if not values and not required: return None
        raise RangeError('missing or ambiguous '+key)
    return values[0]

def fetch_range(target,ip,start,end,timeout=CHUNK_SECONDS,ctx=None):
    """One strictly bounded GET. Never consume a full response or follow redirects."""
    if start<0 or end<start or end>=target.size: raise ValueError('invalid range')
    requested=end-start+1
    if requested>CHUNK_BYTES: raise ValueError('range exceeds max 16MiB')
    started=time.monotonic(); deadline=started+timeout
    if ctx is None:
        ctx = ssl.create_default_context()
        ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    if not ctx.check_hostname or ctx.verify_mode != ssl.CERT_REQUIRED:
        raise PolicyError('TLS verification may not be disabled')
    connection=PinnedTLS(target,ip,timeout,ctx)
    response=None
    try:
        # Start TLS explicitly so header and body time budgets share one deadline.
        connection.connect()
        _remaining(deadline,connection.wire)
        headers={'Range':'bytes=%d-%d'%(start,end),'Accept-Encoding':'identity',
                 'Connection':'close','User-Agent':'Ming-OS-OTA'}
        if target.etag: headers['If-Match']=target.etag
        connection.request('GET',target.path,headers=headers)
        _remaining(deadline,connection.wire)
        response=connection.getresponse()
        status=response.status
        # Never evade access challenges, HTTP redirects, or object-identity mismatch.
        if 300<=status<500:
            raise PolicyError('HTTP %d; stopped (no alternate IP)'%status)
        if status!=206:
            raise RangeError('HTTP %d; exact 206 required (body not consumed)'%status)
        want='bytes %d-%d/%d'%(start,end,target.size)
        if _one_header(response,'Content-Range')!=want:
            raise RangeError('Content-Range mismatch (body not consumed)')
        if _one_header(response,'Content-Length')!=str(requested):
            raise RangeError('Content-Length mismatch (body not consumed)')
        if _one_header(response,'Content-Encoding',False) not in (None,'identity'):
            raise RangeError('encoded content rejected')
        if _one_header(response,'Transfer-Encoding',False) is not None:
            raise RangeError('ambiguous transfer encoding rejected')
        tag=_one_header(response,'ETag')
        if not valid_etag(tag) or (target.etag is not None and target.etag != tag):
            raise RangeError('strong ETag mismatch (body not consumed)')
        result=bytearray()
        while len(result)<requested:
            _remaining(deadline,connection.wire)
            piece=response.read1(min(READ_BYTES,requested-len(result)))
            if not piece: raise RangeError('short range response')
            result.extend(piece)
        _remaining(deadline)
        return Sample(bytes(result),tag,time.monotonic()-started)
    except ssl.SSLError as e:
        # A TLS trust or negotiation failure is not routed around.
        raise PolicyError('TLS validation/negotiation failed: '+type(e).__name__) from None
    except (OSError,http.client.HTTPException) as e:
        raise RangeError('connection/range failure: '+type(e).__name__) from None
    finally:
        if response is not None: response.close()
        connection.close()

def probe_candidates(target,ips,fetch=fetch_range,ctx=None,report=None):
    """Serial probes prevent two simultaneous candidates competing for the same access link."""
    if not ips or len(ips)>MAX_ROUTES: raise PolicyError('invalid candidate count')
    good=[]; seen_tag=target.etag; seen_sha=None
    end=min(target.size-1,PROBE_START+PROBE_BYTES-1)
    for ip in ips:
        try:
            # When no signed/expected ETag is supplied, require all working paths to
            # agree with the first strong observed ETag, then pin it for all data GETs.
            sample=fetch(target,ip,PROBE_START,end,PROBE_SECONDS,ctx)
            if len(sample.data)!=end-PROBE_START+1 or not valid_etag(sample.etag):
                raise RangeError('probe returned nonexact bytes/ETag')
            if seen_tag and sample.etag!=seen_tag:
                raise PolicyError('candidate responses disagree on ETag')
            sample_sha=hashlib.sha256(sample.data).hexdigest()
            if seen_sha and seen_sha!=sample_sha:
                raise PolicyError('candidate same Range has inconsistent bytes')
            seen_sha=sample_sha
            seen_tag=sample.etag
            good.append(Route(ip,sample.bps))
            if report is not None:
                report.append({'ip':ip,'range':[PROBE_START,end],'bytes':len(sample.data),
                               'seconds':round(sample.seconds,6),'MBps':round(sample.bps/1e6,6),
                               'etag':sample.etag,'sample_sha256':sample_sha,
                               'status':'206 exact'})
        except RangeError as e:
            if report is not None: report.append({'ip':ip,'status':'unavailable','reason':str(e)})
    if not good: raise RangeError('no exact HTTPS Range route')
    target.etag=seen_tag
    return sorted(good,key=lambda r:r.bps,reverse=True)

class RoutePool:
    def __init__(self,routes):
        self.rates={r.ip:r.bps for r in routes}; self.cool={r.ip:0 for r in routes}
        self.lock=threading.Lock(); self.stop=threading.Event()
    def order(self):
        now=time.monotonic()
        with self.lock:
            return sorted(self.rates,key=lambda ip:(self.cool[ip]>now,-self.rates[ip]))
    def success(self,ip,bps):
        with self.lock:
            # Observe full chunks too. If throughput drops sharply, favor a healthy
            # previously measured standby for subsequent chunks. No redo of valid data.
            old=self.rates[ip]
            self.rates[ip]=bps*0.8 + old*0.2
            if bps<old*0.35: self.cool[ip]=time.monotonic()+30
            else: self.cool[ip]=0
    def fail(self,ip):
        with self.lock:
            self.rates[ip]*=0.25; self.cool[ip]=time.monotonic()+30


def accelerate_r2(target, path, *, resolve=current_public_ipv4, fetch=fetch_range,
                  ctx=None, chunk=CHUNK_BYTES, min_size=MIN_ACCEL_BYTES):
    """Append bounded batches only to the OTA's existing checksum-bound prefix.

    No sparse file or second image. A complete batch becomes contiguous before
    ordinary wget can resume. The enclosing OTA validates the whole signed SHA
    again before promoting the ISO and never treats a partial as a receipt.
    """
    if target.size < min_size or getproxies().get('https') or getproxies().get('all'):
        raise RangeError('standard downloader preferred for small files or configured proxy')
    try:
        fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    except OSError as exc:
        raise PolicyError('unsafe or unavailable partial path') from exc
    with os.fdopen(fd, 'r+b') as output:
        info = os.fstat(output.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise PolicyError('unsafe partial file')
        original = info.st_size
        if original >= target.size:
            raise RangeError('complete-size cache remains under existing OTA policy')
        ips = resolve()
        if len(ips) < 2:
            raise RangeError('no second eligible DNS route')
        routes = probe_candidates(target, ips, fetch=fetch, ctx=ctx)
        pool = RoutePool(routes)
        def get(start, end):
            for ip in pool.order():
                if pool.stop.is_set():
                    raise PolicyError('download stopped')
                try:
                    sample = fetch(target, ip, start, end, CHUNK_SECONDS, ctx)
                    if len(sample.data) != end - start + 1 or sample.etag != target.etag:
                        raise RangeError('range identity mismatch')
                    pool.success(ip, sample.bps)
                    return sample.data
                except PolicyError:
                    pool.stop.set()
                    raise
                except RangeError:
                    pool.fail(ip)
            raise RangeError('measured routes unavailable')

        offset = original
        output.seek(offset)
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as executor:
            while offset < target.size:
                bounds = [(start, min(start + chunk - 1, target.size - 1))
                          for start in range(offset, min(offset + chunk * 2, target.size), chunk)]
                futures = [executor.submit(get, start, end) for start, end in bounds]
                # Stop on policy failures; don't commit either half of a failed batch.
                try:
                    batch = [future.result() for future in futures]
                except BaseException:
                    pool.stop.set()
                    for future in futures:
                        future.cancel()
                    raise
                for data in batch:
                    output.write(data)
                    offset += len(data)
                output.flush()
                os.fsync(output.fileno())
                print(f"R2 accelerated {offset}/{target.size}", file=sys.stderr, flush=True)
        output.seek(0)
        digest = hashlib.sha256()
        for block in iter(lambda: output.read(BLOCK), b''):
            digest.update(block)
        if digest.hexdigest() != target.sha256:
            # Recover the old prefix so ordinary wget can use its own existing
            # corrupt-prefix repair. Never pass newly corrupted bytes to it.
            output.truncate(original)
            output.flush()
            os.fsync(output.fileno())
            raise RangeError('whole ISO SHA256 mismatch; old prefix retained')


def main(args):
    action, manifest, *params = args
    doc = json.loads(Path(manifest).read_bytes())
    urls = validate_manifest(doc)
    if action == 'list':
        candidates = [url for url in urls if url.startswith(R2_PREFIX)]
        candidates.extend(source for source in ('gitee_parts', 'github_parts') if source in doc)
        candidates.extend(url for url in urls if ASSET.fullmatch(url))
        # Legacy production URLs are only useful to manifests without any of
        # the three current sources. They never join the new fallback chain.
        for candidate in candidates or urls:
            print(candidate)
        return
    if action == 'accelerate-r2':
        url, target = params
        if url not in urls or doc.get('update_type', 'major') != 'major':
            raise ValueError('not an eligible signed ISO candidate')
        if not re.fullmatch(r'https://downloads\.sca-hub\.cn/(?:ota/[a-f0-9]{64}\.iso|ming-os-[A-Za-z0-9._-]+\.iso)', url):
            raise RangeError('legacy direct URL uses standard downloader')
        target_info = public_target(url, doc['size'], (doc.get('checksum') or doc['sha256']).lower())
        accelerate_r2(target_info, target)
        return
    if action != 'get':
        raise ValueError('unknown operation')
    url, target = params
    if url in ('gitee_parts', 'github_parts'):
        parts = doc[url]
    elif url in urls and ASSET.fullmatch(url):
        parts = [dict(url=url, size=doc['size'], sha256=doc.get('checksum') or doc['sha256'])]
    else:
        raise ValueError('not a release candidate')
    if not download_parts(parts, target, iso_size=doc['size']):
        print('cache')


if __name__ == '__main__':
    try:
        main(sys.argv[1:])
    except PolicyError as error:
        print(f'Ming OTA accelerated route stopped: {error}', file=sys.stderr)
        sys.exit(2)
    except RangeError as error:
        print(f'Ming OTA accelerated route unavailable: {error}', file=sys.stderr)
        sys.exit(1)
    except (KeyError, TypeError, ValueError, OSError, http.client.HTTPException) as error:
        sys.exit(f'Ming OTA mirror unavailable ({type(error).__name__})')
