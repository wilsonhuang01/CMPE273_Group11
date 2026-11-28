import test from 'node:test';
import assert from 'node:assert/strict';
import {createHash} from 'node:crypto';
import {DownloadController, decision, metricText, renderResults} from '../src/compiler_optimizer/web/static/results.mjs';

const ID = '90093ed0-d470-4eda-a1b6-aa54173b000b';
const bytes = new TextEncoder().encode('PK synthetic attachment');
const sha256 = data => createHash('sha256').update(Buffer.from(data)).digest('hex');
function attachment(headers = {}, status = 200) {
  return new Response(bytes, {status, headers: {'Content-Type': 'application/zip',
    'X-Content-SHA256': sha256(bytes), ...headers}});
}
function environment(fetcher = async () => attachment()) {
  const changes = [], saved = [], requests = [];
  const controller = new DownloadController({fetcher: (url, options) => {
    requests.push({url, ...options}); return fetcher(url, options);
  }, onChange: state => changes.push(state), save: (...args) => saved.push(args), digest: async data => sha256(data)});
  return {controller, changes, saved, requests};
}

test('decisions distinguish baseline retention, selection, rejection and failure', () => {
  assert.equal(decision({state: 'completed', result: {outcome: 'baseline_retained'}}), 'Original retained');
  assert.equal(decision({state: 'completed', result: {outcome: 'candidate_selected'}}), 'Candidate selected');
  assert.equal(decision({state: 'rejected'}), 'Submitted baseline rejected');
  assert.equal(decision({state: 'failed'}), 'Task failed');
  assert.equal(decision({state: 'queued'}), 'Results pending');
});

test('missing and nonfinite metrics are unavailable while measured zero stays zero', () => {
  for (const value of [null, undefined, NaN, Infinity, -1]) {
    assert.equal(metricText({baseline: value, unit: 'ms'}, 'baseline'), 'Unavailable');
  }
  assert.equal(metricText({baseline: 0, unit: 'ms'}, 'baseline'), '0 ms');
});

test('only a complete hash-verified same-task attachment is saved', async () => {
  const env = environment(); await env.controller.download(ID, 'bundle');
  assert.deepEqual(env.changes, ['downloading', 'verified']);
  assert.equal(env.saved.length, 1);
  assert.equal(env.saved[0][1], `task-${ID}-bundle.zip`);
  assert.equal(env.requests[0].method, 'GET');
  assert.equal(env.requests[0].url, `/api/v1/tasks/${ID}/download?kind=bundle`);
});

test('hash mismatch, missing verification metadata, wrong media and oversized declarations never save', async () => {
  for (const headers of [{'X-Content-SHA256': 'a'.repeat(64)}, {'X-Content-SHA256': ''},
    {'Content-Type': 'text/html'}, {'Content-Length': String(512 * 1024 ** 2 + 1)}]) {
    const env = environment(async () => attachment(headers));
    await env.controller.download(ID, 'source');
    assert.equal(env.changes.at(-1), 'integrity'); assert.equal(env.saved.length, 0);
  }
});

test('unavailable or failed downloads offer retry without another submission', async () => {
  for (const [status, state] of [[409, 'unavailable'], [502, 'failed'], [503, 'failed']]) {
    const env = environment(async () => attachment({}, status));
    await env.controller.download(ID, 'source');
    assert.equal(env.changes.at(-1), state); assert.equal(env.saved.length, 0);
    await env.controller.download(ID, 'source');
    assert.equal(env.requests.length, 2);
    assert.ok(env.requests.every(r => r.method === 'GET'));
  }
});

test('navigation aborts pending attachments and ignores their late receipts', async () => {
  let resolve;
  const env = environment(() => new Promise(done => { resolve = done; }));
  const pending = env.controller.download(ID, 'bundle');
  env.controller.cancel(); assert.equal(env.requests[0].signal.aborted, true);
  resolve(attachment()); await pending;
  assert.equal(env.saved.length, 0); assert.equal(env.changes.at(-1), 'idle');
});

test('concurrent download clicks do not overlap', async () => {
  let resolve;
  const env = environment(() => new Promise(done => { resolve = done; }));
  const pending = env.controller.download(ID, 'source');
  await env.controller.download(ID, 'bundle');
  assert.equal(env.requests.length, 1); resolve(attachment()); await pending;
});

test('invalid task identifiers and kinds cannot become download paths', async () => {
  const env = environment();
  await assert.rejects(env.controller.download('../secrets', 'bundle'));
  await assert.rejects(env.controller.download(ID, '../path'));
  assert.equal(env.requests.length, 0);
});

// Minimal document double checks text-only rendering; it does not claim browser layout coverage.
function documentDouble() {
  const doc = {createElement: tag => new Element(tag)};
  class Element {
    constructor(tag) { this.tag = tag; this.ownerDocument = doc; this.children = []; this.textContent = ''; }
    append(child) { this.children.push(child); }
    replaceChildren(...children) { this.children = children; }
    setAttribute(name, value) { this[name] = value; }
    set innerHTML(_) { throw new Error('HTML interpolation is forbidden'); }
  }
  const root = new Element('root');
  const text = node => [node.textContent, ...node.children.map(text)].join('\n');
  return {root, text: () => text(root)};
}

test('source, reason and candidate evidence render as text with unavailable metrics and uncertainty', () => {
  const {root, text} = documentDouble();
  const code = '<script>unsafe()</script>';
  renderResults(root, {state: 'completed', target: 'linux-aarch64', execution_mode: 'native',
    backend: 'unavailable', sources: {original: [{name: 'main.c', text: code}], selected: [{name: 'main.c', text: code}]},
    result: {outcome: 'baseline_retained', reason: 'no_reliable_improvement', selected_source: {},
      candidates: [{proposal_id: ID, state: 'excluded', reasons: ['benchmark_not_qualified'], checks: [],
        measurements: [{workload: 'mixed', performance_qualified: false, context: {},
          execution_mode: 'native', runtime: null, peak_memory: null}]}]}});
  const output = text();
  assert.ok(output.includes('Original retained'));
  assert.ok(output.includes('not a speedup claim'));
  assert.ok(output.includes('Not qualified'));
  assert.ok(output.includes('uncertainty: Unavailable'));
  assert.ok(output.includes('Selected source matches the original.'));
  assert.ok(output.includes(code));
  assert.ok(!output.includes('0 ms'));
});

test('failed and rejected tasks show diagnostics without pretending source or measurements exist', () => {
  for (const state of ['failed', 'rejected']) {
    const {root, text} = documentDouble();
    renderResults(root, {state, reason: 'baseline_rejected', result: null, checks: [],
      sources: {original: null, selected: null}});
    assert.ok(text().includes('Preview unavailable'));
    assert.ok(!text().includes('Candidate selected'));
  }
});
