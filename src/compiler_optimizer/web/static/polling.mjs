import {UUID} from './submission.mjs';

const STATES = new Set(['queued', 'running', 'completed', 'failed', 'rejected']);
const TERMINAL = new Set(['completed', 'failed', 'rejected']);
const STAGES = new Set(['queued', 'baseline', 'analyzing', 'checking_workloads', 'optimizing', 'collecting_candidates', 'completed', 'failed']);
const TRANSIENT = new Set([429, 500, 503, 504]);
const ERROR_CODES = new Set(['invalid_request', 'task_not_found', 'backend_unavailable',
  'deadline_exceeded', 'integrity_error', 'incompatible_backend', 'rate_limited', 'internal_error']);
// Read every 2 s for the first 10 minutes, then every 15 s: a cloud run can take longer
// than 10 minutes, and the slower rate keeps a long-open page cheap. A tab left open
// stops reading after 2 hours until the visitor selects Resume polling.
const FAST_MS = 10 * 60 * 1000;
const FAST_INTERVAL_MS = 2000;
const SLOW_INTERVAL_MS = 15000;
const SESSION_MS = 2 * 60 * 60 * 1000;
// The first read after a task finishes verifies its whole evidence snapshot on the server,
// which can take tens of seconds; later reads are served from a saved copy.
const READ_TIMEOUT_MS = 60000;

export function retryAfter(value, now) {
  if (!value) return 0;
  if (/^\d+$/.test(value.trim())) {
    const milliseconds = Number(value) * 1000;
    return Number.isFinite(milliseconds) ? milliseconds : 0;
  }
  const date = Date.parse(value);
  return Number.isFinite(date) ? Math.max(0, date - now) : 0;
}

function taskResponse(body, id) {
  if (!body || body.schema_version !== 1 || body.task_id !== id || !STATES.has(body.state) ||
      (['failed', 'rejected'].includes(body.state) &&
       (typeof body.reason !== 'string' || !/^[a-z][a-z0-9_]{0,99}$/.test(body.reason)))) {
    throw new Error('incompatible_backend');
  }
  return {...body, stage: STAGES.has(body.stage) ? body.stage : null};
}

// Read-only task observer. No submission/storage capability is passed to this controller.
export class TaskPoller {
  constructor({fetcher = (...args) => globalThis.fetch(...args), onChange = () => {}, now = Date.now,
    setTimer = (...args) => globalThis.setTimeout(...args),
    clearTimer = id => globalThis.clearTimeout(id), random = Math.random,
    visible = true} = {}) {
    Object.assign(this, {fetcher, onChange, now, setTimer, clearTimer, random, visible});
    this.generation = 0;
    this.state = {connection: 'stopped', taskId: null, task: null, lastReadAt: null,
      stale: false, inFlight: false, nextReadAt: null, errorCode: null};
  }

  emit(change) {
    this.state = {...this.state, ...change};
    this.onChange({...this.state});
  }

  cancelRead() {
    ++this.generation;
    this.controller?.abort(); this.controller = null;
    this.clearTimer(this.requestTimer); this.requestTimer = null;
    this.clearTimer(this.pollTimer); this.pollTimer = null;
  }

  stop() {
    this.cancelRead();
    this.clearTimer(this.sessionTimer); this.sessionTimer = null;
    this.halted = true;
    this.emit({connection: 'stopped', inFlight: false, nextReadAt: null});
  }

  start(taskId) {
    if (!UUID.test(taskId)) throw new Error('invalid_request');
    this.stop();
    this.failures = 0; this.earliestRetry = 0; this.halted = false;
    this.state = {taskId, task: null, lastReadAt: null, stale: false, inFlight: false,
      nextReadAt: null, errorCode: null, connection: 'connecting'};
    this.beginSession();
    if (!this.visible) this.emit({connection: 'paused'});
    else return this.read();
  }

  beginSession() {
    this.clearTimer(this.sessionTimer);
    this.deadline = this.now() + SESSION_MS;
    this.fastUntil = this.now() + FAST_MS;
    this.sessionTimer = this.setTimer(() => this.expire(), SESSION_MS);
  }

  expire() {
    this.cancelRead(); this.halted = true;
    this.clearTimer(this.sessionTimer); this.sessionTimer = null;
    this.emit({connection: 'timed_out', stale: !!this.state.task, inFlight: false,
      nextReadAt: null});
  }

