/** Browser-traffic fence for production E2E; never logs credentials or payloads. */

const SAFE_METHODS = new Set(['GET', 'HEAD', 'OPTIONS']);
const KNOWN_METHODS = new Set([...SAFE_METHODS, 'POST', 'PATCH', 'PUT', 'DELETE', 'CONNECT', 'TRACE']);
const LOGIN_LIMIT = 5;
const DIAGNOSTIC_LIMIT = 2000;
const UUID = '[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}';
const API_READS = [
  /^\/auth\/(?:me|capabilities)$/,
  /^\/(?:campaigns|tasks|approvals|content|activities|agents|agent-runs)$/,
  /^\/system\/(?:status|runtime)$/,
  /^\/dashboard\/optimization$/,
  new RegExp(`^/campaigns/${UUID}(?:/(?:workspace|feedback|feedback-analysis|performance-analysis|publication-plans|performance|performance/wordpress|kpis|experiments|optimization-proposals))?$`),
  new RegExp(`^/publications/campaign/${UUID}(?:/calendar)?$`),
  /^\/publications\/delivery-status$/,
  new RegExp(`^/publications/${UUID}(?:/metrics)?$`),
  new RegExp(`^/content/${UUID}(?:/versions)?$`),
  new RegExp(`^/(?:tasks|approvals|agents|agent-runs|experiments|feedback-analysis|publication-plans|optimization-proposals)/${UUID}$`),
  new RegExp(`^/optimization-actions/${UUID}/provenance$`),
  new RegExp(`^/campaigns/${UUID}/(?:website-inventory|website-maintenance|website-audit|website-preparations|website-site-snapshots|studio/assets)$`),
  new RegExp(`^/(?:website-revision-proposals|website-preparations)/${UUID}$`),
];

function scopedKnowledgeRead(path, url) {
  if (path !== '/knowledge-packs' || url.hash) return false;
  const entries = [...url.searchParams.entries()];
  return entries.length === 1 && entries[0][0] === 'task_id'
    && new RegExp(`^${UUID}$`).test(entries[0][1]);
}

