import test from 'node:test';
import assert from 'node:assert/strict';
import { createMaintenanceLabPolicy } from '../lib/maintenance-lab-policy.mjs';

const campaign = '11111111-1111-4111-8111-111111111111';
const id = '22222222-2222-4222-8222-222222222222';
const scope = { placement_id: id, expected_current_version_id: id,
  expected_current_revision_id: null, expected_current_hash: 'a'.repeat(64), link_limit: 1 };
const api = 'http://127.0.0.1:18048';
const endpoint = `${api}/api/v1/campaigns/${campaign}/website-observations/capture`;
const make = () => createMaintenanceLabPolicy({ frontendURL: 'http://localhost:13048', apiURL: `${api}/api/v1`, campaignId: campaign });
const body = fields => JSON.stringify({ ...fields, command_id: id });

test('only one exact armed capture is allowed; replays stay blocked', () => {
  const policy = make();
  assert.equal(policy.allow(endpoint, 'POST', body(scope)), false);
  policy.arm('capture', scope);
  assert.equal(policy.allow(endpoint, 'OPTIONS'), true);
  assert.throws(() => policy.assertConsumed(), /ARMED/);
  assert.equal(policy.allow(endpoint, 'POST', body(scope)), true);
  assert.equal(policy.allow(endpoint, 'POST', body(scope)), false);
  policy.assertConsumed();
  assert.equal(policy.approved.length, 1);
});

test('wrong scope, extra URL, method, path, userinfo and origin cannot consume an intent', () => {
  const policy = make(); policy.arm('capture', scope);
  for (const [url, method, payload] of [
    [endpoint, 'POST', body({ ...scope, expected_current_hash: 'b'.repeat(64) })],
    [endpoint, 'POST', body({ ...scope, url: 'https://external.test' })],
    [endpoint, 'DELETE', body(scope)], [endpoint + '?override=1', 'POST', body(scope)],
    [endpoint + '#fragment', 'POST', body(scope)], [endpoint.replace('127.0.0.1', 'localhost'), 'POST', body(scope)],
    [endpoint.replace('/website-observations', '/%77ebsite-observations'), 'POST', body(scope)],
    [endpoint.replace('http://', 'http://u:p@'), 'POST', body(scope)],
  ]) assert.equal(policy.allow(url, method, payload), false);
  assert.throws(() => policy.assertConsumed(), /ARMED/);
  assert.equal(policy.allow(endpoint, 'POST', body(scope)), true);
});

test('no provider, publication, approval bypass or arbitrary business action is armed', () => {
  const policy = make();
  for (const kind of ['publish', 'apply', 'model', 'intent', 'task']) assert.throws(() => policy.arm(kind, scope));
  assert.throws(() => policy.arm('capture', { ...scope, link_limit: 11 }));
  assert.throws(() => policy.arm('capture', { ...scope, expected_current_hash: 'x' }));
  assert.throws(() => policy.arm('capture', { ...scope, target_url: 'https://external.test' }));
});

test('approval requires exact new boolean acknowledgements and hash without command or extra fields', () => {
  const policy = make();
  const expected = { expected_proposal_hash: 'a'.repeat(64), acknowledges_diff: true, acknowledges_historical_source: true };
  policy.arm('approve', expected, id);
  const url = `${api}/api/v1/website-revision-proposals/${id}/approve`;
  assert.equal(policy.allow(url, 'POST', JSON.stringify({ ...expected, acknowledges_historical_source: false })), false);
  assert.equal(policy.allow(url, 'POST', body(expected)), false);
  assert.equal(policy.allow(url, 'POST', JSON.stringify(expected)), true);
  assert.throws(() => make().arm('approve', { ...expected, acknowledges_diff: 'true' }, id));
});

test('only approved read paths remain available, and login closes after its successful response', () => {
  const policy = make();
  assert.equal(policy.allow(`${api}/api/v1/campaigns/${campaign}/website-maintenance`, 'GET'), true);
  assert.equal(policy.allow(`${api}/api/v1/director/recover`, 'GET'), false);
  assert.equal(policy.allow(`${api}/api/v1/auth/login`, 'POST', '{}'), true);
  policy.closeLogin();
  assert.equal(policy.allow(`${api}/api/v1/auth/login`, 'POST', '{}'), false);
});
