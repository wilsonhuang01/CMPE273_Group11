import {UUID} from './submission.mjs';

const unavailable = 'Unavailable';
export const humanize = value => typeof value === 'string' ? value.replaceAll('_', ' ') : unavailable;
export function metricText(metric, role) {
  const value = metric?.[role];
  return typeof value === 'number' && Number.isFinite(value) && value >= 0 ?
    `${value.toLocaleString(undefined, {maximumFractionDigits: 6})} ${metric.unit}` : unavailable;
}
export function decision(task) {
  if (task?.state === 'rejected') return 'Submitted baseline rejected';
  if (task?.state === 'failed') return 'Task failed';
  if (task?.state !== 'completed') return 'Results pending';
  return ({candidate_selected: 'Candidate selected', baseline_retained: 'Original retained'})[task.result?.outcome] || 'Decision unavailable';
}

export function renderResults(root, task) {
  const doc = root.ownerDocument;
  function node(tag, text, parent = root) {
    const element = doc.createElement(tag);
    if (text !== undefined) element.textContent = text;
    parent.append(element); return element;
  }
  function checks(items, parent) {
    if (!items?.length) { node('p', 'Summarized checks unavailable. Empty evidence is not approval.', parent); return; }
    const list = node('ul', undefined, parent);
    for (const check of items) node('li', `${check.name}: ${humanize(check.outcome)}${check.reason ? ` — ${humanize(check.reason)}` : ''}`, list);
  }
  function context(value, parent) {
    const list = node('dl', undefined, parent);
    for (const [key, name] of [['compiler', 'Compiler'], ['image_digest', 'Compiler image'], ['worker', 'Worker'], ['hardware', 'Hardware']]) {
      node('dt', name, list); node('dd', value?.[key] || unavailable, list);
    }
  }
  function metrics(measurement, parent) {
    node('h5', `Workload: ${measurement.workload}`, parent);
    node('p', `Target: ${measurement.target || unavailable} · Execution: ${humanize(measurement.execution_mode)}`, parent);
    const qualification = measurement.performance_qualified === true ? 'Qualified by backend evidence' :
      measurement.performance_qualified === false ? 'Not qualified; these measurements do not establish a reliable gain' : unavailable;
    node('p', `Performance qualification: ${qualification}`, parent);
    const wrap = node('div', undefined, parent); wrap.className = 'measurement-scroll'; wrap.tabIndex = 0;
    wrap.setAttribute('aria-label', 'Original and candidate measurements');
    const table = node('table', undefined, wrap);
    node('caption', 'Same-workload paired measurements; candidate may be excluded', table);
    const header = node('tr', undefined, node('thead', undefined, table));
    for (const name of ['Measure', 'Original', 'Candidate', 'Observations']) {
      node('th', name, header).scope = 'col';
    }
    const body = node('tbody', undefined, table);
    for (const [key, name] of [['runtime', 'Median runtime'], ['peak_memory', 'Peak RSS']]) {
      const row = node('tr', undefined, body); node('th', name, row).scope = 'row';
      for (const role of ['baseline', 'candidate']) node('td', metricText(measurement[key], role), row);
      node('td', measurement[key]?.repetitions ? String(measurement[key].repetitions) : unavailable, row);
      node('p', `${name} uncertainty: ${measurement[key]?.uncertainty || unavailable}`, parent);
    }
    context(measurement.context, parent);
  }
  root.replaceChildren();
  node('h4', decision(task));
  if (!task || !['completed', 'failed', 'rejected'].includes(task.state)) {
    node('p', 'Results and downloads become available after the task finishes.'); return;
  }
  const result = task.result;
  node('p', `Reason: ${humanize(result?.reason || task.reason)}`);
  if (result?.outcome === 'baseline_retained') node('p', 'The original is the selected result. Candidate measurements below are not a speedup claim for the retained program.');
  node('p', 'Passing checks cover the recorded inputs and do not prove equivalence for every input.');
  node('p', `Execution: ${humanize(task.execution_mode)} · Target: ${task.target || unavailable}`);
  node('p', `Backend provenance: ${task.backend === 'unavailable' ? unavailable : humanize(task.backend)}${task.backend_identity ? ` (${task.backend_identity})` : ''}`);
  if (result) {
    node('p', `Selected source SHA-256: ${result.selected_source?.sha256 || unavailable}`).className = 'identity';
    node('p', `Selected source size: ${result.selected_source?.size_bytes ?? unavailable} bytes`);
    node('p', `Report SHA-256: ${result.report?.sha256 || unavailable}`).className = 'identity';
    node('h4', 'Selected result measurements');
    if (result.runtime || result.peak_memory) metrics({...result, workload: 'selected candidate summary',
      target: task.target, execution_mode: task.execution_mode}, root);
    else {
      node('p', 'Comparable selected-result runtime and peak RSS are unavailable. Per-proposal evidence follows where recorded.');
      context(result.context, root);
    }
  }
  node('h4', 'Overall checks'); checks(task.checks?.length ? task.checks : result?.checks);
  if (result) {
    node('h4', 'Proposals and reviewer outcomes');
    if (!result.candidates?.length) node('p', 'Proposal summaries unavailable. Consult the evidence bundle.');
    for (const candidate of result.candidates || []) {
      const section = node('section'); section.className = 'proposal';
      node('h5', `${humanize(candidate.role || 'proposal')} · ${humanize(candidate.state)}`, section);
      node('p', candidate.proposal_id, section).className = 'identity';
      node('p', `Reasons: ${candidate.reasons?.length ? candidate.reasons.map(humanize).join(', ') : 'None recorded'}`, section);
      checks(candidate.checks, section);
      if (!candidate.measurements?.length) node('p', 'Comparable runtime, peak memory, uncertainty and measurement context unavailable.', section);
      for (const measurement of candidate.measurements || []) metrics(measurement, section);
    }
  }
  const details = node('details'); node('summary', 'Original and selected source', details);
  const original = task.sources?.original, selected = task.sources?.selected;
  if (original && selected) node('p', JSON.stringify(original) === JSON.stringify(selected) ?
    'Selected source matches the original.' : 'The selected source differs from the original.', details);
  const columns = node('div', undefined, details); columns.className = 'source-comparison';
  for (const [name, files] of [['Original submitted source', original], ['Selected source', selected]]) {
    const column = node('section', undefined, columns); node('h5', name, column);
    if (!files?.length) node('p', 'Preview unavailable. Use an available verified download for complete evidence.', column);
    for (const source of files || []) {
      node('p', source.name, column).className = 'identity';
      const pre = node('pre', undefined, column); pre.tabIndex = 0;
      pre.setAttribute('aria-label', `${name}: ${source.name}`); node('code', source.text, pre);
    }
  }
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
