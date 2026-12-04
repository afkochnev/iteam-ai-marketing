/** Single-use, exact-scope UI requests for an explicitly disposable B2 lab. */
import { createReadOnlyPolicy } from './read-only.mjs';

const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/iu;
const HASH = /^[0-9a-f]{64}$/u;
const currentKeys = ['placement_id', 'expected_current_version_id', 'expected_current_revision_id', 'expected_current_hash'];
const same = (left, right) => JSON.stringify(Object.entries(left).sort()) === JSON.stringify(Object.entries(right).sort());

export function createMaintenanceLabPolicy({ frontendURL, apiURL, campaignId }) {
  if (!UUID.test(campaignId)) throw Error('EXACT_LAB_CAMPAIGN_REQUIRED');
  const api = new URL(apiURL);
  const reads = createReadOnlyPolicy({ frontendURL, apiURL, allowLogin: true });
  let armed;
  let loginClosed = false;
  const approved = [];
  const expectedPaths = {
    capture: `/api/v1/campaigns/${campaignId}/website-observations/capture`,
    proposal: `/api/v1/campaigns/${campaignId}/website-revision-proposals`,
  };
  function arm(kind, expected, proposalId) {
    if (armed) throw Error('PREVIOUS_LAB_INTENT_NOT_CONSUMED');
    if (!['capture', 'proposal', 'approve', 'execute', 'cancel', 'reconcile'].includes(kind)) throw Error('UNKNOWN_LAB_INTENT');
    const hasCommand = ['capture', 'proposal', 'execute'].includes(kind);
    const keys = kind === 'capture' ? [...currentKeys, 'link_limit']
      : kind === 'proposal' ? [...currentKeys, 'observation_id', 'mode', 'candidate_preparation_id', 'expected_candidate_preparation_hash', 'expected_candidate_studio_hash']
      : kind === 'execute' ? ['expected_current_version_id', 'expected_current_revision_id', 'expected_current_hash', 'expected_proposal_hash']
      : kind === 'approve' ? ['expected_proposal_hash', 'acknowledges_diff', 'acknowledges_historical_source']
      : ['expected_proposal_hash'];
    if (!same(Object.fromEntries(keys.map(key => [key, true])), Object.fromEntries(Object.keys(expected).map(key => [key, true])))) throw Error('EXACT_LAB_PAYLOAD_REQUIRED');
    for (const [key, value] of Object.entries(expected)) {
      if (key.endsWith('_hash') && !HASH.test(value)) throw Error('EXACT_LAB_HASH_REQUIRED');
      if (key.endsWith('_id') && !(key === 'expected_current_revision_id' && value === null) && !UUID.test(value)) throw Error('EXACT_LAB_ID_REQUIRED');
    }
    if (kind === 'capture' && (!Number.isInteger(expected.link_limit) || expected.link_limit < 0 || expected.link_limit > 10)) throw Error('BOUNDED_LINK_READ_REQUIRED');
    if (kind === 'proposal' && !['update', 'restore'].includes(expected.mode)) throw Error('TYPED_LAB_MODE_REQUIRED');
    if (kind === 'approve' && (expected.acknowledges_diff !== true || typeof expected.acknowledges_historical_source !== 'boolean')) throw Error('EXACT_NEW_ACK_REQUIRED');
    if (!expectedPaths[kind] && !UUID.test(proposalId)) throw Error('EXACT_LAB_PROPOSAL_REQUIRED');
    armed = { kind, expected: structuredClone(expected), hasCommand,
      pathname: expectedPaths[kind] ?? `/api/v1/website-revision-proposals/${proposalId}/${kind}` };
  }
  function allow(raw, method, rawBody) {
    let url;
    try { url = new URL(raw); } catch { return false; }
    if (url.pathname === '/api/v1/auth/login') {
      if (loginClosed || url.search || url.hash) return false;
      return reads.classify(raw, method);
    }
    if (method === 'OPTIONS' && armed && url.origin === api.origin && url.pathname === armed.pathname
      && !url.search && !url.hash && !url.username && !url.password && !/[%\\\s]/u.test(raw)
      && raw.startsWith(api.origin + '/')) return true;
    if (method !== 'POST') return reads.classify(raw, method);
    if (!armed || url.origin !== api.origin || url.pathname !== armed.pathname || url.search || url.hash
      || url.username || url.password || /[%\\\s]/u.test(raw) || !raw.startsWith(api.origin + '/')) return false;
    let payload;
    try { payload = JSON.parse(rawBody); } catch { return false; }
    if (!payload || typeof payload !== 'object' || Array.isArray(payload)) return false;
    const { command_id: command, ...fields } = payload;
    if (armed.hasCommand ? !UUID.test(command) : Object.hasOwn(payload, 'command_id')) return false;
    if (!same(fields, armed.expected)) return false;
    approved.push({ kind: armed.kind, path: armed.pathname, ...(command ? { command_id: command } : {}) });
    armed = undefined;
    return true;
  }
  return { arm, allow, approved, closeLogin() { loginClosed = true; }, assertConsumed() {
    if (armed) throw Error('ARMED_UI_REQUEST_DID_NOT_OCCUR');
  } };
}
