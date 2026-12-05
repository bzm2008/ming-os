const assert = require('node:assert/strict');
const test = require('node:test');
const { bookmarkRows } = require('../apps/ming-browser/extension/start/favorites.js');

test('personal favorites show normal web bookmarks and never unsafe or duplicate destinations', () => {
  const rows = bookmarkRows([
    {url:'javascript:alert(1)', title:'bad'},
    {url:'file:///tmp/report.pdf'},
    {url:'https://name:secret@example.org/'},
    {url:'https://www.debian.org/', title:'\u202EDebian 文档\u0000'},
    {url:'https://www.debian.org', title:'duplicate'},
    {url:'https://example.org/'},
    {title:'folder'},
  ]);
  assert.deepEqual(rows, [
    {title:'Debian 文档', url:'https://www.debian.org/', host:'www.debian.org'},
    {title:'example.org', url:'https://example.org/', host:'example.org'},
  ]);
});
test('personal row has a fixed small display limit and does not truncate URLs', () => {
  const many = Array.from({length:20}, (_,i)=>({url:'https://example.org/site-'+i,title:'标签'}));
  const rows = bookmarkRows(many);
  assert.equal(rows.length,8);
  assert.equal(rows[7].url,many[7].url);
});
