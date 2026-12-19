import { strict as assert } from "node:assert";
import test from "node:test";
import { TOOLS, toolCall } from "../src/policy.ts";
import { proxy } from "../src/proxy.ts";

const pat = "synthetic-credential";
const env = { GITHUB_MCP_PAT: pat, ALLOWED_GITHUB_OWNER: "Example", ALLOWED_REPOSITORIES:
  "example/allowed,example/wiki,example/wiki-private,foreign/allowed" };
const allowed = new Set(env.ALLOWED_REPOSITORIES.split(","));
const owner = "example";
const base = { owner: "EXAMPLE", repo: "Allowed" };
const write = { ...base, branch: "gemini/test-branch", path: "src/allowed.ts", message: "Add file", content: "" };
const check = (name: string, args?: object) => toolCall({ name, arguments: args }, allowed, owner);

test("only the owner's active repositories and scoped searches are admitted", () => {
  for (const repo of ["unlisted", "WIKI", "wiki-private"]) {
    assert.equal(check("get_file_contents", { ...base, repo }), undefined);
    assert.equal(check("search_issues", { query: `repo:example/${repo} search` }), undefined);
  }
  assert.equal(check("get_file_contents", { ...base, owner: "foreign" }), undefined);
  assert.equal(check("search_commits", { query: "repo:foreign/allowed test" }), undefined);
  for (const query of [
    "bug", "repo:example/allowed OR bug", "repo:example/allowed repo:example/wiki bug",
    "repo:example/allowed -repo:example/wiki", "repo:example/allowed org:outside",
    "repo:example/allowed (-repo:other/test OR bug)", '"repo:example/allowed" bug',
  ]) assert.equal(check("search_code", { query }), undefined, query);
  for (const name of ["search_code", "search_commits", "search_issues", "search_pull_requests"]) {
    assert.equal(check(name, { query: "path:src repo:example/allowed пример" })?.args.query,
      "repo:example/allowed path:src пример");
  }
  assert.equal(check("search_code", { query: "repo:example/allowed safe", owner: "foreign" }), undefined);
  assert.ok(check("get_me"));
});

test("tool allowlist is exact", () => {
  assert.deepEqual([...TOOLS].sort(), [
    "get_file_contents", "list_branches", "list_commits", "get_commit",
    "list_pull_requests", "pull_request_read", "search_code", "search_commits",
    "search_issues", "search_pull_requests", "issue_read", "list_issues", "get_me",
    "list_releases", "get_latest_release", "get_release_by_tag", "list_tags", "get_tag", "get_label",
    "create_branch", "create_or_update_file", "push_files", "create_pull_request", "add_issue_comment",
  ].sort());
  for (const name of ["merge_pull_request", "delete_file", "update_pull_request",
    "pull_request_review_write", "issue_write", "create_repository", "fork_repository"]) {
    assert.equal(check(name, base), undefined);
  }
});

test("only normalized gemini/ heads can be written or used to open PRs", () => {
  for (const branch of ["main", "master", "refs/heads/main", "feature/test", "Gemini/test",
    "gemini/", "gemini//test", "gemini/../main", "gemini/.hidden", "gemini/test.lock"]) {
    assert.equal(check("create_branch", { ...base, branch }), undefined, branch);
    assert.equal(check("create_or_update_file", { ...write, branch }), undefined, branch);
    assert.equal(check("push_files", { ...base, branch, message: "Update", files: [{ path: "a", content: "a" }] }), undefined);
    assert.equal(check("create_pull_request", { ...base, head: branch, base: "main", title: "PR" }), undefined);
  }
  assert.equal(check("create_branch", { ...base, branch: "refs/heads/gemini/test-branch" })?.args.branch, "gemini/test-branch");
  assert.equal(check("create_pull_request", { ...base, head: "Example:refs/heads/gemini/test-branch",
    base: "main", title: "Draft PR", draft: true })?.args.head, "gemini/test-branch");
  assert.equal(check("create_pull_request", { ...base, head: "foreign:gemini/test-branch",
    base: "main", title: "PR" }), undefined);
  assert.ok(check("create_or_update_file", write));
});

