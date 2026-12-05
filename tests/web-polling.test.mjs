import test from 'node:test';
import assert from 'node:assert/strict';
import {TaskPoller, retryAfter} from '../src/compiler_optimizer/web/static/polling.mjs';

const ID = '90093ed0-d470-4eda-a1b6-aa54173b000b';
const OTHER = '1c5fa30a-7bbe-435e-8ecc-3835482c996d';
const task = (state = 'running', extra = {}) => ({schema_version: 1, task_id: ID, state,
  stage: 'optimizing', reason: null, ...extra});
const response = (body, status = 200, after = null) => ({ok: status === 200, status,
  headers: {get: () => after}, json: async () => body});
const settle = async () => { for (let i = 0; i < 12; ++i) await Promise.resolve(); };

function environment(responses = [response(task())]) {
  let now = 1000000, serial = 0;
  const timers = new Map(), requests = [], changes = [];
  const options = {now: () => now, random: () => 0,
    setTimer: (callback, delay) => { timers.set(++serial, {callback, at: now + delay}); return serial; },
    clearTimer: id => timers.delete(id), onChange: state => changes.push(state),
    fetcher: async (url, options) => {
      requests.push({url, ...options});
      const next = responses.length > 1 ? responses.shift() : responses[0];
      if (typeof next === 'function') return next(url, options);
      if (next instanceof Error) throw next;
      return next;
    }};
  const poller = new TaskPoller(options);
  async function advance(ms) {
    const end = now + ms;
    for (;;) {
      const next = [...timers.entries()].filter(([, t]) => t.at <= end)
        .sort((a, b) => a[1].at - b[1].at)[0];
      if (!next) break;
      now = next[1].at; timers.delete(next[0]); next[1].callback(); await settle();
    }
    now = end; await settle();
  }
  return {poller, requests, changes, timers, advance, options};
}

test('polls queued/running every 2 seconds and stops at completed', async () => {
  const env = environment([response(task('queued', {stage: 'queued'})), response(task()),
    response(task('completed', {stage: 'completed'}))]);
  await env.poller.start(ID);
  assert.equal(env.poller.state.task.state, 'queued');
  await env.advance(1999); assert.equal(env.requests.length, 1);
  await env.advance(1); assert.equal(env.poller.state.task.state, 'running');
  await env.advance(2000); assert.equal(env.poller.state.task.state, 'completed');
  await env.advance(600000); assert.equal(env.requests.length, 3);
  assert.equal(env.poller.state.connection, 'connected');
  assert.equal(env.timers.size, 0);
  for (const request of env.requests) {
    assert.equal(request.method, 'GET'); assert.equal(request.url, `/api/v1/tasks/${ID}`);
    assert.equal(request.body, undefined);
  }
});

for (const state of ['failed', 'rejected']) {
  test(`${state} is terminal and retains its backend reason`, async () => {
    const reason = state === 'rejected' ? 'baseline_rejected' : 'execution_failed';
    const env = environment([response(task(state, {reason, stage: 'failed'}))]);
    await env.poller.start(ID); await env.advance(600000);
    assert.equal(env.poller.state.task.reason, reason);
    assert.equal(env.poller.state.task.state, state);
    assert.equal(env.requests.length, 1);
  });
}

test('one in-flight read; repeated manual retries cannot overlap it', async () => {
  let resolve;
  const env = environment([() => new Promise(done => { resolve = done; })]);
  const first = env.poller.start(ID);
  await env.poller.retry(); await env.poller.retry(); await env.advance(14000);
  assert.equal(env.requests.length, 1);
  assert.equal(env.poller.state.inFlight, true);
  resolve(response(task())); await first;
  assert.equal(env.poller.state.inFlight, false);
  assert.equal(env.poller.state.nextReadAt, env.options.now() + 2000);
});

test('routine polling preserves the schedule line while a read is in flight', async () => {
  let resolve;
  const env = environment([response(task()), () => new Promise(done => { resolve = done; })]);
  await env.poller.start(ID);
  const scheduled = env.poller.state.nextReadAt;
  await env.advance(2000);
  assert.equal(env.poller.state.inFlight, true);
  assert.equal(env.poller.state.nextReadAt, scheduled);
  resolve(response(task())); await settle();
  assert.equal(env.poller.state.nextReadAt, env.options.now() + 2000);
});

