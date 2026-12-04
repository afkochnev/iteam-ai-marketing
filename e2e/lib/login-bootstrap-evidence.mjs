/** Validate this dedicated scenario's single unauthenticated boot and normal login. */
export function assertExpectedLoginBootstrap(responses) {
  if (!Array.isArray(responses) || responses.some(row => !row || typeof row.path !== 'string'
    || !['GET', 'POST'].includes(row.method) || !Number.isInteger(row.status)
    || row.status < 200 || row.status > 599)) throw Error('INVALID_BOOTSTRAP_HTTP_EVIDENCE');
  const login = responses.map((row, index) => ({ ...row, index }))
    .filter(row => row.path === '/api/v1/auth/login' && row.method === 'POST');
  if (login.length !== 1 || login[0].status !== 200) throw Error('EXACT_SUCCESSFUL_LOGIN_REQUIRED');
  const denied = responses.map((row, index) => ({ ...row, index })).filter(row => row.status >= 400);
  if (denied.length !== 1 || denied[0].method !== 'GET' || denied[0].path !== '/api/v1/auth/me'
    || denied[0].status !== 401 || denied[0].index >= login[0].index) throw Error('UNEXPECTED_HTTP_FAILURE');
  return { unauthenticated_bootstrap_401: 1, successful_login: 1, unexpected_http_errors: 0 };
}
