import assert from 'node:assert/strict';
import test from 'node:test';
import { assertExpectedLoginBootstrap } from '../lib/login-bootstrap-evidence.mjs';

const boot = { method: 'GET', path: '/api/v1/auth/me', status: 401 };
const login = { method: 'POST', path: '/api/v1/auth/login', status: 200 };
const read = { method: 'GET', path: '/api/v1/campaigns', status: 200 };

test('one unauthenticated boot before one normal login is explicit evidence', () => {
  assert.deepEqual(assertExpectedLoginBootstrap([boot, login, read]),
    { unauthenticated_bootstrap_401: 1, successful_login: 1, unexpected_http_errors: 0 });
});

for (const [name, values] of [
  ['post-login session loss', [boot, login, boot]],
  ['wrong bootstrap status', [{ ...boot, status: 403 }, login]],
  ['wrong bootstrap route', [{ ...boot, path: '/api/v1/website-observations' }, login]],
  ['wrong bootstrap method', [{ ...boot, method: 'POST' }, login]],
  ['duplicate bootstrap failure', [boot, boot, login]],
  ['failed normal login', [boot, { ...login, status: 401 }]],
  ['duplicate normal login', [boot, login, login]],
  ['missing bootstrap observation', [login, read]],
  ['missing normal login', [boot, read]],
  ['business endpoint failure', [boot, login, { ...read, status: 500 }]],
  ['untyped status', [boot, login, { ...read, status: '200' }]],
  ['missing response list', null],
]) test(name, () => assert.throws(() => assertExpectedLoginBootstrap(values)));
