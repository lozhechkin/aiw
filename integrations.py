"""Opt-in Google Docs and GitHub operations using existing credentials."""

import json
import os
import re
import subprocess
import unicodedata
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, Request, build_opener

DOCS_API = "https://docs.googleapis.com/v1/documents/"
DOC_ID = re.compile(r"[a-zA-Z0-9_-]{1,200}", re.ASCII)
TAB_ID = re.compile(r"[a-zA-Z0-9_.-]{1,200}", re.ASCII)
OWNER_REPO_RE = re.compile(r"[A-Za-z0-9-]+/[A-Za-z0-9_.-]+", re.ASCII)
GITHUB_LOGIN_RE = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,37}[A-Za-z0-9])?", re.ASCII)
RECEIVER_NAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,62}", re.ASCII)
COMMIT_SHA_RE = re.compile(r"[0-9a-f]{40}", re.ASCII)
WP58_ACK_RE = re.compile(r"WP58 ACK ([0-9a-f]{40})", re.ASCII)
WP58_RESULT_RE = re.compile(r"WP58 RESULT ([0-9a-f]{40}) ([0-9a-f]{40})", re.ASCII)
PR_FIELDS = "number,url,state,isDraft,mergeable,headRefOid,statusCheckRollup"
PR_QUEUE_FIELDS = "number,title,url,state,isDraft,mergeable,headRefOid,statusCheckRollup"
MAX_PR_QUEUE_LIMIT = 1000
INLINE_ELEMENTS = (
    "inlineObjectElement",
    "horizontalRule",
    "person",
    "richLink",
    "footnoteReference",
    "pageBreak",
    "columnBreak",
    "autoText",
    "equation",
)


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def docs_request(doc_id, suffix, payload=None):
    if not DOC_ID.fullmatch(doc_id):
        raise ValueError("Supply a Google Docs document ID.")
    token = os.environ.get("AIWORKSPACE_GOOGLE_ACCESS_TOKEN", "")
    if not token or any(c.isspace() for c in token):
        raise ValueError("Set AIWORKSPACE_GOOGLE_ACCESS_TOKEN to a short-lived Google access token.")
    data = None if payload is None else json.dumps(payload).encode("utf-8")
    request = Request(DOCS_API + doc_id + suffix, data=data, headers={
        "Authorization": "Bearer " + token,
        "Content-Type": "application/json",
    })
    try:
        with build_opener(NoRedirect()).open(request, timeout=25) as response:
            return json.load(response)
    except HTTPError as error:
        code = error.code
        error.close()
        action = "write" if payload is not None else "read"
        if code in (401, 403):
            raise ValueError(
                f"Google Docs {action} permission denied (HTTP {code}). "
                "Check OAuth token scope and document sharing access."
            ) from None
        if code == 404:
            raise ValueError(
                f"Google Docs {action} target not found (HTTP 404). Check document ID and access."
            ) from None
        raise ValueError(f"Google Docs {action} returned HTTP {code}. Check access and revision.") from None
    except (URLError, OSError, ValueError):
        if payload is not None:
            raise ValueError("Google Docs write outcome is unknown. Re-read before retrying.") from None
        raise ValueError("Google Docs read request or response failed.") from None


def _iter_tabs(tabs, parent_id=None):
    for tab in tabs:
        if not isinstance(tab, dict):
            raise TypeError("Invalid tab entry")
        props = tab["tabProperties"]
        current_id = props["tabId"]
        yield tab, parent_id
        children = tab.get("childTabs") or []
        if not isinstance(children, list):
            raise TypeError("Invalid childTabs")
        yield from _iter_tabs(children, current_id)


def _inline_identity(kind, value):
    if not isinstance(value, dict):
        return ""
    for key in ("inlineObjectId", "footnoteId", "personId"):
        if isinstance(value.get(key), str):
            return value[key]
    if kind == "richLink" and isinstance(value.get("richLinkProperties"), dict):
        uri = value["richLinkProperties"].get("uri")
        if isinstance(uri, str):
            return uri
    return ""


