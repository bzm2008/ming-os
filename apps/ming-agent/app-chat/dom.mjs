export function element(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text != null) node.textContent = text;
  return node;
}

export function putText(node, value) {
  if (node.textContent !== value) node.textContent = value;
}

export function button(className, text, onClick) {
  const node = element('button', className, text);
  node.type = 'button';
  node.addEventListener('click', onClick);
  return node;
}

export function messageOf(error) {
  const value = String(error?.message ?? error ?? '').replace(/^Error invoking remote method '[^']+': (?:Error: )?/, '').trim();
  if (!value) return '操作暂时无法完成，请稍后重试。';
  if (/failed to fetch|networkerror|load failed/i.test(value)) return '暂时无法连接服务，请检查网络后重试。';
  if (/timeout|timed out|aborted/i.test(value)) return '请求超时，请稍后重试。';
  return value;
}

export function setNotice(node, text = '', error = false) {
  putText(node, text);
  node.hidden = !text;
  node.toggleAttribute('data-error', Boolean(text && error));
}
