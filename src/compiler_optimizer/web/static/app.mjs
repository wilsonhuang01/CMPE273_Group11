import {SubmissionFlow, STORAGE_KEY, UUID, TARGETS} from './submission.mjs';
import {TaskPoller} from './polling.mjs';
import {DownloadController, renderResults, saveAttachment} from './results.mjs';

const $ = id => document.getElementById(id);
const errors = {
  storage_unavailable: 'Browser storage is unavailable or the saved request is invalid. No new identity will be sent. Enable site storage, or use New run to explicitly replace the saved request.',
  browser_unsupported: 'Submission requires a secure browser with Web Locks and cryptographic UUID support. Open this service on localhost or HTTPS in a current browser.',
  unsupported_target: 'This target is unavailable. Reload examples after the operator validates native capability.',
  example_not_found: 'This example is no longer available. Reload examples and explicitly choose New run.',
  idempotency_conflict: 'The saved identity or package conflicts with this deployment. Keep the task link and contact the operator, or explicitly choose New run.',
  invalid_request: 'The submission was rejected. Reload examples before explicitly starting a new run.',
  invalid_catalog: 'The example catalog is incompatible. Reload examples or contact the operator.',
  backend_unavailable: 'The optimizer is unavailable. Your saved identity is preserved; retry the same submission when it returns.',
  uncertain_receipt: 'No valid receipt was received. The task may already be running. Retry the same submission to recover its receipt.',
  deadline_exceeded: 'Intake timed out. The task may already be running. Retry the same submission.',
  rate_limited: 'The service is busy. Wait briefly, then retry the same submission.',
};
let catalog = [], saved = null, busy = false, storageFailed = false, taskId = null;
let renderedTask = null, lastTaskState = null, downloading = false;
const downloads = new DownloadController({save: saveAttachment, onChange: state => {
  downloading = state === 'downloading';
  const messages = {idle: '', downloading: 'Downloading and verifying the attachment…',
    verified: 'SHA-256 verified. Attachment handed to your browser for saving.',
    unavailable: 'This download is unavailable. Refresh task status before retrying.',
    integrity: 'Attachment verification failed. Nothing was saved. Retry the download or contact the operator.',
    failed: 'Download failed. Retry the download for this same task; no new task was submitted.'};
  text('download-status', messages[state]); updateDownloads();
}});
function updateDownloads() {
  const task = lastTaskState?.task;
  for (const kind of ['source', 'bundle']) $('download-' + kind).disabled =
    downloading || !!lastTaskState?.stale || !task?.downloads?.[kind];
  text('download-availability', !task ? 'Download availability unknown.' :
    !['completed', 'failed', 'rejected'].includes(task.state) ? 'Downloads pending until the task finishes.' :
    lastTaskState.stale ? 'Status is stale. Refresh it before downloading.' :
    !task.downloads?.source && task.downloads?.bundle ? 'Selected source unavailable; verified diagnostics can be downloaded.' :
    !task.downloads?.bundle ? 'No verified downloads available.' : 'The server verifies task-owned evidence; your browser also checks the attachment SHA-256.');
}
const flow = new SubmissionFlow({
  storage: {getItem: key => localStorage.getItem(key), setItem: (key, value) => localStorage.setItem(key, value),
    removeItem: key => localStorage.removeItem(key)},
  locks: navigator.locks, fetcher: (...args) => fetch(...args),
  randomUUID: globalThis.crypto?.randomUUID?.bind(globalThis.crypto),
});
const poller = new TaskPoller({visible: !document.hidden, onChange: showTask});