def _extract_blocks(blocks, texts, structure, prefix=""):
    if not isinstance(blocks, list):
        raise TypeError("Invalid content blocks")
    for index, block in enumerate(blocks):
        if not isinstance(block, dict):
            raise TypeError("Invalid block")
        if "sectionBreak" in block:
            continue
        if "paragraph" in block:
            elements = block["paragraph"]["elements"]
            if not isinstance(elements, list):
                raise TypeError("Invalid paragraph elements")
            for elem_index, part in enumerate(elements):
                if not isinstance(part, dict):
                    raise TypeError("Invalid element")
                if "textRun" in part:
                    content = part["textRun"]["content"]
                    if not isinstance(content, str):
                        raise TypeError("Invalid textRun content")
                    texts.append(content)
                else:
                    matched = [kind for kind in INLINE_ELEMENTS if kind in part]
                    if len(matched) != 1:
                        raise KeyError("Unsupported paragraph element")
                    kind = matched[0]
                    structure.append((
                        "inline",
                        f"{prefix}p{index}.e{elem_index}",
                        kind,
                        _inline_identity(kind, part[kind]),
                    ))
        elif "table" in block:
            rows = block["table"]["tableRows"]
            if not isinstance(rows, list) or not rows:
                raise TypeError("Invalid table rows")
            col_counts = []
            for r_idx, row in enumerate(rows):
                cells = row["tableCells"]
                if not isinstance(cells, list) or not cells:
                    raise TypeError("Invalid table cells")
                col_counts.append(len(cells))
                for c_idx, cell in enumerate(cells):
                    _extract_blocks(
                        cell["content"], texts, structure, f"{prefix}t{index}r{r_idx}c{c_idx}."
                    )
            structure.append(("table", f"{prefix}t{index}", len(rows), tuple(col_counts)))
        elif "tableOfContents" in block:
            structure.append(("toc", f"{prefix}toc{index}"))
            _extract_blocks(
                block["tableOfContents"].get("content", []), texts, structure, f"{prefix}toc{index}."
            )
        else:
            raise KeyError("Unsupported document block")


def _extract_tab(tab):
    props = tab["tabProperties"]
    tab_id = props["tabId"]
    title = props.get("title", "")
    content = tab["documentTab"]["body"]["content"]
    texts = []
    structure = []
    _extract_blocks(content, texts, structure)
    if not isinstance(tab_id, str) or not tab_id or not texts or not texts[-1].endswith("\n"):
        raise ValueError("Google Docs did not return a usable revision and text body.")
    return tab_id, title if isinstance(title, str) else "", "".join(texts), tuple(structure)


def _snapshot_with_structure(doc_id, tab_id=None):
    if tab_id is not None and (not isinstance(tab_id, str) or not TAB_ID.fullmatch(tab_id)):
        raise ValueError("Supply a valid Google Docs tab ID.")
    document = docs_request(doc_id, "?includeTabsContent=true")
    try:
        revision = document["revisionId"]
        tabs = document["tabs"]
        if not isinstance(revision, str) or not revision or not isinstance(tabs, list) or not tabs:
            raise ValueError("Google Docs did not return a usable revision and text body.")
        if tab_id is None:
            if len(tabs) != 1 or tabs[0].get("childTabs"):
                raise ValueError("Specify --tab when the document has more than one tab.")
            target = tabs[0]
        else:
            matches = [tab for tab, _ in _iter_tabs(tabs) if tab["tabProperties"]["tabId"] == tab_id]
            if len(matches) != 1:
                raise ValueError(f"Requested tab was not found in the document: {tab_id}")
            target = matches[0]
        resolved_tab_id, _, text, structure = _extract_tab(target)
        return {"revision": revision, "tab_id": resolved_tab_id, "text": text}, structure
    except ValueError:
        raise
    except (KeyError, IndexError, TypeError):
        raise ValueError(
            "The document must have readable tabs, a revision, and supported body elements."
        ) from None


def document_snapshot(doc_id, tab_id=None):
    snapshot, _ = _snapshot_with_structure(doc_id, tab_id=tab_id)
    return snapshot


def document_tabs(doc_id):
    document = docs_request(doc_id, "?includeTabsContent=true")
    try:
        revision = document["revisionId"]
        tabs = document["tabs"]
        if not isinstance(revision, str) or not revision or not isinstance(tabs, list) or not tabs:
            raise ValueError("Google Docs did not return a usable revision and text body.")
        items = []
        for tab, parent_id in _iter_tabs(tabs):
            tab_id, title, text, _ = _extract_tab(tab)
            items.append({
                "tab_id": tab_id,
                "title": title,
                "parent_tab_id": parent_id,
                "text": text,
            })
        return {"revision": revision, "tabs": items}
    except ValueError:
        raise
    except (KeyError, IndexError, TypeError):
        raise ValueError(
            "The document must have readable tabs, a revision, and supported body elements."
        ) from None


