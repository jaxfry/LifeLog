const test = require('node:test');
const assert = require('node:assert/strict');
const vm = require('node:vm');
const fs = require('node:fs');
function fixture(settings = {}) {
  const calls = [];
  const event = () => ({addListener(fn) { this.callback = fn; }});
  const api = {
    runtime: {onMessage: event(), openOptionsPage() {}},
    storage: {local: {get: async () => ({token: 'fixture-pairing-token', excludedHosts: settings.excludedHosts || []})}},
    windows: {get: async () => ({focused: settings.focused !== false, incognito: false}), onFocusChanged: event()},
    tabs: {query: async () => [], get: async () => ({...(settings.currentTab || tab)}), sendMessage: async () => {}, onActivated: event(), onUpdated: event()},
    webNavigation: {onHistoryStateUpdated: event(), onReferenceFragmentUpdated: event()},
    action: {onClicked: event()}, alarms: {create() {}, onAlarm: event()}
  };
  const context = vm.createContext({chrome: api, URL, Date, AbortSignal, fetch: async (url, options) => {
    calls.push({url, options, body: JSON.parse(options.body)}); return {ok: true};
  }});
  vm.runInContext(fs.readFileSync(`${__dirname}/background.js`, 'utf8'), context);
  return {calls, api, send: vm.runInContext('send', context)};
}
const tab = {id: 1, windowId: 1, active: true, incognito: false, title: 'Article', url: 'https://example.com/article?token=private&q=topic#secret', audible: true};
test('focused page sends context to localhost and strips URL secrets', async () => {
  const f = fixture(); await f.send(tab, 'Useful visible text');
  assert.equal(f.calls.length, 1);
  assert.equal(f.calls[0].url, 'http://127.0.0.1:47831/browser');
  assert.equal(f.calls[0].body.url, 'https://example.com/article?q=topic');
  assert.equal(f.calls[0].body.text, 'Useful visible text');
  assert.equal(f.calls[0].body.audible, true);
});
test('private, inactive, and unfocused tabs never send page content', async () => {
  const f = fixture(); await f.send({...tab, incognito: true}, 'private');
  await f.send({...tab, active: false}, 'background');
  const unfocused = fixture({focused: false}); await unfocused.send(tab, 'unfocused');
  assert.equal(f.calls.length + unfocused.calls.length, 0);
});
test('excluded hosts send a suppression signal without page identity or text', async () => {
  const f = fixture({excludedHosts: ['example.com']}); await f.send(tab, 'sensitive');
  assert.equal(f.calls[0].body.excluded, true);
  assert.equal(f.calls[0].body.url, 'https://excluded.invalid/');
  assert.equal(f.calls[0].body.text, '');
});
test('stale navigation and subframes cannot attach text to the active page', async () => {
  const f = fixture({currentTab: {...tab, url: 'https://different.example/'}});
  f.api.runtime.onMessage.callback({type:'context', text:'old page', url:tab.url}, {tab, frameId:0}, () => {});
  f.api.runtime.onMessage.callback({type:'context', text:'frame', url:tab.url}, {tab, frameId:2}, () => {});
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(f.calls.length, 0);
});
