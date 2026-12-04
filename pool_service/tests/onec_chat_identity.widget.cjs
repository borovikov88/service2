// Isolated host contract: the UI opens a link and only calls the read-only status tool.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');
const html = fs.readFileSync(path.resolve(__dirname, '../../templates/onec_drafts/chat_identity_widget.html'), 'utf8');
const source = html.match(/<script>([\s\S]*?)<\/script>/)[1];
const consent = 'https://service2.example/onec/drafts/identity/signed-old/';
const refreshed = 'https://service2.example/onec/drafts/identity/signed-new/';
const waiting = url => ({status: 'confirmation_required', confirmation_url: url});

function setup(overrides = {}, {standardOnly = false} = {}) {
  const events = {}, clicks = {}, calls = [], reads = [], messages = [];
  const node = () => ({hidden: false, setAttribute(key, value) {this[key] = value;}, removeAttribute(key) {delete this[key];}});
  const nodes = {status: node(), hint: node(), 'open-service': node()};
  nodes['open-service'].addEventListener = (name, fn) => {clicks[name] = fn;};
  let response = {structuredContent: waiting(refreshed)};
  const api = {
    toolOutput: waiting(consent), toolResponseMetadata: {}, widgetState: {}, theme: 'dark',
    openExternal: async options => {calls.push(options);},
    callTool: async (name, args) => {
      reads.push(name); assert.equal(name, 'get_chat_identity'); assert.deepEqual(Object.keys(args), []);
      if (response instanceof Error) throw response;
      return response;
    },
    setWidgetState(value) {this.widgetState = value; events['openai:set_globals']?.();},
    ...overrides,
  };
  const document = {getElementById: name => nodes[name], hidden: false,
    body: {dataset: {confirmationOrigin: 'https://service2.example'}}, documentElement: {dataset: {}},
    addEventListener: (name, fn) => {events[name] = fn;}};
  const parent = {postMessage: (packet, origin) => messages.push({packet, origin})};
  const window = {openai: standardOnly ? undefined : api, parent, addEventListener: (name, fn) => {events[name] = fn;}};
  vm.runInNewContext(source, {window, document, URL, setTimeout, clearTimeout});
  return {events, nodes, calls, reads, api, document, parent, messages,
    receive(packet, origin = 'https://host.example', sender = parent) {
      events.message({source: sender, origin, data: {jsonrpc: '2.0', ...packet}});
    },
    respond(value) {response = value;},
    async click() {let prevented = false; await clicks.click({preventDefault() {prevented = true;}}); return prevented;},
  };
}

