import {UUID} from './submission.mjs';

const unavailable = 'Unavailable';
const activityViews = new WeakMap();
export const humanize = value => typeof value === 'string' ? value.replaceAll('_', ' ') : unavailable;
export const reasonText = value => ({
  benchmark_not_qualified: 'Benchmarks did not demonstrate a reliable improvement.',
  no_reliable_improvement: 'No candidate demonstrated a reliable improvement.',
  no_reliable_weighted_gain: 'The combined runtime and memory improvement was not reliable.',
  generation_failed: 'The agent could not produce a valid code change.',
  generation_abstained: 'The agent did not find a safe change to propose.',
  verification_failed: 'The changed code failed automated verification.',
  review_veto_or_abstention: 'A reviewer rejected the change or could not approve it.',
  duplicate_source: 'This code was already tested in another proposal.',
  candidate_failed_during_measurement: 'The candidate failed while benchmarks were running.',
  incomparable_environment_or_baseline: 'The candidate and original could not be compared under matching conditions.',
  user_stopped: 'You cancelled this task.',
  baseline_rejected: 'The original program failed verification.',
  improvement_found: 'A candidate met the improvement requirements.',
  max_tries_reached: 'All configured attempts were used.',
}[value] || (value ? humanize(value) : 'No reason recorded.'));
export function metricText(metric, role) {
  const value = metric?.[role];
  return typeof value === 'number' && Number.isFinite(value) && value >= 0 ?
    `${value.toLocaleString(undefined, {maximumFractionDigits: 6})} ${metric.unit}` : unavailable;
}
export function decision(task) {
  if (task?.reason === 'user_stopped') return 'Task cancelled';
  if (task?.state === 'rejected') return 'Submitted baseline rejected';
  if (task?.state === 'failed') return 'Task failed';
  if (task?.state !== 'completed') return 'Results pending';
  return ({candidate_selected: 'Candidate selected', baseline_retained: 'Original retained'})[task.result?.outcome] || 'Decision unavailable';
}

// Poll responses are new objects even when their content is unchanged. Preserve
// source disclosures, focus and layout during timestamp/connection-only updates.
export function createResultRenderer(root) {
  let previous;
  return task => {
    const signature = JSON.stringify(task);
    if (signature === previous) return;
    renderResults(root, task);
    previous = signature;
  };
}