def append_document(doc_id, revision, text, tab_id=None):
    if not text.strip() or any(
        (ord(c) < 32 and c not in "\n\t") or 0xE000 <= ord(c) <= 0xF8FF for c in text
    ):
        raise ValueError("Append non-empty plain text without unsupported control characters.")
    before, before_structure = _snapshot_with_structure(doc_id, tab_id=tab_id)
    if revision != before["revision"]:
        raise ValueError("Google Docs revision changed. Read it again before appending.")
    addition = "\n" + text.rstrip("\n")
    docs_request(doc_id, ":batchUpdate", {
        "writeControl": {"requiredRevisionId": revision},
        "requests": [{"insertText": {
            "endOfSegmentLocation": {"tabId": before["tab_id"]},
            "text": addition,
        }}],
    })
    try:
        after, after_structure = _snapshot_with_structure(doc_id, tab_id=before["tab_id"])
    except ValueError as error:
        raise ValueError(f"Append was accepted but readback failed. Re-read before retrying. {error}") from None
    if after_structure != before_structure:
        raise ValueError("Append was accepted but rich content structure changed. Re-read before retrying.")
    if after["tab_id"] != before["tab_id"] or after["text"] != before["text"][:-1] + addition + "\n":
        raise ValueError("Append was accepted but readback differs. Re-read before retrying.")
    return {"revision": after["revision"], "verified": True}


def _classify_gh_error(stderr, action, target):
    lowered = (stderr or "").lower()
    if any(marker in lowered for marker in (
        "401", "403", "forbidden", "permission", "resource not accessible",
        "authentication", "not logged into", "auth login",
    )):
        return (
            f"GitHub permission or authentication failed when trying to {action} {target}. "
            "Check gh auth status and repository read access."
        )
    if "404" in lowered or "could not resolve" in lowered:
        return f"GitHub target not found or inaccessible when trying to {action} {target} (check access)."
    return f"GitHub CLI could not {action} {target}. Check gh auth status and repository access."


PASSING_CHECK_OUTCOMES = frozenset({"SUCCESS", "NEUTRAL", "SKIPPED"})
PENDING_CHECK_OUTCOMES = frozenset({
    "PENDING", "EXPECTED", "IN_PROGRESS", "QUEUED", "WAITING", "REQUESTED",
})


def summarize_checks(rollup):
    if not rollup:
        return {
            "checksReported": False,
            "checksState": "no_checks",
            "failingChecks": [],
            "pendingChecks": [],
            "passingChecks": [],
        }
    failing = []
    pending = []
    passing = []
    for item in rollup:
        if not isinstance(item, dict):
            failing.append("unknown=INVALID")
            continue
        name = str(item.get("name") or item.get("context") or "check").strip() or "check"
        status = str(item.get("status") or "").strip().upper()
        conclusion = str(item.get("conclusion") or "").strip().upper()
        state = str(item.get("state") or "").strip().upper()
        if conclusion:
            label = f"{name}={conclusion}"
            if conclusion in PASSING_CHECK_OUTCOMES:
                passing.append(label)
            else:
                failing.append(label)
        elif status and status != "COMPLETED":
            pending.append(f"{name}={status}")
        elif state:
            label = f"{name}={state}"
            if state in PASSING_CHECK_OUTCOMES:
                passing.append(label)
            elif state in PENDING_CHECK_OUTCOMES:
                pending.append(label)
            else:
                failing.append(label)
        else:
            pending.append(f"{name}={status or 'PENDING'}")
    if failing:
        checks_state = "failing"
    elif pending:
        checks_state = "pending"
    else:
        checks_state = "passing"
    return {
        "checksReported": True,
        "checksState": checks_state,
        "failingChecks": failing,
        "pendingChecks": pending,
        "passingChecks": passing,
    }


def _validate_pr_item(item, expected_number=None):
    if not isinstance(item, dict):
        raise ValueError()
    if not re.fullmatch(r"[0-9a-f]{40}", item["headRefOid"]):
        raise ValueError()
    number = item["number"]
    if type(number) is not int or number < 1:
        raise ValueError()
    if expected_number is not None and number != expected_number:
        raise ValueError()
    if not isinstance(item["statusCheckRollup"], (list, type(None))):
        raise ValueError()
    normalized = dict(item)
    normalized.update(summarize_checks(item["statusCheckRollup"]))
    return normalized


def pull_request_report(repository, number):
    try:
        result = subprocess.run(
            ["gh", "pr", "view", str(number), "--repo", "github.com/" + repository, "--json", PR_FIELDS],
            capture_output=True, text=True, timeout=30,
        )
    except (OSError, subprocess.TimeoutExpired):
        raise ValueError("GitHub CLI is unavailable or timed out.") from None
    if result.returncode:
        raise ValueError(_classify_gh_error(result.stderr, "read PR in", repository))
    try:
        report = _validate_pr_item(json.loads(result.stdout), expected_number=number)
    except (ValueError, TypeError, KeyError):
        raise ValueError("GitHub did not return the requested PR and its head SHA.") from None
    return report


