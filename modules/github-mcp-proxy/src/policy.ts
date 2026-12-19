export type JsonObject = Record<string, unknown>;

const REPOSITORY_READS = [
  "get_file_contents", "list_branches", "list_commits", "get_commit",
  "list_pull_requests", "pull_request_read", "issue_read", "list_issues",
  "list_releases", "get_latest_release", "get_release_by_tag", "list_tags", "get_tag", "get_label",
];
const SEARCH_TOOLS = new Set(["search_code", "search_commits", "search_issues", "search_pull_requests"]);

const WRITE_KEYS: Readonly<Record<string, readonly string[]>> = {
  create_branch: ["owner", "repo", "branch", "from_branch"],
  create_or_update_file: ["owner", "repo", "branch", "path", "content", "message", "sha", "allow_symlink_write"],
  push_files: ["owner", "repo", "branch", "message", "files"],
  create_pull_request: ["owner", "repo", "head", "base", "title", "body", "draft", "maintainer_can_modify"],
  add_issue_comment: ["owner", "repo", "issue_number", "body"],
};
export const READ_TOOLS: ReadonlySet<string> = new Set([...REPOSITORY_READS, ...SEARCH_TOOLS, "get_me"]);
export const TOOLS = new Set([...READ_TOOLS, ...Object.keys(WRITE_KEYS)]);

const PROTECTED = [
  ".github", ".claude", ".githooks", ".gitleaks.toml", ".gitignore", ".gitattributes",
  "agents.md", "claude.md", "spec.md", "docs/agent-rules.md", "templates",
  "config/coordinator.yaml", "scripts/assemble-repo", "scripts/wiki-check",
];
const EXCLUDED_REPOS = new Set(["wiki", "wiki-private"]);

export function object(value: unknown): JsonObject | undefined {
  return value !== null && typeof value === "object" && !Array.isArray(value)
    ? value as JsonObject : undefined;
}

function safeKeys(value: JsonObject): boolean {
  const keys = Object.keys(value);
  return keys.every((key) => /^[A-Za-z][A-Za-z0-9_]*$/.test(key))
    && new Set(keys.map((key) => key.toLowerCase())).size === keys.length;
}

function repoAllowed(owner: unknown, repo: unknown, allowed: Set<string>, allowedOwner: string): boolean {
  return typeof owner === "string" && /^[A-Za-z0-9-]+$/.test(owner)
    && typeof repo === "string" && /^[A-Za-z0-9_][A-Za-z0-9_.-]*$/.test(repo)
    && owner.toLowerCase() === allowedOwner.toLowerCase()
    && !EXCLUDED_REPOS.has(repo.toLowerCase())
    && allowed.has(`${owner}/${repo}`.toLowerCase());
}

