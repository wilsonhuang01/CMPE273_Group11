import {SubmissionFlow, STORAGE_KEY, UUID, TARGETS} from './submission.mjs';
import {TaskPoller} from './polling.mjs';
import {DownloadController, createResultRenderer, saveAttachment, reasonText} from './results.mjs';
import {PackageFlow, browserPackageStore} from './packages.mjs';
import {CUSTOM_FIELDS, parseCriteria} from './strictness.mjs';

const $ = id => document.getElementById(id);
const errors = {
  package_unavailable: 'The package payload expired or is unavailable. Retry the saved package upload, then retry this same submission.',
  invalid_package: 'Choose a non-empty optimizer ZIP package, no larger than 12 MiB.',
  upload_storage_unavailable: 'Package storage is unavailable. Enable IndexedDB site storage to save and retry uploads. Bundled examples are still available.',
  upload_uncertain: 'The upload receipt was not confirmed. Retry the saved package upload; it keeps the same ZIP and identity and does not start a task.',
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
let packageRecord = null, uploaded = null, uploadBusy = false, uploadStorageFailed = false;
let packageLoading = true;
let lastTaskState = null, downloading = false;
let stopping = false;
let stopRetry = false;
let describedStrictness = null;
const updateResults = createResultRenderer($('result-details'));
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
    !task.downloads?.source && task.downloads?.bundle ? 'Result code is unavailable. Reports and logs are ready to download.' :
    !task.downloads?.bundle ? 'No downloads are available for this task.' : 'Downloads are ready. File integrity is checked before saving.');
}
const flow = new SubmissionFlow({
  storage: {getItem: key => localStorage.getItem(key), setItem: (key, value) => localStorage.setItem(key, value),
    removeItem: key => localStorage.removeItem(key)},
  locks: navigator.locks, fetcher: (...args) => fetch(...args),
  randomUUID: globalThis.crypto?.randomUUID?.bind(globalThis.crypto),
});
const packageFlow = new PackageFlow({store: browserPackageStore(), locks: navigator.locks,
  hasSubmission: () => !!flow.read()});
const poller = new TaskPoller({visible: !document.hidden, onChange: showTask});