def repository_pull_requests(repository):
    limit = 100
    while True:
        try:
            result = subprocess.run(
                ["gh", "pr", "list", "--repo", "github.com/" + repository, "--state", "open", "--limit", str(limit), "--json", PR_QUEUE_FIELDS],
                capture_output=True, text=True, timeout=30,
            )
        except (OSError, subprocess.TimeoutExpired):
            return {
                "repository": repository,
                "ok": False,
                "error": "GitHub CLI is unavailable or timed out.",
                "pullRequests": [],
            }
        if result.returncode:
            return {
                "repository": repository,
                "ok": False,
                "error": _classify_gh_error(result.stderr, "list open PRs in", repository),
                "pullRequests": [],
            }
        try:
            raw_items = json.loads(result.stdout)
            if not isinstance(raw_items, list):
                raise ValueError()
        except (ValueError, TypeError):
            return {"repository": repository, "ok": False, "error": "Invalid PR list.", "pullRequests": []}
        if len(raw_items) > MAX_PR_QUEUE_LIMIT:
            return {
                "repository": repository,
                "ok": False,
                "error": f"Repository exceeded the maximum open PR queue limit ({MAX_PR_QUEUE_LIMIT}) for {repository}.",
                "pullRequests": [],
            }
        if len(raw_items) < limit:
            break
        # Request one extra item to distinguish a full queue from overflow.
        limit = min(limit * 2, MAX_PR_QUEUE_LIMIT + 1)
    try:
        items = sorted(
            (_validate_pr_item(entry) for entry in raw_items),
            key=lambda entry: entry["number"],
        )
    except (ValueError, TypeError, KeyError):
        return {
            "repository": repository,
            "ok": False,
            "error": f"GitHub did not return valid PR heads for {repository}.",
            "pullRequests": [],
        }
    return {
        "repository": repository,
        "ok": True,
        "pullRequests": items,
    }


def pull_request_queue(repository_projects):
    if isinstance(repository_projects, dict):
        mapping = {repo: sorted(set(projects)) for repo, projects in repository_projects.items()}
    else:
        mapping = {repo: [] for repo in repository_projects}
    entries = []
    for repository in sorted(mapping):
        entry = repository_pull_requests(repository)
        entry["projects"] = mapping[repository]
        entries.append(entry)
    return {
        "complete": all(entry["ok"] for entry in entries),
        "repositories": entries,
    }


def _decode_paginated_json_arrays(raw_text):
    decoder = json.JSONDecoder()
    items = []
    pos = 0
    length = len(raw_text)
    while pos < length:
        while pos < length and raw_text[pos].isspace():
            pos += 1
        if pos >= length:
            break
        page, next_pos = decoder.raw_decode(raw_text, pos)
        if not isinstance(page, list):
            raise ValueError("Expected JSON array page from GitHub API.")
        items.extend(page)
        pos = next_pos
    return items


def _gh_api_paginated(endpoint, action, target):
    try:
        result = subprocess.run(
            ["gh", "api", "--paginate", endpoint],
            capture_output=True, text=True, timeout=30,
        )
    except (OSError, subprocess.TimeoutExpired):
        raise ValueError("GitHub CLI is unavailable or timed out.") from None
    if result.returncode:
        raise ValueError(_classify_gh_error(result.stderr, action, target))
    try:
        return _decode_paginated_json_arrays(result.stdout)
    except (ValueError, TypeError):
        raise ValueError(f"GitHub API returned invalid JSON when trying to {action} {target}.") from None


