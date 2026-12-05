const messages = new Map([
  ['sca_metadata_unavailable', '主站套餐与模型暂时无法读取。'],
  ['invalid_model_catalog', '主站模型列表格式暂时无法识别。'],
  ['android_package_unavailable', 'Android 安装包尚未发布。'],
]);

export function clientErrorMessage(error, fallback = '操作暂时无法完成，请稍后重试。') {
  if (typeof error === 'string') return error || fallback;
  const name = error?.name;
  const code = error?.code;
  const message = String(error?.message || '').trim();
  if (name === 'AbortError' || name === 'TimeoutError' || code === 'TIMEOUT') return '请求超时，请稍后重试。';
  if (/failed to fetch|networkerror|load failed/i.test(message)) return '暂时无法连接服务，请检查网络后重试。';
  if (messages.has(message)) return messages.get(message);
  return message || fallback;
}