export function renderResults(root, task) {
  const doc = root.ownerDocument;
  function node(tag, text, parent = root) {
    const element = doc.createElement(tag);
    if (text !== undefined) element.textContent = text;
    parent.append(element); return element;
  }
  function checks(items, parent) {
    if (!items?.length) { node('p', 'No check results recorded.', parent); return; }
    const list = node('ul', undefined, parent);
    for (const check of items) node('li', `${check.name}: ${humanize(check.outcome)}${check.reason ? ` — ${humanize(check.reason)}` : ''}`, list);
  }
  function context(value, parent) {
    const details = node('details', undefined, parent);
    node('summary', 'Measurement environment', details);
    const list = node('dl', undefined, details);
    for (const [key, name] of [['compiler', 'Compiler'], ['image_digest', 'Compiler image'], ['worker', 'Worker'], ['hardware', 'Hardware']]) {
      node('dt', name, list); node('dd', value?.[key] || unavailable, list);
    }
  }
  function metrics(measurement, parent) {
    node('h5', `Workload: ${measurement.workload}`, parent);
    node('p', `Target: ${measurement.target || unavailable} · Execution: ${humanize(measurement.execution_mode)}`, parent);
    const qualification = measurement.performance_qualified === true ? 'Meets the benchmark requirements' :
      measurement.performance_qualified === false ? 'No reliable improvement demonstrated' : 'Not recorded';
    node('p', `Benchmark result: ${qualification}`, parent);
    const wrap = node('div', undefined, parent); wrap.className = 'measurement-scroll'; wrap.tabIndex = 0;
    wrap.setAttribute('aria-label', 'Original and candidate measurements');
    const table = node('table', undefined, wrap);
    node('caption', 'Original and candidate, tested on the same workload', table);
    const header = node('tr', undefined, node('thead', undefined, table));
    for (const name of ['Measure', 'Original', 'Candidate', 'Observations']) {
      node('th', name, header).scope = 'col';
    }
    const body = node('tbody', undefined, table);
    for (const [key, name] of [['runtime', 'Median runtime'], ['peak_memory', 'Peak memory (RSS)']]) {
      const row = node('tr', undefined, body); node('th', name, row).scope = 'row';
      for (const role of ['baseline', 'candidate']) node('td', metricText(measurement[key], role), row);
      node('td', measurement[key]?.repetitions ? String(measurement[key].repetitions) : unavailable, row);
      node('p', `${name} uncertainty: ${measurement[key]?.uncertainty || unavailable}`, parent);
    }
    context(measurement.context, parent);
  }
  const previousActivity = activityViews.get(root);
  const sameTask = previousActivity && previousActivity.taskId === task?.task_id;
  const activityOpen = sameTask ? previousActivity.details.open : true;
  const activityFilter = sameTask ? previousActivity.filter.value : 'all';
  root.replaceChildren();
  node('h4', decision(task)).className = 'result-outcome';
  const diagnostics = doc.createElement('div'); diagnostics.className = 'run-diagnostics';
  const backend = doc.createElement('details');
  node('summary', 'Backend details', backend);
  node('p', `Backend: ${humanize(task?.backend)}${task?.backend_identity ? ` (${task.backend_identity})` : ''}`, backend);
  node('p', 'Backend identity is recorded per agent operation. Some checks run without calling a model.', backend);
  const activity = node('details', undefined, diagnostics); activity.className = 'agent-activity'; activity.open = activityOpen;
  node('summary', 'Agent activity', activity);
  node('p', 'These records show finished agent steps. Review decisions appear under Proposals and reviews.', activity);
  const filterLabel = node('label', 'Filter by agent', activity);
  filterLabel.htmlFor = 'agent-activity-filter';
  const filter = node('select', undefined, activity); filter.id = 'agent-activity-filter';
  for (const role of ['all', 'performance', 'memory', 'architecture', 'correctness', 'critic', 'benchmark']) {
    const option = node('option', role === 'all' ? 'All agents' : role.charAt(0).toUpperCase() + role.slice(1), filter);
    option.value = role;
  }
  filter.value = activityFilter;
  const activityContent = node('div', undefined, activity);
  activityViews.set(root, {taskId: task?.task_id, details: activity, filter});
  function showActivity() {
    activityContent.replaceChildren();
    if (!task?.agent_activity?.length) {
      node('p', 'No completed or failed agent steps recorded yet. Active steps appear after they finish.', activityContent);
      return;
    }
    const records = task.agent_activity.filter(agent => filter.value === 'all' || agent.role === filter.value);
    if (!records.length) {
      node('p', 'No recorded activity for this agent yet.', activityContent);
      return;
    }
    const list = node('ul', undefined, activityContent);
    for (const agent of records) {
      const item = node('li', `${humanize(agent.role)}: ${humanize(agent.status)}${agent.error ? ` · ${humanize(agent.error)}` : ''}`, list);
      for (const [key, name] of [['started_at_ms', 'Started'], ['finished_at_ms', 'Finished']]) {
        node('p', `${name}: ${Number.isFinite(agent[key]) ? new Date(agent[key]).toLocaleString() : unavailable}`, item);
      }
      node('p', `Time taken: ${Number.isFinite(agent.duration_ms) && agent.duration_ms >= 0 ? `${(agent.duration_ms / 1000).toLocaleString(undefined, {maximumFractionDigits: 3})} s` : unavailable}`, item);
      const meta = node('details', undefined, item);
      node('summary', 'Operation details', meta);
      node('p', `Backend: ${agent.backend_identity || unavailable}`, meta).className = 'identity';
      node('p', `Operation: ${agent.operation_id}`, meta).className = 'identity';
    }
  }
  filter.addEventListener('change', showActivity);
  showActivity();
  const attempts = node('details', undefined, diagnostics);
  node('summary', 'Execution attempts', attempts);
  if (!task?.recovery_events?.length) node('p', 'No execution attempt records have been published yet.', attempts);
  else {
    node('p', 'Attempt numbers restart for each proposal. Attempt 1 is its first execution; higher numbers are retries.', attempts);
    const list = node('ul', undefined, attempts);
    for (const event of task.recovery_events) {
      const item = node('li', `Attempt ${event.attempt}: ${humanize(event.status)}`, list);
      node('p', `Proposal: ${event.proposal_id} · Worker: ${event.worker_id || unavailable}`, item).className = 'identity';
      for (const [key, name] of [['started_at_ms', 'Started'], ['finished_at_ms', 'Finished']]) {
        node('p', `${name}: ${Number.isFinite(event[key]) ? new Date(event[key]).toLocaleString() : unavailable}`, item);
      }
    }
  }
  diagnostics.append(backend);
  if (!task || !['completed', 'failed', 'rejected'].includes(task.state)) {
    node('p', 'Results and downloads become available after the task finishes.');
    root.append(diagnostics); return;
  }
  const result = task.result;
  if (result?.candidate_loop) {
    node('p', `Candidates attempted: ${result.candidate_loop.tries_used} of ${result.candidate_loop.max_tries}. ${reasonText(result.candidate_loop.stop_reason)}`);
  }
  node('p', reasonText(result?.reason || task.reason));
  if (result?.outcome === 'baseline_retained') node('p', 'Your original code is the result of this run. The measurements below describe proposed changes that were not selected.');
  node('p', `Execution: ${humanize(task.execution_mode)} · Target: ${task.target || unavailable}`, backend);
  if (result) {
    const files = node('details', undefined, backend);
    node('summary', 'File verification', files);
    node('p', `Result code SHA-256: ${result.selected_source?.sha256 || unavailable}`, files).className = 'identity';
    node('p', `Result code size: ${result.selected_source?.size_bytes ?? unavailable} bytes`, files);
    node('p', `Report SHA-256: ${result.report?.sha256 || unavailable}`, files).className = 'identity';
    node('h4', 'Result measurements');
    if (result.runtime || result.peak_memory) metrics({...result, workload: 'selected candidate summary',
      target: task.target, execution_mode: task.execution_mode}, root);
    else {
      node('p', 'No comparable measurements are recorded for the result code. Check each proposal below for its measurements.');
    }
  }
  node('h4', 'Overall checks'); checks(task.checks?.length ? task.checks : result?.checks);
  if (result) {
    node('h4', 'Proposals and reviews');
    if (!result.candidates?.length) node('p', 'No proposal summaries recorded.');
    for (const candidate of result.candidates || []) {
      const section = node('section'); section.className = 'proposal';
      const role = candidate.role ? `${humanize(candidate.role)} proposal` : 'Proposal';
      const status = candidate.state === 'excluded' ? 'Not eligible for selection' : humanize(candidate.state);
      node('h5', `${role.charAt(0).toUpperCase()}${role.slice(1)} · ${status}`, section);
      node('p', candidate.proposal_id, section).className = 'identity';
      node('p', candidate.reasons?.length ? candidate.reasons.map(reasonText).join(' ') : 'No selection issues recorded.', section);
      checks(candidate.checks, section);
      if (!candidate.measurements?.length) node('p', 'No benchmark measurements recorded for this proposal.', section);
      for (const measurement of candidate.measurements || []) metrics(measurement, section);
    }
  }
  const details = node('details'); details.className = 'source-details';
  node('summary', 'Original and selected source', details);
  const original = task.sources?.original, selected = task.sources?.selected;
  if (original && selected) node('p', JSON.stringify(original) === JSON.stringify(selected) ?
    'Selected source matches the original.' : 'The selected source differs from the original.', details);
  const columns = node('div', undefined, details); columns.className = 'source-comparison';
  for (const [name, files] of [['Original submitted source', original], ['Selected source', selected]]) {
    const column = node('section', undefined, columns); node('h5', name, column);
    if (!files?.length) node('p', name === 'Selected source' && task.state !== 'completed' ?
      'No result code was selected because this task did not complete.' :
      'Preview unavailable. Download the result code or reports to inspect the saved files.', column);
    for (const source of files || []) {
      node('p', source.name, column).className = 'identity';
      const pre = node('pre', undefined, column); pre.tabIndex = 0;
      pre.setAttribute('aria-label', `${name}: ${source.name}`); node('code', source.text, pre);
    }
  }
  node('h5', 'Generated candidate code', details);
  node('p', 'Generated candidates may be rejected or fail compilation. Their code is shown separately from the selected result.', details);
  if (!task.sources?.generated?.length) node('p', 'No generated candidate source is available in the recorded evidence.', details);
  for (const candidate of task.sources?.generated || []) {
    const section = node('section', undefined, details); section.className = 'proposal';
    const role = candidate.role ? `${humanize(candidate.role)} proposal` : 'Proposal';
    const status = candidate.state === 'excluded' ? 'Not eligible for selection' : humanize(candidate.state);
    node('h5', `${role.charAt(0).toUpperCase()}${role.slice(1)} · ${status}`, section);
    node('p', candidate.proposal_id, section).className = 'identity';
    const reasons = result?.candidates?.find(item => item.proposal_id === candidate.proposal_id)?.reasons || [];
    if (!candidate.files?.length) node('p', candidate.state === 'skipped' ?
      'This candidate was skipped because the search had stopped.' :
      reasons.includes('generation_failed') ? 'No candidate code was produced: generation failed before a valid source bundle was recorded.' :
      'Generated source preview unavailable. Generation may have failed or no previewable source was recorded.', section);
    for (const source of candidate.files || []) {
      node('p', source.name, section).className = 'identity';
      const pre = node('pre', undefined, section); pre.tabIndex = 0;
      pre.setAttribute('aria-label', `Generated ${candidate.role || 'candidate'} source: ${source.name}`);
      node('code', source.text, pre);
    }
  }
  root.append(diagnostics);
}

