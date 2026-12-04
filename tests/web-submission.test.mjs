import test from 'node:test';
import assert from 'node:assert/strict';
import {randomUUID} from 'node:crypto';
import {SubmissionFlow, STORAGE_KEY} from '../src/compiler_optimizer/web/static/submission.mjs';
import {CUSTOM_FIELDS} from '../src/compiler_optimizer/web/static/strictness.mjs';

const example = {id: 'sum-array', ready: true, target: 'linux-aarch64', example_sha256: 'a'.repeat(64)};
function environment() {
  const values = new Map();
  const storage = {getItem: key => values.get(key) ?? null,
    setItem: (key, value) => values.set(key, value), removeItem: key => values.delete(key)};
  let tail = Promise.resolve();
  const locks = {request: (_key, _options, action) => {
    const next = tail.then(action); tail = next.catch(() => {}); return next;
  }};
  const requests = [];
  const fetcher = async (url, options) => {
    const body = JSON.parse(options.body);
    assert.equal(JSON.parse(storage.getItem(STORAGE_KEY)).body.request_id, body.request_id);
    requests.push({url, ...options});
    return {status: 202, json: async () => ({schema_version: 1, request_id: body.request_id,
      task_id: body.request_id, status_url: `/api/v1/tasks/${body.request_id}`})};
  };
  return {storage, locks, fetcher, randomUUID, requests};
}

test('persists the complete identity before upload; completed receipt prevents duplicate POST', async () => {
  const env = environment(), flow = new SubmissionFlow(env);
  const result = await flow.submit(example);
  assert.deepEqual(await flow.submit(example), result);
  assert.equal(env.requests.length, 1);
  assert.equal(result.body.request_id, result.receipt.task_id);
  assert.equal(JSON.stringify(result.body), env.requests[0].body);
});

test('strictness is saved for both examples and uploads and cannot change on retry', async () => {
  for (const selection of [example, {ready: true, target: example.target,
    package_reference: randomUUID(), package_sha256: 'b'.repeat(64)}]) {
    const env = environment();
    const flow = new SubmissionFlow({...env, fetcher: async () => { throw new Error('offline'); }});
    await assert.rejects(flow.submit(selection, 'relaxed'), {code: 'uncertain_receipt'});
    assert.equal(flow.read().body.strictness_policy, 'relaxed');
    await new SubmissionFlow(env).submit(selection, 'strict');
    assert.equal(JSON.parse(env.requests[0].body).strictness_policy, 'relaxed');
    const invalid = new SubmissionFlow(environment());
    await assert.rejects(invalid.submit(selection, 'unchecked'), {code: 'invalid_request'});
  }
});

test('custom criteria are numeric snapshots and survive failed submission and changed inputs', async () => {
  const env = environment();
  const criteria = Object.fromEntries(Object.entries(CUSTOM_FIELDS).map(([key, field]) => [key, field.initial]));
  const flow = new SubmissionFlow({...env, fetcher: async () => { throw new Error('offline'); }});
  await assert.rejects(flow.submit(example, 'custom', criteria), {code: 'uncertain_receipt'});
  criteria.variability_percent = 80;
  assert.equal(flow.read().body.strictness_criteria.variability_percent, 15);
  await new SubmissionFlow(env).submit(example, 'custom', criteria);
  assert.equal(JSON.parse(env.requests[0].body).strictness_criteria.variability_percent, 15);
  const invalid = environment();
  await assert.rejects(new SubmissionFlow(invalid).submit(example, 'custom', {}), {code: 'invalid_request'});
  assert.equal(invalid.requests.length, 0);
});

test('concurrent clicks and tabs serialize to one POST and one identity', async () => {
  const env = environment();
  const one = new SubmissionFlow(env), two = new SubmissionFlow(env);
  const records = await Promise.all([one.submit(example), two.submit(example), one.submit(example)]);
  assert.equal(env.requests.length, 1);
  assert.deepEqual(records[0], records[1]);
  assert.deepEqual(records[1], records[2]);
});

test('lost receipt, reload and changed catalog preserve the exact request body', async () => {
  const env = environment();
  let original;
  const flow = new SubmissionFlow({...env, fetcher: async (_url, options) => {
    original = options.body; throw new TypeError('connection lost after acceptance');
  }});
  await assert.rejects(flow.submit(example), {code: 'uncertain_receipt'});
  const reloaded = new SubmissionFlow(env);
  assert.equal(reloaded.read().receipt, null);
  assert.equal(env.requests.length, 0); // Reading storage never submits automatically.
  await reloaded.submit({...example, example_sha256: 'b'.repeat(64), target: 'linux-x86_64'});
  assert.equal(env.requests[0].body, original);
});

