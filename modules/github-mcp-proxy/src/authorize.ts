import type { OAuthHelpers } from "@cloudflare/workers-oauth-provider";

const LOCAL_ANTIGRAVITY_CALLBACK = "https://antigravity.google/oauth-callback";
const CALLBACK_HOSTS = new Set([
  "oauth-redirect.googleusercontent.com",
  "oauth-redirect-sandbox.googleusercontent.com",
  "oauth-redirect-test.googleusercontent.com",
]);

export function allowedRedirect(value: unknown): boolean {
  if (value === LOCAL_ANTIGRAVITY_CALLBACK) return true;
  if (typeof value !== "string" || value !== value.trim() || /[\\\x00-\x20]/.test(value)) return false;
  try {
    const url = new URL(value);
    return url.protocol === "https:" && CALLBACK_HOSTS.has(url.hostname)
      && !url.port && !url.username && !url.password && !url.hash && /^\/[ar]\/.+/.test(url.pathname);
  } catch {
    return false;
  }
}

function escapeHtml(text: string): string {
  const entities: Record<string, string> = { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" };
  return text.replace(/[&<>"']/g, (c) => entities[c]);
}

function secureHeaders(base?: Headers): Headers {
  const headers = new Headers(base);
  headers.set("cache-control", "no-store");
  headers.set("content-security-policy", "default-src 'none'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'");
  headers.set("referrer-policy", "no-referrer");
  headers.set("x-content-type-options", "nosniff");
  return headers;
}

function reject(message: string, status = 403): Response {
  return new Response(message, { status, headers: secureHeaders() });
}

async function approved(expected: string, candidate: unknown): Promise<boolean> {
  if (typeof candidate !== "string" || candidate.length > 128) return false;
  const encoder = new TextEncoder();
  const [a, b] = await Promise.all([expected, candidate].map(
    (value) => crypto.subtle.digest("SHA-256", encoder.encode(value)),
  ));
  return crypto.subtle.timingSafeEqual(a, b);
}

interface AuthorizationEnv {
  OAUTH_PROVIDER: OAuthHelpers;
  OWNER_APPROVAL_SECRET?: string;
}

export async function authorize(request: Request, env: AuthorizationEnv): Promise<Response> {
  const url = new URL(request.url);
  if (url.pathname !== "/authorize") return reject("Not found", 404);

  if (request.method === "GET") {
    const redirects = url.searchParams.getAll("redirect_uri");
    if (redirects.length !== 1 || !allowedRedirect(redirects[0])) return reject("Redirect URI is not allowed.");
    if (url.searchParams.get("code_challenge_method") !== "S256"
      || !/^[A-Za-z0-9_-]{43}$/.test(url.searchParams.get("code_challenge") ?? "")) {
      return reject("PKCE S256 is required.", 400);
    }
    if (!env.OWNER_APPROVAL_SECRET) return reject("Owner approval is unavailable.", 503);

    try {
      const auth = await env.OAUTH_PROVIDER.parseAuthRequest(request);
      const consent = await env.OAUTH_PROVIDER.beginConsent(auth);
      const headers = secureHeaders(consent.headers);
      headers.set("content-type", "text/html; charset=utf-8");
      headers.set("referrer-policy", "same-origin");
      const callbackOrigin = new URL(auth.redirectUri).origin;
      headers.set("content-security-policy",
        `default-src 'none'; form-action 'self' ${callbackOrigin}; base-uri 'none'; frame-ancestors 'none'`);
      const host = escapeHtml(new URL(auth.redirectUri).hostname);
      const client = auth.redirectUri === LOCAL_ANTIGRAVITY_CALLBACK ? "Antigravity" : "Gemini";
      const handle = escapeHtml(consent.handle);
      return new Response(`<!doctype html>
<html lang="en"><meta charset="utf-8"><title>GitHub MCP access</title>
<h1>Approve GitHub MCP Branch-PR access</h1>
<p>${client} can read approved repositories, write files in gemini/ branches, open pull requests, and comment on issues and pull requests.</p>
<p>OAuth callback: ${host}</p>
<form method="post" action="/authorize">
<input type="hidden" name="csrf" value="${handle}">
<label>Owner approval secret <input name="approval" type="password" required autocomplete="off"></label>
<button type="submit">Approve</button>
</form></html>`, { headers });
    } catch {
      return reject("Invalid OAuth authorization request.", 400);
    }
  }
  if (request.method !== "POST") {
    const headers = secureHeaders();
    headers.set("allow", "GET, POST");
    return new Response(null, { status: 405, headers });
  }
  if (request.headers.get("origin") !== url.origin) return reject("Invalid approval origin.");
  if (!env.OWNER_APPROVAL_SECRET) return reject("Owner approval is unavailable.", 503);
  if (request.headers.get("content-type")?.split(";")[0] !== "application/x-www-form-urlencoded") {
    return reject("Invalid approval form.", 400);
  }
  try {
    // Limit the form independently of Content-Length, which is supplied by the caller.
    const reader = request.body?.getReader();
    if (!reader) return reject("Invalid approval form.", 400);
    const decoder = new TextDecoder("utf-8", { fatal: true, ignoreBOM: false });
    let text = "";
    let size = 0;
    for (;;) {
      const { value, done } = await reader.read();
      if (done) break;
      size += value.byteLength;
      if (size > 4096) {
        await reader.cancel();
        return reject("Invalid approval form.", 400);
      }
      text += decoder.decode(value, { stream: true });
    }
    const form = new URLSearchParams(text + decoder.decode());
    const csrf = form.get("csrf");
    if (!csrf || form.getAll("csrf").length !== 1 || form.getAll("approval").length !== 1
      || !await approved(env.OWNER_APPROVAL_SECRET, form.get("approval"))) return reject("Approval failed.");

    const consent = await env.OAUTH_PROVIDER.approveConsent(request, csrf);
    if (!allowedRedirect(consent.request.redirectUri) || consent.request.codeChallengeMethod !== "S256") {
      return reject("Invalid OAuth authorization request.");
    }
    const { redirectTo } = await env.OAUTH_PROVIDER.completeAuthorization({
      request: consent.request, userId: "owner", metadata: {}, scope: ["mcp"], props: {},
    });
    const headers = secureHeaders(consent.headers);
    headers.set("location", redirectTo);
    return new Response(null, { status: 303, headers });
  } catch {
    return reject("Approval failed.");
  }
}
