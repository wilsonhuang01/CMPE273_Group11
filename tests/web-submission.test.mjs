import test from 'node:test';
import assert from 'node:assert/strict';
import {randomUUID} from 'node:crypto';
import {SubmissionFlow, STORAGE_KEY} from '../src/compiler_optimizer/web/static/submission.mjs';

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
