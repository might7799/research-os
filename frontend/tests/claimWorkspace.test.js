import test from 'node:test';
import assert from 'node:assert/strict';

import {
  activeWorkspaceStorageKey,
  currentClaimStorageKey,
  restoreCurrentClaim,
} from '../src/claimWorkspace.js';

function createStorage(initial = {}) {
  const values = new Map(Object.entries(initial));
  return {
    getItem: (key) => values.has(key) ? values.get(key) : null,
    setItem: (key, value) => values.set(key, String(value)),
    removeItem: (key) => values.delete(key),
    has: (key) => values.has(key),
  };
}

test('restores the current claim and its evidence from the API after app reload', async () => {
  const storage = createStorage({
    [currentClaimStorageKey(7, 31)]: '902',
  });
  let requestedUrl;
  let requestOptions;

  const claim = {
    id: 902,
    workspace_id: 31,
    claim_text: 'ادعاء بحثي محفوظ',
    evidence: [{ id: 77, excerpt: 'مقتطف محفوظ' }],
  };

  const restored = await restoreCurrentClaim({
    userId: 7,
    workspaceId: 31,
    token: 'user-token',
    apiRoot: '/api',
    storage,
    fetchImpl: async (url, options) => {
      requestedUrl = url;
      requestOptions = options;
      return { ok: true, status: 200, json: async () => claim };
    },
  });

  assert.equal(requestedUrl, '/api/claims/902');
  assert.equal(requestOptions.headers.Authorization, 'Bearer user-token');
  assert.deepEqual(restored, claim);
  assert.equal(restored.evidence.length, 1);
});

test('keeps active workspace and current claim keys isolated by user', () => {
  assert.notEqual(activeWorkspaceStorageKey(7), activeWorkspaceStorageKey(8));
  assert.notEqual(currentClaimStorageKey(7, 31), currentClaimStorageKey(8, 31));
  assert.notEqual(currentClaimStorageKey(7, 31), currentClaimStorageKey(7, 32));
});

test('does not restore a claim outside the selected workspace', async () => {
  const key = currentClaimStorageKey(7, 31);
  const storage = createStorage({ [key]: '903' });
  const restored = await restoreCurrentClaim({
    userId: 7,
    workspaceId: 31,
    token: 'user-token',
    storage,
    fetchImpl: async () => ({
      ok: true,
      status: 200,
      json: async () => ({ id: 903, workspace_id: 32, evidence: [] }),
    }),
  });
  assert.equal(restored, null);
  assert.equal(storage.has(key), false);
});

test('clears a stale current-claim key when the API reports not found', async () => {
  const key = currentClaimStorageKey(7, 31);
  const storage = createStorage({ [key]: '999' });
  await assert.rejects(() => restoreCurrentClaim({
    userId: 7,
    workspaceId: 31,
    token: 'user-token',
    storage,
    fetchImpl: async () => ({
      ok: false,
      status: 404,
      json: async () => ({ detail: 'Claim not found' }),
    }),
  }), /Claim not found/);
  assert.equal(storage.has(key), false);
});
