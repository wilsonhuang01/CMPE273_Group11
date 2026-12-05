import test from 'node:test';
import assert from 'node:assert/strict';
import {createHash} from 'node:crypto';
import {DownloadController, createResultRenderer, decision, metricText, newestActivity, renderResults} from '../src/compiler_optimizer/web/static/results.mjs';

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

test('activities use descending start times, retain ties, and put missing times last without mutating data', () => {
  const records = [{operation_id: 'missing'}, {operation_id: 'older', started_at_ms: 10, finished_at_ms: 100},
    {operation_id: 'newer', started_at_ms: 20, finished_at_ms: 30},
    {operation_id: 'tied', started_at_ms: 20}, {operation_id: 'null', started_at_ms: null}];
  assert.deepEqual(newestActivity(records).map(row => row.operation_id), ['newer', 'tied', 'older', 'missing', 'null']);
  assert.equal(records[0].operation_id, 'missing');
});

test('proposal measurements show variability, median memory and applicable memory evidence', () => {
  const {root, text} = documentDouble();
  renderResults(root, {task_id: ID, state: 'completed', result: {candidates: [{proposal_id: ID,
    state: 'excluded', reasons: ['benchmark_not_qualified'], measurements: [{workload: 'mixed',
      performance_qualified: false, runtime: {baseline: 12, candidate: 2, unit: 'ms', repetitions: 15},
      runtime_variability: {baseline: 2.5, candidate: 13.8, unit: '%', repetitions: 15},
      median_memory: {baseline: 1600, candidate: 1500, unit: 'KiB', repetitions: 15},
      benchmark_details: {objective: 'memory', workload_passed: false, reasons: ['unstable_runtime'],
        median_relative_gain: .1, median_gain_lower_bound: -.02, minimum_relative_improvement: .05,
        wins_above_minimum_gain: 12, one_sided_sign_p: .01, per_case_alpha: .016,
        maximum_relative_mad: .1, maximum_memory_regression: .05, minimum_sample_seconds: .0005,
        memory_relative_mad: .02, runtime_regression_upper_bound: .03, maximum_runtime_regression: .05},
    }]}]}});
  assert.match(text(), /Runtime variability \(MAD \/ median\)/);
  assert.match(text(), /13.8 %/);
  assert.match(text(), /Median memory \(RSS\)/);
  assert.match(text(), /Workload failed — runtime variability exceeded the limit/);
  assert.match(text(), /One-sided lower bound: -2%/);
  assert.match(text(), /Largest memory variability.*2%/);
  assert.match(text(), /upper bound on runtime regression: 3%/);
});

test('workload headings distinguish a passing workload from the candidate-wide memory failure', () => {
  const {root, text} = documentDouble();
  renderResults(root, {task_id: ID, state: 'completed', result: {candidates: [{
    proposal_id: ID, state: 'excluded', reasons: ['benchmark_not_qualified'],
    measurements: [
      {workload: 'large-duplicates', performance_qualified: false,
        benchmark_details: {workload_passed: true, reasons: []}},
      {workload: 'large-mixed', performance_qualified: false,
        benchmark_details: {workload_passed: false, reasons: ['memory_regression'],
          maximum_memory_regression: .05}},
    ],
  }]}});
  assert.match(text(), /Benchmark requirements failed on large-mixed \(peak or median RSS exceeded the 5% increase limit\)/);
  assert.match(text(), /Workload: large-duplicates\n[^\n]+\nWorkload passed\. Candidate failed benchmark requirements elsewhere\./);
  assert.match(text(), /Workload: large-mixed\n[^\n]+\nWorkload failed — peak or median RSS exceeded the 5% increase limit\./);
  assert.doesNotMatch(text(), /No reliable improvement demonstrated/);
});

