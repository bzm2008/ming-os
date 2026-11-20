export const previewOrigin = 'ming-preview://surface';
export const appOrigin = 'ming-preview://app';
export const bridgeRoute = `${previewOrigin}/bridge.js`;
export const shellRoute = (version) => `${previewOrigin}/show/${version}`;
export const appRoute = (version) => `${appOrigin}/${version}`;

export const appHeaders = {
  'Content-Type': 'text/html; charset=utf-8',
  'Content-Security-Policy': "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src data:; base-uri 'none'; form-action 'none'; sandbox allow-scripts",
  'Permissions-Policy': 'camera=(), microphone=(), geolocation=(), usb=(), serial=(), hid=(), payment=(), display-capture=(), autoplay=()',
  'Referrer-Policy': 'no-referrer',
  'X-Content-Type-Options': 'nosniff',
  'Cache-Control': 'no-store',
};

export function shellPage(version) {
  return `<!doctype html><html lang="en"><head><meta charset="utf-8"><title>Preview</title>
    <style>html,body,iframe { margin:0; width:100%; height:100%; border:0; display:block; background:white; }</style></head>
    <body><iframe id="preview" sandbox="allow-scripts" title="Mini app preview"></iframe>
    <script type="module" src="/bridge.js"></script>
    <span id="preview-url" hidden>${appRoute(version)}</span></body></html>`;
}
