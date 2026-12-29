import assert from 'node:assert/strict';
import test from 'node:test';
import { connectorIcon } from '../catalog-view.mjs';

test('connector icons use bundled brand assets when available', () => {
  const icon = connectorIcon({id: 'github', name: 'GitHub', category: '开发'});
  assert.match(icon, /assets\/connector-github\.png$/u);
});

test('connector icons provide a local data fallback for every catalog category', () => {
  for (const category of ['金融', '办公与知识', '搜索与资讯', '开发', '设计', '其他']) {
    const icon = connectorIcon({id: 'example', name: 'Example', category});
    assert.match(icon, /^data:image\/svg\+xml;charset=utf-8,/u);
    assert.match(decodeURIComponent(icon), /<svg/u);
  }
});

test('the map connector uses its local category mark', () => {
  const icon = connectorIcon({id: 'mapbox', name: 'Mapbox', category: '地图与生活'});
  assert.match(icon, /^data:image\/svg\+xml;charset=utf-8,/u);
  assert.match(decodeURIComponent(icon), /aria-label="Mapbox"/u);
});

test('connector icon ignores remote icon sources', () => {
  const icon = connectorIcon({id: 'example', name: 'Example', category: '开发', icon: {src: 'https://example.test/logo.svg'}});
  assert.match(icon, /^data:image\/svg\+xml;charset=utf-8,/u);
});
