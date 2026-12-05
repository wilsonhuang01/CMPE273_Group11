import {estimatedCost} from './model-cost.mjs';
import {UUID} from './submission.mjs';

const get = id => document.getElementById(id);
const taskId = new URLSearchParams(location.search).get('task_id') || '';
const number = new Intl.NumberFormat();
const seconds = new Intl.NumberFormat(undefined, {maximumFractionDigits: 3});
const dollars = new Intl.NumberFormat(undefined, {
  style: 'currency', currency: 'USD', minimumFractionDigits: 4, maximumFractionDigits: 7,
});
const timestamp = new Intl.DateTimeFormat(undefined, {dateStyle: 'short', timeStyle: 'medium'});
const dash = '—';
const duration = ms => Number.isFinite(ms) && ms >= 0 ? `${seconds.format(ms / 1000)} s` : dash;
const count = value => Number.isFinite(value) ? number.format(value) : dash;
const costText = value => value === null ? dash : dollars.format(value);
const label = value => value ? value.replaceAll('_', ' ').replace(/^./, char => char.toUpperCase()) : dash;
const modelPath = '/api/v1/admin/bedrock-model';

function add(parent, tag, text, className) {
  const node = document.createElement(tag);
  if (text !== undefined) node.textContent = text;
  if (className) node.className = className;
  parent.append(node);
  return node;
}

async function setupModelSelection() {
  const picker = get('bedrock-model');
  const save = get('save-model');
  const message = get('model-message');
  try {
    const response = await fetch(modelPath, {cache: 'no-store', signal: AbortSignal.timeout(8000)});
    if (!response.ok) throw new Error();
    const setting = await response.json();
    for (const [id, name] of Object.entries(setting.models)) add(picker, 'option', name).value = id;
    let saved = setting.model_id;
    picker.value = saved;
    if (!setting.selectable) {
      message.textContent = 'This coordinator uses local agents. Model selection requires Bedrock-enabled RPC agents.';
      return;
    }
    picker.disabled = false;
    message.textContent = 'Applies when a new task is accepted.';
    picker.addEventListener('change', () => { save.disabled = picker.value === saved; });
    get('model-setting').addEventListener('submit', async event => {
      event.preventDefault();
      if (save.disabled) return;
      picker.disabled = save.disabled = true;
      message.textContent = 'Saving model…';
      try {
        const response = await fetch(modelPath, {
          method: 'PUT', headers: {'Content-Type': 'application/json'},
          body: JSON.stringify({model_id: picker.value}), signal: AbortSignal.timeout(8000),
        });
        if (!response.ok) throw new Error();
        saved = (await response.json()).model_id;
        picker.value = saved;
        message.textContent = 'Saved. New tasks will use this selection.';
      } catch {
        message.textContent = 'Could not confirm the change. Reload to check the saved selection.';
      } finally {
        picker.disabled = false;
        save.disabled = picker.value === saved;
      }
    });
  } catch {
    message.textContent = 'Could not load the saved selection. Reload to try again.';
  }
}

function taskLink(parent, id) {
  if (UUID.test(id)) add(parent, 'a', id, 'task-id').href = `/tasks/${id}`;
}

function timeCell(row, ms) {
  const cell = add(row, 'td');
  if (!Number.isFinite(ms) || ms <= 0 || ms > 8.64e15) {
    cell.textContent = dash;
    return;
  }
  add(cell, 'time', timestamp.format(ms)).dateTime = new Date(ms).toISOString();
}

function statusCell(row, value, detail) {
  const cell = add(row, 'td');
  const status = add(cell, 'span', label(value), 'status');
  if (['running', 'completed', 'failed'].includes(value)) status.classList.add(value);
  if (detail) add(cell, 'small', label(detail));
}

function renderTasks(tasks) {
  const table = get('tasks');
  const body = table.tBodies[0];
  body.replaceChildren();
  table.hidden = !tasks?.length;
  get('tasks-note').textContent = tasks === null ? 'Task history is unavailable from the coordinator.' :
    !tasks.length ? 'No task runs have been accepted.' : '';
  for (const task of tasks || []) {
    const row = add(body, 'tr');
    taskLink(add(row, 'td'), task.task_id);
    statusCell(row, task.status === 'accepted' ? 'queued' : task.status, task.error_code);
    add(row, 'td', label(task.stage));
    timeCell(row, task.accepted_at_ms);
    const end = ['completed', 'failed'].includes(task.status) ? task.updated_at_ms : Date.now();
    add(row, 'td', duration(end - task.accepted_at_ms), 'numeric');
    add(row, 'td', count(task.execution_attempts), 'numeric');
    const cell = add(row, 'td');
    if (task.task_id === taskId) cell.textContent = 'Viewing calls';
    else if (UUID.test(task.task_id)) add(cell, 'a', 'View calls').href = `/admin?task_id=${task.task_id}#calls-heading`;
  }
}