const lifecycle = {
  queued: 'Queued — waiting for the optimizer.',
  running: 'Running — the optimizer is working on this task.',
  completed: 'Completed — optimization finished. The original may have been retained.',
  rejected: 'Rejected — the submitted baseline did not pass verification.',
  failed: 'Failed — the optimizer could not complete this task.',
};
const readErrors = {
  integrity_error: 'Evidence verification failed. Contact the operator before retrying this read.',
  incompatible_backend: 'The service returned incompatible task data. Contact the operator.',
  invalid_request: 'The task link was rejected. Check the saved task ID.',
  backend_unavailable: 'The optimizer is unavailable. Retrying status reads automatically.',
  deadline_exceeded: 'The status read timed out. Retrying automatically.',
  rate_limited: 'The service is busy. Waiting before the next status read.',
  internal_error: 'The status service failed. Retrying the read automatically.',
};
function text(id, value) { if ($(id).textContent !== value) $(id).textContent = value; }
function showTask(state) {
  if (!taskId || state.taskId !== taskId) return;
  lastTaskState = state;
  if (renderedTask !== state.task) {
    renderedTask = state.task; renderResults($('result-details'), state.task);
  }
  updateDownloads();
  text('task-status', state.task ? `${lifecycle[state.task.state]}${state.stale ? ' Last known status; this information is stale.' : ''}` : 'Task status unavailable.');
  text('task-stage', state.task?.stage?.replaceAll('_', ' ') || 'Stage detail unavailable');
  text('task-reason', ['failed', 'rejected'].includes(state.task?.state) ?
    state.task.reason.replaceAll('_', ' ') : state.task ? 'No terminal failure reported' : 'Unavailable until status is read');
  const lastRead = state.lastReadAt === null ? 'No successful status read yet' : new Date(state.lastReadAt).toLocaleString();
  text('last-read', lastRead);
  const connections = {
    connecting: 'Connecting to the task service…', connected: 'Connected',
    disconnected: readErrors[state.errorCode] || 'Connection lost. Retrying status reads automatically.',
    paused: 'Polling paused while this page is hidden. It resumes when you return.',
    timed_out: 'Polling paused after 10 minutes. Your task can still be running. Select Resume polling to continue reading this task.',
    not_found: 'Task not found in this environment. Check the task link or ask the operator. This does not start another task.',
    error: readErrors[state.errorCode] || 'Status cannot be read. Contact the operator or retry this read.',
    stopped: 'Polling stopped.',
  };
  text('connection-status', connections[state.connection]);
  text('next-read', state.nextReadAt === null ? '' : `Next status read: ${new Date(state.nextReadAt).toLocaleTimeString()}.`);
  $('task').classList.toggle('stale', state.stale);
  $('refresh-task').disabled = state.inFlight;
  $('refresh-task').textContent = state.connection === 'timed_out' ? 'Resume polling' :
    ['disconnected', 'error', 'not_found'].includes(state.connection) ? 'Retry status read' : 'Refresh task status';
}

function notice(message, error = false) {
  $('notice').textContent = message;
  $('notice').classList.toggle('error', error);
}

function readSaved() {
  try { saved = flow.read(); storageFailed = false; }
  catch (error) { storageFailed = true; notice(errors[error.code], true); }
}

function selected() { return catalog.find(item => item.id === $('example').value); }

function render() {
  const example = selected();
  $('submission-form').setAttribute('aria-busy', String(busy));
  $('example').disabled = busy || !!saved || !catalog.length || !!taskId;
  $('run').disabled = busy || !!saved || storageFailed || !!taskId || !example?.ready || !TARGETS.has(example?.target);
  $('run').textContent = busy ? 'Submitting…' : 'Run example';
  $('retry').hidden = !saved || !!saved.receipt || storageFailed || (!!taskId && taskId !== saved.body.request_id);
  $('retry').disabled = busy;
  $('new-run').hidden = !saved && !taskId && !storageFailed;
  $('new-run').disabled = busy;
  $('saved-request').hidden = !saved || (!!taskId && taskId !== saved.body.request_id);
  if (saved) {
    $('request-id').textContent = saved.body.request_id;
    $('saved-detail').textContent = saved.receipt ? 'Receipt saved. Reopen the task at any time.' :
      `A receipt has not been confirmed. Retry reuses ${saved.body.target} and package ${saved.body.example_sha256}. The preview shows the current bundled source.`;
  }
}

function preview() {
  const item = selected();
  $('description').textContent = item?.description || 'No bundled examples are available.';
  $('target').textContent = item?.target ? `${item.target} · native CPU` : 'Unavailable';
  $('backend').textContent = ({deterministic: 'Deterministic rules; no live model calls.',
    replay: 'Recorded replies; no live inference.', model: 'Model-backed',
    unavailable: 'Backend identity unavailable.'})[item?.backend] || 'Backend identity unavailable.';
  $('qualification').textContent = item?.performance_qualified ? 'Qualified by backend evidence' : 'Not established; no speedup claim';
  $('availability').textContent = item?.ready ? 'Native capability validated. Ready to submit.' :
    item?.unavailable_reason || 'No available target. Ask the operator to validate capability, then reload examples.';
  $('sources').replaceChildren();
  for (const source of item?.sources || []) {
    const name = document.createElement('p'); name.className = 'source-name'; name.textContent = source.name;
    const pre = document.createElement('pre'); pre.tabIndex = 0;
    pre.setAttribute('aria-label', `Source preview: ${source.name}`);
    const code = document.createElement('code');
    code.textContent = source.text; pre.append(code); $('sources').append(name, pre);
  }
  render();
}