test('transport outage preserves stale lifecycle and last read, then recovers the same task', async () => {
  const env = environment([response(task()), new TypeError('network lost'),
    response(task('completed'))]);
  await env.poller.start(ID);
  const lastReadAt = env.poller.state.lastReadAt;
  await env.advance(2000);
  assert.equal(env.poller.state.connection, 'disconnected');
  assert.equal(env.poller.state.task.state, 'running');
  assert.equal(env.poller.state.lastReadAt, lastReadAt);
  assert.equal(env.poller.state.stale, true);
  await env.advance(2000);
  assert.equal(env.poller.state.connection, 'connected');
  assert.equal(env.poller.state.stale, false);
  assert.equal(env.poller.state.task.state, 'completed');
  assert.ok(env.requests.every(r => r.method === 'GET' && r.url.endsWith(ID)));
});

test('exponential backoff grows from 2s to a jittered 30s ceiling', async () => {
  const env = environment([new TypeError('offline')]);
  env.poller.random = () => 1;
  await env.poller.start(ID);
  for (const delay of [2500, 5000, 10000, 20000, 30000, 30000]) {
    assert.equal(env.poller.state.nextReadAt - env.options.now(), delay);
    await env.advance(delay);
  }
  assert.equal(env.poller.state.task, null);
});

test('Retry-After seconds are respected by automatic, manual and visibility retries', async () => {
  const env = environment([response({error: {code: 'rate_limited', retryable: true}}, 429, '60'),
    response(task('completed'))]);
  await env.poller.start(ID);
  assert.equal(env.poller.state.nextReadAt - env.options.now(), 60000);
  await env.poller.retry();
  env.poller.setVisible(false); await env.advance(5000); env.poller.setVisible(true);
  assert.equal(env.poller.state.connection, 'disconnected');
  await env.advance(54999); assert.equal(env.requests.length, 1);
  await env.advance(1); assert.equal(env.requests.length, 2);
  assert.equal(env.poller.state.task.state, 'completed');
});

test('Retry-After supports HTTP dates and ignores invalid or past values', () => {
  const now = Date.parse('2026-11-28T12:00:00Z');
  assert.equal(retryAfter('Sat, 28 Nov 2026 12:01:00 GMT', now), 60000);
  for (const value of [null, 'bad', '-4', 'Sat, 28 Nov 2026 11:00:00 GMT']) {
    assert.equal(retryAfter(value, now), 0);
  }
});

test('hiding aborts a read, suppresses late data and suspends requests until visible', async () => {
  let resolve;
  const env = environment([() => new Promise(done => { resolve = done; }), response(task())]);
  const pending = env.poller.start(ID);
  env.poller.setVisible(false);
  assert.equal(env.requests[0].signal.aborted, true);
  assert.equal(env.poller.state.connection, 'paused');
  resolve(response(task('completed'))); await pending;
  assert.equal(env.poller.state.task, null);
  await env.advance(5000); assert.equal(env.requests.length, 1);
  await env.poller.setVisible(true);
  assert.equal(env.requests.length, 2);
  assert.equal(env.poller.state.task.state, 'running');
});

test('starting hidden does not issue a request', async () => {
  const env = environment(); env.poller.visible = false;
  await env.poller.start(ID); await env.advance(10000);
  assert.equal(env.requests.length, 0);
  await env.poller.setVisible(true); assert.equal(env.requests.length, 1);
});

test('navigation cancels timers/requests and ignores responses from the old task', async () => {
  let resolve;
  const env = environment([() => new Promise(done => { resolve = done; }),
    response(task('completed', {task_id: OTHER}))]);
  const old = env.poller.start(ID);
  await env.poller.start(OTHER);
  assert.equal(env.requests[0].signal.aborted, true);
  resolve(response(task())); await old;
  assert.equal(env.poller.state.taskId, OTHER);
  assert.equal(env.poller.state.task.state, 'completed');
  env.poller.stop();
  assert.equal(env.timers.size, 0);
  await env.advance(600000); assert.equal(env.requests.length, 2);
});

test('reads slow to every 15 seconds after 10 minutes instead of stopping', async () => {
  const env = environment();
  await env.poller.start(ID); await env.advance(600000);
  assert.equal(env.poller.state.connection, 'connected');
  const count = env.requests.length;
  // The last fast read lands at the 10-minute mark; the next comes 15 s later.
  await env.advance(14999); assert.equal(env.requests.length, count);
  await env.advance(1); assert.equal(env.requests.length, count + 1);
  await env.advance(15000); assert.equal(env.requests.length, count + 2);
  assert.equal(env.poller.state.task.state, 'running');
});

test('a completion after the fast window is still picked up', async () => {
  let done = false;
  const env = environment([() => response(task(done ? 'completed' : 'running'))]);
  await env.poller.start(ID); await env.advance(20 * 60000);
  done = true; await env.advance(15000);
  assert.equal(env.poller.state.task.state, 'completed');
  assert.equal(env.timers.size, 0);
});