function renderCalls(calls, noSources, truncated) {
  const usage = key => calls.some(call => call[key] !== null) ?
    calls.reduce((sum, call) => sum + (call[key] ?? 0), 0) : null;
  get('call-count').textContent = count(noSources ? null : calls.length);
  get('failure-count').textContent = count(noSources ? null : calls.filter(call => call.status === 'failed').length);
  get('input-count').textContent = count(usage('input_tokens'));
  get('output-count').textContent = count(usage('output_tokens'));
  const costs = calls.map(estimatedCost);
  const priced = costs.filter(cost => cost !== null);
  get('estimated-cost').textContent = costText(priced.length ? priced.reduce((sum, cost) => sum + cost, 0) : null);
  const costNote = get('cost-note');
  costNote.hidden = !calls.length;
  costNote.textContent = `Estimated from recorded tokens at US Standard on-demand list rates · ${priced.length} of ${calls.length} displayed calls. `;
  add(costNote, 'a', 'Bedrock pricing').href = 'https://aws.amazon.com/bedrock/pricing/';
  get('calls-note').textContent = noSources ? 'No agent call records could be loaded.' :
    !calls.length ? 'No model calls were recorded for this view.' :
      `${truncated ? 'Only the most recent records are shown. ' : ''}Token totals use reported usage for the calls shown.`;

  const table = get('calls');
  const body = table.tBodies[0];
  body.replaceChildren();
  table.hidden = !calls.length;
  for (const [index, call] of calls.entries()) {
    const row = add(body, 'tr');
    timeCell(row, call.created_at_ms);
    taskLink(add(row, 'td'), call.task_id);
    const operation = add(row, 'td', label(call.role));
    if (call.purpose) add(operation, 'small', call.purpose.split(':')[0]);
    add(row, 'td', call.backend || dash, 'identity');
    statusCell(row, call.status);
    add(row, 'td', duration(call.latency_ms), 'numeric');
    add(row, 'td', count(call.input_tokens), 'numeric');
    add(row, 'td', count(call.output_tokens), 'numeric');
    add(row, 'td', costText(costs[index]), 'numeric');
    add(row, 'td', label(call.stop_reason));
  }
}

async function refresh() {
  const button = get('refresh');
  if (button.disabled) return;
  button.disabled = true;
  try {
    const query = taskId ? `?task_id=${encodeURIComponent(taskId)}` : '';
    const response = await fetch(`/api/v1/admin${query}`, {cache: 'no-store', signal: AbortSignal.timeout(8000)});
    if (!response.ok) throw new Error('Admin data unavailable');
    const data = await response.json();
    renderTasks(data.tasks);
    renderCalls(data.calls, data.unavailable_agents.length === 6, data.calls_truncated);
    const coverage = get('coverage');
    coverage.hidden = !data.unavailable_agents.length;
    coverage.textContent = `Model call data unavailable for ${data.unavailable_agents.map(label).join(', ')}.`;
    get('refresh-status').textContent = `Last refreshed at ${new Date().toLocaleTimeString()}`;
  } catch {
    get('refresh-status').textContent = 'Could not refresh activity. Any rows shown are from the last successful refresh.';
  } finally {
    button.disabled = false;
  }
}

const scope = get('calls-scope');
const modelSelection = setupModelSelection();
if (taskId && UUID.test(taskId)) {
  scope.textContent = 'Calls for task ';
  taskLink(scope, taskId);
} else {
  scope.textContent = 'Up to 50 recent calls across agent services.';
}
get('all-calls').hidden = !taskId;
if (taskId && !UUID.test(taskId)) {
  get('refresh-status').textContent = 'The task filter is invalid. Open all recent calls to reset the filter.';
  get('refresh').disabled = true;
} else {
  get('refresh').addEventListener('click', refresh);
  // The task table expands above the anchor once the first request completes.
  Promise.all([modelSelection, refresh()]).then(() => {
    if (location.hash !== '#calls-heading') return;
    const heading = get('calls-heading');
    heading.focus({preventScroll: true});
    heading.scrollIntoView({block: 'start'});
  });
  setInterval(() => { if (!document.hidden) refresh(); }, 15000);
}