function readLocator(value: unknown): boolean {
  return typeof value === "string" && !/[%\\?#\x00-\x1f\x7f]/.test(value)
    && value.split("/").every((part) => part !== "." && part !== "..");
}

export function writablePath(value: unknown): value is string {
  if (typeof value !== "string" || !value || value.length > 1024
    || /[%\\?#\x00-\x1f\x7f]/.test(value)) return false;
  const canonical = value.normalize("NFKC").toLowerCase();
  if (/[%\\?#\x00-\x1f\x7f]/.test(canonical) || canonical.split("/").some((part) => !part || part === "." || part === ".." || part === ".git")) return false;
  const orchestrator = "docs/wp55/orchestrator-";
  return !PROTECTED.some((path) => canonical === path || canonical.startsWith(path + "/")
      || path.startsWith(canonical + "/"))
    && !canonical.startsWith(orchestrator) && !orchestrator.startsWith(canonical + "/");
}

function branchName(value: unknown): string | undefined {
  if (typeof value !== "string") return;
  const branch = value.replace(/^refs\/heads\//, "");
  if (!branch || branch.length > 255 || branch.startsWith("-") || branch.endsWith(".") || branch.includes("..")
    || !/^[A-Za-z0-9_./-]+$/.test(branch)
    || branch.split("/").some((part) => !part || part.startsWith(".") || part.endsWith(".lock"))) return;
  return branch;
}

function writeBranch(value: unknown): string | undefined {
  const branch = branchName(value);
  if (branch?.startsWith("gemini/")) return branch;
}

function pullHead(value: unknown, owner: string): string | undefined {
  if (typeof value !== "string") return;
  const parts = value.split(":");
  if (parts.length === 1) return writeBranch(parts[0]);
  if (parts.length === 2 && parts[0].toLowerCase() === owner.toLowerCase()) {
    return writeBranch(parts[1]);
  }
}

function scopedSearch(args: JsonObject, allowed: Set<string>, allowedOwner: string): JsonObject | undefined {
  const acceptedKeys = new Set(["query", "page", "perPage", "sort", "order"]);
  if (Object.keys(args).some((key) => !acceptedKeys.has(key))
    || typeof args.query !== "string" || args.query.length > 2048) return;
  // Accept one positive repo qualifier and a conjunctive query. Rebuild the
  // qualifier so the downstream parser cannot reinterpret the repository scope.
  const parts = args.query.trim().split(/ +/);
  const qualifiers = parts.filter((part) => /^repo:/i.test(part));
  const repo = qualifiers[0]?.match(/^repo:([A-Za-z0-9-]+)\/([A-Za-z0-9_.-]+)$/i);
  if (qualifiers.length !== 1 || !repo || !repoAllowed(repo[1], repo[2], allowed, allowedOwner)) return;
  const search = parts.filter((part) => part !== qualifiers[0]);
  if (search.some((part) => !/^[\p{L}\p{N}_.:/@+*-]+$/u.test(part)
    || /^(?:OR|NOT)$/i.test(part) || /^-?(?:repo|org|user):/i.test(part))) return;
  return { ...args, query: [`repo:${repo[1]}/${repo[2]}`, ...search].join(" ") };
}

interface FilePatch {
  path: string;
  content: string;
}

function fileBatch(value: unknown): FilePatch[] | undefined {
  if (!Array.isArray(value) || value.length === 0 || value.length > 100) return;
  const files: FilePatch[] = [];
  for (const file of value) {
    const entry = object(file);
    if (!entry || Object.keys(entry).length !== 2 || !writablePath(entry.path)
      || typeof entry.content !== "string") return;
    files.push({ path: entry.path, content: entry.content });
  }
  const paths = new Set(files.map((file) => file.path.normalize("NFKC").toLowerCase()));
  if (paths.size !== files.length) return;
  for (const path of paths) {
    const parts = path.split("/");
    for (let count = 1; count < parts.length; count++) {
      if (paths.has(parts.slice(0, count).join("/"))) return;
    }
  }
  return files;
}

export interface ToolCall {
  name: string;
  args: JsonObject;
  check?: {
    owner: string;
    repo: string;
    branch?: string;
    base?: string;
    files?: { changes: FilePatch[]; message: string; singleFile?: boolean; expectedBlobSha?: string };
  };
}

export function toolCall(params: JsonObject | undefined, repositories: Set<string>, allowedOwner: string): ToolCall | undefined {
  const name = params?.name;
  if (typeof name !== "string" || !TOOLS.has(name)) return;
  const args = object(params?.arguments) ?? (params?.arguments === undefined && name === "get_me" ? {} : undefined);
  if (!args || !safeKeys(args)) return;
  if (name === "get_me") return Object.keys(args).length === 0 ? { name, args } : undefined;
  if (SEARCH_TOOLS.has(name)) {
    const scoped = scopedSearch(args, repositories, allowedOwner);
    return scoped ? { name, args: scoped } : undefined;
  }
  const { owner, repo } = args;
  if (!repoAllowed(owner, repo, repositories, allowedOwner)) return;
  if (!Object.hasOwn(WRITE_KEYS, name)) {
    const locatorFields = new Set(["path", "ref", "sha", "tag", "tagname"]);
    return Object.keys(args).every((key) => !locatorFields.has(key.toLowerCase()) || readLocator(args[key]))
      ? { name, args } : undefined;
  }
  if (Object.keys(args).some((key) => !WRITE_KEYS[name].includes(key))) return;
  const check = { owner: owner as string, repo: repo as string };
  if (name === "add_issue_comment") {
    return typeof args.issue_number === "number" && Number.isSafeInteger(args.issue_number)
      && args.issue_number > 0 && typeof args.body === "string" && args.body.trim()
      ? { name, args } : undefined;
  }
  if (name === "create_pull_request") {
    const head = pullHead(args.head, check.owner);
    const base = branchName(args.base);
    if (!head || !base || head === base || typeof args.title !== "string") return;
    return { name, args: { ...args, head, base }, check: { ...check, branch: head, base } };
  }
  const branch = writeBranch(args.branch);
  if (!branch) return;
  if (name === "create_branch") {
    const from = args.from_branch === undefined ? undefined : branchName(args.from_branch);
    if (args.from_branch !== undefined && !from) return;
    return { name, args: { ...args, branch, from_branch: from } };
  }
  if (typeof args.message !== "string") return;
  if (name === "create_or_update_file") {
    if (!writablePath(args.path) || typeof args.content !== "string"
      || (args.allow_symlink_write !== undefined && args.allow_symlink_write !== false)
      || (args.sha !== undefined && (typeof args.sha !== "string" || !/^[a-f0-9]{40}$/i.test(args.sha)))) return;
    return { name, args: { ...args, branch, allow_symlink_write: false },
      check: { ...check, branch, files: { changes: [{ path: args.path, content: args.content }],
        message: args.message, singleFile: true, expectedBlobSha: typeof args.sha === "string" ? args.sha : undefined } } };
  }
  const files = fileBatch(args.files);
  if (!files) return;
  return { name, args: { ...args, branch, files },
    check: { ...check, branch, files: { changes: files, message: args.message } } };
}
