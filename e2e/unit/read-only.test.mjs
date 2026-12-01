import assert from 'node:assert/strict';
import { test } from 'node:test';
import { createReadOnlyPolicy, installReadOnlyGuard } from '../lib/read-only.mjs';

const ID = '96ff146e-50ae-4168-8cd7-ca111a3517c5';
const options = { frontendURL: 'http://localhost:3000/', apiURL: 'http://localhost:8000/api/v1' };
const policy = overrides => createReadOnlyPolicy({ ...options, ...overrides });
const endpoint = path => `http://localhost:8000/api/v1${path}`;

test('allows frontend documents, JS assets, and Results reads', () => {
  const p = policy();
  for (const url of ['http://localhost:3000/', 'http://localhost:3000/login', `http://localhost:3000/campaigns/${ID}/performance`, 'http://localhost:3000/_next/static/chunks/app.js']) {
    assert.equal(p.classify(url, 'GET'), true, url);
  }
  for (const path of ['/auth/me', '/auth/capabilities', '/campaigns', '/tasks', '/approvals', '/content', '/activities', '/agents', '/agent-runs', '/system/status', '/system/runtime', '/dashboard/optimization',
    `/campaigns/${ID}`, `/campaigns/${ID}/workspace`, `/campaigns/${ID}/performance?from=start&to=end&channel=VK`, `/campaigns/${ID}/performance/wordpress`, `/campaigns/${ID}/feedback`, `/campaigns/${ID}/feedback-analysis`, `/campaigns/${ID}/performance-analysis`, `/campaigns/${ID}/kpis`, `/campaigns/${ID}/experiments`, `/campaigns/${ID}/publication-plans`, `/campaigns/${ID}/optimization-proposals`,
    `/publications/campaign/${ID}`, `/publications/campaign/${ID}/calendar`, `/publications/${ID}/metrics`, `/content/${ID}`, `/content/${ID}/versions`, `/feedback-analysis/${ID}`, `/publication-plans/${ID}`, `/experiments/${ID}`, `/optimization-actions/${ID}/provenance`]) {
    assert.equal(p.classify(endpoint(path), 'GET'), true, path);
  }
  assert.equal(p.classify('http://localhost:8000/health/ready', 'GET'), true);
});

test('read endpoints permit HEAD and required CORS OPTIONS', () => {
  const p = policy();
  assert.equal(p.classify(endpoint(`/campaigns/${ID}/performance`), 'OPTIONS'), true);
  assert.equal(p.classify(endpoint('/auth/me'), 'HEAD'), true);
  assert.equal(p.classify(endpoint(`/publications/${ID}/metrics/sync`), 'OPTIONS'), false);
});

test('blocks every business write including accidental UI actions', () => {
  const p = policy({ allowLogin: true });
  for (const method of ['POST', 'PATCH', 'PUT', 'DELETE', 'CONNECT', 'TRACE']) {
    for (const path of ['/campaigns', `/campaigns/${ID}/feedback-analysis`, `/campaigns/${ID}/kpis`, `/experiments/${ID}/approve`, `/optimization-actions/${ID}/apply`, `/publications/${ID}/metrics/sync`, `/tasks/${ID}/run`]) {
      assert.equal(p.classify(endpoint(path), method), false, `${method} ${path}`);
    }
    assert.equal(p.classify('http://localhost:3000/', method), false, method);
  }
});

test('ordinary login is opt-in and limited to five POSTs', () => {
  assert.equal(policy().classify(endpoint('/auth/login'), 'POST'), false);
  const p = policy({ allowLogin: true });
  assert.equal(p.classify(endpoint('/auth/login'), 'GET'), false);
  assert.equal(p.classify(endpoint('/auth/login'), 'PUT'), false);
  for (let i = 0; i < 5; i += 1) {
    assert.equal(p.classify(endpoint('/auth/login'), 'OPTIONS'), true);
    assert.equal(p.classify(endpoint('/auth/login'), 'POST'), true);
  }
  assert.equal(p.loginAttempts, 5);
  assert.equal(p.classify(endpoint('/auth/login'), 'POST'), false);
  assert.equal(p.classify(endpoint('/auth/login'), 'OPTIONS'), false);
  assert.equal(p.classify(endpoint('/auth/logout'), 'POST'), false);
  assert.equal(p.classify(endpoint('/auth/change-password'), 'POST'), false);
  assert.equal(policy({ allowLogin: true }).classify(endpoint('/%61uth/login'), 'POST'), false);
});

