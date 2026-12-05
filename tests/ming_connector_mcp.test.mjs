import assert from 'node:assert/strict';
import { createServer } from 'node:http';
import { mkdtempSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import test from 'node:test';
import { createConnectorRuntime } from '../apps/ming-agent/lib/connector-runtime.mjs';

test('MCP discovers tools but requires a current, single-use preview to call one', async t => {
  const storage = mkdtempSync(join(tmpdir(), 'ming-mcp-'));
  t.after(() => rmSync(storage, { recursive: true, force: true }));
  const calls = [];
  let interrupt = false;
  const server = createServer(async (req, res) => {
    const chunks = [];
    for await (const chunk of req) chunks.push(chunk);
    const message = JSON.parse(Buffer.concat(chunks));
    if (message.id === undefined) return res.writeHead(202).end();
    const { method, params } = message;
    let result;
    if (method === 'initialize') result = {
      protocolVersion: params.protocolVersion, capabilities: { tools: {} },
      serverInfo: { name: 'fixture', version: '1' },
    };
    if (method === 'tools/list') result = { tools: [{
      name: 'lookup', description: 'Look up a record', inputSchema: { type: 'object' },
    }] };
    if (method === 'tools/call') {
      calls.push(params);
      if (interrupt) { req.socket.destroy(); return; }
      result = { content: [{ type: 'text', text: 'record found' }] };
    }
    res.writeHead(200, { 'Content-Type': 'application/json' });
    res.end(JSON.stringify({ jsonrpc: '2.0', id: message.id, result }));
  });
  await new Promise(resolve => server.listen(0, '127.0.0.1', resolve));
  t.after(() => server.close());
  const path = join(storage, 'connectors.sqlite');
  const runtime = createConnectorRuntime({ path });
  t.after(() => runtime.close());
  const base = 'http://127.0.0.1:' + server.address().port + '/mcp';
  await assert.rejects(runtime.dispatch('mcp.server.save', { label: 'unsafe', url: 'http://example.org/mcp' }));
  const account = await runtime.dispatch('mcp.server.save', { label: 'Local', url: base, enabled: true });
  assert.equal((await runtime.dispatch('mcp.tools.list', { id: account.id }))[0].name, 'lookup');
  const preview = await runtime.dispatch('mcp.call.preview', { id: account.id, tool: 'lookup', args: { query: 'a' } });
  await assert.rejects(runtime.dispatch('mcp.call.commit', { previewId: preview.previewId, confirmed: false }));
  assert.equal(calls.length, 0);
  const committed = await runtime.dispatch('mcp.call.commit', { previewId: preview.previewId, confirmed: true });
  assert.equal(committed.text, 'record found');
  assert.equal(committed.trust, 'external');
  assert.deepEqual(calls, [{ name: 'lookup', arguments: { query: 'a' } }]);
  assert.equal((await runtime.dispatch('mcp.call.commit', { previewId: preview.previewId, confirmed: true })).status, 'succeeded');
  assert.equal(calls.length, 1);
  const other = await runtime.dispatch('mcp.call.preview', { id: account.id, tool: 'lookup', args: {} });
  await runtime.dispatch('mcp.server.save', { ...account, enabled: false });
  assert.equal((await runtime.dispatch('mcp.call.commit', { previewId: other.previewId, confirmed: true })).status, 'revoked');
  assert.equal(calls.length, 1);

  await runtime.dispatch('mcp.server.save', { ...account, enabled: true });
  const lost = await runtime.dispatch('mcp.call.preview', { id: account.id, tool: 'lookup', args: { query: 'b' } });
  interrupt = true;
  assert.equal((await runtime.dispatch('mcp.call.commit', { previewId: lost.previewId, confirmed: true })).status, 'unknown');
  await runtime.close();
  const reopened = createConnectorRuntime({ path });
  t.after(() => reopened.close());
  const history = await reopened.dispatch('mcp.call.list', { id: account.id });
  assert.equal(history.find(row => row.previewId === lost.previewId).status, 'unknown');
  assert.equal((await reopened.dispatch('mcp.call.commit', { previewId: lost.previewId, confirmed: true })).status, 'unknown');
  assert.equal(calls.length, 2);
});