test('run details display the saved acceptance policy and numeric thresholds', () => {
  const {root, text} = documentDouble();
  renderResults(root, {task_id: ID, state: 'running', acceptance_policy: {
    preset: 'relaxed', maximum_relative_mad: .3, minimum_relative_improvement: .01,
    minimum_weighted_gain: .005, maximum_memory_regression: .1,
    maximum_runtime_regression: .1, minimum_sample_seconds: .00025,
    benchmark_alpha: .1, selection_alpha: .1,
  }});
  assert.match(text(), /Acceptance strictness: relaxed/);
  assert.match(text(), /Runtime variability limit: 30%/);
  assert.match(text(), /Minimum median runtime: 0.25 ms/);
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

function sourceComparison(root) {
  const details = root.children.find(node => node.className === 'source-details');
  const columns = details.children.find(node => node.className === 'source-comparison');
  const [left, right] = columns.children;
  const select = right.children[0].children.find(node => node.tag === 'select');
  return {details, columns, left, right, select, preview: right.children[1]};
}
function chooseSource(root, value) {
  const view = sourceComparison(root);
  view.select.value = value;
  view.select.events.get('change')();
  return view;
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
  assert.match(output, /Agent backend: No identity recorded for this run/);
  assert.ok(output.includes('Your original code is the result of this run.'));
  assert.ok(output.includes('Candidate failed benchmark requirements. Workload result unavailable.'));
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
  assert.match(text(), /Memory: Failed/);
  assert.ok(text().includes(`Started: ${new Date(1000).toLocaleString()}`));
  assert.ok(text().includes(`Finished: ${new Date(2250).toLocaleString()}`));
  assert.match(text(), /Time taken: 1.25 s/);
  assert.match(text(), /Time taken: Unavailable/);
  assert.match(text(), /Performance proposal 90093ed0 · Attempt 2 ended when the worker lease expired\n/);
  assert.match(text(), /Worker: Unavailable/);
  assert.match(text(), /Backend identity: Not recorded/);
  assert.match(text(), /Results and downloads become available/);
});

test('execution attempt headings use proposal numbers and include valid elapsed time', () => {
  const {root, text} = documentDouble();
  const second = '90093ed0-d470-4eda-a1b6-aa54173b0002';
  const job = '90093ed0-d470-4eda-a1b6-aa54173b0003';
  renderResults(root, {task_id: ID, state: 'completed', result: {candidates: [
    {proposal_id: ID, role: 'performance'}, {proposal_id: second, role: 'memory'},
  ]}, recovery_events: [
    {proposal_id: second, job_id: job, attempt: 1, status: 'completed',
      worker_id: job, started_at_ms: 1000, finished_at_ms: 2250},
    {proposal_id: ID, job_id: job, attempt: 2, status: 'infrastructure_failure',
      worker_id: null, started_at_ms: 1000, finished_at_ms: 999},
  ]});
  assert.match(text(), /Memory proposal 2 · Attempt 1 completed · 1\.25 s elapsed/);
  assert.match(text(), /Performance proposal 1 · Attempt 2 ended after an infrastructure failure\n/);
  assert.ok(text().includes(`Job: ${job} · Worker: ${job}`));
});

test('agent backend details distinguish pending identity from an unclassified identity', () => {
  const {root, text} = documentDouble();
  renderResults(root, {state: 'running', backend: 'unavailable'});
  assert.match(text(), /Agent backend: No identity recorded yet/);
  renderResults(root, {state: 'completed', backend: 'unavailable', backend_identity: 'custom-v1'});
  assert.match(text(), /Agent backend: Unclassified \(custom-v1\)/);
});

test('source selector renders rejected code as text and explains missing previews', () => {
  const {root, text} = documentDouble();
  const missingID = '90093ed0-d470-4eda-a1b6-aa54173b000c';
  renderResults(root, {state: 'completed', sources: {original: [], selected: [], generated: [
    {proposal_id: ID, role: 'performance', state: 'excluded',
      files: [{name: 'main.c', text: '<script>generated()</script>'}]},
    {proposal_id: missingID, role: 'memory', state: 'excluded', files: null},
  ]}});
  assert.match(text(), /Original and selected source/);
  assert.equal(sourceComparison(root).select.children.length, 3);
  assert.doesNotMatch(text(), /<script>generated\(\)<\/script>/);
  chooseSource(root, `proposal:${ID}`);
  assert.match(text(), /Generated candidate code/);
  assert.match(text(), /Performance proposal 1 · Not eligible for selection/);
  assert.match(text(), /<script>generated\(\)<\/script>/);
  chooseSource(root, `proposal:${missingID}`);
  assert.match(text(), /Generated source preview unavailable/);
  assert.doesNotMatch(text(), /<script>generated\(\)<\/script>/);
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
  chooseSource(root, `proposal:${ID}`);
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

test('agent activity nests each assessment under its proposal and keeps the parent when filtered', () => {
  const {root} = documentDouble();
  const performance = '90093ed0-d470-4eda-a1b6-aa54173b0001';
  const memory = '90093ed0-d470-4eda-a1b6-aa54173b0002';
  const architecture = '90093ed0-d470-4eda-a1b6-aa54173b0003';
  const step = (role, operation_id, started_at_ms, duration_ms, status = 'completed') =>
    ({role, operation_id, started_at_ms, duration_ms, status});
  renderResults(root, {task_id: ID, state: 'running', agent_activity: [
    step('benchmark', `${performance}:${ID}:2`, 70, 3000),
    step('critic', `${performance}:${ID}:1`, 65, 2000),
    step('correctness', `${performance}:${ID}:1`, 50, 1000),
    step('critic', `${memory}:${ID}:1`, 55, 2500),
    step('correctness', `${architecture}:${ID}:1`, 60),
    step('critic', `${ID}:${memory}:1`, 10, 9000), // A baseline review has no generation receipt.
    step('performance', 'analyze-snippet', 1, 0),
    step('performance', performance, 20, 1250),
    step('performance', performance, 25, 750, 'failed'),
    step('memory', memory, 30, 1000),
    step('architecture', architecture, 40, 4000),
  ]});
  const diagnostics = root.children.find(node => node.className === 'run-diagnostics');
  const activity = diagnostics.children.find(node => node.className === 'agent-activity');
  const filter = activity.children.find(node => node.tag === 'select');
  const headings = nodes => nodes.map(node => node.textContent);
  const groups = () => activity.children.find(node => node.tag === 'div').children[0].children;
  const nested = group => headings(group.children.find(node => node.tag === 'ul')?.children || []);
  const total = group => group.children.find(node => node.textContent.startsWith('Total time taken: '))?.textContent;
  const select = role => {
    filter.value = role;
    filter.events.get('change')();
  };

  assert.deepEqual(headings(groups()), ['Architecture: Completed', 'Memory: Completed',
    'Performance: Failed', 'Performance: Completed', 'Critic: Completed', 'Performance: Completed']);
  assert.deepEqual(groups().map(nested), [['Correctness: Completed'], ['Critic: Completed'], [],
    ['Benchmark: Completed', 'Critic: Completed', 'Correctness: Completed'], [], []]);
  assert.deepEqual(groups().map(total), ['Total time taken: Unavailable', 'Total time taken: 3.5 s',
    'Total time taken: 0.75 s', 'Total time taken: 7.25 s', undefined, 'Total time taken: 0 s']);
  select('memory');
  assert.deepEqual(headings(groups()), ['Memory: Completed']);
  assert.deepEqual(nested(groups()[0]), ['Critic: Completed']);
  select('correctness');
  assert.deepEqual(headings(groups()), ['Architecture: Completed', 'Performance: Completed']);
  assert.deepEqual(groups().map(nested), [['Correctness: Completed'], ['Correctness: Completed']]);
  assert.equal(total(groups()[1]), 'Total time taken: 7.25 s');
  select('critic');
  assert.deepEqual(headings(groups()), ['Memory: Completed', 'Performance: Completed', 'Critic: Completed']);
});

test('duplicate proposals explain skipped assessment in cards and generated source', () => {
  const {root, text} = documentDouble();
  renderResults(root, {state: 'completed', result: {candidates: [
    {proposal_id: ID, role: 'memory', state: 'excluded',
      reasons: ['duplicate_patch_no_progress'], checks: [], measurements: []},
  ]}, sources: {generated: [{proposal_id: ID, role: 'memory', state: 'excluded',
    files: [{name: 'main.c', text: 'int main(void) { return 0; }'}]}]}});
  chooseSource(root, `proposal:${ID}`);
  assert.match(text(), /Memory proposal\s+Skipped: duplicate code/);
  assert.match(text(), /Memory proposal 1 · Skipped: duplicate code/);
  assert.match(text(), /identical code to another proposal/);
  assert.match(text(), /Checks were not run because this proposal was skipped before assessment/);
  assert.match(text(), /Benchmarks were not run because this proposal was skipped before assessment/);
  assert.doesNotMatch(text(), /assessment failed|No benchmark measurements recorded for this proposal/);
});

test('critic rejection shows the recorded summary and blocking findings as text', () => {
  const {root, text} = documentDouble();
  const task = {state: 'completed', result: {candidates: [{
    proposal_id: ID, state: 'excluded', reasons: ['review_veto_or_abstention'],
    checks: [{name: 'critic reviewer', outcome: 'rejected', reason: null,
      review_summary: 'Changed input validation.',
      blocking_findings: ['read_count accepts < 0.', 'The empty-input case reads past the array.'],
    }],
  }]}};
  renderResults(root, task);
  assert.match(text(), /Critic reviewer\nrejected\nChanged input validation\./);
  assert.match(text(), /read_count accepts < 0\./);
  assert.match(text(), /The empty-input case reads past the array\./);
  task.result.candidates[0].checks = [{name: 'critic reviewer', outcome: 'rejected', reason: null}];
  renderResults(root, task);
  assert.match(text(), /Critic reviewer\nrejected\nNo rejection details were recorded\./);
});

test('critic abstention explains why the review could not approve', () => {
  const {root, text} = documentDouble();
  const task = {state: 'completed', result: {candidates: [{
    proposal_id: ID, state: 'excluded', reasons: ['review_veto_or_abstention'],
    checks: [{name: 'critic reviewer', outcome: 'abstained', reason: null,
      review_summary: 'Edge-case coverage is missing.',
      review_findings: [
        {severity: 'warning', message: 'Only spaces and tabs are skipped.'},
        {severity: 'info', message: 'The original parser accepts vertical tabs.'},
      ],
    }],
  }]}};
  renderResults(root, task);
  assert.match(text(), /Critic reviewer\nabstained\nEdge-case coverage is missing\./);
  assert.match(text(), /Warning: Only spaces and tabs are skipped\./);
  assert.match(text(), /Info: The original parser accepts vertical tabs\./);
  task.result.candidates[0].checks = [{name: 'critic reviewer', outcome: 'abstained', reason: null}];
  renderResults(root, task);
  assert.match(text(), /Critic reviewer\nabstained\nNo abstention details were recorded\./);
});

test('search limits and real assessment failures have distinct messages', () => {
  for (const [reason, message, skipped] of [
    ['time_budget_exhausted', /configured search time limit was reached/, true],
    ['call_budget_exhausted', /configured limit on agent calls was reached/, true],
    ['no_actionable_progress', /no actionable change to try next/, true],
    ['assessment_failed', /could not complete assessment/, false],
    ['recovery_terminal', /execution could not recover/, false],
    ['verification_failed', /changed code failed automated verification/, false],
  ]) {
    const {root, text} = documentDouble();
    renderResults(root, {state: 'completed', result: {candidates: [
      {proposal_id: ID, role: 'memory', state: 'excluded', reasons: [reason]},
    ]}});
    assert.match(text(), message);
    assert.equal(/Memory proposal\s+Skipped/.test(text()), skipped);
    assert.equal(text().includes('Benchmarks were not run because this proposal was skipped'), skipped);
  }
});


test('two-column comparison switches sources without replacing the original code', () => {
  const {root, text} = documentDouble();
  const original = [{name: 'main.c', text: 'original program'}];
  const selected = [{name: 'main.c', text: 'selected program'}];
  const secondID = '90093ed0-d470-4eda-a1b6-aa54173b000c';
  renderResults(root, {task_id: ID, state: 'completed', sources: {original, selected, generated: [
    {proposal_id: ID, role: 'memory', state: 'excluded', files: [
      {name: 'main.c', text: '<script>candidate()</script>'}, {name: 'helper.h', text: '#define SIZE 10'},
    ]},
    {proposal_id: secondID, role: 'memory', state: 'excluded', files: [{name: 'main.c', text: 'second program'}]},
  ]}});
  const initial = sourceComparison(root);
  const originalCode = initial.left.children[2];
  assert.equal(initial.columns.children.length, 2);
  assert.equal(initial.select.value, 'selected');
  assert.equal(initial.select.children[0].textContent, 'Selected source');
  assert.match(initial.select.children[1].textContent, /Memory proposal 1/);
  assert.match(initial.select.children[2].textContent, /Memory proposal 2/);
  assert.match(text(), /selected program/);
  chooseSource(root, `proposal:${ID}`);
  assert.equal(initial.left.children[2], originalCode);
  assert.match(text(), /<script>candidate\(\)<\/script>/);
  assert.match(text(), /#define SIZE 10/);
  assert.doesNotMatch(text(), /selected program/);
  chooseSource(root, `proposal:${secondID}`);
  assert.match(text(), /second program/);
  assert.doesNotMatch(text(), /#define SIZE 10/);
  chooseSource(root, 'selected');
  assert.match(text(), /selected program/);
  assert.doesNotMatch(text(), /second program/);
  assert.equal(initial.left.children[2], originalCode);
});

test('source choice and disclosure survive updates and reset when unavailable or changing tasks', () => {
  const {root, text} = documentDouble();
  const update = createResultRenderer(root);
  const task = {task_id: ID, state: 'completed', sources: {
    original: [{name: 'main.c', text: 'original'}], selected: [{name: 'main.c', text: 'selected'}],
    generated: [{proposal_id: ID, role: 'memory', state: 'excluded', files: [{name: 'main.c', text: 'candidate v1'}]}],
  }};
  update(task);
  const view = chooseSource(root, `proposal:${ID}`);
  view.details.open = true;
  update({...task, agent_activity: [{role: 'memory', operation_id: ID, status: 'completed'}]});
  assert.equal(sourceComparison(root).details.open, true);
  assert.equal(sourceComparison(root).select.value, `proposal:${ID}`);
  assert.match(text(), /candidate v1/);
  update({...task, sources: {...task.sources, generated: []}});
  assert.equal(sourceComparison(root).select.value, 'selected');
  assert.doesNotMatch(text(), /candidate v1/);
  chooseSource(root, 'selected');
  update({...task, task_id: '90093ed0-d470-4eda-a1b6-aa54173b000c'});
  assert.equal(sourceComparison(root).details.open, false);
  assert.equal(sourceComparison(root).select.value, 'selected');
});

test('proposal disclosures retain recorded information regardless of eligibility or duplication', () => {
  const {root, text} = documentDouble();
  const secondID = '90093ed0-d470-4eda-a1b6-aa54173b000c';
  renderResults(root, {task_id: ID, state: 'completed', result: {candidates: [
    {proposal_id: ID, role: 'performance', state: 'excluded', reasons: ['verification_failed'],
      checks: [{name: 'correctness reviewer', outcome: 'rejected'}], measurements: []},
    {proposal_id: secondID, role: 'memory', state: 'excluded', reasons: ['duplicate_patch_no_progress'],
      checks: [], measurements: []},
  ]}, agent_activity: [
    {operation_id: ID, role: 'performance', status: 'completed', duration_ms: 1250, backend_identity: 'model-v1:test'},
    {operation_id: `${ID}:review`, role: 'correctness', status: 'completed'},
    {operation_id: secondID, role: 'memory', status: 'completed', duration_ms: 2400, backend_identity: 'model-v1:other'},
  ]});
  const cards = root.children.filter(node => node.className === 'proposal');
  assert.equal(cards.length, 2);
  for (const card of cards) {
    assert.equal(card.tag, 'details');
    assert.equal(card.open, false);
    assert.equal(card.children[0].tag, 'summary');
    assert.equal(card.children[1].className, 'proposal-body');
    card.open = true;
  }
  assert.match(text(), /Correctness reviewer\s+rejected/);
  assert.match(text(), /Code generation: Completed/);
  assert.match(text(), /Time taken: 1.25 s/);
  assert.match(text(), /Time taken: 2.4 s/);
  assert.match(text(), /model-v1:other/);
  assert.match(text(), /identical code to another proposal/);
  assert.match(text(), /Checks were not run because this proposal was skipped/);
  const textOf = node => [node.textContent, ...node.children.map(textOf)].join('\n');
  assert.doesNotMatch(textOf(cards[0]), /model-v1:other|2.4 s/);
  assert.doesNotMatch(textOf(cards[1]), /correctness reviewer: rejected|1.25 s/);
});

test('proposal disclosures preserve independent open states across updates and reset for a new task', () => {
  const {root} = documentDouble();
  const update = createResultRenderer(root);
  const secondID = '90093ed0-d470-4eda-a1b6-aa54173b000c';
  const task = {task_id: ID, state: 'completed', result: {candidates: [
    {proposal_id: ID, role: 'performance', state: 'excluded', reasons: ['verification_failed']},
    {proposal_id: secondID, role: 'memory', state: 'excluded', reasons: ['duplicate_patch_no_progress']},
  ]}};
  const cards = () => root.children.filter(node => node.className === 'proposal');
  update(task);
  cards()[0].open = true;
  cards()[0].disclosures.get('measurements').open = true;
  update({...task, backend: 'model'});
  assert.equal(cards()[0].disclosures.get('measurements').open, true);
  assert.equal(cards()[1].disclosures.get('measurements').open, false);
  assert.deepEqual(cards().map(card => card.open), [true, false]);
  cards()[0].open = false;
  cards()[1].open = true;
  update({...task, backend: 'mixed'});
  assert.deepEqual(cards().map(card => card.open), [false, true]);
  update({...task, task_id: secondID});
  assert.deepEqual(cards().map(card => card.open), [false, false]);
  assert.equal(cards()[0].disclosures.get('measurements').open, false);
});

test('proposal source links open the matching code comparison without changing the selected result', () => {
  const {root} = documentDouble();
  renderResults(root, {task_id: ID, state: 'completed', result: {outcome: 'baseline_retained', candidates: [
    {proposal_id: ID, role: 'memory', state: 'excluded', reasons: ['duplicate_patch_no_progress']},
  ]}, sources: {generated: [{proposal_id: ID, role: 'memory', state: 'excluded',
    files: [{name: 'main.c', text: 'candidate source'}]}]}});
  const card = root.children.find(node => node.className === 'proposal');
  const button = card.children[1].children.find(node => node.tag === 'button');
  assert.equal(button.type, 'button');
  button.events.get('click')();
  const view = sourceComparison(root);
  assert.equal(view.details.open, true);
  assert.equal(view.select.value, `proposal:${ID}`);
  assert.equal(root.children[0].textContent, 'Original retained');
});

test('terminal recovery failures describe the recorded cause instead of a generic stop', () => {
  for (const [reason, expected] of [
    ['invalid_worker_evidence', /coordinator rejected the execution evidence/],
    ['confirmed_program_crash', /repeated execution confirmed a program crash/],
    ['infrastructure_attempts_exhausted', /configured recovery attempt limit/],
    ['sandbox_cleanup_unconfirmed', /sandbox cleanup could not be confirmed/],
  ]) {
    const {root, text} = documentDouble();
    renderResults(root, {task_id: ID, state: 'completed', result: {candidates: [
      {proposal_id: ID, role: 'performance', state: 'excluded', reasons: [reason]},
    ]}});
    const card = root.children.find(node => node.className === 'proposal');
    card.open = true;
    assert.match(text(), expected);
    assert.doesNotMatch(text(), /execution could not recover/);
    if (reason === 'invalid_worker_evidence') assert.match(text(), /does not establish that the proposed code is incorrect/);
  }
});
