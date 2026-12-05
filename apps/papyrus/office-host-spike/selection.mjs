const MAX_SELECTION = 12_000;

export function normalizeProof(text) {
  return text.split(/\r?\n/).map(line => line.replace(/[ \t]+$/g, '').replace(/ {2,}/g, ' ')).join('\n');
}

function method(plugin, name, args, timeoutMs = 3500) {
  return new Promise((resolve, reject) => {
    const timer = setTimeout(() => reject(new Error('编辑器未响应，请重试。')), timeoutMs);
    try {
      plugin.executeMethod(name, args, result => { clearTimeout(timer); resolve(result); });
    } catch (err) {
      clearTimeout(timer); reject(err);
    }
  });
}

export function createSelectionFlow(plugin) {
  let snapshot = null;
  let draft = null;

  async function read() {
    const text = await method(plugin, 'GetSelectedText', [{ NewLine: true }]);
    if (typeof text !== 'string' || !text.trim()) throw new Error('当前没有可读取的文字选区。');
    if (text.length > MAX_SELECTION) throw new Error('选区过大，请缩小后再试。');
    return text;
  }

  return {
    async capture() {
      snapshot = null;
      draft = null;
      snapshot = await read();
      return snapshot;
    },
    proof() {
      if (snapshot === null) throw new Error('请先读取选区。');
      draft = normalizeProof(snapshot);
      return { text: draft, changed: draft !== snapshot };
    },
    canWrite() {
      // Only Writer selection replacement is in this spike. No accidental cell or shape writes.
      return plugin.info?.editorType === 'word' && snapshot !== null && draft !== null && draft !== snapshot;
    },
    async apply() {
      if (!this.canWrite()) throw new Error('这个模式没有可以写回的校样。');
      const current = await read();
      if (current !== snapshot) {
        snapshot = null; draft = null;
        throw new Error('当前选区已变化，没有修改文档。请重新读取。');
      }
      const value = draft;
      snapshot = null; draft = null;
      const complete = await method(plugin, 'PasteText', [value]);
      if (complete === false) throw new Error('编辑器拒绝了修改。');
      return value;
    },
  };
}
