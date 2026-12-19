import { object, READ_TOOLS, TOOLS, toolCall, type JsonObject, type ToolCall } from "./policy.ts";
import { commitFiles, verifyWrite } from "./github.ts";

const UPSTREAM = "https://api.githubcopilot.com/mcp/";
const TOOLSETS = "repos,pull_requests,issues,context";
const MAX_REQUEST_BYTES = 128 * 1024;
const MAX_RESPONSE_BYTES = 4 * 1024 * 1024;
const FORWARD_REQUEST = [
  "content-type", "accept", "mcp-session-id", "mcp-protocol-version", "last-event-id",
];
const FORWARD_RESPONSE = [
  "content-type", "mcp-session-id", "mcp-protocol-version", "retry-after",
];

const FILE_TOOLS = new Set(["create_or_update_file", "push_files"]);
const COMMIT_SCHEMA = {
  type: "object",
  properties: { oid: { type: "string" }, url: { type: "string" } },
  required: ["oid", "url"],
  additionalProperties: false,
};
const MCP_METHODS = new Set([
  "initialize", "ping", "tools/list", "notifications/initialized", "notifications/cancelled",
]);

export interface ProxyEnv {
  GITHUB_MCP_PAT?: string;
  ALLOWED_REPOSITORIES: string;
  ALLOWED_GITHUB_OWNER: string;
}

function rpcError(id: unknown, code: number, message: string): Response {
  return Response.json({ jsonrpc: "2.0", id: typeof id === "string" || typeof id === "number" ? id : null,
    error: { code, message } }, { headers: { "cache-control": "no-store" } });
}

async function boundedText(body: ReadableStream<Uint8Array> | null, limit: number): Promise<string> {
  const reader = body?.getReader();
  if (!reader) throw new Error("Missing body");
  const decoder = new TextDecoder("utf-8", { fatal: true, ignoreBOM: false });
  const parts: string[] = [];
  let length = 0;
  try {
    for (;;) {
      const { value, done } = await reader.read();
      if (done) return parts.join("") + decoder.decode();
      length += value.byteLength;
      if (length > limit) throw new Error("Body exceeds limit");
      parts.push(decoder.decode(value, { stream: true }));
    }
  } catch (error) {
    await reader.cancel().catch(() => undefined);
    throw error;
  } finally {
    reader.releaseLock();
  }
}

function copyHeaders(source: Headers, permitted: string[]): Headers {
  const headers = new Headers();
  for (const name of permitted) {
    const value = source.get(name);
    if (value !== null) headers.set(name, value);
  }
  return headers;
}

function resourceText(value: unknown): unknown {
  const entry = object(value);
  if (entry?.type !== "resource") return value;
  const resource = object(entry.resource);
  if (!resource) return value;
  const uri = `URI: ${typeof resource.uri === "string" ? resource.uri : "(unknown)"}\n\n`;
  if (typeof resource.text === "string") return { type: "text", text: uri + resource.text };
  if (typeof resource.blob !== "string") return value;
  const data = resource.blob.replace(/\s/g, "");
  const bytes = Math.floor(data.replace(/=+$/, "").length * 6 / 8);
  const mime = typeof resource.mimeType === "string" ? resource.mimeType : "application/octet-stream";
  return { type: "text", text: `${uri}Binary resource (${mime}, ${bytes} bytes)` };
}

export function rewriteJson(value: unknown): unknown {
  const envelope = object(value);
  const result = object(envelope?.result);
  if (!envelope || !result) return value;
  const updated = { ...result };
  if (Array.isArray(result.content)) updated.content = result.content.map(resourceText);
  const structured = object(result.structuredContent);
  if (structured && Array.isArray(structured.content)) {
    updated.structuredContent = { ...structured, content: structured.content.map(resourceText) };
  }
  if (Array.isArray(result.tools)) {
    updated.tools = result.tools.flatMap((tool) => {
      const item = object(tool);
      const name = item?.name;
      if (!item || typeof name !== "string" || !TOOLS.has(name)) return [];
      const readOnly = READ_TOOLS.has(name);
      const toolWithHints = {
        ...item,
        annotations: {
          ...object(item.annotations),
          readOnlyHint: readOnly,
          destructiveHint: !readOnly,
          idempotentHint: readOnly,
          openWorldHint: !readOnly,
        },
      };
      return [FILE_TOOLS.has(name) ? { ...toolWithHints, outputSchema: COMMIT_SCHEMA } : toolWithHints];
    });
  }
  return { ...envelope, result: updated };
}