test('blocks origin lookalikes, protocol changes, and all URL userinfo', () => {
  const p = policy({ allowLogin: true });
  for (const url of ['https://localhost:8000/api/v1/auth/me', 'http://localhost:8000.evil.test/api/v1/auth/me', 'http://localhost.evil.test:8000/api/v1/auth/me', 'http://evil.test:8000/api/v1/auth/me', 'http://localhost:8001/api/v1/auth/me', 'http://username:secret@localhost:8000/api/v1/auth/me', 'http://@localhost:8000/api/v1/auth/me', 'http://localhost:8000@evil.test/api/v1/auth/me', 'file:///api/v1/auth/me', 'javascript:alert(1)', '/api/v1/auth/me']) {
    assert.equal(p.classify(url, 'GET'), false, url);
  }
});

test('same-origin frontend cannot bypass API restrictions', () => {
  const p = policy({ apiURL: 'http://localhost:3000/api/v1' });
  assert.equal(p.classify('http://localhost:3000/api/v1/auth/me', 'GET'), true);
  for (const path of ['/api/v1/marketing-conversations', `/api/v1/marketing-conversations/${ID}/messages`, '/api/v1/unreviewed-route', '/api/some-other-prefix']) {
    assert.equal(p.classify(`http://localhost:3000${path}`, 'GET'), false, path);
  }
  assert.equal(policy().classify('http://localhost:3000/api/v1/auth/me', 'GET'), false);
});

test('unknown GET endpoints and stateful Director chat remain denied', () => {
  const p = policy();
  for (const path of ['/marketing-conversations', `/marketing-conversations/${ID}/messages`, `/campaigns/${ID}/director-chat`, `/content/${ID}/revision-status`, `/experiments/${ID}/approve`, `/publications/${ID}/reconcile`, '/unknown', '/knowledge/search', '/system/recover']) {
    assert.equal(p.classify(endpoint(path), 'GET'), false, path);
  }
});

test('rejects encoded API path aliases and delimiter tricks', () => {
  const p = policy({ apiURL: 'http://localhost:3000/api/v1' });
  for (const url of ['http://localhost:3000/api/v1/%61uth/me', 'http://localhost:3000/api%2fv1/auth/me', 'http://localhost:3000/api%252fv1/auth/me', 'http://localhost:3000/api/v1/auth%5cme', 'http://localhost:3000/api/v1/auth/%00me', 'http://localhost:3000/api/v1/auth/%0ame', 'http://localhost:3000/api/v1/unknown%3Ftoken%3Dsecret', 'http://localhost:3000/api/v1/auth/%zz', 'http://localhost:3000\\@evil.test/api/v1/auth/me', ' http://localhost:3000/api/v1/auth/me']) {
    assert.equal(p.classify(url, 'GET'), false, url);
  }
});

test('base URLs fail closed for bad configuration', () => {
  for (const frontendURL of ['file:///tmp', 'http://user:secret@localhost:3000/', 'http://localhost:3000/?secret=x', 'http://localhost:3000/#x', 'http://localhost:3000/login']) {
    assert.throws(() => policy({ frontendURL }), TypeError);
  }
  assert.throws(() => policy({ apiURL: 'http://localhost:8000/anything' }), TypeError);
  assert.throws(() => createReadOnlyPolicy(), TypeError);
  assert.equal(policy({ apiURL: 'http://localhost:8000' }).classify(endpoint('/auth/me'), 'GET'), true);
});

test('allowed accepts actual browser Request-like objects', () => {
  const p = policy();
  assert.equal(p.allowed({ url: () => endpoint('/auth/me'), method: () => 'GET' }), true);
  assert.equal(p.allowed({ url: endpoint('/campaigns'), method: 'POST' }), false);
  assert.equal(p.allowed(null), false);
});