test("both file tools reject every protected path, traversal and symlink edits", () => {
  for (const path of [
    "", "/x", "./x", "src/../other", "x\\y", "x//y", ".git/config", "x/%2e%2e",
    ".github/workflows/test.yml", ".claude/settings.json", ".GiThOoKs/pre-commit",
    ".gitleaks.toml", ".gitignore", ".gitattributes", "AGENTS.md", "claude.md", "SPEC.md",
    "docs/agent-rules.md", "templates/a.md", "config/coordinator.yaml",
    "docs/wp55/orchestrator-prompt.md", "docs/wp55/orchestrator-routine-prompt-short.md",
    "scripts/assemble-repo", "scripts/wiki-check", "scripts", "docs", "config", "docs/wp55",
  ]) {
    assert.equal(check("create_or_update_file", { ...write, path }), undefined, path);
    assert.equal(check("push_files", { ...base, branch: write.branch, message: "Update",
      files: [{ path: "valid", content: "a" }, { path, content: "b" }] }), undefined, path);
  }
  assert.ok(check("create_or_update_file", { ...write, path: "scripts/allowed-tool" }));
  assert.equal(check("create_or_update_file", { ...write, allow_symlink_write: true }), undefined);
  assert.equal(check("create_or_update_file", { ...write, PATH: "AGENTS.md" }), undefined);
  assert.equal(check("push_files", { ...base, branch: write.branch, message: "Update",
    files: [{ path: "dir", content: "replace" }, { path: "dir/file", content: "nested" }] }), undefined);
  assert.ok(check("add_issue_comment", { ...base, issue_number: 1, body: "Comment" }));
  assert.equal(check("add_issue_comment", { ...base, issue_number: 1, reaction: "+1" }), undefined);
});

function request(name: string, arguments_: object) {
  return new Request("https://mcp-gh.example.com/mcp", {
    method: "POST",
    body: JSON.stringify({ jsonrpc: "2.0", id: 5, method: "tools/call", params: {
      name, arguments: arguments_,
    } }),
  });
}

test("forbidden writes never reach either GitHub endpoint", async () => {
  const never = async () => { assert.fail("request left the gateway"); };
  for (const [name, args] of [
    ["merge_pull_request", base],
    ["create_or_update_file", { ...write, branch: "main" }],
    ["push_files", { ...base, branch: write.branch, message: "Update",
      files: [{ path: ".github/workflows/test.yml", content: "blocked" }] }],
    ["create_or_update_file", { ...write, path: "../outside" }],
  ] as const) {
    const response = await proxy(request(name, args), env, never);
    assert.equal((await response.json()).error.code, -32001);
  }
});

test("allowed write goes to upstream only after verifying the Git tree", async () => {
  const sha = "a".repeat(40);
  for (const mode of ["100644", "120000", "040000", "missing-sha"]) {
    let calls = 0;
    const upstream = async (target: RequestInfo | URL, init?: RequestInit) => {
      const url = new URL(String(target));
      assert.equal(new Headers(init?.headers).get("authorization"), `Bearer ${pat}`);
      calls++;
      if (url.pathname.includes("/branches/")) {
        assert.match(url.pathname, /gemini%2Ftest-branch$/);
        return Response.json({ name: write.branch, commit: { sha, commit: { tree: { sha } } } });
      }
      if (url.pathname.includes("/git/trees/")) {
        assert.equal(url.searchParams.get("recursive"), "1");
        return Response.json({ truncated: false, tree: [{ path: "src", mode: "040000" }, { path: write.path, mode: mode === "missing-sha" ? "100644" : mode, sha }] });
      }
      assert.equal(url.href, "https://api.github.com/graphql");
      assert.equal(mode, "100644");
      const { input } = JSON.parse(String(init?.body)).variables;
      assert.equal(input.branch.refName, "gemini/test-branch");
      assert.equal(input.expectedHeadOid, sha);
      assert.deepEqual(input.fileChanges, { additions: [{ path: write.path, contents: "" }] });
      return Response.json({ data: { createCommitOnBranch: { commit: {
        oid: "c".repeat(40), url: "https://github.com/example/allowed/commit/abc",
      } } } });
    };
    const response = await proxy(request("create_or_update_file", { ...write, branch: "refs/heads/gemini/test-branch",
      sha: mode === "missing-sha" ? undefined : sha }), env, upstream);
    const payload = await response.json();
    assert.equal(calls, mode === "100644" ? 3 : 2);
    assert.equal(payload.error?.code, mode === "100644" ? undefined : -32001);
    if (mode === "100644") {
      assert.deepEqual(payload.result.structuredContent, {
        oid: "c".repeat(40), url: "https://github.com/example/allowed/commit/abc",
      });
    }
  }
});