(async () => {
  const standard = setup({}, {standardOnly: true});
  const init = standard.messages[0].packet;
  assert.equal(init.method, 'ui/initialize');
  assert.equal(init.params.protocolVersion, '2026-01-26');
  assert.ok(init.params.appInfo.name && init.params.appInfo.version);
  const hello = {id: init.id, result: {protocolVersion: '2026-01-26', hostCapabilities: {openLinks: {}, serverTools: {}},
    hostContext: {theme: 'dark'}}};
  const waitingResult = {method: 'ui/notifications/tool-result', params: {structuredContent: waiting(consent)}};
  standard.receive(hello, 'https://sibling.example', {});
  standard.receive(waitingResult);
  assert.equal(standard.messages.length, 1);
  assert.equal(standard.nodes['open-service'].href, undefined);
  standard.receive(hello);
  assert.equal(standard.messages[1].packet.method, 'ui/notifications/initialized');
  assert.equal(standard.messages[1].origin, 'https://host.example');
  standard.receive(waitingResult, 'https://different.example');
  assert.equal(standard.nodes['open-service'].href, undefined);
  standard.receive(waitingResult);
  assert.equal(standard.nodes['open-service'].href, consent);
  const opening = standard.click();
  const open = standard.messages[2];
  assert.equal(open.packet.method, 'ui/open-link');
  assert.equal(open.packet.params.url, consent);
  assert.equal(open.origin, 'https://host.example');
  standard.receive({id: open.packet.id, result: {}});
  assert.equal(await opening, true);
  const checking = standard.events.focus();
  const read = standard.messages[3].packet;
  assert.equal(read.method, 'tools/call');
  assert.equal(read.params.name, 'get_chat_identity');
  assert.deepEqual(Object.keys(read.params.arguments), []);
  standard.receive({id: read.id, result: {structuredContent: {status: 'confirmed', employee_name: 'Сотрудник Б'}}});
  await checking;
  assert.equal(standard.nodes.status.textContent, 'Сотрудник: Сотрудник Б');
  assert.equal(standard.nodes['open-service'].href, undefined);
  standard.receive({id: 98, method: 'ui/resource-teardown', params: {}});
  assert.equal(standard.messages.at(-1).packet.id, 98);
  standard.receive({id: 97, method: 'ping'});
  assert.equal(standard.messages.at(-1).packet.id, 97);
  assert.deepEqual(Object.keys(standard.messages.at(-1).packet.result), []);

  const hybrid = setup();
  await hybrid.click();
  hybrid.respond({structuredContent: {status: 'confirmed', employee_name: 'Сотрудник А'}});
  await hybrid.events.focus();
  hybrid.receive(hello);
  hybrid.receive(waitingResult);
  hybrid.api.toolOutput = waiting(consent);
  hybrid.events['openai:set_globals']();
  assert.equal(hybrid.nodes['open-service'].href, undefined);
  assert.equal(hybrid.nodes.status.textContent, 'Сотрудник: Сотрудник А');

  const t = setup();
  const link = t.nodes['open-service'];
  assert.equal(link.hidden, false);
  assert.equal(t.document.documentElement.dataset.theme, 'dark');
  await t.events.focus();
  assert.equal(t.reads.length, 0); // Rendering and focus do not start extra auth checks.
  assert.equal(await t.click(), true);
  assert.equal(t.calls[0].href, consent);
  assert.deepEqual(Object.keys(t.calls[0]), ['href']); // Only the host knows the return URL.
  assert.equal(t.reads.length, 0); // Opening is not confirmation.
  await Promise.all([t.events.focus(), t.events.focus()]);
  assert.equal(t.reads.length, 1);
  await t.click();
  assert.equal(t.calls[1].href, refreshed);
  t.respond({structuredContent: {status: 'confirmed', employee_name: '<b>Сотрудник А</b>'}});
  await t.events.focus();
  assert.equal(link.hidden, true);
  assert.equal(link.href, undefined);
  assert.equal(t.nodes.status.textContent, 'Сотрудник: <b>Сотрудник А</b>');
  t.events['openai:set_globals'](); // State/theme changes cannot restore stale pending output.
  assert.equal(link.hidden, true);
  await t.events.focus();
  assert.equal(t.reads.length, 2);

  const fallback = setup({openExternal: undefined});
  assert.match(fallback.nodes.hint.textContent, /вернитесь в этот чат/);
  assert.equal(await fallback.click(), false); // Ordinary link works, with explicit manual return.
  assert.equal(fallback.calls.length, 0);

  for (const url of ['https://outside.example/onec/drafts/identity/x/', 'https://service2.example/accounts/login/',
    'https://service2.example.evil.example/onec/drafts/identity/x/', 'javascript:alert(1)']) {
    const invalid = setup({toolOutput: waiting(url)});
    assert.equal(invalid.nodes['open-service'].hidden, true);
    assert.equal(await invalid.click(), true);
    assert.equal(invalid.calls.length, 0);
  }
  const legacy = setup({toolOutput: {status: 'identity_required'},
    toolResponseMetadata: {mcp_tool_result: {_meta: {confirmation_url: consent}}}});
  await legacy.click();
  assert.equal(legacy.calls[0].href, consent);

  const resumed = setup({widgetState: {opened: true}});
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(resumed.reads.length, 1);
  assert.equal(resumed.calls.length, 0); // Reload never opens Service2 automatically.
  resumed.respond(new Error('status unavailable'));
  await resumed.events.focus();
  assert.match(resumed.nodes.hint.textContent, /Не удалось проверить ответ/);

  const broken = setup({openExternal: async () => {throw new Error('unavailable');}});
  await broken.click();
  await broken.events.focus();
  assert.equal(broken.reads.length, 0);
  assert.match(broken.nodes.hint.textContent, /Не удалось открыть Service2/);
  console.log('Chat return host contract passed');
})().catch(error => {console.error(error);process.exitCode = 1;});
