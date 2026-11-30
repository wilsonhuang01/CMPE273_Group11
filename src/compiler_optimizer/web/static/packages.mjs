import {IntakeError, STORAGE_KEY, UUID, TARGETS} from './submission.mjs';

export const MAX_PACKAGE_BYTES = 12 * 1024 ** 2;
export function validPackageReceipt(receipt, id) {
  return receipt?.schema_version === 1 && receipt.package_reference === id &&
    /^[0-9a-f]{64}$/.test(receipt.package_sha256) && receipt.language === 'c17' &&
    TARGETS.has(receipt.target) && Array.isArray(receipt.sources) &&
    receipt.sources.every(source => typeof source.name === 'string' && typeof source.text === 'string');
}
export class PackageFlow {
  constructor({store, locks, hasSubmission = () => false, fetcher = (...args) => fetch(...args), randomUUID = () => crypto.randomUUID(),
    digest = async data => Array.from(new Uint8Array(await crypto.subtle.digest('SHA-256', data)),
      b => b.toString(16).padStart(2, '0')).join('')}) {
    Object.assign(this, {store, locks, hasSubmission, fetcher, randomUUID, digest});
  }
  async exclusive(action) {
    if (!this.locks?.request) throw new IntakeError('browser_unsupported', false);
    return this.locks.request(STORAGE_KEY, {mode: 'exclusive'}, action);
  }
  async read() {
    try {
      const record = await this.store.read();
      if (record && (!UUID.test(record.id) || !/^[0-9a-f]{64}$/.test(record.digest) ||
          !(record.blob instanceof Blob) || record.blob.size > MAX_PACKAGE_BYTES ||
          record.receipt !== null && !validPackageReceipt(record.receipt, record.id))) throw new Error();
      return record;
    } catch { throw new IntakeError('upload_storage_unavailable', false); }
  }
  async prepare(blob) {
    if (!(blob instanceof Blob) || !blob.size || blob.size > MAX_PACKAGE_BYTES) throw new IntakeError('invalid_package', false);
    return this.exclusive(async () => {
      if (this.hasSubmission()) throw new IntakeError('idempotency_conflict', false);
      const digest = await this.digest(await blob.arrayBuffer());
      const previous = await this.read();
      if (previous?.digest === digest) return previous;
      const record = {id: this.randomUUID(), digest, blob, receipt: null};
      try { await this.store.write(record); }
      catch { throw new IntakeError('upload_storage_unavailable', false); }
      return record;
    });
  }
  async upload(expectedId) {
    return this.exclusive(async () => {
      const record = await this.read();
      if (!record) throw new IntakeError('invalid_package', false);
      if (expectedId !== undefined && record.id !== expectedId) throw new IntakeError('idempotency_conflict', false);
      // Always allow an explicit identical re-upload to rehydrate an expired payload.
      const controller = new AbortController();
      const timer = setTimeout(() => controller.abort(), 35000);
      try {
        const response = await this.fetcher('/api/v1/packages', {method: 'POST',
          headers: {'Content-Type': 'application/zip', 'X-Upload-ID': record.id,
            'X-Package-SHA256': record.digest}, body: record.blob, signal: controller.signal,
          credentials: 'same-origin', redirect: 'error', cache: 'no-store'});
        const receipt = await response.json();
        if (response.status !== 201) throw new IntakeError(receipt?.error?.code || 'upload_uncertain');
        if (!validPackageReceipt(receipt, record.id)) throw new IntakeError('upload_uncertain');
        await this.store.write({...record, receipt});
        return {...record, receipt};
      } catch (error) {
        if (error instanceof IntakeError) throw error;
        throw new IntakeError('upload_uncertain');
      } finally { clearTimeout(timer); }
    });
  }
  async clear() { return this.exclusive(() => this.store.clear()); }
}

// Transaction completion, not just request success, acknowledges a durable browser snapshot.
export function browserPackageStore() {
  async function transact(mode, operation) {
    const db = await new Promise((resolve, reject) => {
      let blocked = false;
      const request = indexedDB.open('compiler-optimizer.web.v1.packages', 1);
      request.onupgradeneeded = () => request.result.createObjectStore('uploads');
      request.onsuccess = () => {
        if (blocked) request.result.close();
        else resolve(request.result);
      };
      request.onerror = request.onblocked = () => {
        blocked = true; reject(new Error('Package storage unavailable'));
      };
    });
    try {
      return await new Promise((resolve, reject) => {
        const transaction = db.transaction('uploads', mode);
        const request = operation(transaction.objectStore('uploads'));
        transaction.oncomplete = () => resolve(request.result ?? null);
        transaction.onerror = transaction.onabort = () => reject(new Error('Package storage transaction failed'));
      });
    } finally { db.close(); }
  }
  return {read: () => transact('readonly', store => store.get('active')),
    write: record => transact('readwrite', store => store.put(record, 'active')),
    clear: () => transact('readwrite', store => store.delete('active'))};
}