test("concurrent batch cannot overwrite a directory created by another commit", async () => {
  const branchHead = "a".repeat(40);
  const treeSha = "b".repeat(40);
  const newHead = "c".repeat(40);
  let liveHead = branchHead;
  const results: string[] = [];
  let lookupCount = 0;
  let continueLookups!: () => void;
  const bothLookups = new Promise<void>((resolve) => { continueLookups = resolve; });
  const upstream = async (target: RequestInfo | URL, init?: RequestInit) => {
    const url = new URL(String(target));
    if (url.pathname.includes("/branches/")) {
      const observed = liveHead;
      lookupCount++;
      if (lookupCount === 2) continueLookups();
      await bothLookups;
      return Response.json({ name: write.branch, commit: { sha: observed, commit: { tree: { sha: treeSha } } } });
    }
    if (url.pathname.includes("/git/trees/")) return Response.json({ truncated: false, tree: [] });
    assert.equal(url.href, "https://api.github.com/graphql");
    const { input } = JSON.parse(String(init?.body)).variables;
    assert.equal(input.expectedHeadOid, branchHead);
    if (input.expectedHeadOid !== liveHead) return Response.json({ errors: [{ message: "stale head" }] });
    liveHead = newHead;
    results.push(input.fileChanges.additions[0].path);
    return Response.json({ data: { createCommitOnBranch: { commit: {
      oid: newHead, url: "https://github.com/example/allowed/commit/new",
    } } } });
  };
  const writes = ["dir/file", "dir"].map((path) => proxy(request("push_files",
    { ...base, branch: write.branch, message: "Update", files: [{ path, content: "value" }] }), env, upstream));
  const responses = await Promise.all(writes);
  const payloads = await Promise.all(responses.map((response) => response.json()));
  assert.equal(results.length, 1);
  assert.equal(payloads.filter((message) => message.error?.code === -32002).length, 1);
});

test("PR opens only for a complete compare without deletions or protected changes", async () => {
  const args = { ...base, head: "gemini/test-branch", base: "main", title: "Draft", draft: true };
  for (const file of [
    { filename: "src/allowed.ts", status: "added" },
    { filename: "src/allowed.ts", status: "removed" },
    { filename: "src/x", previous_filename: "AGENTS.md", status: "renamed" },
    { filename: ".github/workflows/test.yml", status: "modified" },
  ]) {
    const response = await proxy(request("create_pull_request", args), env, async (target, init) => {
      const url = new URL(String(target));
      if (url.hostname === "api.github.com") {
        assert.match(url.pathname, /compare\/main\.\.\.gemini%2Ftest-branch$/);
        return Response.json({ files: [file] });
      }
      assert.equal(file.status, "added");
      assert.equal(JSON.parse(String(init?.body)).params.arguments.draft, true);
      return Response.json({ result: { content: [] } });
    });
    assert.equal((await response.json()).error?.code, file.status === "added" ? undefined : -32001);
  }
});