test('two-hour expiry keeps task identity and requires explicit Resume without POST', async () => {
  const env = environment();
  await env.poller.start(ID); await env.advance(2 * 3600000);
  assert.equal(env.poller.state.connection, 'timed_out');
  assert.equal(env.poller.state.taskId, ID);
  assert.equal(env.poller.state.task.state, 'running');
  const count = env.requests.length;
  env.poller.setVisible(false); env.poller.setVisible(true);
  await env.advance(2 * 3600000); assert.equal(env.requests.length, count);
  await env.poller.retry(); assert.equal(env.requests.length, count + 1);
  assert.ok(env.requests.every(r => r.method === 'GET' && r.url.endsWith(ID)));
});

test('two-hour expiry also aborts a hanging read', async () => {
  const env = environment([() => new Promise(() => {})]);
  void env.poller.start(ID); await env.advance(2 * 3600000);
  assert.equal(env.requests[0].signal.aborted, true);
  assert.equal(env.poller.state.connection, 'timed_out');
  assert.equal(env.poller.state.inFlight, false);
});

test('request deadline aborts at 60s and schedules a recoverable read error', async () => {
  const env = environment([(_url, {signal}) => new Promise((_resolve, reject) => {
    signal.addEventListener('abort', () => reject(new DOMException('Timed out', 'AbortError')));
  })]);
  void env.poller.start(ID); await env.advance(59999);
  // A slow first read of a finished task must not be abandoned early.
  assert.equal(env.requests[0].signal.aborted, false);
  await env.advance(1);
  assert.equal(env.requests[0].signal.aborted, true);
  assert.equal(env.poller.state.connection, 'disconnected');
  assert.equal(env.poller.state.nextReadAt, env.options.now() + 2000);
});

test('404 and permanent errors stop automatic reads, preserve stale status and allow read retry', async () => {
  for (const [status, code] of [[404, 'task_not_found'], [502, 'integrity_error'],
    [502, 'incompatible_backend'], [400, 'invalid_request']]) {
    const env = environment([response(task()), response({error: {code, retryable: false}}, status),
      response(task('completed'))]);
    await env.poller.start(ID); await env.advance(2000);
    assert.equal(env.poller.state.connection, status === 404 ? 'not_found' : 'error');
    assert.equal(env.poller.state.errorCode, code);
    assert.equal(env.poller.state.task.state, 'running');
    assert.equal(env.poller.state.stale, true);
    await env.advance(600000); assert.equal(env.requests.length, 2);
    await env.poller.retry(); assert.equal(env.requests.length, 3);
  }
});

test('unknown lifecycle, wrong identity and malformed success bodies fail closed', async () => {
  for (const body of [null, {}, task('accepted'), task('running', {task_id: OTHER}),
    task('failed'), task('rejected', {reason: '<script>bad</script>'})]) {
    const env = environment([response(body)]);
    await env.poller.start(ID); await env.advance(600000);
    assert.equal(env.poller.state.errorCode, 'incompatible_backend');
    assert.equal(env.poller.state.task, null);
    assert.equal(env.requests.length, 1);
  }
});

test('unknown stage is unavailable and a nonterminal reason never changes lifecycle', async () => {
  const env = environment([response(task('running', {stage: 'secret-path', reason: 'retrying'}))]);
  await env.poller.start(ID);
  assert.equal(env.poller.state.task.stage, null);
  assert.equal(env.poller.state.task.state, 'running');
});

test('reload opens the same identity with GET and never resumes a submission', async () => {
  const env = environment();
  await env.poller.start(ID); env.poller.stop();
  const reloaded = new TaskPoller(env.options);
  await reloaded.start(ID);
  assert.equal(reloaded.state.taskId, ID);
  assert.equal(env.requests.length, 2);
  assert.ok(env.requests.every(r => r.method === 'GET' && !r.body));
});

test('default browser timers are called with the global receiver', async context => {
  let serial = 0;
  context.mock.method(globalThis, 'setTimeout', function () {
    assert.equal(this, globalThis); return ++serial;
  });
  context.mock.method(globalThis, 'clearTimeout', function () { assert.equal(this, globalThis); });
  const poller = new TaskPoller({fetcher: async () => response(task('completed'))});
  await poller.start(ID);
  assert.equal(poller.state.task.state, 'completed');
  poller.stop();
});

test('non-JSON capacity errors and interrupted response bodies remain retryable', async () => {
  for (const [status, error] of [[503, new SyntaxError('upstream HTML')],
    [200, new TypeError('body stream disconnected')]]) {
    const env = environment([{ok: status === 200, status, headers: {get: () => null},
      json: async () => { throw error; }}, response(task('completed'))]);
    await env.poller.start(ID);
    assert.equal(env.poller.state.connection, 'disconnected');
    await env.advance(2000);
    assert.equal(env.poller.state.task.state, 'completed');
  }
});