test('malformed and mismatched receipts remain uncertain and never overwrite identity', async () => {
  for (const receipt of [null, {}, {schema_version: 1, request_id: randomUUID(), task_id: randomUUID(), status_url: 'https://elsewhere.example'}]) {
    const env = environment();
    const flow = new SubmissionFlow({...env, fetcher: async () => ({status: 202, json: async () => receipt})});
    await assert.rejects(flow.submit(example), {code: 'uncertain_receipt'});
    assert.equal(flow.read().receipt, null);
  }
});

test('HTTP failures retain identity for retry and expose safe action codes', async () => {
  for (const [status, code] of [[503, 'backend_unavailable'], [409, 'unsupported_target'], [404, 'example_not_found']]) {
    const env = environment();
    const flow = new SubmissionFlow({...env, fetcher: async () => ({status,
      json: async () => ({error: {code, retryable: status === 503}})})});
    await assert.rejects(flow.submit(example), {code});
    const saved = flow.read();
    assert.ok(saved.body.request_id);
    assert.equal(saved.receipt, null);
  }
});

test('New run deliberately clears the draft and generates a new identity on next Run', async () => {
  const env = environment(), flow = new SubmissionFlow(env);
  const first = await flow.submit(example);
  await flow.newRun();
  assert.equal(flow.read(), null);
  const second = await flow.submit(example);
  assert.notEqual(first.body.request_id, second.body.request_id);
  assert.equal(env.requests.length, 2);
});

test('blocked, full, silently failing and corrupted storage prevent network submission', async () => {
  for (const change of [
    {getItem() { throw new Error('disabled'); }},
    {setItem() { throw new Error('quota'); }},
    {setItem() {}},
    {getItem() { return 'invalid JSON'; }},
    {getItem() { return JSON.stringify({body: {request_id: randomUUID()}, receipt: null}); }},
  ]) {
    const env = environment();
    const flow = new SubmissionFlow({...env, storage: {...env.storage, ...change}});
    await assert.rejects(flow.submit(example), {code: 'storage_unavailable'});
    assert.equal(env.requests.length, 0);
  }
});

test('missing coordination support fails closed', async () => {
  const env = environment(), flow = new SubmissionFlow({...env, locks: undefined});
  await assert.rejects(flow.submit(example), {code: 'browser_unsupported'});
  assert.equal(env.requests.length, 0);
});

test('unavailable and nonallowlisted examples never post', async () => {
  for (const change of [{ready: false}, {id: '../anything'}, {target: 'emulated'}, {target: null}]) {
    const env = environment(), flow = new SubmissionFlow(env);
    await assert.rejects(flow.submit({...example, ...change}), {code: 'unsupported_target'});
    assert.equal(env.requests.length, 0);
  }
});

test('receipt storage failure still preserves the pre-upload request for recovery', async () => {
  const env = environment(); let writes = 0;
  const storage = {...env.storage, setItem(key, value) {
    if (++writes === 2) throw new Error('disk full after receipt');
    env.storage.setItem(key, value);
  }};
  const flow = new SubmissionFlow({...env, storage});
  await assert.rejects(flow.submit(example), {code: 'storage_unavailable'});
  assert.equal(flow.read().receipt, null);
  const recovered = await new SubmissionFlow(env).submit(example);
  assert.equal(recovered.body.request_id, JSON.parse(env.requests[0].body).request_id);
});

