const API = 'https://api.github.com';
const tokens = new WeakMap();
const encoder = new TextEncoder();
const REFRESH_MARGIN_MS = 60_000;

export function githubAppConfigured(env) {
  return /^\d+$/.test(env.GITHUB_APP_ID ?? '')
    && /^\d+$/.test(env.GITHUB_APP_INSTALLATION_ID ?? '')
    && typeof env.GITHUB_APP_PRIVATE_KEY === 'string'
    && env.GITHUB_APP_PRIVATE_KEY.trim() !== '';
}

function base64Url(bytes) {
  return btoa(String.fromCharCode(...bytes)).replace(/=/g, '').replace(/\+/g, '-').replace(/\//g, '_');
}

async function appJwt(env, now) {
  const pem = env.GITHUB_APP_PRIVATE_KEY.trim();
  const match = /^-{5}BEGIN PRIVATE KEY-{5}\s+([A-Za-z0-9+/=\s]+)-{5}END PRIVATE KEY-{5}$/.exec(pem);
  if (!match) throw new Error('github_app_key');
  const bytes = Uint8Array.from(atob(match[1].replace(/\s/g, '')), char => char.charCodeAt(0));
  const algorithm = 'RSASSA-PKCS1-v1_5';
  const key = await crypto.subtle.importKey('pkcs8', bytes, { name: algorithm, hash: 'SHA-256' }, false, ['sign']);
  const seconds = Math.floor(now / 1000);
  const claims = { iat: seconds - 60, exp: seconds + 480, iss: env.GITHUB_APP_ID };
  const message = [JSON.stringify({ alg: 'RS256', typ: 'JWT' }), JSON.stringify(claims)]
    .map(value => base64Url(encoder.encode(value))).join('.');
  const signature = await crypto.subtle.sign(algorithm, key, encoder.encode(message));
  return message + '.' + base64Url(new Uint8Array(signature));
}

export async function repositoryToken(env, fetchFn, budget, repository) {
  if (!githubAppConfigured(env) || !/^[A-Za-z0-9_.-]+$/.test(repository)) {
    throw new Error('github_app_config');
  }
  let cache = tokens.get(env);
  if (!cache) {
    cache = new Map();
    tokens.set(env, cache);
  }
  const now = Date.now();
  const cached = cache.get(repository);
  if (cached?.expiresAt > now + REFRESH_MARGIN_MS) return cached.token;

  const jwt = await appJwt(env, now);
  const result = await fetchFn(API + '/app/installations/' + env.GITHUB_APP_INSTALLATION_ID + '/access_tokens', {
    method: 'POST',
    headers: {
      authorization: 'Bearer ' + jwt,
      accept: 'application/vnd.github+json',
      'content-type': 'application/json',
      'user-agent': 'aiworkspace-telegram',
    },
    body: JSON.stringify({ repositories: [repository], permissions: { contents: 'read' } }),
    redirect: 'error',
    signal: AbortSignal.timeout(budget.step()),
  });
  if (!result.ok) throw new Error('github_app_token');
  const { token, expires_at: expires } = await result.json();
  const expiresAt = Date.parse(expires);
  if (typeof token !== 'string' || !token || !(expiresAt > Date.now())) throw new Error('github_app_token');
  cache.set(repository, { token, expiresAt });
  return token;
}