export function rewriteSse(): TransformStream<Uint8Array, Uint8Array> {
  const decoder = new TextDecoder();
  const encoder = new TextEncoder();
  let remainder = "";
  let lines: string[] = [];
  let eventLength = 0;

  function emitEvent(controller: TransformStreamDefaultController<Uint8Array>, separated: boolean) {
    const data = lines.filter((line) => /^data(?::|$)/.test(line));
    if (data.length) {
      try {
        const input = JSON.parse(data.map((line) => line.replace(/^data(?:: ?)?/, "")).join("\n"));
        const rewritten = rewriteJson(input);
        // Keep id, event, retry and comments, including their original relative order.
        if (rewritten !== input) {
          let inserted = false;
          lines = lines.flatMap((line) => {
            if (!/^data(?::|$)/.test(line)) return [line];
            if (inserted) return [];
            inserted = true;
            return ["data: " + JSON.stringify(rewritten)];
          });
        }
      } catch {
        // SSE can carry non-JSON application events.
      }
    }
    const output = lines.map((line) => line + "\n").join("") + (separated ? "\n" : "");
    if (output) controller.enqueue(encoder.encode(output));
    lines = [];
    eventLength = 0;
  }

  function consume(chunk: string, controller: TransformStreamDefaultController<Uint8Array>, final = false) {
    const input = remainder + chunk;
    let start = 0;
    const lineBreak = /\r\n|\r|\n/g;
    for (const match of input.matchAll(lineBreak)) {
      if (!final && match[0] === "\r" && match.index === input.length - 1) break;
      const line = input.slice(start, match.index);
      start = match.index + match[0].length;
      if (!line) {
        emitEvent(controller, true);
      } else {
        if (line.startsWith(":") && lines.length === 0) {
          controller.enqueue(encoder.encode(line + "\n"));
        } else {
          eventLength += line.length + 1;
          if (eventLength > MAX_RESPONSE_BYTES) throw new Error("SSE event exceeds limit");
          lines.push(line);
        }
      }
    }
    remainder = input.slice(start);
    if (remainder.length + eventLength > MAX_RESPONSE_BYTES) throw new Error("SSE event exceeds limit");
  }

  return new TransformStream({
    transform(chunk, controller) { consume(decoder.decode(chunk, { stream: true }), controller); },
    flush(controller) {
      consume(decoder.decode(), controller, true);
      if (remainder) lines.push(remainder);
      if (lines.length) emitEvent(controller, false);
    },
  });
}

export async function proxy(request: Request, env: ProxyEnv, upstream: typeof fetch = fetch): Promise<Response> {
  if (!["POST", "GET", "DELETE"].includes(request.method)) {
    return new Response(null, { status: 405, headers: { allow: "POST, GET, DELETE" } });
  }
  if (!env.GITHUB_MCP_PAT) {
    return new Response("GitHub MCP is pending owner setup.", { status: 503,
      headers: { "cache-control": "no-store" } });
  }
  let body: string | undefined;
  let requestId: unknown;
  let check: ToolCall["check"];
  if (request.method === "POST") {
    const repositories = new Set((env.ALLOWED_REPOSITORIES ?? "").toLowerCase().split(",").filter(Boolean));
    let message: JsonObject | undefined;
    try {
      body = await boundedText(request.body, MAX_REQUEST_BYTES);
      message = object(JSON.parse(body));
    } catch {
      return rpcError(null, -32700, "Invalid JSON request");
    }
    if (!message || message.jsonrpc !== "2.0" || typeof message.method !== "string") {
      return rpcError(message?.id, -32600, "Invalid MCP request");
    }
    const params = object(message.params);
    const call = message.method === "tools/call" ? toolCall(params, repositories, env.ALLOWED_GITHUB_OWNER ?? "") : undefined;
    if (!call && !MCP_METHODS.has(message.method)) {
      return rpcError(message.id, -32001, "Method, tool, repository, branch or path is outside the configured access");
    }
    const id = typeof message.id === "string" || typeof message.id === "number" ? message.id : undefined;
    const allowedParams = call ? { name: call.name, arguments: call.args, _meta: params?._meta } : params;
    body = JSON.stringify({ jsonrpc: "2.0", method: message.method, id, params: allowedParams });
    requestId = id;
    check = call?.check;
  }

  const headers = copyHeaders(request.headers, FORWARD_REQUEST);
  const authorization = `Bearer ${env.GITHUB_MCP_PAT}`;
  headers.set("authorization", authorization);
  headers.set("x-mcp-toolsets", TOOLSETS);
  if (body !== undefined) headers.set("content-type", "application/json");

  try {
    if (check) {
      const verified = await verifyWrite(check, authorization, upstream, boundedText);
      if (!verified) return rpcError(requestId, -32001, "Cannot verify the PR or permitted file changes");
      if (check.files && verified.head) {
        const commit = await commitFiles(check, verified.head, authorization, upstream, boundedText);
        if (!commit) return rpcError(requestId, -32002, "GitHub did not accept the commit on the checked branch head");
        return Response.json({ jsonrpc: "2.0", id: requestId ?? null, result: { structuredContent: commit, content: [
          { type: "text", text: JSON.stringify(commit) },
        ] } }, { headers: { "cache-control": "no-store" } });
      }
    }
    const response = await upstream(UPSTREAM, { method: request.method, headers, body, redirect: "error" });
    if (response.status === 401 || response.status === 403) {
      await response.body?.cancel();
      return new Response("GitHub MCP rejected the upstream credential.", { status: 502,
        headers: { "cache-control": "no-store" } });
    }
    const resultHeaders = copyHeaders(response.headers, FORWARD_RESPONSE);
    resultHeaders.set("cache-control", "no-store");
    const { status, body: resultBody } = response;
    const type = (resultHeaders.get("content-type") ?? "").split(";")[0].trim().toLowerCase();
    if (resultBody && type === "application/json") {
      const value = JSON.parse(await boundedText(resultBody, MAX_RESPONSE_BYTES));
      return Response.json(rewriteJson(value), { status, headers: resultHeaders });
    }
    const output = resultBody && type === "text/event-stream"
      ? resultBody.pipeThrough(rewriteSse()) : resultBody;
    return new Response(output, { status, headers: resultHeaders });
  } catch {
    return new Response("GitHub MCP is unavailable.", { status: 502,
      headers: { "cache-control": "no-store" } });
  }
}