// Execute the actual browser entry point against a minimal document/storage double.
// This checks startup side effects rather than just testing a routing helper.
async function startup(pathname, action, cancelResponse, catalog, hasSaved = true) {
  const id = '253f5b32-932f-4f15-af7c-30eaa5d014b4';
  const record = {body: {schema_version: 1, request_id: id, example_id: 'sum-array',
    example_sha256: 'a'.repeat(64), target: 'linux-aarch64'}, receipt: {
    schema_version: 1, request_id: id, task_id: id, status_url: `/api/v1/tasks/${id}`}};
  const stored = hasSaved ? JSON.stringify(record) : null, nodes = new Map(), requests = [], navigations = [];
  const events = new Map(); let doc;
  class Element {
    constructor(tag) {
      this.tag = tag; this.ownerDocument = doc; this.children = []; this.files = [];
      this.textContent = ''; this.value = ''; this.classList = {toggle() {}};
    }
    append(...children) { this.children.push(...children); }
    replaceChildren(...children) { this.children = children; }
    setAttribute(name, value) { this[name] = value; }
    addEventListener(name, handler) { (this.events ||= new Map()).set(name, handler); }
    focus() {}
  }
  doc = {hidden: false, createElement: tag => new Element(tag), addEventListener() {},
    getElementById(id) {
      if (!nodes.has(id)) {
        const element = new Element('element');
        if (id === 'strictness') element.value = 'balanced';
        if (id.startsWith('custom-') && CUSTOM_FIELDS[id.slice(7)]) element.value = String(CUSTOM_FIELDS[id.slice(7)].initial);
        nodes.set(id, element);
      }
      return nodes.get(id);
    }};
  const globals = {
    document: doc, location: {pathname}, history: {pushState: (...args) => navigations.push(args)},
    navigator: {locks: {request: async (_name, _options, action) => action()}},
    localStorage: {getItem: () => stored, setItem() { throw new Error('Startup must not write storage'); },
      removeItem() { throw new Error('Startup must not delete the saved task'); }},
    addEventListener: (name, handler) => events.set(name, handler),
    Option: class extends Element { constructor(text, value) { super('option'); this.textContent = text; this.value = value; } },
    indexedDB: {open() {
      const request = {result: {close() {}, transaction() {
        const transaction = {objectStore: () => ({get: () => ({result: null})})};
        queueMicrotask(() => transaction.oncomplete()); return transaction;
      }}};
      queueMicrotask(() => request.onsuccess()); return request;
    }},
    fetch: async (url, options = {}) => {
      requests.push({url, ...options});
      if (url.endsWith('/stop') && cancelResponse) return cancelResponse;
      if (url === '/api/v1/examples' && catalog) return {ok: true, status: 200,
        json: async () => ({schema_version: 1, examples: catalog})};
      if (url === '/api/v1/examples') return {ok: false, status: 503,
        json: async () => ({schema_version: 1, error: {code: 'backend_unavailable'}})};
      return {ok: true, status: 200, json: async () => ({schema_version: 1, task_id: id,
        state: action && !requests.some(r => r.method === 'POST') ? 'running' : 'completed', stage: 'completed', result: null, backend: 'unavailable',
        downloads: {source: false, bundle: false}})};
    },
  };
  const originals = new Map(Object.keys(globals).map(key => [key, Object.getOwnPropertyDescriptor(globalThis, key)]));
  try {
    for (const [key, value] of Object.entries(globals)) Object.defineProperty(globalThis, key, {configurable: true, writable: true, value});
    await import(new URL(`../src/compiler_optimizer/web/static/app.mjs?startup=${randomUUID()}`, import.meta.url));
    await new Promise(resolve => setImmediate(resolve));
    if (action) await action({id, nodes, requests, navigations});
    return {id, nodes, requests, navigations};
  } finally {
    events.get('pagehide')?.();
    for (const [key, descriptor] of originals) {
      if (descriptor) Object.defineProperty(globalThis, key, descriptor);
      else delete globalThis[key];
    }
  }
}

test('workspace with a saved receipt does not navigate to or poll its task when the backend is offline', async () => {
  const {id, nodes, requests, navigations} = await startup('/');
  assert.deepEqual(navigations, []);
  assert.deepEqual(requests.map(request => request.url), ['/api/v1/examples']);
  assert.equal(nodes.get('task').hidden, true);
  assert.equal(nodes.get('workspace').hidden, false);
  assert.equal(nodes.get('saved-task-link').hidden, false);
  assert.equal(nodes.get('saved-task-link').href, `/tasks/${id}`);
  assert.ok(nodes.get('notice').textContent.includes('optimizer service or durable request storage'));
});

