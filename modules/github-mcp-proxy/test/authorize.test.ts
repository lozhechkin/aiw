import { strict as assert } from "node:assert";
import { timingSafeEqual } from "node:crypto";
import test from "node:test";
import { allowedRedirect, authorize } from "../src/authorize.ts";

const ORIGIN = "https://mcp-gh.example.com";
const CALLBACK = "https://oauth-redirect.googleusercontent.com/r/example";
const ANTIGRAVITY_CALLBACK = "https://antigravity.google/oauth-callback";
const SECRET = "synthetic-approval-secret";
const oauth = {
  async parseAuthRequest() {
    return { redirectUri: CALLBACK, codeChallengeMethod: "S256" };
  },
  async beginConsent() {
    return { handle: "opaque-cookie-bound-csrf", headers: new Headers({ "Set-Cookie": "__Host-test=a; Secure; Path=/" }) };
  },
  async approveConsent(request: Request, csrf: string) {
    assert.equal(request.headers.get("cookie"), "__Host-test=a");
    assert.equal(csrf, "opaque-cookie-bound-csrf");
    return { request: await this.parseAuthRequest(), headers: new Headers() };
  },
  async completeAuthorization() {
    return { redirectTo: CALLBACK + "?code=synthetic-code" };
  },
};

Object.defineProperty(crypto.subtle, "timingSafeEqual", {
  value(a: ArrayBuffer, b: ArrayBuffer) { return timingSafeEqual(Buffer.from(a), Buffer.from(b)); },
});

test("callback hosts are exact HTTPS Google Connected Apps endpoints", () => {
  for (const host of ["oauth-redirect", "oauth-redirect-sandbox", "oauth-redirect-test"]) {
    assert.ok(allowedRedirect(`https://${host}.googleusercontent.com/a/connector`));
  }
  for (const uri of [
    "https://example.com/r/connector",
    "https://oauth-redirect.googleusercontent.com.example.com/r/connector",
    "https://oauth-redirect.googleusercontent.com@example.com/r/connector",
    "https://someone@oauth-redirect.googleusercontent.com/r/connector",
    "http://oauth-redirect.googleusercontent.com/r/connector",
    "https://oauth-redirect.googleusercontent.com:444/r/connector",
    "https://oauth-redirect.googleusercontent.com/public/connector",
  ]) assert.equal(allowedRedirect(uri), false, uri);
});

test("foreign redirects fail before the registry or secret is consulted", async () => {
  const response = await authorize(new Request(ORIGIN + "/authorize?redirect_uri=https://example.com/r/x"), {});
  assert.equal(response.status, 403);
});

test("only the exact local Antigravity callback is accepted", async () => {
  assert.ok(allowedRedirect(ANTIGRAVITY_CALLBACK));
  for (const uri of [
    `${ANTIGRAVITY_CALLBACK}/`,
    `${ANTIGRAVITY_CALLBACK}?next=elsewhere`,
    `${ANTIGRAVITY_CALLBACK}#fragment`,
    "http://antigravity.google/oauth-callback",
    "https://antigravity.google:443/oauth-callback",
    "https://antigravity.google/oauth%2Dcallback",
    "https://antigravity.google/oauth/callback",
    "https://antigravity.google.com/oauth/callback",
    "https://antigravity.google.example.org/oauth-callback",
    "https://someone@antigravity.google/oauth-callback",
  ]) assert.equal(allowedRedirect(uri), false, uri);

  const response = await authorize(new Request(ORIGIN + "/authorize?" + new URLSearchParams({
    redirect_uri: ANTIGRAVITY_CALLBACK, code_challenge_method: "S256", code_challenge: "a".repeat(43),
  })), { OWNER_APPROVAL_SECRET: SECRET, OAUTH_PROVIDER: {
    ...oauth, async parseAuthRequest() {
      return { redirectUri: ANTIGRAVITY_CALLBACK, codeChallengeMethod: "S256" };
    },
  } });
  assert.equal(response.status, 200);
  assert.match(response.headers.get("content-security-policy") ?? "", /form-action 'self' https:\/\/antigravity\.google;/);
  assert.match(await response.text(), /Antigravity can read approved repositories/);
});

test("GET creates a CSRF-bound approval form and requires S256", async () => {
  const endpoint = ORIGIN + "/authorize?redirect_uri=" + encodeURIComponent(CALLBACK);
  const env = { OWNER_APPROVAL_SECRET: SECRET, OAUTH_PROVIDER: oauth };
  assert.equal((await authorize(new Request(endpoint), env)).status, 400);
  const response = await authorize(new Request(endpoint + "&code_challenge_method=S256&code_challenge=" + "a".repeat(43)), env);
  assert.equal(response.status, 200);
  assert.match(response.headers.get("set-cookie") ?? "", /__Host-test/);
  assert.match(response.headers.get("content-security-policy") ?? "", /frame-ancestors 'none'/);
  assert.match(response.headers.get("content-security-policy") ?? "",
    /form-action 'self' https:\/\/oauth-redirect\.googleusercontent\.com/);
  assert.equal(response.headers.get("referrer-policy"), "same-origin");
  assert.match(await response.text(), /opaque-cookie-bound-csrf/);
});

test("POST checks origin, owner secret and consent handle before redirecting", async () => {
  const form = (origin: string, secret: string, cookie = "__Host-test=a") => new Request(ORIGIN + "/authorize", {
    method: "POST", headers: { origin, cookie }, body: new URLSearchParams({
      csrf: "opaque-cookie-bound-csrf", approval: secret,
    }),
  });
  const env = { OWNER_APPROVAL_SECRET: SECRET, OAUTH_PROVIDER: oauth };
  for (const request of [form("https://outside.example", SECRET), form(ORIGIN, "wrong"), form(ORIGIN, SECRET, "missing")]) {
    assert.equal((await authorize(request, env)).status, 403);
  }
  const response = await authorize(form(ORIGIN, SECRET), env);
  assert.equal(response.status, 303);
  assert.equal(response.headers.get("location"), CALLBACK + "?code=synthetic-code");
  assert.equal(response.headers.get("cache-control"), "no-store");
});
