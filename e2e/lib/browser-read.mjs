/** Browser-only authenticated reads; SDK errors and call logs never escape. */
const safeErrors = new WeakMap();

function safeError(code) {
  const error = new Error(code);
  safeErrors.set(error, code);
  return error;
}

/** Only codes created here may enter acceptance reports or rethrown errors. */
export function safeAcceptanceError(error) {
  return safeErrors.get(error) || 'BROWSER_ACCEPTANCE_FAILED';
}

/** Use normal browser cookies and the installed browser network guard. */
export async function readOnlyBrowserGet(page, policy, url, { timeoutMs = 20000 } = {}) {
  if (!policy.classify(url, 'GET')) throw safeError('API_READ_OUTSIDE_ALLOWLIST');
  if (!Number.isInteger(timeoutMs) || timeoutMs < 1 || timeoutMs > 45000) {
    throw safeError('API_READ_INVALID_TIMEOUT');
  }
  let result;
  try {
    result = await page.evaluate(async ({ url, timeoutMs }) => {
      const controller = new AbortController();
      const timer = setTimeout(() => controller.abort(), timeoutMs);
      try {
        let response;
        try {
          response = await fetch(url, {
            method: 'GET', credentials: 'include', mode: 'cors',
            cache: 'no-store', redirect: 'error', signal: controller.signal,
          });
        } catch {
          return { error: 'API_READ_TRANSPORT_FAILED' };
        }
        if (response.status !== 200) return { status: response.status };
        try {
          return { status: 200, data: await response.json() };
        } catch {
          return { error: 'API_READ_JSON_FAILED' };
        }
      } finally {
        clearTimeout(timer);
      }
    }, { url, timeoutMs });
  } catch {
    // Page closure, navigation, and SDK timeouts can include sensitive call logs.
    throw safeError('API_READ_TRANSPORT_FAILED');
  }
  if (result?.error === 'API_READ_JSON_FAILED') throw safeError('API_READ_JSON_FAILED');
  if (Number.isInteger(result?.status) && result.status >= 100 && result.status <= 599 && result.status !== 200) {
    throw safeError(`API_READ_HTTP_${result.status}`);
  }
  if (result?.status !== 200 || !Object.hasOwn(result, 'data')) {
    throw safeError('API_READ_TRANSPORT_FAILED');
  }
  return result.data;
}
