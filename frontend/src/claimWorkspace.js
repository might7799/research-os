export function activeWorkspaceStorageKey(userId) {
  return `research-os-active-workspace:${userId}`;
}

export function currentClaimStorageKey(userId, workspaceId) {
  return `research-os-current-claim:${userId}:${workspaceId}`;
}

export async function restoreCurrentClaim({
  userId,
  workspaceId,
  token,
  apiRoot = '/api',
  storage,
  fetchImpl,
  parseResponse = (response) => response.json(),
}) {
  if (!userId || !workspaceId || !token || !storage || !fetchImpl) return null;

  const key = currentClaimStorageKey(userId, workspaceId);
  const claimId = storage.getItem(key);
  if (!claimId) return null;

  const response = await fetchImpl(`${apiRoot}/claims/${encodeURIComponent(claimId)}`, {
    headers: { Authorization: `Bearer ${token}` },
  });
  const claim = await parseResponse(response);

  if (!response.ok) {
    if (response.status === 403 || response.status === 404) storage.removeItem(key);
    throw new Error(claim.detail || 'تعذر استعادة الادعاء الحالي');
  }

  if (String(claim.workspace_id) !== String(workspaceId)) {
    storage.removeItem(key);
    return null;
  }

  return claim;
}
