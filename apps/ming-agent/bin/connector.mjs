#!/usr/bin/env node
import { createConnectorRuntime } from '../lib/connector-runtime.mjs';
import { storeConnectorSecret } from '../lib/connector-secrets.mjs';
import { startFeishuListener } from '../lib/connector-feishu-transport.mjs';

const help = `Ming Agent 本地连接器工具

  node bin/connector.mjs secret-store feishu-doc REFERENCE
    从标准输入读取 {"appId":"…","appSecret":"…"} 并保存到系统密钥环
  node bin/connector.mjs secret-store feishu-im REFERENCE
    从标准输入读取 {"verificationToken":"…"}，回复另需 appId 和 appSecret
  node bin/connector.mjs secret-store github|mcp REFERENCE
    从标准输入读取 {"token":"…"} 并保存到系统密钥环
  node bin/connector.mjs action ACTION
    从标准输入读取可选的 JSON 参数，调用连接器配置或读取接口
  node bin/connector.mjs receive-feishu BOT_ID
    从标准输入读取飞书官方明文事件，验证后存入该机器人的收件箱
  node bin/connector.mjs serve-feishu PORT
    启动本地飞书回调并处理回复队列
  node bin/connector.mjs health [BOT_ID]
    查看本地队列状态摘要

回复动作 im.reply.preview 根据收件 id 排队生成，im.reply.list 查看草稿，
im.reply.confirm 使用回复 id 和 confirmed:true 确认回送原消息。

凭据通过标准输入传递。启用飞书文档只读前需为对应账号授权 feishu.doc.read。
`;

async function readStdin(limit) {
  const chunks = [];
  let size = 0;
  for await (const chunk of process.stdin) {
    size += chunk.length;
    if (size > limit) throw new Error('输入超过允许大小。');
    chunks.push(chunk);
  }
  return Buffer.concat(chunks);
}

async function serve(runtime, port) {
  let stopping = false;
  const wake = () => {
    if (!stopping) void runtime.drainIm().catch(() => process.stderr.write('无法处理飞书回复队列。\n'));
  };
  const server = await startFeishuListener({runtime, port, onAccepted: wake});
  const interval = setInterval(wake, 1000);
  const stop = () => { stopping = true; clearInterval(interval); server.close(); server.closeIdleConnections(); };
  process.once('SIGINT', stop);
  process.once('SIGTERM', stop);
  process.stdout.write(JSON.stringify({status: 'listening', address: server.address()}) + '\n');
  wake();
  try {
    await new Promise((resolve, reject) => { server.once('close', resolve); server.once('error', reject); });
  } finally {
    stop();
    process.removeListener('SIGINT', stop);
    process.removeListener('SIGTERM', stop);
  }
}

await (async () => {
  const [operation, target, reference, extra] = process.argv.slice(2);
  if (!operation || operation === '--help') {
    process.stdout.write(help);
    return;
  }
  if (operation === 'secret-store' && target && reference && !extra) {
    if (process.stdin.isTTY) throw new Error('请用私有输入管道传递凭据。');
    const content = await readStdin(4096);
    try { await storeConnectorSecret(target, reference, content); }
    finally { content.fill(0); }
    process.stdout.write('凭据已保存到系统密钥环。\n');
    return;
  }
  if (!['action', 'receive-feishu', 'serve-feishu', 'health'].includes(operation) ||
      (operation !== 'health' && !target) || reference) {
    throw new Error('无法识别命令，请使用 --help。');
  }
  if (operation === 'receive-feishu' && process.stdin.isTTY) {
    throw new Error('请通过受信输入传递事件。');
  }
  const runtime = createConnectorRuntime();
  try {
    if (operation === 'serve-feishu') {
      if (!/^\d{1,5}$/.test(target) || Number(target) > 65535) throw new Error('端口无效。');
      await serve(runtime, Number(target));
      return;
    }
    if (operation === 'health') {
      const result = await runtime.dispatch('im.health', target ? {botId:target} : {});
      process.stdout.write(JSON.stringify(result) + '\n');
      return;
    }
    const body = process.stdin.isTTY ? '' : await readStdin(128 * 1024);
    let result;
    if (operation === 'action') {
      let args;
      try { args = String(body).trim() ? JSON.parse(String(body)) : {}; }
      catch { throw new Error('请输入有效的 JSON 参数。'); }
      result = await runtime.dispatch(target, args);
    } else {
      result = await runtime.receiveFeishu(target, body);
    }
    process.stdout.write(JSON.stringify(result) + '\n');
  } finally {
    await runtime.close();
  }
})().catch(error => {
  process.stderr.write((error.code ? error.code + ' · ' : '') + error.message + '\n');
  process.exitCode = 1;
});
