import assert from 'node:assert/strict';
import { test } from 'node:test';
import fs from 'node:fs/promises';
import vm from 'node:vm';
import { createReadOnlyPolicy, installReadOnlyGuard } from '../lib/read-only.mjs';
import { readOnlyBrowserGet, safeAcceptanceError } from '../lib/browser-read.mjs';

const ID = '96ff146e-50ae-4168-8cd7-ca111a3517c5';
const options = { frontendURL: 'http://localhost:3000/', apiURL: 'http://localhost:8000/api/v1' };
const policy = overrides => createReadOnlyPolicy({ ...options, ...overrides });
const endpoint = path => `http://localhost:8000/api/v1${path}`;

test('website history is readable while capture, approval and execution remain blocked', () => {
  const p = policy();
  for (const path of [`/campaigns/${ID}/website-inventory`, `/campaigns/${ID}/website-maintenance`, `/campaigns/${ID}/website-preparations`, `/campaigns/${ID}/website-site-snapshots`, `/website-revision-proposals/${ID}`]) {
    assert.equal(p.classify(endpoint(path), 'GET'), true);
    for (const method of ['POST', 'PUT', 'PATCH', 'DELETE']) assert.equal(p.classify(endpoint(path), method), false);
  }
  for (const path of [`/campaigns/${ID}/website-observations/capture`, `/website-revision-proposals/${ID}/approve`, `/website-revision-proposals/${ID}/execute`, `/website-revision-proposals/${ID}/cancel`, `/website-revision-proposals/${ID}/reconcile`]) {
    for (const method of ['GET', 'POST', 'PUT', 'PATCH', 'DELETE']) assert.equal(p.classify(endpoint(path), method), false);
  }
});

test('bounded audit GET is readable while every audit write and capture alias remains blocked', () => {
  const p = policy();
  const path = `/campaigns/${ID}/website-audit?topic=measured+service&max_observation_age_seconds=3600`;
  for (const method of ['GET', 'HEAD', 'OPTIONS']) assert.equal(p.classify(endpoint(path), method), true);
  for (const method of ['POST', 'PUT', 'PATCH', 'DELETE']) assert.equal(p.classify(endpoint(path), method), false);
  for (const suffix of ['/capture', '/apply', '/approve', '/execute']) {
    for (const method of ['GET', 'POST']) assert.equal(p.classify(endpoint(`/campaigns/${ID}/website-audit${suffix}`), method), false);
  }
});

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

