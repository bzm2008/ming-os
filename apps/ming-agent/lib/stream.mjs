// D-Bus Stream API 封装
// 参考：apps/ming-browser/extension/sidebar/sidebar.js

import dbus from 'dbus-next';

const BUS_NAME = 'os.ming.AI1';
const OBJECT_PATH = '/os/ming/AI1';
const INTERFACE_NAME = 'os.ming.AI1';

let bus;
let proxy;

async function ensureConnection() {
  if (proxy) return proxy;

  bus = dbus.sessionBus();
  const obj = await bus.getProxyObject(BUS_NAME, OBJECT_PATH);
  proxy = obj.getInterface(INTERFACE_NAME);
  return proxy;
}

/**
 * 订阅 Stream 事件
 * @param {string} requestId - 请求 ID（与 Respond 调用对应）
 * @param {Object} handlers - 事件处理器
 * @param {Function} handlers.onDelta - (seq, text) => void
 * @param {Function} handlers.onDone - () => void
 * @param {Function} handlers.onError - (error) => void
 */
export async function subscribeStream(requestId, handlers) {
  const iface = await ensureConnection();

  // 去重与补序
  let lastSeq = -1;
  const pending = new Map();

  const flushPending = (fromSeq) => {
    let seq = fromSeq;
    while (pending.has(seq)) {
      const text = pending.get(seq);
      pending.delete(seq);
      handlers.onDelta(seq, text);
      seq++;
    }
    lastSeq = seq - 1;
  };

  const deltaHandler = (rid, seq, text) => {
    if (rid !== requestId) return;

    // seq 去重
    if (seq <= lastSeq) return;

    // 补序：收到连续 seq 直接输出，否则缓存
    if (seq === lastSeq + 1) {
      handlers.onDelta(seq, text);
      lastSeq = seq;
      flushPending(lastSeq + 1);
    } else {
      pending.set(seq, text);
    }
  };

  const doneHandler = (rid) => {
    if (rid !== requestId) return;

    // 缺号降级：输出"部分结果"
    if (pending.size > 0) {
      handlers.onError(new Error('部分结果：回答未收完整，可以重试。'));
      pending.clear();
    }

    iface.off('StreamDelta', deltaHandler);
    iface.off('StreamDone', doneHandler);
    iface.off('StreamError', errorHandler);
    handlers.onDone();
  };

  const errorHandler = (rid, error) => {
    if (rid !== requestId) return;

    iface.off('StreamDelta', deltaHandler);
    iface.off('StreamDone', doneHandler);
    iface.off('StreamError', errorHandler);
    handlers.onError(new Error(error));
  };

  iface.on('StreamDelta', deltaHandler);
  iface.on('StreamDone', doneHandler);
  iface.on('StreamError', errorHandler);

  return () => {
    iface.off('StreamDelta', deltaHandler);
    iface.off('StreamDone', doneHandler);
    iface.off('StreamError', errorHandler);
  };
}
