import test from 'node:test';
import assert from 'node:assert/strict';
import {readFile} from 'node:fs/promises';
import {nestedRadius} from '../nested-corners.mjs';

test('nested corners follow all four distance bands and cap the short side', () => {
  for (const [distance, expected] of [[0, 16], [8, 8], [12, 8], [20, 8], [26, 7], [32, 6], [40, 6]]) {
    assert.equal(nestedRadius(16, distance, 6, 80), expected);
  }
  assert.equal(nestedRadius(16, 1, 6, 10), 5);
  assert.equal(nestedRadius(16, 16, 0, 80), 8, 'square child gets a matched inner corner');
  assert.equal(nestedRadius(16, 0, 20, 80), 16, 'touching arcs share the same centre');
});

test('web and desktop ship the same corner geometry', async () => {
  const desktop = await readFile(new URL('../nested-corners.mjs', import.meta.url), 'utf8');
  const web = await readFile(new URL('../../im-hub/public/nested-corners.mjs', import.meta.url), 'utf8');
  assert.equal(web, desktop);
});