const lifecycle = {
  queued: 'Queued — waiting for the optimizer.',
  running: 'Running — the optimizer is working on this task.',
  completed: 'Completed — review the result below.',
  rejected: 'Original code rejected — verification failed.',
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
  updateResults(state.task);
  updateDownloads();
  $('stop-task').disabled = stopping || !state.task || !stopRetry && ['completed', 'failed', 'rejected'].includes(state.task.state);
  const statusText = state.task?.reason === 'user_stopped' ? 'Cancelled — this task has been stopped.' :
    state.task?.result?.outcome === 'baseline_retained' ? 'Completed — original code kept.' :
    state.task?.result?.outcome === 'candidate_selected' ? 'Completed — an improved candidate was selected.' : lifecycle[state.task?.state];
  // Say why updates stopped in the banner itself; the details section starts collapsed.
  const note = state.connection === 'timed_out' ? ' Updates paused after 10 minutes; select Resume polling to check again.' :
    state.stale ? ' Last known status; this information is stale.' : '';
  text('task-status', state.task ? `${statusText}${note}` : state.connection === 'not_found' ?
    'Task not found. Check the task link; this page does not start a new task.' : 'Task status unavailable.');
  $('task-status').setAttribute('data-state', state.task?.reason === 'user_stopped' ? 'cancelled' : state.task?.state || 'unknown');
  const stages = {queued: 'Waiting to start', baseline: 'Verifying the original program',
    analyzing: 'Analyzing what the original code does',
    checking_workloads: 'Checking workloads and collecting baseline evidence',
    optimizing: 'Generating and evaluating candidates', compiling: 'Compiling code',
    collecting_candidates: 'Generating and evaluating candidates', completed: 'Finished',
    failed: 'Stopped', retry_wait: 'Waiting to retry'};
  text('task-stage', state.task?.reason === 'user_stopped' ? 'Cancelled' : stages[state.task?.stage] || 'Waiting for step information');
  text('task-activity', state.task ? `${state.task.agent_activity?.length || 0} recorded agent steps · ${state.task.recovery_events?.length || 0} execution attempts` : 'Waiting for activity');
  text('task-reason', ['failed', 'rejected'].includes(state.task?.state) ?
    reasonText(state.task.reason) : state.task ? 'No failure reported.' : 'Waiting for status.');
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
  // The controller already prevents overlapping reads. Keep an established
  // task's refresh control visually stable during background polling.
  $('refresh-task').disabled = state.inFlight && !state.task;
  $('refresh-task').setAttribute('aria-busy', String(state.inFlight));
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

function selected() { return uploaded || catalog.find(item => item.id === $('example').value); }

function setPackage(record) {
  packageRecord = record;
  uploaded = record?.receipt ? {...record.receipt, ready: true, backend: 'unavailable',
    performance_qualified: false, description: 'Uploaded C17 package. The saved package is used for this run.'} : null;
  text('package-status', record?.receipt ? 'Package validated. Select Run uploaded package to start.' :
    record ? 'Upload acceptance has not been confirmed. Select Retry package upload to check it.' : 'No package uploaded.');
  preview();
}

function render() {
  const example = selected();
  $('workspace').hidden = !!taskId;
  $('notice').hidden = !!taskId;
  $('submission-form').setAttribute('aria-busy', String(busy));
  $('example').disabled = busy || uploadBusy || !!packageRecord || !!saved || !catalog.length || !!taskId;
  $('strictness').disabled = busy || !!saved || !!taskId;
  if (saved) $('strictness').value = saved.body.strictness_policy || 'balanced';
  if (saved?.body.strictness_policy === 'custom') {
    for (const key of Object.keys(CUSTOM_FIELDS)) $(`custom-${key}`).value = String(saved.body.strictness_criteria[key]);
  }
  $('custom-policy-fields').disabled = busy || !!saved || !!taskId || $('strictness').value !== 'custom';
  showStrictnessDescription();
  const customValid = validateCustomFields();
  $('run').disabled = busy || uploadBusy || packageLoading || !!saved || storageFailed || !!taskId ||
    !!$('package-file').files.length || !!packageRecord && !uploaded || !example?.ready || !TARGETS.has(example?.target) || !customValid;
  $('run').textContent = busy ? 'Submitting…' : uploaded ? 'Run uploaded package' : 'Run example';
  const packageLocked = busy || uploadBusy || packageLoading || !!saved || !!taskId || uploadStorageFailed;
  $('package-file').disabled = packageLocked;
  $('upload-package').disabled = packageLocked || !$('package-file').files.length;
  $('upload-package').textContent = uploadBusy ? 'Validating package…' : 'Validate package';
  $('retry-package').hidden = !packageRecord;
  $('retry-package').disabled = busy || uploadBusy || uploadStorageFailed ||
    !!saved && (!!saved.receipt || saved.body.package_reference !== packageRecord?.id) ||
    !!taskId && (!saved || saved.body.package_reference !== packageRecord?.id);
  $('use-example').hidden = !packageRecord;
  $('use-example').disabled = packageLocked;
  $('retry').hidden = !saved || !!saved.receipt || storageFailed || (!!taskId && taskId !== saved.body.request_id);
  $('retry').disabled = busy;
  $('new-run').hidden = !saved && !taskId && !storageFailed;
  $('new-run').disabled = busy;
  $('saved-request').hidden = !saved || (!!taskId && taskId !== saved.body.request_id);
  $('saved-task-link').hidden = !saved?.receipt;
  $('saved-task-link').href = saved?.receipt ? `/tasks/${saved.receipt.task_id}` : '/';
  if (saved) {
    $('request-id').textContent = saved.body.request_id;
    $('saved-detail').textContent = saved.receipt ? 'You have a saved task. Open it to check the result, or choose New run.' :
      'The submission was sent, but acceptance has not been confirmed. Retry submission to check it without creating a duplicate task.';
  }
}

function preview() {
  const item = selected();
  text('source-title', uploaded ? 'Uploaded package preview' : 'Source preview');
  $('description').textContent = item?.description || 'No bundled examples are available.';
  $('target').textContent = item?.target ? `${item.target} · native CPU` : 'Unavailable';
  $('backend').textContent = ({deterministic: 'Built-in optimization rules',
    replay: 'Previously recorded model replies', model: 'Model agents'})[item?.backend] ||
    'Reported when agent activity is recorded';
  $('qualification').textContent = item?.performance_qualified ? 'Verified performance evidence is available' : 'Measured during the run';
  $('availability').textContent = saved ? 'Choose New run to start another optimization.' : item?.ready ? 'Ready to run on the available target.' :
    item?.unavailable_reason || 'No execution target is ready. Check the coordinator, then reload examples.';
  $('sources').replaceChildren();
  if (!item?.sources?.length) {
    const empty = document.createElement('p'); empty.className = 'muted';
    empty.textContent = uploaded ? 'Preview unavailable: source content exceeds the 128 KiB preview budget. The validated package can still be submitted.' : 'Source preview unavailable.';
    $('sources').append(empty);
  }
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
    if (!response.ok) throw new Error(body?.error?.code || 'catalog');
    if (body.schema_version !== 1 || !Array.isArray(body.examples)) throw new Error('catalog');
    catalog = body.examples;
    $('example').replaceChildren();
    for (const item of catalog) {
      const option = document.createElement('option'); option.value = item.id; option.textContent = item.label;
      $('example').append(option);
    }
    if (!catalog.length) $('example').append(new Option('No examples available', ''));
    if (!storageFailed && !saved && !taskId) notice(catalog.length ? 'Choose an example or upload a package, then start a run.' : 'No bundled examples are available. Reload examples to try again.');
  } catch (error) {
    catalog = [];
    $('example').replaceChildren(new Option('Examples unavailable', ''));
    if (!storageFailed) notice(error.message === 'backend_unavailable' ?
      'The optimizer service or durable request storage is unavailable. Restore the service, then choose Reload examples. Your saved task identity is preserved.' :
      'Cannot load examples. Check the service connection, then choose Reload examples. Saved submissions can still be retried.', true);
  } finally { $('reload-catalog').disabled = false; preview(); }
}