export class DownloadController {
  constructor({fetcher = (...args) => fetch(...args), onChange = () => {}, save,
    digest = async buffer => Array.from(new Uint8Array(await crypto.subtle.digest('SHA-256', buffer)),
      b => b.toString(16).padStart(2, '0')).join('')} = {}) {
    Object.assign(this, {fetcher, onChange, save, digest}); this.generation = 0;
  }
  cancel() { ++this.generation; this.controller?.abort(); clearTimeout(this.timer); this.controller = null;
    this.active = false; this.onChange('idle'); }
  async download(taskId, kind) {
    if (this.active) return;
    if (!UUID.test(taskId) || !['bundle', 'source'].includes(kind)) throw new Error('invalid_request');
    const generation = ++this.generation, controller = new AbortController();
    this.controller = controller; this.active = true; this.onChange('downloading');
    const timer = setTimeout(() => controller.abort(), 300000);
    this.timer = timer;
    try {
      const response = await this.fetcher(`/api/v1/tasks/${taskId}/download?kind=${kind}`, {
        method: 'GET', credentials: 'same-origin', cache: 'no-store', redirect: 'error', signal: controller.signal,
      });
      if (generation !== this.generation) { await response.body?.cancel(); return; }
      async function reject(code) { await response.body?.cancel(); throw new Error(code); }
      if (!response.ok) await reject(response.status === 409 ? 'unavailable' : 'failed');
      const expected = response.headers.get('X-Content-SHA256');
      if (!/^[0-9a-f]{64}$/.test(expected || '') ||
        !response.headers.get('Content-Type')?.startsWith('application/zip')) await reject('integrity');
      const budget = 512 * 1024 ** 2;
      if (Number(response.headers.get('Content-Length')) > budget) await reject('integrity');
      const reader = response.body.getReader(), chunks = []; let size = 0;
      try {
        for (;;) {
          const {done, value} = await reader.read(); if (done) break;
          size += value.byteLength;
          if (size > budget) throw new Error('integrity');
          chunks.push(value);
        }
      } catch (error) { await reader.cancel(); throw error; }
      const blob = new Blob(chunks, {type: 'application/zip'});
      if (await this.digest(await blob.arrayBuffer()) !== expected) throw new Error('integrity');
      if (generation !== this.generation) return;
      if (controller.signal.aborted) throw new Error('failed');
      this.save(blob, `task-${taskId}-${kind}.zip`); this.onChange('verified');
    } catch (error) {
      if (generation === this.generation) this.onChange(['unavailable', 'integrity'].includes(error.message) ? error.message : 'failed');
    } finally {
      clearTimeout(timer);
      if (generation === this.generation) { this.active = false; this.controller = null; }
    }
  }
}

export function saveAttachment(blob, name) {
  const url = URL.createObjectURL(blob), anchor = document.createElement('a');
  anchor.href = url; anchor.download = name; document.body.append(anchor); anchor.click(); anchor.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}
