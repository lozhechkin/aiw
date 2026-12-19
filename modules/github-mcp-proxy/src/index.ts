import OAuthProvider, { type OAuthHelpers } from "@cloudflare/workers-oauth-provider";
import { allowedRedirect, authorize } from "./authorize.ts";
import { proxy, type ProxyEnv } from "./proxy.ts";

interface Env extends ProxyEnv {
  OAUTH_KV: KVNamespace;
  OAUTH_PROVIDER: OAuthHelpers;
  OWNER_APPROVAL_SECRET?: string;
  PUBLIC_ORIGIN: string;
}

const RESOURCE_METADATA = "/.well-known/oauth-protected-resource";

export default {
  async fetch(request: Request, env: Env, ctx: ExecutionContext): Promise<Response> {
    const url = new URL(request.url);
    if (url.origin !== env.PUBLIC_ORIGIN) return new Response(null, { status: 404 });

    try {
      const provider = new OAuthProvider<Env>({
        apiRoute: "/mcp",
        apiHandler: { fetch: (req, bindings) => proxy(req, bindings) },
        defaultHandler: { fetch: authorize },
        authorizeEndpoint: "/authorize",
        tokenEndpoint: "/oauth/token",
        clientRegistrationEndpoint: "/oauth/register",
        scopesSupported: ["mcp"],
        requiredScopes: ["mcp"],
        onError: () => undefined,
        clientRegistrationCallback({ clientMetadata }) {
          const uris = clientMetadata.redirect_uris;
          if (!Array.isArray(uris) || !uris.length || !uris.every(allowedRedirect)) {
            return { code: "invalid_redirect_uri", description: "Use an approved Google OAuth callback." };
          }
        },
        resourceMetadata: { resource: env.PUBLIC_ORIGIN + "/mcp", authorization_servers: [env.PUBLIC_ORIGIN] },
      });

      // The library publishes RFC 9728 metadata at the path-specific URL in the
      // challenge. Serve the same document at the origin-level discovery URL.
      if (url.pathname === RESOURCE_METADATA) {
        url.pathname += "/mcp";
        request = new Request(url, request);
      }
      if (url.pathname.startsWith("/mcp") && url.pathname !== "/mcp") {
        return new Response(null, { status: 404 });
      }
      return await provider.fetch(request, env, ctx);
    } catch {
      return new Response("OAuth or MCP is unavailable.", { status: 503,
        headers: { "cache-control": "no-store" } });
    }
  },
} satisfies ExportedHandler<Env>;
