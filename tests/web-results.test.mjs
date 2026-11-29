import test from 'node:test';
import assert from 'node:assert/strict';
import {createHash} from 'node:crypto';
import {DownloadController, createResultRenderer, decision, metricText, renderResults} from '../src/compiler_optimizer/web/static/results.mjs';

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
    addEventListener(name, handler) { (this.events ||= new Map()).set(name, handler); }
    set innerHTML(_) { throw new Error('HTML interpolation is forbidden'); }
  }
  const root = new Element('root');
  const text = node => [node.textContent, ...node.children.map(text)].join('\n');
  return {root, text: () => text(root)};
}

test('identical poll snapshots preserve result nodes and open source disclosures', () => {
  const {root} = documentDouble();
  const update = createResultRenderer(root);
  const task = {task_id: ID, state: 'completed', result: null, sources: {original: null, selected: null}};
  update(task);
  const children = [...root.children];
  const details = root.children.find(node => node.tag === 'details');
  details.open = true;
  update(structuredClone(task));
  assert.ok(root.children.every((node, index) => node === children[index]));
  assert.equal(details.open, true);
  update({...task, state: 'rejected', reason: 'baseline_rejected'});
  assert.notEqual(root.children[0], children[0]);
});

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
  assert.ok(output.includes('Your original code is the result of this run.'));
  assert.ok(output.includes('No reliable improvement demonstrated'));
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

test('active tasks show backend receipts and recovery attempts safely', () => {
  const {root, text} = documentDouble();
  renderResults(root, {state: 'running', backend: 'model', backend_identity: 'model-v1:bedrock:test',
    agent_activity: [{role: 'performance', status: 'completed', operation_id: ID,
      started_at_ms: 1000, finished_at_ms: 2250, duration_ms: 1250,
      backend_identity: 'model-v1:bedrock:test'}, {role: 'memory', status: 'failed',
      operation_id: ID, error: 'FAILED_PRECONDITION', backend_identity: null}],
    recovery_events: [{proposal_id: ID, attempt: 2, status: 'lease_expired',
      worker_id: null, started_at_ms: 1000, finished_at_ms: null}]});
  assert.match(text(), /model-v1:bedrock:test/);
  assert.match(text(), /memory: failed/);
  assert.ok(text().includes(`Started: ${new Date(1000).toLocaleString()}`));
  assert.ok(text().includes(`Finished: ${new Date(2250).toLocaleString()}`));
  assert.match(text(), /Time taken: 1.25 s/);
  assert.match(text(), /Time taken: Unavailable/);
  assert.match(text(), /Attempt 2: lease expired/);
  assert.match(text(), /Worker: Unavailable/);
  assert.match(text(), /Results and downloads become available/);
});

test('source section includes rejected generated code as text and missing generation evidence', () => {
  const {root, text} = documentDouble();
  renderResults(root, {state: 'completed', sources: {original: [], selected: [], generated: [
    {proposal_id: ID, role: 'performance', state: 'excluded',
      files: [{name: 'main.c', text: '<script>generated()</script>'}]},
    {proposal_id: ID, role: 'memory', state: 'excluded', files: null},
  ]}});
  assert.match(text(), /Original and selected source/);
  assert.match(text(), /Generated candidate code/);
  assert.match(text(), /Performance proposal · Not eligible for selection/);
  assert.match(text(), /<script>generated\(\)<\/script>/);
  assert.match(text(), /Generated source preview unavailable/);
});

test('candidate loop summary shows the used budget and stop reason', () => {
  const {root, text} = documentDouble();
  renderResults(root, {state: 'completed', result: {candidate_loop: {
    max_tries: 4, tries_used: 2, stop_reason: 'improvement_found'}, candidates: []}});
  assert.match(text(), /Candidates attempted: 2 of 4. A candidate met the improvement requirements./);
});

test('source disclosure starts collapsed and explains a failed generation without inventing code', () => {
  const {root, text} = documentDouble();
  renderResults(root, {state: 'completed', result: {candidates: [
    {proposal_id: ID, state: 'excluded', reasons: ['generation_failed']}],
  }, sources: {generated: [{proposal_id: ID, role: 'memory', state: 'excluded', files: null}]}});
  assert.ok(!root.children.find(element => element.className === 'source-details').open);
  assert.match(text(), /No candidate code was produced: generation failed/);
});

test('agent activity filters receipts and preserves disclosure and filter across updates', () => {
  const {root, text} = documentDouble();
  const update = createResultRenderer(root);
  const task = {task_id: ID, state: 'running', agent_activity: [
    {role: 'performance', status: 'completed', operation_id: 'performance-step', duration_ms: 1234},
    {role: 'memory', status: 'failed', operation_id: 'memory-step'},
  ]};
  const view = () => {
    const diagnostics = root.children.find(node => node.className === 'run-diagnostics');
    const details = diagnostics.children.find(node => node.className === 'agent-activity');
    return {details, filter: details.children.find(node => node.tag === 'select')};
  };
  update(task);
  let {details, filter} = view();
  assert.equal(details.open, true);
  assert.equal(filter.value, 'all');
  assert.equal(filter.children.length, 7);
  assert.match(text(), /performance-step/);
  assert.match(text(), /memory-step/);
  filter.value = 'performance'; filter.events.get('change')();
  assert.match(text(), /performance-step/);
  assert.match(text(), /Time taken: 1.234 s/);
  assert.doesNotMatch(text(), /memory-step/);
  details.open = false;
  update({...task, agent_activity: [...task.agent_activity,
    {role: 'performance', status: 'completed', operation_id: 'next-performance-step'}]});
  ({details, filter} = view());
  assert.equal(details.open, false);
  assert.equal(filter.value, 'performance');
  assert.match(text(), /next-performance-step/);
  assert.doesNotMatch(text(), /memory-step/);
  filter.value = 'critic'; filter.events.get('change')();
  assert.match(text(), /No recorded activity for this agent yet/);
  filter.value = 'all'; filter.events.get('change')();
  assert.match(text(), /memory-step/);
  update({...task, task_id: 'another-task'});
  assert.equal(view().details.open, true);
  assert.equal(view().filter.value, 'all');
});
