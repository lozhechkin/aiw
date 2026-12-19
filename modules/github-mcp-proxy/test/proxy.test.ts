import { strict as assert } from "node:assert";
import test from "node:test";
import { proxy, rewriteJson, rewriteSse } from "../src/proxy.ts";

const env = { GITHUB_MCP_PAT: "synthetic-credential", ALLOWED_GITHUB_OWNER: "example", ALLOWED_REPOSITORIES: "example/allowed" };
const resource = { type: "resource", resource: { uri: "git://sample", text: "строка" } };
const message = { jsonrpc: "2.0", id: 1, result: { content: [resource] } };
const converted = { type: "text", text: "URI: git://sample\n\nстрока" };

function rpc(name: string, args: object): Request {
  return new Request("https://mcp-gh.example.com/mcp", {
    method: "POST",
    headers: {
      authorization: "Bearer client-only", "x-mcp-readonly": "false", "x-mcp-toolsets": "all",
      "mcp-session-id": "s1", "mcp-protocol-version": "2025-06-18", cookie: "private=1",
    },
    body: JSON.stringify({ jsonrpc: "2.0", id: 7, method: "tools/call", params: { name, arguments: args } }),
  });
}

test("unpacks text resources and reports only binary metadata", () => {
  const blob = { type: "resource", resource: { uri: "git://bin", mimeType: "image/png", blob: "aGVsbG8=" } };
  const existing = { type: "text", text: "already text" };
  const result = rewriteJson({ result: { content: [resource, blob, existing] } });
  const expected = [
    converted, { type: "text", text: "URI: git://bin\n\nBinary resource (image/png, 5 bytes)" }, existing,
  ];
  assert.deepEqual(result, { result: { content: expected } });
  assert.deepEqual(rewriteJson({ result: { structuredContent: { content: [blob], count: 1 } } }),
    { result: { structuredContent: { content: [expected[1]], count: 1 } } });
});

test("reassembles fragmented CRLF SSE and UTF-8 while retaining event metadata", async () => {
  const source = `: keepalive\r\nid: 7\r\nevent: message\r\ndata: {\r\ndata: ${JSON.stringify(message).slice(1)}\r\n\r\ndata: done\r\r`;
  const stream = new ReadableStream({
    start(controller) {
      for (const byte of new TextEncoder().encode(source)) controller.enqueue(Uint8Array.of(byte));
      controller.close();
    },
  });
  const result = await new Response(stream.pipeThrough(rewriteSse())).text();
  assert.equal(result, `: keepalive\nid: 7\nevent: message\ndata: ${JSON.stringify({
    ...message, result: { content: [converted] },
  })}\n\ndata: done\n\n`);
});

test("SSE delivers its first event while the upstream stream is still open", async () => {
  let sender!: ReadableStreamDefaultController<Uint8Array>;
  const stream = new ReadableStream<Uint8Array>({ start(controller) { sender = controller; } });
  const reader = stream.pipeThrough(rewriteSse()).getReader();
  sender.enqueue(new TextEncoder().encode(`data: ${JSON.stringify(message)}\n\n`));
  const result = await reader.read();
  assert.match(new TextDecoder().decode(result.value), /git:\/\/sample/);
  sender.close();
  assert.equal((await reader.read()).done, true);
});

const readNames = [
  "get_file_contents", "list_branches", "list_commits", "get_commit", "list_pull_requests",
  "pull_request_read", "search_code", "search_commits", "search_issues", "search_pull_requests",
  "issue_read", "list_issues", "get_me", "list_releases", "get_latest_release", "get_release_by_tag",
  "list_tags", "get_tag", "get_label",
];
const writeNames = ["create_branch", "create_or_update_file", "push_files", "create_pull_request", "add_issue_comment"];
const readHints = { readOnlyHint: true, destructiveHint: false, idempotentHint: true, openWorldHint: false };
const writeHints = { readOnlyHint: false, destructiveHint: true, idempotentHint: false, openWorldHint: true };

for (const contentType of ["application/json", "text/event-stream"]) {
  test(`tools/list normalizes all 24 permitted tools in ${contentType}`, async () => {
    const request = new Request("https://mcp-gh.example.com/mcp", {
      method: "POST",
      body: JSON.stringify({ jsonrpc: "2.0", id: 8, method: "tools/list" }),
    });
    const response = await proxy(request, env, async () => {
      const tools = [
        ...readNames.map((name) => ({ name, annotations: { title: `Чтение: ${name}`, readOnlyHint: true } })),
        ...writeNames.map((name) => name === "push_files" ? { name } : { name, annotations: readHints }),
        { name: "merge_pull_request", annotations: readHints },
        { name: "delete_file" },
      ];
      const result = { jsonrpc: "2.0", id: 8, result: { tools, nextCursor: "next" } };
      if (contentType === "application/json") return Response.json(result);

      const event = new TextEncoder().encode(`event: message\r\ndata: {\r\ndata: ${JSON.stringify(result).slice(1)}\r\n\r\n`);
      const chunks = new ReadableStream({
        start(controller) {
          for (let offset = 0; offset < event.length; offset += 7) controller.enqueue(event.subarray(offset, offset + 7));
          controller.close();
        },
      });
      return new Response(chunks, { headers: { "content-type": contentType } });
    });

    assert.equal(response.status, 200);
    assert.equal(response.headers.get("content-type"), contentType);
    const result = contentType === "application/json"
      ? await response.json()
      : JSON.parse((await response.text()).split("\n").find((line) => line.startsWith("data: "))!.slice(6));
    assert.equal(result.id, 8);
    assert.equal(result.result.nextCursor, "next");
    assert.deepEqual(result.result.tools.map((tool: { name: string }) => tool.name), [...readNames, ...writeNames]);
    for (const [i, name] of readNames.entries()) {
      assert.deepEqual(result.result.tools[i].annotations, { title: `Чтение: ${name}`, ...readHints }, name);
    }
    for (const [i, name] of writeNames.entries()) {
      assert.deepEqual(result.result.tools[readNames.length + i].annotations, writeHints, name);
    }
  });
}

