import test from 'node:test';
import assert from 'node:assert/strict';
import { validateRelayEnvelope, validateFeedEdition } from '../src/relay-contract.mjs';

test('relay accepts bounded session snapshots and idempotent user commands', () => {
  assert.deepEqual(validateRelayEnvelope({type: 'sessions', items: [{id: 'session_1', title: '记账'}]}), {
    type: 'sessions', items: [{id: 'session_1', title: '记账'}],
  });
  assert.deepEqual(validateRelayEnvelope({type: 'command', client_msg_id: 'msg_1', session_id: 'session_1', text: '继续'}), {
    type: 'command', clientMsgId: 'msg_1', sessionId: 'session_1', text: '继续',
  });
  assert.throws(() => validateRelayEnvelope({type: 'command', client_msg_id: 'msg_1', session_id: '../x', text: '运行'}));
  assert.throws(() => validateRelayEnvelope({type: 'sessions', items: Array.from({length: 501}, (_, index) => ({id: `s${index}`, title: 'x'}))}));
});

test('relay execution events preserve run and sequence identity', () => {
  assert.deepEqual(validateRelayEnvelope({type: 'event', event: {
    sessionId: 'session_1', runId: 'run_1', seq: 4, kind: 'text', text: '完成',
  }}), {type: 'event', event: {
    sessionId: 'session_1', runId: 'run_1', seq: 4, kind: 'text', text: '完成',
  }});
  assert.throws(() => validateRelayEnvelope({type: 'event', event: {sessionId: 's', seq: 0, kind: 'text'}}));
});

test('feed editions preserve edition and unit structure and reject activity records', () => {
  assert.deepEqual(validateFeedEdition({id: 'edition_1', title: '今日科技', units: [
    {id: 'unit_1', title: '新发布', summary: '模型推出了新功能。', content: '詳細内容'},
  ]}), {id: 'edition_1', title: '今日科技', units: [
    {id: 'unit_1', title: '新发布', summary: '模型推出了新功能。', content: '詳細内容', sources: []},
  ]});
  assert.throws(() => validateFeedEdition({id: 'run_1', kind: 'tool', status: 'completed'}));
});

test('feed editions preserve bounded HTTPS source attribution and reject unsafe URLs', () => {
  assert.deepEqual(validateFeedEdition({id: 'edition_1', title: '今日科技', units: [{
    id: 'unit_1', title: '新发布', summary: '摘要', content: '正文', sources: [{title: '报道',
      url: 'https://news.example.test/story', publishedAt: '2026-12-05T08:30:00Z'}],
  }]}).units[0].sources, [{title: '报道', url: 'https://news.example.test/story',
    publishedAt: '2026-12-05T08:30:00Z'}]);
  assert.throws(() => validateFeedEdition({id: 'edition_1', title: '今日科技', units: [{
    id: 'unit_1', title: '新发布', summary: '摘要', content: '正文',
    sources: [{title: '伪造来源', url: 'javascript:alert(1)'}],
  }]}), /invalid_feed/);
});