test('custom fields open in the guide, block invalid submission, and keep selector explanations qualitative', async () => {
  await startup('/', async ({nodes, requests}) => {
    nodes.get('example').value = 'sum-array';
    nodes.get('example').events.get('change')();
    const policy = nodes.get('strictness'); policy.value = 'custom';
    policy.events.get('change')();
    assert.equal(nodes.get('policy-custom').hidden, false);
    assert.equal(nodes.get('custom-policy-fields').disabled, false);
    assert.equal(nodes.get('run').disabled, false);
    assert.doesNotMatch(nodes.get('strictness-description').textContent, /\d/);
    const input = nodes.get('custom-variability_percent');
    input.value = '<script>'; input.events.get('input')();
    assert.equal(nodes.get('run').disabled, true);
    assert.equal(nodes.get('custom-policy-error').hidden, false);
    assert.doesNotMatch(nodes.get('custom-policy-error').textContent, /<script>/);
    input.value = ' 20.5 '; input.events.get('input')();
    assert.equal(nodes.get('run').disabled, false);
    assert.equal(nodes.get('custom-policy-error').hidden, true);
    policy.value = 'strict'; policy.events.get('change')();
    assert.equal(nodes.get('custom-policy-fields').disabled, true);
    assert.doesNotMatch(nodes.get('strictness-description').textContent, /\d/);
    assert.equal(requests.some(request => request.method === 'POST'), false);
  }, undefined, [{...example, sources: []}], false);
});

test('an explicit saved-task permalink still reads its task without resubmission', async () => {
  const id = '253f5b32-932f-4f15-af7c-30eaa5d014b4';
  const {nodes, requests, navigations} = await startup(`/tasks/${id}`);
  assert.deepEqual(navigations, []);
  assert.ok(requests.some(request => request.url === `/api/v1/tasks/${id}`));
  assert.ok(requests.every(request => (request.method || 'GET') === 'GET'));
  assert.equal(nodes.get('task').hidden, false);
  assert.equal(nodes.get('workspace').hidden, true);
});

test('cancel sends one task-specific POST and refreshes status without resubmitting', async () => {
  const id = '253f5b32-932f-4f15-af7c-30eaa5d014b4';
  await startup(`/tasks/${id}`, async ({nodes, requests}) => {
    const button = nodes.get('stop-task');
    assert.equal(button.disabled, false);
    const stopped = button.events.get('click')();
    await button.events.get('click')();
    await stopped;
    const writes = requests.filter(r => r.method === 'POST');
    assert.deepEqual(writes.map(r => r.url), [`/api/v1/tasks/${id}/stop`]);
    assert.equal(button.disabled, true);
    assert.match(nodes.get('stop-status').textContent, /Stop acknowledged/);
  });
});

test('cancel reports an older backend instead of suggesting an immediate retry', async () => {
  const id = '253f5b32-932f-4f15-af7c-30eaa5d014b4';
  await startup(`/tasks/${id}`, async ({nodes}) => {
    await nodes.get('stop-task').events.get('click')();
    assert.match(nodes.get('stop-status').textContent, /running coordinator/);
    assert.match(nodes.get('stop-status').textContent, /Restart the coordinator and web service/);
    assert.equal(nodes.get('stop-task').disabled, false);
  }, {ok: false, status: 503, json: async () => ({error: {code: 'incompatible_backend'}})});
});

test('every bundled example can be submitted and restored from browser storage', async () => {
  for (const id of ['sum-array', 'dot-product', 'array-stats', 'matrix-multiply', 'prefix-sum', 'histogram', 'insertion-sort', 'linear-search', 'convolution', 'sum-array-slow', 'prefix-sum-slow', 'distinct-count-slow', 'inversion-count-slow']) {
    const env = environment();
    const record = await new SubmissionFlow(env).submit({...example, id});
    assert.equal(JSON.parse(env.requests[0].body).example_id, id);
    assert.deepEqual(new SubmissionFlow(env).read(), record);
  }
});


test('webpage lists every catalog example and previews the selected source', async () => {
  const catalog = ['sum-array', 'dot-product', 'array-stats', 'matrix-multiply', 'prefix-sum', 'histogram', 'insertion-sort', 'linear-search', 'convolution', 'sum-array-slow', 'prefix-sum-slow', 'distinct-count-slow', 'inversion-count-slow'].map(id => ({
    ...example, id, label: id, backend: 'unavailable', description: `Description for ${id}`,
    sources: [{name: 'main.c', text: `/* ${id} */`}],
  }));
  await startup('/', async ({nodes}) => {
    const select = nodes.get('example');
    assert.deepEqual(select.children.map(option => option.value), catalog.map(item => item.id));
    for (const item of catalog) {
      select.value = item.id;
      await select.events.get('change')();
      assert.equal(nodes.get('backend').textContent, 'Reported when agent activity is recorded');
      assert.equal(nodes.get('run').disabled, false);
      assert.equal(nodes.get('description').textContent, item.description);
      assert.equal(nodes.get('sources').children[1].children[0].textContent, item.sources[0].text);
    }
  }, undefined, catalog, false);
});