async function loadCatalog() {
  $('reload-catalog').disabled = true;
  try {
    const response = await fetch('/api/v1/examples', {cache: 'no-store', signal: AbortSignal.timeout(15000)});
    const body = await response.json();
    if (!response.ok || body.schema_version !== 1 || !Array.isArray(body.examples)) throw new Error('catalog');
    catalog = body.examples.filter(item => item.id === 'sum-array');
    $('example').replaceChildren();
    for (const item of catalog) {
      const option = document.createElement('option'); option.value = item.id; option.textContent = item.label;
      $('example').append(option);
    }
    if (!catalog.length) $('example').append(new Option('No examples available', ''));
    if (!storageFailed && !saved && !taskId) notice(catalog.length ? 'Preview the example and check capability before running.' : 'No bundled examples are available. Reload examples to try again.');
  } catch {
    catalog = [];
    $('example').replaceChildren(new Option('Examples unavailable', ''));
    if (!storageFailed) notice('Cannot load examples. Check the service connection, then choose Reload examples. Saved submissions can still be retried.', true);
  } finally { $('reload-catalog').disabled = false; preview(); }
}

function openTask(id, navigate = false) {
  downloads.cancel(); renderedTask = null; lastTaskState = null;
  renderResults($('result-details'), null);
  taskId = id;
  if (navigate) history.pushState({}, '', `/tasks/${id}`);
  $('task').hidden = false;
  $('task-id').textContent = id;
  $('permalink').href = `/tasks/${id}`;
  render();
  if (navigate) $('task-title').focus();
  void poller.start(id);
}

async function submit() {
  if (busy || taskId && (!saved || saved.body.request_id !== taskId)) return;
  busy = true; render(); notice('Saving submission identity and requesting intake…');
  try {
    const record = await flow.submit(selected());
    saved = record; storageFailed = false;
    notice('Submission accepted. Your task link is ready to reopen.');
    openTask(record.receipt.task_id, true);
  } catch (error) {
    readSaved();
    notice(errors[error.code] || 'The operation could not be confirmed. Keep the saved identity and retry the same submission.', true);
  } finally { busy = false; render(); }
}

$('submission-form').addEventListener('submit', event => { event.preventDefault(); void submit(); });
$('retry').addEventListener('click', () => { void submit(); });
$('example').addEventListener('change', preview);
$('reload-catalog').addEventListener('click', loadCatalog);
$('refresh-task').addEventListener('click', () => { void poller.retry(); });
for (const kind of ['source', 'bundle']) $('download-' + kind).addEventListener('click', () => {
  if (taskId && !lastTaskState?.stale && lastTaskState?.task?.downloads?.[kind]) void downloads.download(taskId, kind);
});
$('new-run').addEventListener('click', async () => {
  if (busy) return;
  if ((storageFailed || saved && !saved.receipt) && !confirm('The saved request may already be running. Starting a new run creates a separate task. Continue?')) return;
  busy = true; render();
  try {
    await flow.newRun(); poller.stop(); downloads.cancel(); saved = null; storageFailed = false; taskId = null;
    history.pushState({}, '', '/'); $('task').hidden = true;
    notice('Ready for a new run. A fresh identity will be saved when you select Run example.');
    await loadCatalog();
  } catch (error) { notice(errors[error.code] || 'Cannot reset the saved request.', true); }
  finally { busy = false; render(); $('example').focus(); }
});
addEventListener('storage', event => {
  if (event.key === STORAGE_KEY && !busy) {
    readSaved(); render();
    if (saved && !taskId && !storageFailed) notice('Submission updated in another tab. Reuse its saved identity or explicitly choose New run.');
  }
});
addEventListener('popstate', route);
function route() {
  downloads.cancel();
  poller.stop();
  const match = location.pathname.match(/^\/tasks\/([^/]+)$/);
  taskId = null; $('task').hidden = true;
  if (match && UUID.test(match[1])) openTask(match[1]);
  else if (location.pathname !== '/') notice('Invalid task link. Return to the workspace to choose an example.', true);
  render();
}
document.addEventListener('visibilitychange', () => { void poller.setVisible(!document.hidden); });
addEventListener('pagehide', () => { poller.stop(); downloads.cancel(); });
addEventListener('pageshow', event => { if (event.persisted && taskId) void poller.start(taskId); });
readSaved();
if (saved && !storageFailed) notice(saved.receipt ? 'A previous receipt is saved. Open its task link or choose New run.' : 'A saved request needs receipt reconciliation. Retry the same submission; nothing is resent automatically.');
route();
if (saved?.receipt && location.pathname === '/') openTask(saved.receipt.task_id, true);
void loadCatalog();
