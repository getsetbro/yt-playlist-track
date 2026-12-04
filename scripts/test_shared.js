// Offline runtime checks: node scripts/test_shared.js
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const root = path.resolve(__dirname, '..');

function loadPage(relativePath) {
  const elements = new Map();
  const document = {
    addEventListener() {},
    getElementById(id) {
      if (id === 'gutter') return null;
      if (!elements.has(id)) elements.set(id, {
        innerHTML: '',
        querySelectorAll(selector) {
          if (selector !== 'th.sort') return [];
          this.headers = [...this.innerHTML.matchAll(/<th[^>]*data-k="([^"]+)"/g)]
            .map(match => ({dataset: {k: match[1]}}));
          return this.headers;
        },
      });
      return elements.get(id);
    },
  };
  const context = vm.createContext({
    document, URLSearchParams, location: {hash: '', replace() {}},
    history: {replaceState() {}}, window: {addEventListener() {}},
  });
  const pagePath = path.join(root, relativePath);
  const html = fs.readFileSync(pagePath, 'utf8');
  for (const script of html.matchAll(/<script(?: src="([^"]+)")?>([\s\S]*?)<\/script>/g)) {
    const filename = script[1] ? path.resolve(path.dirname(pagePath), script[1]) : pagePath;
    const code = script[1] ? fs.readFileSync(filename, 'utf8') : script[2];
    vm.runInContext(code, context, {filename});
  }
  return {context, elements};
}

for (const platform of ['youtube', 'tiktok', 'facebook', 'instagram']) {
  const {context, elements} = loadPage(`${platform}/index.html`);
  const table = elements.get('t');
  assert.ok(table.innerHTML.includes('data-k="likes"'));
  assert.ok(!table.innerHTML.includes('Region #'));
  assert.equal(table.innerHTML.includes('data-k="shares"'), platform === 'tiktok');
  assert.equal(table.innerHTML.includes('data-k="updated"'), ['facebook', 'instagram'].includes(platform));
  for (const header of table.headers) header.onclick();
  vm.runInContext('renderPlatformTable(null, "tiktok")', context);
  assert.ok(table.innerHTML.includes('No TikTok data yet.'));
}
const {context, elements} = loadPage('index.html');
assert.ok(elements.get('all').innerHTML.includes('data-k="likes"'));
assert.equal(vm.runInContext('esc("<a>&")', context), '&lt;a&gt;&amp;');
assert.equal(vm.runInContext('n0(null)', context), '—');
assert.equal(vm.runInContext('pct(0.125)', context), '12.5%');
assert.equal(vm.runInContext('parts({title: "Ada, Physics, USA, North America Region: contest", region: "North America"}).country', context), 'USA');
assert.equal(vm.runInContext('parts({title: "Ada, Physics, Lebanon, Middle East/Africa Region", region: "Middle East/Africa"}).country', context), 'Lebanon');
console.log('Shared JavaScript renders all five pages successfully.');