test('task knowledge reads require exactly one valid task scope and never permit writes', () => {
  const p = policy();
  for (const method of ['GET', 'HEAD', 'OPTIONS']) {
    assert.equal(p.classify(endpoint(`/knowledge-packs?task_id=${ID}`), method), true);
  }
  for (const path of ['/knowledge-packs', '/knowledge-packs?task_id=', '/knowledge-packs?task_id=invalid', `/knowledge-packs?task_id=${ID}&task_id=${ID}`, `/knowledge-packs?task_id=${ID}&campaign_id=${ID}`, `/knowledge-packs?task_id=${ID}#fragment`]) {
    assert.equal(p.classify(endpoint(path), 'GET'), false, path);
  }
  for (const method of ['POST', 'PATCH', 'PUT', 'DELETE']) {
    assert.equal(p.classify(endpoint(`/knowledge-packs?task_id=${ID}`), method), false);
  }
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

// Execute the actual browser callback in an isolated JS realm, with no network.
function pageWithFetch(fetch) {
  return {
    async evaluate(callback, argument) {
      return vm.runInNewContext(`(${callback.toString()})(argument)`, {
        argument, fetch, AbortController, setTimeout, clearTimeout,
      });
    },
  };
}

const cookieSentinel = 'SYNTHETIC_COOKIE_MUST_NEVER_REACH_REPORTS';
const unsafeFailure = () => new Error(`Request timed out\nCall log:\n  - Cookie: session=${cookieSentinel}`);

test('API reads use browser GET with normal cookies and no explicit credentials', async () => {
  const data = { is_active: true, role: 'ADMIN' };
  let fetched = false;
  const page = pageWithFetch(async (url, init) => {
    fetched = true;
    assert.equal(url, endpoint('/auth/me'));
    assert.equal(init.method, 'GET');
    assert.equal(init.credentials, 'include');
    assert.equal(init.redirect, 'error');
    assert.equal(init.cache, 'no-store');
    assert.equal(init.mode, 'cors');
    assert.equal(init.headers, undefined);
    assert.equal(init.body, undefined);
    assert.ok(init.signal instanceof AbortSignal);
    return { status: 200, json: async () => data };
  });
  assert.deepEqual(await readOnlyBrowserGet(page, policy(), endpoint('/auth/me')), data);
  assert.equal(fetched, true);
});

test('unapproved browser API reads never invoke the browser', async () => {
  let evaluated = false;
  const page = { async evaluate() { evaluated = true; } };
  await assert.rejects(() => readOnlyBrowserGet(page, policy(), endpoint('/marketing-conversations')), {
    message: 'API_READ_OUTSIDE_ALLOWLIST',
  });
  assert.equal(evaluated, false);
});

test('browser fetch and SDK transport failures cannot expose Cookie call logs', async () => {
  const pages = [
    pageWithFetch(async () => { throw unsafeFailure(); }),
    { async evaluate() { throw unsafeFailure(); } },
  ];
  for (const page of pages) {
    try {
      await readOnlyBrowserGet(page, policy(), endpoint('/auth/me'));
      assert.fail('transport failure should reject');
    } catch (error) {
      assert.equal(error.message, 'API_READ_TRANSPORT_FAILED');
      assert.equal(error.cause, undefined);
      const report = { status: 'FAIL', error: safeAcceptanceError(error) };
      const finalError = new Error(report.error);
      const evidence = JSON.stringify(report) + finalError.stack;
      assert.equal(evidence.includes(cookieSentinel), false);
      assert.doesNotMatch(evidence, /Cookie|Call log/iu);
    }
  }
});

test('HTTP failures preserve only a bounded status and never read response bodies', async () => {
  let bodyRead = false;
  const page = pageWithFetch(async () => ({ status: 401, json: async () => {
    bodyRead = true;
    throw unsafeFailure();
  } }));
  await assert.rejects(() => readOnlyBrowserGet(page, policy(), endpoint('/auth/me')), error => {
    assert.equal(safeAcceptanceError(error), 'API_READ_HTTP_401');
    assert.equal(error.cause, undefined);
    return true;
  });
  assert.equal(bodyRead, false);
});

test('JSON parsing failures retain no raw error or response text', async () => {
  const page = pageWithFetch(async () => ({ status: 200, json: async () => { throw unsafeFailure(); } }));
  await assert.rejects(() => readOnlyBrowserGet(page, policy(), endpoint('/auth/me')), error => {
    assert.equal(safeAcceptanceError(error), 'API_READ_JSON_FAILED');
    assert.equal(error.stack.includes(cookieSentinel), false);
    return true;
  });
});

test('browser fetch timeout is bounded and returns a fixed transport error', async () => {
  const page = pageWithFetch(async (_url, init) => new Promise((_resolve, reject) => {
    init.signal.addEventListener('abort', () => reject(unsafeFailure()), { once: true });
  }));
  await assert.rejects(() => readOnlyBrowserGet(page, policy(), endpoint('/auth/me'), { timeoutMs: 1 }), {
    message: 'API_READ_TRANSPORT_FAILED',
  });
  for (const timeoutMs of [0, -1, 45001, Infinity, '20000']) {
    await assert.rejects(() => readOnlyBrowserGet(page, policy(), endpoint('/auth/me'), { timeoutMs }), {
      message: 'API_READ_INVALID_TIMEOUT',
    });
  }
});

test('acceptance catch reports only registered safe codes for arbitrary failures', () => {
  for (const error of [unsafeFailure(), { message: cookieSentinel }, cookieSentinel, null, undefined]) {
    const report = { status: 'FAIL', error: safeAcceptanceError(error) };
    assert.equal(report.error, 'BROWSER_ACCEPTANCE_FAILED');
    assert.equal(JSON.stringify(report).includes(cookieSentinel), false);
  }
  // Error text is never consulted, including custom getters from SDK failures.
  assert.equal(safeAcceptanceError({ get message() { throw unsafeFailure(); } }), 'BROWSER_ACCEPTANCE_FAILED');
});

test('Test runner specs cannot reintroduce APIRequestContext or raw error messages', async () => {
  const specs = new URL('../specs/', import.meta.url);
  for (const file of await fs.readdir(specs)) {
    if (!file.endsWith('.mjs')) continue;
    const source = await fs.readFile(new URL(file, specs), 'utf8');
    assert.doesNotMatch(source, /\bAPIRequestContext\b|\bcontext\s*\.\s*request\b|\.\s*request\s*\.\s*(?:get|fetch|post|put|patch|delete)\s*\(/u, file);
    assert.doesNotMatch(source, /\berror\s*\.\s*message\b/u, file);
  }
});
