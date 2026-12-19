import { object, writablePath, type ToolCall } from "./policy.ts";

const GITHUB = "https://api.github.com";
const SHA = /^[a-f0-9]{40}$/i;
const MAX_CHECK_BYTES = 4 * 1024 * 1024;
type Write = NonNullable<ToolCall["check"]>;
type ReadBody = (body: ReadableStream<Uint8Array> | null, limit: number) => Promise<string>;

function githubHeaders(authorization: string): HeadersInit {
  return { authorization, accept: "application/vnd.github+json", "user-agent": "github-mcp-proxy" };
}

export async function verifyWrite(
  check: Write,
  authorization: string,
  upstream: typeof fetch,
  read: ReadBody,
): Promise<{ head?: string } | undefined> {
  const prefix = `${GITHUB}/repos/${check.owner}/${check.repo}`;
  async function get(path: string) {
    const response = await upstream(prefix + path, { redirect: "error", headers: githubHeaders(authorization) });
    if (!response.ok) {
      await response.body?.cancel();
      return;
    }
    return object(JSON.parse(await read(response.body, MAX_CHECK_BYTES)));
  }

  if (!check.branch) return;

  if (check.base) {
    const base = encodeURIComponent(check.base);
    const head = encodeURIComponent(check.branch);
    const comparison = await get(`/compare/${base}...${head}`);
    const files = comparison?.files;
    // GitHub caps compare responses at 300 files. A complete, smaller
    // comparison is required before opening a PR.
    if (Array.isArray(files) && files.length > 0 && files.length < 300
      && files.every((file) => writablePath(file?.filename) && file.previous_filename === undefined
        && (file.status === "added" || file.status === "modified"))) return {};
    return;
  }

  const branch = await get(`/branches/${encodeURIComponent(check.branch)}`);
  if (branch?.name !== check.branch || !check.files) return;
  const branchCommit = object(branch.commit);
  const head = branchCommit?.sha;
  const treeSha = object(object(branchCommit?.commit)?.tree)?.sha;
  if (typeof head !== "string" || !SHA.test(head) || typeof treeSha !== "string" || !SHA.test(treeSha)) return;
  const tree = await get(`/git/trees/${treeSha}?recursive=1`);
  if (tree?.truncated !== false || !Array.isArray(tree.tree)) return;
  const entries = new Map<string, { mode: string; sha?: string }>(
    tree.tree.map((entry) => [entry.path, { mode: entry.mode, sha: entry.sha }]),
  );
  // Prevent a write through a symlink or submodule and replacement of a
  // directory (which could erase protected content below it).
  for (const { path } of check.files.changes) {
    const parts = path.split("/");
    for (let count = 1; count < parts.length; count++) {
      const mode = entries.get(parts.slice(0, count).join("/"))?.mode;
      if (mode && mode !== "040000") return;
    }
    const existing = entries.get(path);
    if (existing && existing.mode !== "100644" && existing.mode !== "100755") return;
    if (check.files.singleFile) {
      const expected = check.files.expectedBlobSha?.toLowerCase();
      if (existing ? !expected || existing.sha !== expected : expected !== undefined) return;
    }
  }
  return { head };
}

function base64(text: string): string {
  const bytes = new TextEncoder().encode(text);
  let binary = "";
  for (let offset = 0; offset < bytes.length; offset += 0x4000) {
    binary += String.fromCharCode(...bytes.subarray(offset, offset + 0x4000));
  }
  return btoa(binary);
}

export async function commitFiles(
  check: Write,
  head: string,
  authorization: string,
  upstream: typeof fetch,
  read: ReadBody,
): Promise<{ oid: string; url: string } | undefined> {
  if (!check.files || !check.branch) return;
  const [headline, ...lines] = check.files.message.trim().split(/\r?\n/);
  if (!headline) return;
  // Unlike MCP push_files, this mutation commits only against the exact
  // checked head. It sends additions alone and never deletes file entries.
  const input = {
    branch: { repositoryNameWithOwner: `${check.owner}/${check.repo}`, refName: check.branch },
    expectedHeadOid: head,
    message: { headline, body: lines.join("\n") },
    fileChanges: {
      additions: check.files.changes.map(({ path, content }) => ({ path, contents: base64(content) })),
    },
  };
  const response = await upstream(GITHUB + "/graphql", {
    method: "POST",
    headers: { ...githubHeaders(authorization), "content-type": "application/json" },
    redirect: "error",
    body: JSON.stringify({
      query: "mutation BranchCommit($input: CreateCommitOnBranchInput!) { createCommitOnBranch(input: $input) { commit { oid url } } }",
      variables: { input },
    }),
  });
  if (!response.ok) {
    await response.body?.cancel();
    return;
  }
  const payload = object(JSON.parse(await read(response.body, MAX_CHECK_BYTES)));
  const commit = object(object(object(payload?.data)?.createCommitOnBranch)?.commit);
  if (payload?.errors || typeof commit?.oid !== "string" || !SHA.test(commit.oid)
    || typeof commit.url !== "string") return;
  return { oid: commit.oid, url: commit.url };
}
