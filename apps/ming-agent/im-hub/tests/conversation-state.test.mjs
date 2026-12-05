import assert from 'node:assert/strict';
import test from 'node:test';
import {conversationRows} from '../public/conversation-state.mjs';

test('mobile chat projects a synchronized goal proposal as a typed card', () => {
  const [row] = conversationRows([{seq: 9, kind: 'runtime', body: {event: {kind: 'goal-proposal', goalId: 'goal-1',
    title: '家庭账目', condition: '每周复核收支', repeat: 'weekly', status: 'proposed',
    steps: [{id: 'step-1', title: '记录收支', status: 'pending'}]}}}]);
  assert.equal(row.goalProposal.id, 'goal-1');
  assert.equal(row.goalProposal.status, 'proposed');
  assert.equal(row.goalProposal.steps[0].title, '记录收支');
});