  finish(change) {
    this.halted = true;
    this.clearTimer(this.sessionTimer); this.sessionTimer = null;
    this.emit({inFlight: false, nextReadAt: null, ...change});
  }

  schedule(delay) {
    this.clearTimer(this.pollTimer);
    const nextReadAt = this.now() + delay;
    this.emit({nextReadAt});
    this.pollTimer = this.setTimer(() => { this.pollTimer = null; void this.read(); },
      Math.min(delay, 2147483647));
  }

  setVisible(visible) {
    this.visible = visible;
    if (!this.state.taskId || this.halted) return;
    if (!visible) {
      this.cancelRead();
      this.emit({connection: 'paused', stale: !!this.state.task, inFlight: false});
    } else if (this.now() >= this.deadline) this.expire();
    else if (!this.state.inFlight) {
      const delay = Math.max(0, (this.state.nextReadAt || 0) - this.now(),
        this.earliestRetry - this.now());
      if (delay) {
        this.emit({connection: this.failures ? 'disconnected' : 'connecting'});
        this.schedule(delay);
      }
      else return this.read();
    }
  }

  retry() {
    if (!this.state.taskId || this.state.inFlight) return;
    if (this.halted) { this.halted = false; this.failures = 0; this.beginSession(); }
    if (!this.visible) { this.emit({connection: 'paused'}); return; }
    const delay = this.earliestRetry - this.now();
    if (delay > 0) this.schedule(delay);
    else return this.read();
  }

  async read() {
    if (this.halted || !this.visible || this.state.inFlight) return;
    if (this.now() >= this.deadline) { this.expire(); return; }
    if (this.earliestRetry > this.now()) { this.schedule(this.earliestRetry - this.now()); return; }
    this.clearTimer(this.pollTimer); this.pollTimer = null;
    const generation = ++this.generation;
    const controller = new AbortController(); this.controller = controller;
    this.requestTimer = this.setTimer(() => controller.abort(), READ_TIMEOUT_MS);
    this.emit({inFlight: true,
      connection: ['paused', 'timed_out', 'not_found', 'error', 'stopped'].includes(this.state.connection) ?
        'connecting' : this.state.connection});
    let delay = null;
    try {
      const response = await this.fetcher(`/api/v1/tasks/${this.state.taskId}`, {
        method: 'GET', cache: 'no-store', credentials: 'same-origin', redirect: 'error',
        signal: controller.signal,
      });
      let body;
      try { body = await response.json(); }
      catch (error) {
        if (response.ok && !(error instanceof SyntaxError)) throw error;
        body = null;
      }
      if (generation !== this.generation) return;
      if (!response.ok) {
        const code = response.status === 404 ? 'task_not_found' :
          ERROR_CODES.has(body?.error?.code) ? body.error.code :
            TRANSIENT.has(response.status) ? 'backend_unavailable' : 'incompatible_backend';
        if (!TRANSIENT.has(response.status) || body?.error?.retryable === false) {
          this.finish({connection: response.status === 404 ? 'not_found' : 'error',
            errorCode: code, stale: !!this.state.task});
          return;
        }
        this.earliestRetry = this.now() + retryAfter(response.headers?.get('Retry-After'), this.now());
        const error = new Error(code); error.transient = true; throw error;
      }
      const task = taskResponse(body, this.state.taskId);
      this.failures = 0; this.earliestRetry = 0;
      const change = {task, lastReadAt: this.now(), stale: false, connection: 'connected', errorCode: null};
      if (TERMINAL.has(task.state)) this.finish(change);
      else {
        this.emit(change);
        delay = this.now() < this.fastUntil ? FAST_INTERVAL_MS : SLOW_INTERVAL_MS;
      }
    } catch (error) {
      if (generation !== this.generation) return;
      if (error.message === 'incompatible_backend' && !error.transient) {
        this.finish({connection: 'error', errorCode: 'incompatible_backend', stale: !!this.state.task});
        return;
      }
      const base = Math.min(30000, 2000 * 2 ** Math.min(this.failures++, 4));
      delay = Math.max(Math.min(30000, base * (1 + this.random() * .25)),
        this.earliestRetry - this.now());
      this.emit({connection: 'disconnected', stale: !!this.state.task,
        errorCode: error.transient ? error.message : 'connection_lost'});
    } finally {
      if (generation === this.generation) {
        this.clearTimer(this.requestTimer); this.requestTimer = null; this.controller = null;
        this.emit({inFlight: false});
        if (delay !== null && !this.halted && this.visible) this.schedule(delay);
      }
    }
  }
}