function parseURL(value) {
  if (typeof value !== 'string' || /[\u0000-\u0020\u007f\\]/u.test(value)) return null;
  // URL normalizes empty userinfo away, so reject it before parsing as well.
  if (/^[a-z][a-z0-9+.-]*:\/\/[^/?#]*@/iu.test(value)) return null;
  try {
    const url = new URL(value);
    if (!['http:', 'https:'].includes(url.protocol) || url.username || url.password) return null;
    if (/%(?:2f|5c|00|0a|0d)/iu.test(url.pathname)) return null;
    const path = decodeURIComponent(url.pathname);
    if (/[\u0000-\u001f\u007f\\]/u.test(path)) return null;
    if (/%[0-9a-f]{2}/iu.test(path)) return null;
    return { url, path };
  } catch {
    return null;
  }
}

function baseURL(value, kind) {
  const parsed = parseURL(value);
  if (!parsed || parsed.url.search || parsed.url.hash) {
    throw new TypeError(`${kind} must be an absolute HTTP(S) URL without credentials, query, or fragment`);
  }
  return parsed;
}

/**
 * Login is the sole optional write: at most five ordinary form submissions.
 * classify consumes that budget, once per browser request. Do not call it again
 * for a response. APIRequestContext is outside this browser-routing fence.
 */
export function createReadOnlyPolicy({ frontendURL, apiURL, allowLogin = false } = {}) {
  const frontend = baseURL(frontendURL, 'frontendURL');
  const api = baseURL(apiURL, 'apiURL');
  if (frontend.path !== '/') throw new TypeError('frontendURL must identify the frontend root');
  const apiPrefix = api.path.replace(/\/$/u, '') || '/api/v1';
  if (apiPrefix !== '/api/v1') throw new TypeError('apiURL must use /api/v1 or the API origin root');
  let loginAttempts = 0;

  function apiPath(path) {
    if (path === apiPrefix) return '';
    return path.startsWith(`${apiPrefix}/`) ? path.slice(apiPrefix.length) : null;
  }

  function assess(rawURL, rawMethod, consume) {
    const parsed = parseURL(rawURL);
    const method = typeof rawMethod === 'string' ? rawMethod.toUpperCase() : '';
    if (!parsed) return { allowed: false, reason: 'invalid_url' };
    const { url, path } = parsed;
    const onAPI = url.origin === api.url.origin;
    const onFrontend = url.origin === frontend.url.origin;
    if (!onAPI && !onFrontend) return { allowed: false, reason: 'external_origin' };
    const relativeAPIPath = apiPath(path);

    // Apply the API fence before the frontend rule, including same-origin setups.
    if (relativeAPIPath !== null || path === '/api' || path.startsWith('/api/')) {
      if (!onAPI || relativeAPIPath === null) return { allowed: false, reason: 'unapproved_api_path' };
      if (url.pathname !== path) return { allowed: false, reason: 'unapproved_api_path' };
      if (relativeAPIPath === '/auth/login') {
        if (!allowLogin || loginAttempts >= LOGIN_LIMIT) return { allowed: false, reason: 'login_not_allowed' };
        if (method === 'OPTIONS') return { allowed: true, reason: 'login_preflight' };
        if (method !== 'POST') return { allowed: false, reason: 'login_method_not_allowed' };
        if (consume) loginAttempts += 1;
        return { allowed: true, reason: 'normal_login' };
      }
      if (!SAFE_METHODS.has(method)) return { allowed: false, reason: 'write_method' };
      // Avoid encoded-path aliases; approved application endpoints contain no escapes.
      if (!API_READS.some(pattern => pattern.test(relativeAPIPath)) && !scopedKnowledgeRead(relativeAPIPath, url)) {
        return { allowed: false, reason: 'unapproved_api_path' };
      }
      return { allowed: true, reason: 'read_only_api' };
    }
    if (onAPI && ['/health', '/health/ready'].includes(path) && SAFE_METHODS.has(method)) {
      return { allowed: true, reason: 'readiness' };
    }
    if (onFrontend && SAFE_METHODS.has(method)) return { allowed: true, reason: 'frontend_read' };
    return { allowed: false, reason: SAFE_METHODS.has(method) ? 'unapproved_api_path' : 'write_method' };
  }

  function describe(rawURL, rawMethod) {
    const parsed = parseURL(rawURL);
    const upperMethod = typeof rawMethod === 'string' ? rawMethod.toUpperCase() : '';
    const method = KNOWN_METHODS.has(upperMethod) ? upperMethod : '[other method]';
    if (!parsed) return { method, origin: '[invalid URL]', path: '[redacted]' };
    const { url, path } = parsed;
    if (![frontend.url.origin, api.url.origin].includes(url.origin)) {
      return { method, origin: '[external origin]', path: '[redacted]' };
    }
    const relativeAPIPath = apiPath(path);
    const knownAPI = relativeAPIPath === '/auth/login'
      || (relativeAPIPath !== null && (API_READS.some(pattern => pattern.test(relativeAPIPath)) || scopedKnowledgeRead(relativeAPIPath, url)));
    // Unknown paths may themselves contain credentials; retain only known routes.
    const knownFrontend = url.origin === frontend.url.origin
      && (/^\/(?:login|register|campaigns|content|tasks|approvals|agents|publications)?\/?$/u.test(path)
        || new RegExp(`^/(?:campaigns|content|tasks|agents)/${UUID}(?:/(?:performance|plan|content|publications|strategy|tasks|activity|studio))?$`).test(path)
        || path.startsWith('/_next/') || path === '/favicon.ico');
    return {
      method,
      origin: url.origin,
      path: path.length <= 240 && (knownAPI || knownFrontend || ['/health', '/health/ready'].includes(path)) ? path : '[redacted]',
    };
  }

  return {
    classify: (url, method) => assess(url, method, true).allowed,
    allowed: request => Boolean(request) && assess(
      typeof request.url === 'function' ? request.url() : request.url,
      typeof request.method === 'function' ? request.method() : request.method,
      true,
    ).allowed,
    explain: (url, method) => assess(url, method, false),
    describe,
    get loginAttempts() { return loginAttempts; },
  };
}

/** Install before navigating or signing in; diagnostics deliberately omit payloads. */
export async function installReadOnlyGuard(context, options) {
  const policy = createReadOnlyPolicy(options);
  const blocked = [];
  const responses = [];
  const omitted = { blocked: 0, responses: 0 };
  const append = (name, value) => {
    const target = name === 'blocked' ? blocked : responses;
    if (target.length < DIAGNOSTIC_LIMIT) target.push(value);
    else omitted[name] += 1;
  };

  await context.route('**/*', async route => {
    const request = route.request();
    const url = request.url();
    const method = request.method();
    const explanation = policy.explain(url, method);
    if (!policy.classify(url, method)) {
      append('blocked', { ...policy.describe(url, method), reason: explanation.reason });
      await route.abort('blockedbyclient');
      return;
    }
    await route.continue();
  });
  context.on('response', response => {
    const request = response.request();
    append('responses', {
      ...policy.describe(request.url(), request.method()),
      status: response.status(),
    });
  });
  if (typeof context.routeWebSocket === 'function') {
    await context.routeWebSocket('**/*', async socket => {
      append('blocked', { method: 'WEBSOCKET', origin: '[redacted]', path: '[redacted]', reason: 'websocket_not_allowed' });
      await socket.close({ code: 1008, reason: 'Read-only E2E session' });
    });
  }
  return { blocked, responses, omitted, policy };
}
