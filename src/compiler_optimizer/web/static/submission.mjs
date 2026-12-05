// Storage and intake logic shared by the browser and dependency-free Node tests.
import {validCriteria} from './strictness.mjs';
export const STORAGE_KEY = 'compiler-optimizer.web.v1.submission';
export const UUID = /^(?!00000000-0000-0000-0000-000000000000$)[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/;
export const TARGETS = new Set(['linux-aarch64', 'linux-x86_64']);
export const STRICTNESS = new Set(['strict', 'balanced', 'relaxed', 'custom']);

export const EXAMPLE_IDS = new Set([
  'sum-array', 'dot-product', 'array-stats', 'matrix-multiply', 'prefix-sum',
  'histogram', 'insertion-sort', 'linear-search', 'convolution', 'sum-array-slow',
  'prefix-sum-slow', 'distinct-count-slow', 'inversion-count-slow',
  'sum-array-unused-variables', 'count-negatives-reparsed',
]);

export function validBody(body) {
  if (!body || body.schema_version !== 1 || !UUID.test(body.request_id) || !TARGETS.has(body.target)) return false;
  if ('strictness_policy' in body && !STRICTNESS.has(body.strictness_policy)) return false;
  if (body.strictness_policy === 'custom' ? !validCriteria(body.strictness_criteria) : 'strictness_criteria' in body) return false;
  const keys = Object.keys(body).filter(key => !['strictness_policy', 'strictness_criteria'].includes(key)).sort().join(',');
  return keys === 'example_id,example_sha256,request_id,schema_version,target' &&
    EXAMPLE_IDS.has(body.example_id) && /^[0-9a-f]{64}$/.test(body.example_sha256) ||
    keys === 'package_reference,package_sha256,request_id,schema_version,target' &&
    UUID.test(body.package_reference) && /^[0-9a-f]{64}$/.test(body.package_sha256);
}

export function validReceipt(receipt, body) {
  return receipt?.schema_version === 1 && receipt.request_id === body.request_id &&
    receipt.task_id === body.request_id && receipt.status_url === `/api/v1/tasks/${body.request_id}`;
}

export class IntakeError extends Error {
  constructor(code, retryable = true) { super(code); this.code = code; this.retryable = retryable; }
}

export class SubmissionFlow {
  constructor({storage, locks, fetcher, randomUUID}) {
    Object.assign(this, {storage, locks, fetcher, randomUUID});
  }

  read() {
    try {
      const text = this.storage.getItem(STORAGE_KEY);
      if (text === null) return null;
      const record = JSON.parse(text);
      if (!validBody(record.body) || (record.receipt !== null && !validReceipt(record.receipt, record.body))) {
        throw new Error('Invalid saved record');
      }
      return record;
    } catch { throw new IntakeError('storage_unavailable', false); }
  }

  save(record) {
    try {
      const text = JSON.stringify(record);
      this.storage.setItem(STORAGE_KEY, text);
      if (this.storage.getItem(STORAGE_KEY) !== text) throw new Error('Storage did not persist');
    } catch { throw new IntakeError('storage_unavailable', false); }
  }

  async exclusive(action) {
    if (!this.locks?.request) throw new IntakeError('browser_unsupported', false);
    return this.locks.request(STORAGE_KEY, {mode: 'exclusive'}, action);
  }

  async submit(example, strictness = 'balanced', criteria = undefined) {
    return this.exclusive(async () => {
      let record = this.read();
      if (!record) {
        if (!STRICTNESS.has(strictness)) throw new IntakeError('invalid_request', false);
        if (strictness === 'custom' ? !validCriteria(criteria) : criteria !== undefined) throw new IntakeError('invalid_request', false);
        if (!example || (!example.package_reference && !EXAMPLE_IDS.has(example.id)) || !example.ready || !TARGETS.has(example.target)) {
          throw new IntakeError('unsupported_target', false);
        }
        if (!this.randomUUID) throw new IntakeError('browser_unsupported', false);
        const body = example.package_reference ?
          {schema_version: 1, request_id: this.randomUUID(), package_reference: example.package_reference,
            package_sha256: example.package_sha256, target: example.target} :
          {schema_version: 1, request_id: this.randomUUID(), example_id: example.id,
            example_sha256: example.example_sha256, target: example.target};
        body.strictness_policy = strictness;
        if (strictness === 'custom') body.strictness_criteria = {...criteria};
        if (!validBody(body)) throw new IntakeError('invalid_catalog', false);
        record = {body, receipt: null};
        this.save(record); // A durable full request always precedes the first POST.
      }
      if (record.receipt) return record;
      const controller = new AbortController();
      const timer = setTimeout(() => controller.abort(), 125000);
      try {
        const response = await this.fetcher('/api/v1/tasks', {
          method: 'POST', headers: {'Content-Type': 'application/json'},
          body: JSON.stringify(record.body), signal: controller.signal,
          credentials: 'same-origin', cache: 'no-store', redirect: 'error',
        });
        const receipt = await response.json();
        if (response.status !== 202) {
          throw new IntakeError(receipt?.error?.code || 'uncertain_receipt',
            receipt?.error?.retryable !== false);
        }
        if (!validReceipt(receipt, record.body)) throw new IntakeError('uncertain_receipt');
        record = {...record, receipt};
        this.save(record);
        return record;
      } catch (error) {
        if (error instanceof IntakeError) throw error;
        throw new IntakeError('uncertain_receipt');
      } finally { clearTimeout(timer); }
    });
  }

  async newRun() {
    return this.exclusive(() => {
      try { this.storage.removeItem(STORAGE_KEY); }
      catch { throw new IntakeError('storage_unavailable', false); }
    });
  }
}