test("replaces client headers with the owner PAT and configured toolsets", async () => {
  const response = await proxy(rpc("get_file_contents", { owner: "Example", repo: "Allowed", path: "README.md" }), env,
    async (url, init) => {
      assert.equal(url, "https://api.githubcopilot.com/mcp/");
      const headers = new Headers(init?.headers);
      assert.equal(headers.get("authorization"), "Bearer synthetic-credential");
      assert.equal(headers.get("x-mcp-readonly"), null);
      assert.equal(headers.get("x-mcp-toolsets"), "repos,pull_requests,issues,context");
      assert.equal(headers.get("mcp-session-id"), "s1");
      assert.equal(headers.get("mcp-protocol-version"), "2025-06-18");
      assert.equal(headers.get("cookie"), null);
      assert.equal(init?.redirect, "error");
      return Response.json(message, { headers: { "mcp-session-id": "s2", "set-cookie": "ignore=1" } });
    });
  assert.deepEqual(await response.json(), { ...message, result: { content: [converted] } });
  assert.equal(response.headers.get("mcp-session-id"), "s2");
  assert.equal(response.headers.get("set-cookie"), null);
  assert.equal(response.headers.get("cache-control"), "no-store");
});

test("rejects unapproved repositories, unscoped searches, disallowed writes and unsafe locators locally", async () => {
  const deny = async () => { assert.fail("request left the gateway"); };
  for (const [name, args] of [
    ["get_file_contents", { owner: "Example", repo: "public" }],
    ["get_file_contents", { owner: "Other", repo: "Allowed" }],
    ["get_file_contents", { owner: "Example", repo: "Allowed", path: "a/%2e%2e" }],
    ["get_file_contents", { owner: "Example", repo: "Allowed", path: "../outside" }],
    ["get_commit", { owner: "Example", repo: "Allowed", Repo: "outside" }],
    ["get_file_contents", { owner: "Example", repo: "Allowed", Path: "../outside" }],
    ["get_file_contents", { owner: "Example", repo: "Allowed", ſha: "../outside" }],
    ["search_code", { query: "repo:example/public" }],
    ["create_or_update_file", { owner: "Example", repo: "Allowed" }],
  ] as const) {
    const response = await proxy(rpc(name, args), env, deny);
    assert.equal((await response.json()).error.code, -32001);
  }
  const advertised = rewriteJson({ result: { tools: [
    { name: "get_file_contents" }, { name: "search_code" },
    { name: "create_or_update_file", outputSchema: { type: "object", required: ["content"] } },
    { name: "push_files" }, { name: "merge_pull_request" }, { name: "delete_file" }, { name: "issue_write" },
  ] } }) as { result: { tools: Array<{ name: string; outputSchema?: { required: string[] } }> } };
  assert.deepEqual(advertised.result.tools.map((tool) => tool.name),
    ["get_file_contents", "search_code", "create_or_update_file", "push_files"]);
  for (const tool of advertised.result.tools.slice(2)) assert.deepEqual(tool.outputSchema?.required, ["oid", "url"]);
});

test("forwards GET and DELETE with the session ID and reconnection cursor", async () => {
  for (const method of ["GET", "DELETE"]) {
    const request = new Request("https://mcp-gh.example.com/mcp", {
      method, headers: { "mcp-session-id": "session", "last-event-id": "event" },
    });
    const result = await proxy(request, env, async (_url, init) => {
      assert.equal(init?.method, method);
      assert.equal(init?.body, undefined);
      assert.equal(new Headers(init?.headers).get("last-event-id"), "event");
      assert.equal(new Headers(init?.headers).get("mcp-session-id"), "session");
      return new Response(null, { status: 204 });
    });
    assert.equal(result.status, 204);
  }
});

test("missing PAT fails closed and upstream auth errors cannot trigger Gemini OAuth", async () => {
  const request = new Request("https://mcp-gh.example.com/mcp");
  assert.equal((await proxy(request, { ALLOWED_GITHUB_OWNER: "example", ALLOWED_REPOSITORIES: "" }, async () => {
    assert.fail("request left gateway without a PAT");
  })).status, 503);
  const denied = await proxy(request, env, async () => new Response("sensitive upstream message", {
    status: 401, headers: { "www-authenticate": "upstream challenge" },
  }));
  assert.equal(denied.status, 502);
  assert.equal(denied.headers.get("www-authenticate"), null);
  assert.doesNotMatch(await denied.text(), /sensitive/);
});
