import test from 'node:test';
import assert from 'node:assert/strict';
import {createHash, randomUUID} from 'node:crypto';
import {PackageFlow, MAX_PACKAGE_BYTES} from '../src/compiler_optimizer/web/static/packages.mjs';
import {SubmissionFlow, validBody} from '../src/compiler_optimizer/web/static/submission.mjs';

function environment() {
  let record = null, tail = Promise.resolve();
  const requests = [];
  const store = {read: async () => record ? structuredClone(record) : null,
    write: async value => { record = structuredClone(value); }, clear: async () => { record = null; }};
  const locks = {request: (_key, _options, action) => {
    const next = tail.then(action); tail = next.catch(() => {}); return next;
  }};
  const digest = async data => createHash('sha256').update(Buffer.from(data)).digest('hex');
  const fetcher = async (url, options) => {
    const saved = await store.read();
    assert.equal(saved.id, options.headers['X-Upload-ID']);
    assert.equal(saved.digest, options.headers['X-Package-SHA256']);
    assert.equal(await digest(await options.body.arrayBuffer()), saved.digest);
    requests.push({url, ...options});
    return {status: 201, json: async () => ({schema_version: 1, package_reference: saved.id,
      package_sha256: 'b'.repeat(64), language: 'c17', target: 'linux-aarch64',
      sources: [{name: 'main.c', text: 'synthetic source'}]})};
  };
  return {store, locks, digest, fetcher, randomUUID, requests};
}

test('durably saves ZIP and upload identity before any network call', async () => {
  const env = environment(), flow = new PackageFlow(env);
  const record = await flow.prepare(new Blob(['PK synthetic package']));
  assert.equal(env.requests.length, 0);
  const accepted = await flow.upload(record.id);
  assert.equal(accepted.receipt.package_reference, record.id);
  assert.equal(env.requests[0].url, '/api/v1/packages');
  assert.equal(env.requests[0].method, 'POST');
  assert.equal(env.requests[0].headers['Content-Type'], 'application/zip');
});

test('lost receipt and reload re-upload the same saved bytes, digest and identity', async () => {
  const env = environment();
  const first = new PackageFlow({...env, fetcher: async (...args) => {
    await env.fetcher(...args); throw new TypeError('lost receipt');
  }});
  const saved = await first.prepare(new Blob(['PK upload']));
  await assert.rejects(first.upload(saved.id), {code: 'upload_uncertain'});
  const reloaded = new PackageFlow(env);
  assert.equal((await reloaded.read()).receipt, null);
  assert.equal(env.requests.length, 1); // A read does not automatically upload.
  await reloaded.upload(saved.id);
  assert.deepEqual(env.requests[0].headers, env.requests[1].headers);
});

test('same ZIP reuses its identity; selecting a different ZIP creates a separate upload', async () => {
  const env = environment(), flow = new PackageFlow(env);
  const first = await flow.prepare(new Blob(['one']));
  assert.equal((await flow.prepare(new Blob(['one']))).id, first.id);
  const second = await flow.prepare(new Blob(['two']));
  assert.notEqual(second.id, first.id);
  await assert.rejects(flow.upload(first.id), {code: 'idempotency_conflict'});
  assert.equal(env.requests.length, 0);
});

test('an accepted package can be identically re-uploaded to restore its expired server payload', async () => {
  const env = environment(), flow = new PackageFlow(env);
  const saved = await flow.prepare(new Blob(['package']));
  const first = await flow.upload(saved.id), second = await flow.upload(saved.id);
  assert.deepEqual(first.receipt, second.receipt);
  assert.equal(env.requests.length, 2);
});

test('blocked browser storage prevents upload', async () => {
  const env = environment();
  const flow = new PackageFlow({...env, store: {...env.store, write: async () => { throw new Error('quota'); }}});
  await assert.rejects(flow.prepare(new Blob(['package'])), {code: 'upload_storage_unavailable'});
  assert.equal(env.requests.length, 0);
});

test('empty and oversized browser inputs cannot be persisted or uploaded', async () => {
  const env = environment(), flow = new PackageFlow(env);
  for (const blob of [new Blob([]), new Blob([new Uint8Array(MAX_PACKAGE_BYTES + 1)])]) {
    await assert.rejects(flow.prepare(blob), {code: 'invalid_package'});
  }
  assert.equal(await flow.read(), null); assert.equal(env.requests.length, 0);
});

test('conflicting or malformed receipts do not replace the durable upload identity', async () => {
  const env = environment();
  const flow = new PackageFlow({...env, fetcher: async () => ({status: 201,
    json: async () => ({schema_version: 1, package_reference: randomUUID()})})});
  const saved = await flow.prepare(new Blob(['package']));
  await assert.rejects(flow.upload(saved.id), {code: 'upload_uncertain'});
  assert.equal((await flow.read()).id, saved.id);
  assert.equal((await flow.read()).receipt, null);
});

test('a pending task prevents another tab from replacing its active package snapshot', async () => {
  const env = environment(), flow = new PackageFlow({...env, hasSubmission: () => true});
  await assert.rejects(flow.prepare(new Blob(['package'])), {code: 'idempotency_conflict'});
  assert.equal(await flow.read(), null);
});

test('uploaded task retries bind package reference/digest rather than current example data', async () => {
  const env = environment(), packages = new PackageFlow(env);
  const prepared = await packages.prepare(new Blob(['package']));
  const {receipt} = await packages.upload(prepared.id);
  const storageData = new Map(), posted = [];
  const options = {storage: {getItem: key => storageData.get(key) ?? null,
    setItem: (key, value) => storageData.set(key, value), removeItem: key => storageData.delete(key)},
    locks: env.locks, randomUUID, fetcher: async (_url, options) => {
      posted.push(options.body); throw new TypeError('receipt lost');
    }};
  await assert.rejects(new SubmissionFlow(options).submit({...receipt, ready: true}));
  const body = JSON.parse(posted[0]); assert.equal(validBody(body), true);
  assert.equal(body.package_reference, receipt.package_reference);
  assert.equal(body.example_id, undefined);
  await assert.rejects(new SubmissionFlow(options).submit({id: 'sum-array', ready: true}));
  assert.equal(posted[0], posted[1]);
  assert.equal(validBody({...body, example_id: 'sum-array'}), false);
});

test('discarding a package explicitly removes the browser snapshot without a task call', async () => {
  const env = environment(), flow = new PackageFlow(env);
  await flow.prepare(new Blob(['package'])); await flow.clear();
  assert.equal(await flow.read(), null); assert.equal(env.requests.length, 0);
});
