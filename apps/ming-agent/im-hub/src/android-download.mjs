const releaseApi = 'https://sca-hub.cn/api/ming-tea/download/latest?platform=android&arch=arm64';
const artifactPath = /^\/downloads\/ming-tea\/Ming-Tea-android-arm64-[A-Za-z0-9._-]+\.apk$/u;

function unavailable(status = 502) {
  return new Response('Android 安装包暂时无法下载。', {
    status,
    headers: {'content-type': 'text/plain; charset=utf-8', 'cache-control': 'no-store'},
  });
}

export async function androidDownload(request, fetchImpl = fetch) {
  if (request.method !== 'GET' && request.method !== 'HEAD') {
    return new Response('Method not allowed', {status: 405, headers: {allow: 'GET, HEAD'}});
  }

  try {
    const upstream = await fetchImpl(releaseApi, {method: request.method, redirect: 'manual'});
    if (![301, 302, 303, 307, 308].includes(upstream.status)) return unavailable(upstream.status === 404 ? 404 : 502);

    const location = upstream.headers.get('location');
    if (!location) return unavailable();
    const artifact = new URL(location, releaseApi);
    if (artifact.protocol !== 'https:' || artifact.origin !== 'https://sca-hub.cn' || !artifactPath.test(artifact.pathname)) {
      return unavailable();
    }

    const response = await fetchImpl(artifact.href, {method: request.method, redirect: 'error'});
    const contentType = (response.headers.get('content-type') || '').split(';', 1)[0].trim().toLowerCase();
    if (!response.ok || !['application/vnd.android.package-archive', 'application/octet-stream'].includes(contentType)) {
      return unavailable(response.status === 404 ? 404 : 502);
    }

    const headers = new Headers({
      'content-type': contentType,
      'content-disposition': `attachment; filename="${artifact.pathname.split('/').at(-1)}"`,
      'cache-control': 'no-store',
      'x-content-type-options': 'nosniff',
    });
    for (const name of ['content-length', 'accept-ranges']) {
      const value = response.headers.get(name);
      if (value) headers.set(name, value);
    }
    return new Response(request.method === 'HEAD' ? null : response.body, {status: 200, headers});
  } catch {
    return unavailable();
  }
}