def _result_commit_error(repository, sha):
    endpoint = f"repos/{repository}/git/commits/{sha}"
    try:
        reply = subprocess.run(["gh", "api", endpoint], capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        return "GitHub CLI is unavailable or timed out."
    if reply.returncode:
        return _classify_gh_error(reply.stderr, "verify result commit in", repository)
    try:
        commit = json.loads(reply.stdout)
    except ValueError:
        commit = None
    if not isinstance(commit, dict) or commit.get("sha") != sha:
        return "GitHub did not return the requested result commit."
    return None


def _parse_wp58_receipt(body):
    if not isinstance(body, str):
        return None
    if body.endswith("\r\n"):
        line = body[:-2]
    elif body.endswith("\n"):
        line = body[:-1]
    else:
        line = body
    if any(unicodedata.category(c) in {"Cc", "Zl", "Zp", "Cs"} for c in line):
        return None
    ack = WP58_ACK_RE.fullmatch(line)
    if ack:
        return "ACK", ack.group(1), None
    result = WP58_RESULT_RE.fullmatch(line)
    if result:
        return "RESULT", result.group(1), result.group(2)
    return None


def _validate_branch_name(value):
    if (
        not isinstance(value, str)
        or not value
        or value.startswith("-")
        or ".." in value
        or any(c.isspace() or unicodedata.category(c) in {"Cc", "Zl", "Zp", "Cs"} for c in value)
    ):
        raise ValueError("Supply a valid Git base branch name without whitespace or control characters.")
    return value


def _validate_inbox_params(repository, sender, receiver, base_branch="main", receiver_login=None):
    if (
        not isinstance(repository, str)
        or not OWNER_REPO_RE.fullmatch(repository)
        or repository.rsplit("/", 1)[1] in (".", "..", ".git")
    ):
        raise ValueError("Use owner/repository without credentials, query, or fragment.")
    if not isinstance(sender, str) or not GITHUB_LOGIN_RE.fullmatch(sender):
        raise ValueError("Supply a valid GitHub sender login.")
    if not isinstance(receiver, str) or not RECEIVER_NAME_RE.fullmatch(receiver):
        raise ValueError("Supply a valid handoff receiver name.")
    effective_receiver_login = sender if receiver_login is None else receiver_login
    if not isinstance(effective_receiver_login, str) or not GITHUB_LOGIN_RE.fullmatch(effective_receiver_login):
        raise ValueError("Supply a valid GitHub receiver login.")
    _validate_branch_name(base_branch)
    return effective_receiver_login


def _pr_matches_trust_rules(pr, repository, sender, receiver, base_branch):
    if not isinstance(pr, dict):
        return False
    user = pr.get("user") if isinstance(pr.get("user"), dict) else {}
    base = pr.get("base") if isinstance(pr.get("base"), dict) else {}
    head = pr.get("head") if isinstance(pr.get("head"), dict) else {}
    base_repo = base.get("repo") if isinstance(base.get("repo"), dict) else {}
    head_repo = head.get("repo") if isinstance(head.get("repo"), dict) else {}
    title = pr.get("title")
    prefix = f"[handoff to {receiver}] "
    return (
        user.get("login") == sender
        and base.get("ref") == base_branch
        and base_repo.get("full_name") == repository
        and head_repo.get("full_name") == repository
        and isinstance(title, str)
        and title.startswith(prefix)
    )


def _collect_wp58_receipts(repository, pr_number, target_head_sha, effective_receiver_login):
    comments = _gh_api_paginated(
        f"repos/{repository}/issues/{pr_number}/comments?per_page=100",
        f"read comments on PR #{pr_number} in",
        repository,
    )
    ack_comments = []
    result_comments = []
    unverified_results = []
    for comment in comments:
        if not isinstance(comment, dict):
            continue
        author = (comment.get("user") or {}).get("login")
        if author != effective_receiver_login:
            continue
        parsed = _parse_wp58_receipt(comment.get("body"))
        if parsed is None:
            continue
        kind, receipt_head, result_sha = parsed
        if receipt_head != target_head_sha:
            continue
        entry = {
            "id": comment.get("id"),
            "url": comment.get("html_url"),
            "createdAt": comment.get("created_at"),
        }
        if kind == "ACK":
            ack_comments.append(entry)
        else:
            entry["resultCommitSha"] = result_sha
            entry["resultCommitUrl"] = f"https://github.com/{repository}/commit/{result_sha}"
            error = _result_commit_error(repository, result_sha)
            if error:
                entry["error"] = error
                unverified_results.append(entry)
            else:
                result_comments.append(entry)
    return ack_comments, result_comments, unverified_results


def handoff_inbox(repository, sender, receiver, base_branch="main", receiver_login=None):
    effective_receiver_login = _validate_inbox_params(
        repository, sender, receiver, base_branch=base_branch, receiver_login=receiver_login
    )
    pulls = _gh_api_paginated(
        f"repos/{repository}/pulls?state=all&per_page=100",
        "read handoff PRs in",
        repository,
    )
    matched = []
    for pr in pulls:
        if not _pr_matches_trust_rules(pr, repository, sender, receiver, base_branch):
            continue
        head = pr.get("head") if isinstance(pr.get("head"), dict) else {}
        number = pr.get("number")
        head_sha = head.get("sha")
        if type(number) is not int or number < 1 or not isinstance(head_sha, str) or not COMMIT_SHA_RE.fullmatch(head_sha):
            raise ValueError(f"GitHub returned invalid handoff PR metadata in {repository}.")
        matched.append({
            "number": number,
            "title": pr.get("title"),
            "url": pr.get("html_url") or f"https://github.com/{repository}/pull/{number}",
            "state": pr.get("state") or "unknown",
            "merged": bool(pr.get("merged_at")),
            "headRef": head.get("ref") or "",
            "headSha": head_sha,
        })

    matched.sort(key=lambda item: item["number"])
    handoffs = []
    counts = {"pending": 0, "acknowledged": 0, "completed": 0}
    for item in matched:
        ack_comments, result_comments, unverified_results = _collect_wp58_receipts(
            repository, item["number"], item["headSha"], effective_receiver_login
        )
        if result_comments:
            status = "completed"
        elif ack_comments:
            status = "acknowledged"
        else:
            status = "pending"
        counts[status] += 1
        record = dict(item)
        record.update({
            "status": status,
            "ackComments": ack_comments,
            "resultComments": result_comments,
            "unverifiedResultComments": unverified_results,
        })
        handoffs.append(record)

    return {
        "repository": repository,
        "sender": sender,
        "receiver": receiver,
        "receiverLogin": effective_receiver_login,
        "baseBranch": base_branch,
        "pendingCount": counts["pending"],
        "acknowledgedCount": counts["acknowledged"],
        "completedCount": counts["completed"],
        "handoffs": handoffs,
    }


def handoff_lookup(repository, number, expected_head_sha, sender, receiver, base_branch="main", receiver_login=None):
    effective_receiver_login = _validate_inbox_params(
        repository, sender, receiver, base_branch=base_branch, receiver_login=receiver_login
    )
    if type(number) is not int or number < 1:
        raise ValueError("Supply a positive pull request number.")
    if not isinstance(expected_head_sha, str) or not COMMIT_SHA_RE.fullmatch(expected_head_sha):
        raise ValueError("Supply a 40-character lowercase hexadecimal request head SHA.")

    try:
        pr_res = subprocess.run(
            ["gh", "api", f"repos/{repository}/pulls/{number}"],
            capture_output=True, text=True, timeout=30,
        )
    except (OSError, subprocess.TimeoutExpired):
        raise ValueError("GitHub CLI is unavailable or timed out.") from None
    if pr_res.returncode:
        raise ValueError(_classify_gh_error(pr_res.stderr, f"read handoff PR #{number} in", repository))
    try:
        pr = json.loads(pr_res.stdout)
    except ValueError:
        raise ValueError(f"GitHub API returned invalid JSON for PR #{number} in {repository}.") from None

    if not _pr_matches_trust_rules(pr, repository, sender, receiver, base_branch):
        raise ValueError(
            f"PR #{number} in {repository} does not match approved handoff sender, receiver, repository, or base branch."
        )
    head = pr.get("head") if isinstance(pr.get("head"), dict) else {}
    current_head_sha = head.get("sha")
    if not isinstance(current_head_sha, str) or not COMMIT_SHA_RE.fullmatch(current_head_sha):
        raise ValueError(f"GitHub returned invalid head SHA for PR #{number} in {repository}.")

    pr_url = pr.get("html_url") or f"https://github.com/{repository}/pull/{number}"
    base_payload = {
        "repository": repository,
        "number": number,
        "title": pr.get("title"),
        "url": pr_url,
        "state": pr.get("state") or "unknown",
        "merged": bool(pr.get("merged_at")),
        "sender": sender,
        "receiver": receiver,
        "receiverLogin": effective_receiver_login,
        "baseBranch": base_branch,
        "expectedHeadSha": expected_head_sha,
        "currentHeadSha": current_head_sha,
    }

    if current_head_sha != expected_head_sha:
        base_payload.update({
            "status": "superseded",
            "ackComments": [],
            "resultComments": [],
            "unverifiedResultComments": [],
            "resultCommitSha": None,
            "resultCommitUrl": None,
            "resultCommentUrl": None,
        })
        return base_payload

    ack_comments, result_comments, unverified_results = _collect_wp58_receipts(
        repository, number, expected_head_sha, effective_receiver_login
    )
    if result_comments:
        status = "verified_result"
        latest = result_comments[-1]
        result_sha = latest["resultCommitSha"]
        result_commit_url = latest["resultCommitUrl"]
        result_comment_url = latest["url"]
    elif unverified_results:
        status = "unavailable_result"
        result_sha = None
        result_commit_url = None
        result_comment_url = None
    elif ack_comments:
        status = "acknowledged"
        result_sha = None
        result_commit_url = None
        result_comment_url = None
    else:
        status = "pending"
        result_sha = None
        result_commit_url = None
        result_comment_url = None

    base_payload.update({
        "status": status,
        "ackComments": ack_comments,
        "resultComments": result_comments,
        "unverifiedResultComments": unverified_results,
        "resultCommitSha": result_sha,
        "resultCommitUrl": result_commit_url,
        "resultCommentUrl": result_comment_url,
    })
    return base_payload


def _authenticated_gh_login():
    try:
        res = subprocess.run(
            ["gh", "api", "user"],
            capture_output=True, text=True, timeout=30,
        )
    except (OSError, subprocess.TimeoutExpired):
        raise ValueError("GitHub CLI is unavailable or timed out.") from None
    if res.returncode:
        raise ValueError(_classify_gh_error(res.stderr, "verify authenticated GitHub user for", "github.com"))
    try:
        data = json.loads(res.stdout)
    except ValueError:
        raise ValueError("GitHub API returned invalid JSON for authenticated user.") from None
    login = data.get("login") if isinstance(data, dict) else None
    if not isinstance(login, str) or not login.strip():
        raise ValueError("GitHub API returned no login for authenticated user.")
    return login.strip()


def _post_pr_comment(repository, number, body):
    try:
        res = subprocess.run(
            ["gh", "api", "--method", "POST", f"repos/{repository}/issues/{number}/comments", "--input", "-"],
            input=json.dumps({"body": body}),
            capture_output=True, text=True, timeout=30,
        )
    except (OSError, subprocess.TimeoutExpired):
        raise ValueError("GitHub CLI is unavailable or timed out.") from None
    if res.returncode:
        raise ValueError(_classify_gh_error(res.stderr, f"post comment on PR #{number} in", repository))
    try:
        data = json.loads(res.stdout)
    except ValueError:
        raise ValueError(f"GitHub API returned invalid JSON after posting comment on PR #{number} in {repository}.") from None
    if not isinstance(data, dict) or type(data.get("id")) is not int:
        raise ValueError(f"GitHub API returned unexpected comment payload for PR #{number} in {repository}.")
    return data


def handoff_ack(
    repository,
    number,
    expected_head_sha,
    sender,
    receiver,
    base_branch="main",
    receiver_login=None,
    dry_run=False,
):
    lookup = handoff_lookup(
        repository,
        number,
        expected_head_sha,
        sender=sender,
        receiver=receiver,
        base_branch=base_branch,
        receiver_login=receiver_login,
    )
    effective_receiver_login = lookup["receiverLogin"]
    body = f"WP58 ACK {expected_head_sha}"

    if lookup["status"] == "superseded":
        raise ValueError(
            f"PR #{number} head moved to {lookup['currentHeadSha']} (expected {expected_head_sha}); "
            "refusing to post WP58 ACK."
        )
    if lookup["ackComments"]:
        return {
            "repository": repository,
            "number": number,
            "expectedHeadSha": expected_head_sha,
            "receiptKind": "ACK",
            "receiptBody": body,
            "dryRun": dry_run,
            "posted": False,
            "alreadyPresent": True,
            "verifiedReadback": True,
            "status": lookup["status"],
            "comment": lookup["ackComments"][-1],
            "ackCount": len(lookup["ackComments"]),
        }
    if lookup["resultComments"] or lookup["unverifiedResultComments"]:
        raise ValueError(
            f"PR #{number} already has a WP58 RESULT for {expected_head_sha}; "
            "refusing to post a late WP58 ACK."
        )

    auth_login = _authenticated_gh_login()
    if auth_login != effective_receiver_login:
        raise ValueError(
            f"Authenticated GitHub login '{auth_login}' does not match approved receiverLogin "
            f"'{effective_receiver_login}'; refusing to post WP58 ACK."
        )

    if dry_run:
        return {
            "repository": repository,
            "number": number,
            "expectedHeadSha": expected_head_sha,
            "receiptKind": "ACK",
            "receiptBody": body,
            "dryRun": True,
            "posted": False,
            "alreadyPresent": False,
            "verifiedReadback": False,
            "status": lookup["status"],
            "authenticatedLogin": auth_login,
            "comment": None,
            "ackCount": 0,
        }

    created = _post_pr_comment(repository, number, body)
    created_id = created["id"]
    readback = handoff_lookup(
        repository,
        number,
        expected_head_sha,
        sender=sender,
        receiver=receiver,
        base_branch=base_branch,
        receiver_login=receiver_login,
    )
    matched = next((item for item in readback["ackComments"] if item.get("id") == created_id), None)
    if readback["status"] not in ("acknowledged", "verified_result") or matched is None:
        raise ValueError(
            f"WP58 ACK readback verification failed for PR #{number} in {repository} "
            f"(comment id {created_id} not observed)."
        )
    return {
        "repository": repository,
        "number": number,
        "expectedHeadSha": expected_head_sha,
        "receiptKind": "ACK",
        "receiptBody": body,
        "dryRun": False,
        "posted": True,
        "alreadyPresent": False,
        "verifiedReadback": True,
        "status": readback["status"],
        "authenticatedLogin": auth_login,
        "comment": matched,
        "ackCount": len(readback["ackComments"]),
    }


def handoff_result(
    repository,
    number,
    expected_head_sha,
    result_commit_sha,
    sender,
    receiver,
    base_branch="main",
    receiver_login=None,
    allow_without_ack=False,
    dry_run=False,
):
    if not isinstance(result_commit_sha, str) or not COMMIT_SHA_RE.fullmatch(result_commit_sha):
        raise ValueError("Supply a 40-character lowercase hexadecimal result commit SHA.")
    if result_commit_sha == expected_head_sha:
        raise ValueError("WP58 RESULT commit SHA must be distinct from the request head SHA.")

    lookup = handoff_lookup(
        repository,
        number,
        expected_head_sha,
        sender=sender,
        receiver=receiver,
        base_branch=base_branch,
        receiver_login=receiver_login,
    )
    effective_receiver_login = lookup["receiverLogin"]
    body = f"WP58 RESULT {expected_head_sha} {result_commit_sha}"

    if lookup["status"] == "superseded":
        raise ValueError(
            f"PR #{number} head moved to {lookup['currentHeadSha']} (expected {expected_head_sha}); "
            "refusing to post WP58 RESULT."
        )

    if lookup["unverifiedResultComments"]:
        raise ValueError("A WP58 RESULT already exists but its commit could not be verified; retry lookup before posting.")
    if any(item.get("resultCommitSha") != result_commit_sha for item in lookup["resultComments"]):
        raise ValueError("An existing WP58 RESULT points to a different commit; refusing to post conflicting result.")

    commit_error = _result_commit_error(repository, result_commit_sha)
    if commit_error is not None:
        raise ValueError(f"Cannot post WP58 RESULT for {result_commit_sha}: {commit_error}")

    for existing in lookup["resultComments"]:
        if existing.get("resultCommitSha") == result_commit_sha:
            return {
                "repository": repository,
                "number": number,
                "expectedHeadSha": expected_head_sha,
                "resultCommitSha": result_commit_sha,
                "receiptKind": "RESULT",
                "receiptBody": body,
                "dryRun": dry_run,
                "posted": False,
                "alreadyPresent": True,
                "verifiedReadback": True,
                "status": lookup["status"],
                "comment": existing,
                "resultCount": len(lookup["resultComments"]),
            }
    if not lookup["ackComments"] and not allow_without_ack:
        raise ValueError(
            f"PR #{number} has no WP58 ACK for {expected_head_sha}; "
            "acknowledge first with 'inbox-ack' or pass --allow-without-ack."
        )

    auth_login = _authenticated_gh_login()
    if auth_login != effective_receiver_login:
        raise ValueError(
            f"Authenticated GitHub login '{auth_login}' does not match approved receiverLogin "
            f"'{effective_receiver_login}'; refusing to post WP58 RESULT."
        )

    if dry_run:
        return {
            "repository": repository,
            "number": number,
            "expectedHeadSha": expected_head_sha,
            "resultCommitSha": result_commit_sha,
            "receiptKind": "RESULT",
            "receiptBody": body,
            "dryRun": True,
            "posted": False,
            "alreadyPresent": False,
            "verifiedReadback": False,
            "resultCommitVerified": True,
            "status": lookup["status"],
            "authenticatedLogin": auth_login,
            "comment": None,
            "resultCount": 0,
        }

    created = _post_pr_comment(repository, number, body)
    created_id = created["id"]
    readback = handoff_lookup(
        repository,
        number,
        expected_head_sha,
        sender=sender,
        receiver=receiver,
        base_branch=base_branch,
        receiver_login=receiver_login,
    )
    matched = next(
        (
            item
            for item in readback["resultComments"]
            if item.get("id") == created_id and item.get("resultCommitSha") == result_commit_sha
        ),
        None,
    )
    if readback["status"] != "verified_result" or matched is None:
        raise ValueError(
            f"WP58 RESULT readback verification failed for PR #{number} in {repository} "
            f"(comment id {created_id} not observed as verified_result)."
        )
    return {
        "repository": repository,
        "number": number,
        "expectedHeadSha": expected_head_sha,
        "resultCommitSha": result_commit_sha,
        "receiptKind": "RESULT",
        "receiptBody": body,
        "dryRun": False,
        "posted": True,
        "alreadyPresent": False,
        "verifiedReadback": True,
        "resultCommitVerified": True,
        "status": readback["status"],
        "authenticatedLogin": auth_login,
        "comment": matched,
        "resultCount": len(readback["resultComments"]),
    }
