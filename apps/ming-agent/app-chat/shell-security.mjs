export function normalizeVerification(value) {
  if (typeof value !== 'string' || value.includes(String.fromCharCode(92))) throw new Error('登录地址无法验证。');
  const url = new URL(value);
  if (url.origin !== 'https://sca-hub.cn' || url.username || url.password) {
    throw new Error('登录地址无法验证。');
  }
  return url.href;
}