function openTask(id, navigate = false) {
  downloads.cancel(); lastTaskState = null;
  text('stop-status', ''); $('stop-task').disabled = true;
  stopRetry = false;
  updateResults(null);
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
  if (busy || uploadBusy || packageLoading || !saved &&
      (!!$('package-file').files.length || packageRecord && !uploaded) ||
      taskId && (!saved || saved.body.request_id !== taskId)) return;
  if (!saved && !validateCustomFields()) { notice('Check the custom acceptance criteria before submitting.', true); return; }
  busy = true; render(); notice('Saving submission identity and requesting intake…');
  try {
    const criteria = !saved && $('strictness').value === 'custom' ? readCustomCriteria() : undefined;
    const record = await flow.submit(selected(), $('strictness').value, criteria);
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
function showStrictnessDescription() {
  const descriptions = {
    strict: 'Favors stable measurements and stronger evidence of a substantial improvement.',
    balanced: 'Balances measurement stability with meaningful improvements for everyday runs.',
    relaxed: 'Tolerates more measurement noise and smaller gains, with weaker statistical evidence.',
    custom: 'Set your own acceptance criteria in the policy guide below.',
  };
  text('strictness-description', `${descriptions[$('strictness').value]} Correctness and required reviews always apply.`);
  $('policy-custom').hidden = $('strictness').value !== 'custom';
  if (describedStrictness !== $('strictness').value) {
    describedStrictness = $('strictness').value;
    for (const preset of ['strict', 'balanced', 'relaxed', 'custom']) {
      $(`policy-${preset}`).open = preset === describedStrictness;
    }
  }
}
function readCustomCriteria() {
  return parseCriteria(Object.fromEntries(Object.keys(CUSTOM_FIELDS).map(key => [key, $(`custom-${key}`).value])));
}
function validateCustomFields() {
  for (const key of Object.keys(CUSTOM_FIELDS)) $(`custom-${key}`).setCustomValidity?.('');
  let message = '';
  if ($('strictness').value === 'custom') {
    try { readCustomCriteria(); }
    catch (error) {
      message = error.message;
      if (error.field) $(`custom-${error.field}`).setCustomValidity?.(message);
    }
  }
  text('custom-policy-error', message);
  $('custom-policy-error').hidden = !message;
  return !message;
}
$('strictness').addEventListener('change', render);
for (const key of Object.keys(CUSTOM_FIELDS)) $(`custom-${key}`).addEventListener('input', render);
$('reload-catalog').addEventListener('click', loadCatalog);
$('package-file').addEventListener('change', render);
async function uploadPackage(retry = false) {
  if (busy || uploadBusy) return;
  uploadBusy = true; render(); text('package-status', 'Saving ZIP and validating the package…');
  try {
    const prepared = retry ? await packageFlow.read() : await packageFlow.prepare($('package-file').files[0]);
    if (!prepared) throw new Error('invalid_package');
    setPackage(prepared);
    const record = await packageFlow.upload(prepared.id);
    uploadStorageFailed = false; $('package-file').value = ''; setPackage(record);
  } catch (error) {
    try { setPackage(await packageFlow.read()); } catch { uploadStorageFailed = true; }
    text('package-status', error.code === 'invalid_request' ?
      'Package rejected. Check ZIP_STORED regular files, UTF-8 text, manifest and required fixtures; select a corrected ZIP.' :
      error.code === 'unsupported_target' ? 'Uploads require validated native C17 capability. C++ and CUDA uploads are not supported by this capability record.' :
      errors[error.code] || 'Package rejected. Check ZIP format, manifest and required fixtures. Then retry or select a corrected package.');
  } finally { uploadBusy = false; render(); }
}
$('upload-package').addEventListener('click', () => { void uploadPackage(); });
$('retry-package').addEventListener('click', () => { void uploadPackage(true); });
$('use-example').addEventListener('click', async () => {
  if (busy || uploadBusy || saved || taskId) return;
  try { await packageFlow.clear(); $('package-file').value = ''; setPackage(null); }
  catch { text('package-status', errors.upload_storage_unavailable); }
});
$('refresh-task').addEventListener('click', () => { void poller.retry(); });
$('stop-task').addEventListener('click', async () => {
  if (!taskId || stopping) return;
  const stoppingTask = taskId;
  stopping = true; $('stop-task').disabled = true;
  text('stop-status', 'Stopping task…');
  try {
    const response = await fetch(`/api/v1/tasks/${encodeURIComponent(stoppingTask)}/stop`, {method: 'POST'});
    if (!response.ok) {
      let code;
      try { code = (await response.json())?.error?.code; } catch {}
      const error = new Error('Cancel request failed');
      error.restart = code === 'incompatible_backend' ? 'coordinator' :
        [400, 404, 405].includes(response.status) ? 'web service' : null;
      throw error;
    }
    if (taskId === stoppingTask) {
      stopRetry = false;
      text('stop-status', 'Stop acknowledged. Active sandbox cleanup may take a moment.');
      await poller.retry();
    }
  } catch (error) {
    if (taskId === stoppingTask) {
      stopRetry = true;
      text('stop-status', error.restart ?
        `Cancel is unavailable in the running ${error.restart}. Restart the coordinator and web service with the updated code, refresh this page, then retry Cancel task.` :
        'Cancel could not be confirmed. Retry cancel; this does not start a new task.');
    }
  } finally {
    stopping = false;
    $('stop-task').disabled = !lastTaskState?.task || !stopRetry && ['completed', 'failed', 'rejected'].includes(lastTaskState.task.state);
  }
});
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
if (saved && !storageFailed) notice(saved.receipt ? 'A previous task is saved. Open saved task to view it, or choose New run to enable a new submission.' : 'Submission acceptance has not been confirmed. Retry submission to check it without creating a duplicate task.');
route();
void loadCatalog();
void packageFlow.read().then(setPackage).catch(() => {
  uploadStorageFailed = true; text('package-status', errors.upload_storage_unavailable); render();
}).finally(() => { packageLoading = false; render(); });