test('diagnostics never retain URL query, userinfo, request bodies, or headers', () => {
  const p = policy({ allowLogin: true });
  const described = p.describe(endpoint(`/campaigns/${ID}/performance?token=SECRET_QUERY&password=SECRET_PASSWORD`), 'GET');
  assert.deepEqual(described, { method: 'GET', origin: 'http://localhost:8000', path: `/api/v1/campaigns/${ID}/performance` });
  const summaries = [described, p.describe('http://username:SECRET_USERINFO@localhost:8000/api/v1/auth/me', 'GET'), p.describe('https://SECRET_EXTERNAL.example.test/secret?token=SECRET_QUERY', 'GET'), p.describe(endpoint('/SECRET_PATH'), 'GET')];
  assert.equal(JSON.stringify(summaries).includes('SECRET_'), false);
  assert.equal(p.describe(endpoint('/auth/me'), 'SECRET_METHOD').method, '[other method]');
});

function fakeContext() {
  return {
    routePattern: null, routeHandler: null, listeners: {}, socketHandler: null,
    async route(pattern, handler) { this.routePattern = pattern; this.routeHandler = handler; },
    on(name, handler) { this.listeners[name] = handler; },
    async routeWebSocket(_pattern, handler) { this.socketHandler = handler; },
  };
}
function fakeRoute(url, method) {
  return { continued: 0, aborted: [], request: () => ({ url: () => url, method: () => method }),
    async continue() { this.continued += 1; }, async abort(code) { this.aborted.push(code); } };
}

test('installed guard aborts writes before they reach the server', async () => {
  const context = fakeContext();
  const guard = await installReadOnlyGuard(context, options);
  assert.equal(context.routePattern, '**/*');
  const write = fakeRoute(endpoint(`/publications/${ID}/metrics/sync?token=SECRET`), 'POST');
  await context.routeHandler(write);
  assert.equal(write.continued, 0);
  assert.deepEqual(write.aborted, ['blockedbyclient']);
  assert.equal(guard.blocked.length, 1);
  assert.equal(JSON.stringify(guard).includes('SECRET'), false);
  const read = fakeRoute(endpoint(`/campaigns/${ID}/performance`), 'GET');
  await context.routeHandler(read);
  assert.equal(read.continued, 1);
});

test('response diagnostics do not consume login budget twice or expose secrets', async () => {
  const context = fakeContext();
  const guard = await installReadOnlyGuard(context, { ...options, allowLogin: true });
  for (let i = 0; i < 5; i += 1) {
    const login = fakeRoute(endpoint('/auth/login?password=SECRET_QUERY'), 'POST');
    await context.routeHandler(login);
    context.listeners.response({ request: login.request, status: () => 200 });
    assert.equal(login.continued, 1);
  }
  assert.equal(guard.policy.loginAttempts, 5);
  assert.equal(guard.responses.length, 5);
  assert.equal(guard.blocked.length, 0);
  assert.equal(JSON.stringify(guard.responses).includes('SECRET'), false);
  const extra = fakeRoute(endpoint('/auth/login'), 'POST');
  await context.routeHandler(extra);
  assert.equal(extra.continued, 0);
  assert.equal(guard.blocked[0].reason, 'login_not_allowed');
});

test('WebSockets close without connecting an upstream socket', async () => {
  const context = fakeContext();
  const guard = await installReadOnlyGuard(context, options);
  const socket = { closed: null, close(value) { this.closed = value; } };
  await context.socketHandler(socket);
  assert.equal(socket.closed.code, 1008);
  assert.equal(guard.blocked[0].reason, 'websocket_not_allowed');
});

test('an abort error cannot turn a denied request into a continued request', async () => {
  const context = fakeContext();
  await installReadOnlyGuard(context, options);
  const request = fakeRoute(endpoint('/campaigns'), 'POST');
  request.abort = async () => { throw new Error('test abort failed'); };
  await assert.rejects(() => context.routeHandler(request), /abort failed/u);
  assert.equal(request.continued, 0);
});
