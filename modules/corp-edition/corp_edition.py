#!/usr/bin/env python3
"""AIWA Corporate Edition (Individual Enterprise Mode) — zero-dependency CLI.

Enables running an individual AIWA workspace inside a corporate network using:
- An internal Corporate LLM Gateway (supporting corporate-managed models,
  BYOK API keys, and optional personal subscriptions where provider ToS allows),
- Local on-device models (Ollama / MLX / vLLM on 127.0.0.1),
- Internal corporate MCP servers (read-only by default, automatic data-class elevation),
- Fail-closed Data-Classification & License/ToS routing (no silent exfiltration),
- Pre-flight DLP & secret scanning, plus corporate TLS (SSL_CERT_FILE) & HTTPS_PROXY checks.

Pure Python 3.9+ standard library. Zero telemetry. Dry-run by default for `init`.
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
import stat
import sys
import tempfile
from typing import Any
import urllib.parse


SCHEMA_POLICY = "aiwa.corp.policy.v1"
SCHEMA_MCP = "aiwa.corp.mcp.v1"

DATA_CLASS_ORDER: dict[str, int] = {
    "public": 0,
    "corp-internal": 1,
    "corp-confidential": 2,
}
VALID_TIERS = frozenset({"corp-managed", "local-device", "byok-api", "personal-sub"})
LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
CLOUD_SYNC_PATH_MARKERS = (
    "icloud",
    "mobile documents",
    "google drive",
    "googledrive",
    "dropbox",
    "onedrive",
    "syncthing",
)
PERSONAL_MCP_DENYLIST = frozenset({
    "gmail",
    "gdrive",
    "gdocs",
    "gcalendar",
    "google-drive",
    "google-docs",
    "google-calendar",
    "outlook",
    "telegram",
    "icloud",
    "whatsapp",
    "personal-wiki",
    "personal-mail",
})
FORBIDDEN_PERSONAL_ENV_PREFIXES = (
    "GMAIL_",
    "GDRIVE_",
    "AIWA_PERSONAL_",
    "PERSONAL_OPENAI_",
    "PERSONAL_ANTHROPIC_",
    "PERSONAL_GEMINI_",
)
FORBIDDEN_PERSONAL_ENV_KEYS = frozenset({
    "TELEGRAM_BOT_TOKEN",
    "TELEGRAM_CHAT_ID",
    "PERSONAL_GITHUB_TOKEN",
})
CONSUMER_EMAIL_DOMAINS = frozenset({
    "gmail.com",
    "googlemail.com",
    "outlook.com",
    "hotmail.com",
    "live.com",
    "icloud.com",
    "me.com",
    "yahoo.com",
    "proton.me",
    "protonmail.com",
})
_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@([A-Za-z0-9.-]+\.[A-Za-z]{2,})")

SECRET_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("github_pat", re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9_]{16,}|github_pat_[A-Za-z0-9_]{20,})\b")),
    ("api_key_sk", re.compile(r"\bsk-(?:proj-|ant-)?[A-Za-z0-9_-]{20,}\b")),
    ("google_api_key", re.compile(r"\bAIza[0-9A-Za-z_-]{20,}\b")),
    ("aws_key", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b")),
    ("slack_token", re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{16,}\b")),
    ("pem_private_key", re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----")),
    ("jwt_token", re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b")),
    ("age_secret_key", re.compile(r"\bAGE-SECRET-KEY-1[A-Z0-9]{20,}\b")),
    ("bearer_header", re.compile(r"\bBearer\s+[A-Za-z0-9._-]{16,}\b", re.IGNORECASE)),
)
_MAX_FILE_BYTES = 1024 * 1024


def _read_regular_text(path: Path, max_bytes: int = _MAX_FILE_BYTES) -> str:
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    fd = -1
    try:
        fd = os.open(str(path), flags)
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise ValueError(f"Not a regular file: {path}")
        if st.st_size > max_bytes:
            raise ValueError(f"File exceeds {max_bytes} bytes: {path}")
        fh = os.fdopen(fd, "rb")
        fd = -1
        with fh:
            return fh.read(max_bytes).decode("utf-8", errors="replace")
    finally:
        if fd >= 0:
            try:
                os.close(fd)
            except OSError:
                pass


def _is_cloud_sync_path(path: Path) -> bool:
    low = str(path.expanduser().resolve()).lower()
    return any(marker in low for marker in CLOUD_SYNC_PATH_MARKERS)


def _paths_overlap(a: Path, b: Path) -> bool:
    ra = a.expanduser().resolve()
    rb = b.expanduser().resolve()
    if ra == rb:
        return True
    return ra in rb.parents or rb in ra.parents


def _is_personal_mcp_name(name: str) -> bool:
    low = (name or "").strip().lower()
    if not low:
        return False
    if low in PERSONAL_MCP_DENYLIST:
        return True
    return any(tok in low for tok in ("gmail", "gdrive", "gdocs", "gcalendar", "telegram", "icloud", "personal-"))


def _check_git_config_emails(path: Path) -> list[str]:
    if not path.is_file():
        return []
    text = _read_regular_text(path)
    bad: list[str] = []
    for m in _EMAIL_RE.finditer(text):
        domain = m.group(1).strip().lower()
        if domain in CONSUMER_EMAIL_DOMAINS and domain not in bad:
            bad.append(domain)
    return bad


def audit_hybrid_isolation(
    corp_dir: Path,
    *,
    personal_dir: Path | None = None,
    env: dict[str, str] | None = None,
    mcp_catalog: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Fail-closed coexistence audit for running Corporate and Personal AIWA on one machine."""
    errors: list[str] = []
    warnings: list[str] = []
    env_map = dict(os.environ) if env is None else dict(env)

    corp_resolved = corp_dir.expanduser().resolve()
    if _is_cloud_sync_path(corp_resolved):
        errors.append("corp_dir is inside a consumer cloud-sync folder")

    personal_resolved: Path | None = None
    if personal_dir is not None:
        personal_resolved = personal_dir.expanduser().resolve()
        if _paths_overlap(corp_resolved, personal_resolved):
            errors.append("corp_dir and personal_dir overlap or are nested; keep strictly disjoint paths")

    # 1. Workspace & agent config directory env isolation
    for var in ("AIWS_ROOT", "AIWS_PROFILE", "AIWA_HOME", "CLAUDE_CONFIG_DIR", "CODEX_HOME"):
        val = (env_map.get(var) or "").strip()
        if not val:
            continue
        p = Path(val).expanduser().resolve()
        if personal_resolved is not None and _paths_overlap(p, personal_resolved):
            errors.append(f"{var} points inside personal_dir during corporate session")
        elif var in ("AIWS_ROOT", "AIWS_PROFILE") and not _paths_overlap(p, corp_resolved):
            warnings.append(f"{var} points outside corp_dir; verify it does not reference personal workspace")

    for agent_var in ("CLAUDE_CONFIG_DIR", "CODEX_HOME"):
        if not (env_map.get(agent_var) or "").strip():
            warnings.append(f"{agent_var} is unset; global personal plugins/MCPs could leak into corporate CLI sessions")

    # 2. Forbidden personal connector / token environment variables
    for k, v in sorted(env_map.items()):
        if not str(v or "").strip():
            continue
        ku = k.upper()
        if ku in FORBIDDEN_PERSONAL_ENV_KEYS or any(ku.startswith(p) for p in FORBIDDEN_PERSONAL_ENV_PREFIXES):
            errors.append(f"personal environment variable present in corporate shell: {k}")

    # 3. MCP isolation (corp-mcp.json and optional workspace .mcp.json)
    if mcp_catalog is None and (corp_resolved / "corp-mcp.json").is_file():
        try:
            mcp_catalog = _load_json_doc(corp_resolved / "corp-mcp.json")
        except Exception as exc:
            errors.append(f"failed to read corp-mcp.json: {exc}")

    if isinstance(mcp_catalog, dict):
        for srv in mcp_catalog.get("servers") or []:
            if not isinstance(srv, dict):
                continue
            sid = str(srv.get("id") or "").strip()
            title = str(srv.get("title") or "").strip()
            if _is_personal_mcp_name(sid) or _is_personal_mcp_name(title):
                errors.append(f"personal/consumer MCP forbidden in corporate catalog: {sid or title}")

    ws_mcp = corp_resolved / ".mcp.json"
    if ws_mcp.is_file():
        try:
            ws_mcp_doc = _load_json_doc(ws_mcp)
            srv_map = ws_mcp_doc.get("mcpServers")
            if isinstance(srv_map, dict):
                for srv_name in srv_map.keys():
                    if _is_personal_mcp_name(str(srv_name)):
                        errors.append(f"personal/consumer MCP forbidden in workspace .mcp.json: {srv_name}")
        except Exception as exc:
            errors.append(f"failed to parse workspace .mcp.json: {exc}")

    # 4. Git identity isolation
    git_configs = [corp_resolved / ".gitconfig-corp", corp_resolved / ".git" / "config"]
    for gc in git_configs:
        bad_domains = _check_git_config_emails(gc)
        if bad_domains:
            errors.append(f"consumer email domain(s) {bad_domains} found in {gc.name}; use corporate identity")

    if not (corp_resolved / ".gitconfig-corp").is_file() and not (corp_resolved / ".gitconfig-corp.example").is_file():
        warnings.append("no .gitconfig-corp template found; configure git includeIf for corporate commits")

    return {
        "ok": len(errors) == 0,
        "hybrid_isolated": len(errors) == 0,
        "corp_dir": str(corp_resolved),
        "personal_dir": str(personal_resolved) if personal_resolved is not None else "",
        "errors": errors,
        "warnings": warnings,
    }


def _validate_endpoint_url(raw_url: str, tier: str) -> tuple[bool, str]:
    try:
        parsed = urllib.parse.urlsplit((raw_url or "").strip())
    except ValueError:
        return False, "invalid_url"
    scheme = parsed.scheme.lower()
    host = (parsed.hostname or "").lower()
    if not host:
        return False, "missing_host"
    if parsed.username or parsed.password:
        return False, "embedded_credentials_forbidden"
    if tier == "local-device":
        if host not in LOOPBACK_HOSTS:
            return False, "local_device_must_use_loopback"
        if scheme not in ("http", "https"):
            return False, "invalid_scheme"
        return True, "ok"
    if scheme != "https":
        return False, "remote_gateway_requires_https"
    return True, "ok"


def scan_text_dlp(text: str, extra_blocked_patterns: list[str] | None = None) -> dict[str, Any]:
    """Scan text for secrets and optional corporate DLP markers without echoing raw values."""
    findings: list[dict[str, Any]] = []
    redacted = text
    for kind, rx in SECRET_PATTERNS:
        matches = list(rx.finditer(text))
        if matches:
            findings.append({"kind": kind, "count": len(matches), "source": "builtin_secret"})
            redacted = rx.sub(f"[REDACTED:{kind}]", redacted)

    for idx, pat in enumerate(extra_blocked_patterns or []):
        clean = str(pat or "").strip()
        if not clean:
            continue
        try:
            rx = re.compile(clean, re.IGNORECASE)
        except re.error:
            findings.append({"kind": f"invalid_dlp_regex_{idx}", "count": 1, "source": "policy_error"})
            continue
        matches = list(rx.finditer(text))
        if matches:
            findings.append({"kind": f"corp_dlp_{idx}", "count": len(matches), "source": "corp_dlp"})
            redacted = rx.sub("[REDACTED:corp_dlp]", redacted)

    return {
        "ok": len(findings) == 0,
        "finding_count": len(findings),
        "findings": findings,
        "redacted_preview": redacted[:400],
    }


def _load_json_doc(path: Path) -> dict[str, Any]:
    raw = _read_regular_text(path)
    data = json.loads(raw)
    if not isinstance(data, dict):
        raise ValueError(f"JSON root must be an object: {path}")
    return data


def _effective_class(requested: str, mcp_class: str = "") -> str:
    req = (requested or "").strip().lower()
    if req not in DATA_CLASS_ORDER:
        raise ValueError(f"Unknown data class: {requested!r}")
    if not mcp_class:
        return req
    mc = mcp_class.strip().lower()
    if mc not in DATA_CLASS_ORDER:
        raise ValueError(f"Unknown MCP data class: {mcp_class!r}")
    return req if DATA_CLASS_ORDER[req] >= DATA_CLASS_ORDER[mc] else mc


def audit_policy(
    policy: dict[str, Any],
    mcp_catalog: dict[str, Any] | None = None,
    workspace_dir: Path | None = None,
) -> dict[str, Any]:
    """Fail-closed audit of corporate policy, gateway routes, ToS guards, and MCP catalog."""
    errors: list[str] = []
    warnings: list[str] = []

    if policy.get("schema") != SCHEMA_POLICY:
        errors.append(f"policy schema must be {SCHEMA_POLICY!r}")

    if workspace_dir is not None and _is_cloud_sync_path(workspace_dir):
        errors.append("workspace path appears to be inside a consumer cloud-sync folder")

    dlp_check = scan_text_dlp(json.dumps(policy, ensure_ascii=False))
    if not dlp_check["ok"]:
        errors.append(f"literal secret-like value detected in policy ({[f['kind'] for f in dlp_check['findings']]})")

    net = policy.get("network") if isinstance(policy.get("network"), dict) else {}
    bind_host = str(net.get("local_bind_host") or "127.0.0.1").strip().lower()
    if bind_host not in LOOPBACK_HOSTS:
        errors.append(f"local_bind_host must be loopback, got {bind_host!r}")
    if bool(net.get("allow_external_tunnels", False)):
        errors.append("allow_external_tunnels must be false in corporate mode")

    ca_env = str(net.get("ca_bundle_env") or "SSL_CERT_FILE").strip()
    ca_val = (os.environ.get(ca_env) or "").strip()
    if ca_val and not Path(ca_val).is_file():
        warnings.append(f"{ca_env} points to a non-existent file")

    routes = policy.get("routes")
    if not isinstance(routes, list) or not routes:
        errors.append("policy must define a non-empty 'routes' list")
        routes = []

    seen_ids: set[str] = set()
    corp_capable_count = 0
    for r in routes:
        if not isinstance(r, dict):
            errors.append("each route must be an object")
            continue
        rid = str(r.get("id") or "").strip()
        if not rid or rid in seen_ids:
            errors.append(f"missing or duplicate route id: {rid!r}")
            continue
        seen_ids.add(rid)

        tier = str(r.get("tier") or "").strip().lower()
        if tier not in VALID_TIERS:
            errors.append(f"route {rid}: invalid tier {tier!r}")
            continue

        ok_url, url_reason = _validate_endpoint_url(str(r.get("gateway_url") or ""), tier)
        if not ok_url:
            errors.append(f"route {rid}: invalid gateway_url ({url_reason})")

        if "api_key" in r and str(r.get("api_key") or "").strip():
            errors.append(f"route {rid}: literal 'api_key' is forbidden; use 'api_key_env'")

        allowed = r.get("allowed_classes")
        if not isinstance(allowed, list) or not allowed:
            errors.append(f"route {rid}: allowed_classes must be a non-empty list")
            continue
        clean_classes = {str(c).strip().lower() for c in allowed}
        bad_classes = clean_classes - set(DATA_CLASS_ORDER.keys())
        if bad_classes:
            errors.append(f"route {rid}: unknown data classes {sorted(bad_classes)}")

        if tier == "personal-sub":
            tos_ok = bool(r.get("tos_allows_corp_use", False))
            if not tos_ok and (clean_classes & {"corp-confidential", "corp-internal"}):
                errors.append(
                    f"route {rid}: personal-sub with tos_allows_corp_use=false cannot allow corp-internal/corp-confidential"
                )
            if "corp-confidential" in clean_classes:
                warnings.append(
                    f"route {rid}: personal-sub mapped to corp-confidential requires explicit legal & InfoSec sign-off"
                )

        if tier in ("corp-managed", "local-device") and "corp-confidential" in clean_classes:
            corp_capable_count += 1

    if corp_capable_count == 0:
        warnings.append("no corp-managed or local-device route accepts corp-confidential data")

    if mcp_catalog is not None:
        if mcp_catalog.get("schema") != SCHEMA_MCP:
            errors.append(f"mcp catalog schema must be {SCHEMA_MCP!r}")
        servers = mcp_catalog.get("servers")
        if not isinstance(servers, list):
            errors.append("mcp catalog 'servers' must be a list")
        else:
            for srv in servers:
                if not isinstance(srv, dict):
                    errors.append("each MCP server entry must be an object")
                    continue
                sid = str(srv.get("id") or "").strip()
                mode = str(srv.get("mode") or "read-only").strip().lower()
                dclass = str(srv.get("data_class") or "corp-confidential").strip().lower()
                if dclass not in DATA_CLASS_ORDER:
                    errors.append(f"mcp {sid}: invalid data_class {dclass!r}")
                if mode not in ("read-only", "scoped-write"):
                    errors.append(f"mcp {sid}: invalid mode {mode!r}")
                elif mode == "scoped-write":
                    warnings.append(f"mcp {sid}: mode=scoped-write requires human approval gate")

    return {
        "ok": len(errors) == 0,
        "errors": errors,
        "warnings": warnings,
        "route_count": len(routes),
        "corp_confidential_ready": corp_capable_count > 0,
    }


def select_route(
    policy: dict[str, Any],
    *,
    data_class: str,
    task: str = "general",
    mcp_catalog: dict[str, Any] | None = None,
    require_mcp: str = "",
) -> dict[str, Any]:
    """Deterministically pick the highest-priority compliant gateway route (fail-closed)."""
    mcp_class = ""
    if require_mcp:
        servers = (mcp_catalog or {}).get("servers") if isinstance(mcp_catalog, dict) else []
        matched = [
            s for s in (servers or []) if isinstance(s, dict) and str(s.get("id") or "").strip() == require_mcp
        ]
        if not matched:
            return {
                "ok": False,
                "error": f"unknown_mcp_server:{require_mcp}",
                "effective_class": data_class,
                "rejected": [],
            }
        mcp_class = str(matched[0].get("data_class") or "corp-confidential").strip().lower()

    effective = _effective_class(data_class, mcp_class)
    routes = policy.get("routes") if isinstance(policy.get("routes"), list) else []

    candidates: list[tuple[int, int, dict[str, Any]]] = []
    rejected: list[dict[str, str]] = []

    for idx, r in enumerate(routes):
        if not isinstance(r, dict):
            continue
        rid = str(r.get("id") or f"route-{idx}")
        if not bool(r.get("enabled", True)):
            rejected.append({"id": rid, "reason": "disabled"})
            continue
        tier = str(r.get("tier") or "").strip().lower()
        if tier not in VALID_TIERS:
            rejected.append({"id": rid, "reason": "invalid_tier"})
            continue
        ok_url, url_reason = _validate_endpoint_url(str(r.get("gateway_url") or ""), tier)
        if not ok_url:
            rejected.append({"id": rid, "reason": url_reason})
            continue
        allowed = {str(c).strip().lower() for c in (r.get("allowed_classes") or [])}
        if effective not in allowed:
            rejected.append({"id": rid, "reason": f"class_not_allowed:{effective}"})
            continue
        if tier == "personal-sub" and effective != "public" and not bool(r.get("tos_allows_corp_use", False)):
            rejected.append({"id": rid, "reason": "tos_blocks_corp_use"})
            continue
        tasks = [str(t).strip().lower() for t in (r.get("tasks") or ["general"])]
        task_clean = (task or "general").strip().lower()
        if task_clean not in tasks and "all" not in tasks and "general" not in tasks:
            rejected.append({"id": rid, "reason": f"task_mismatch:{task_clean}"})
            continue
        prio = int(r.get("priority", 100))
        task_bonus = 0 if task_clean in tasks else 1
        candidates.append((prio, task_bonus, r))

    if not candidates:
        return {
            "ok": False,
            "error": "no_compliant_route_fail_closed",
            "requested_class": data_class,
            "effective_class": effective,
            "mcp_elevated": bool(mcp_class and effective != data_class),
            "rejected": rejected,
        }

    candidates.sort(key=lambda item: (item[0], item[1], str(item[2].get("id") or "")))
    chosen = candidates[0][2]
    return {
        "ok": True,
        "requested_class": data_class,
        "effective_class": effective,
        "mcp_elevated": bool(mcp_class and effective != data_class),
        "selected": {
            "id": str(chosen.get("id")),
            "tier": str(chosen.get("tier")),
            "model": str(chosen.get("model") or ""),
            "gateway_url": str(chosen.get("gateway_url") or ""),
            "api_key_env": str(chosen.get("api_key_env") or ""),
            "via_corp_gateway": bool(chosen.get("via_corp_gateway", True)),
        },
        "rejected": rejected,
    }


def _default_policy() -> dict[str, Any]:
    return {
        "schema": SCHEMA_POLICY,
        "profile": "corp-strict",
        "network": {
            "local_bind_host": "127.0.0.1",
            "allow_external_tunnels": False,
            "ca_bundle_env": "SSL_CERT_FILE",
            "proxy_env": "HTTPS_PROXY",
        },
        "dlp": {
            "blocked_patterns": [
                r"\bINTERNAL-SECRET-PROJECT\b",
            ]
        },
        "routes": [
            {
                "id": "corp-gw-frontier",
                "tier": "corp-managed",
                "via_corp_gateway": True,
                "gateway_url": "https://llm-gateway.corp.example/v1",
                "model": "corp-frontier-coding",
                "api_key_env": "CORP_LLM_GATEWAY_TOKEN",
                "allowed_classes": ["corp-confidential", "corp-internal", "public"],
                "tasks": ["all"],
                "priority": 10,
                "enabled": True,
            },
            {
                "id": "local-ollama-device",
                "tier": "local-device",
                "via_corp_gateway": False,
                "gateway_url": "http://127.0.0.1:11434/v1",
                "model": "qwen3:14b",
                "api_key_env": "",
                "allowed_classes": ["corp-confidential", "corp-internal", "public"],
                "tasks": ["all"],
                "priority": 20,
                "enabled": True,
            },
            {
                "id": "corp-gw-byok-api",
                "tier": "byok-api",
                "via_corp_gateway": True,
                "gateway_url": "https://llm-gateway.corp.example/v1",
                "model": "byok-zero-retention-api",
                "api_key_env": "CORP_LLM_GATEWAY_TOKEN",
                "allowed_classes": ["corp-internal", "public"],
                "tasks": ["coding", "analysis", "writing", "general"],
                "priority": 30,
                "enabled": True,
            },
            {
                "id": "corp-gw-personal-sub",
                "tier": "personal-sub",
                "via_corp_gateway": True,
                "gateway_url": "https://llm-gateway.corp.example/v1",
                "model": "personal-sub-alias",
                "api_key_env": "CORP_LLM_GATEWAY_TOKEN",
                "tos_allows_corp_use": False,
                "allowed_classes": ["public"],
                "tasks": ["writing", "analysis", "general"],
                "priority": 90,
                "enabled": True,
            },
        ],
    }


def _default_mcp_catalog() -> dict[str, Any]:
    return {
        "schema": SCHEMA_MCP,
        "default_mode": "read-only",
        "servers": [
            {
                "id": "corp-git",
                "title": "Corporate Git (GHE / GitLab)",
                "mode": "read-only",
                "data_class": "corp-confidential",
                "transport": "stdio",
            },
            {
                "id": "corp-tracker",
                "title": "Corporate Issue Tracker (Jira / Linear)",
                "mode": "read-only",
                "data_class": "corp-confidential",
                "transport": "stdio",
            },
            {
                "id": "corp-wiki",
                "title": "Corporate Knowledge Base (Confluence / Internal Docs)",
                "mode": "read-only",
                "data_class": "corp-confidential",
                "transport": "stdio",
            },
        ],
    }


def _default_corp_agents_md() -> str:
    return (
        "# AGENTS.md — AIWA Corporate Edition (corp-strict)\n\n"
        "## Hard Security & Data Boundaries\n"
        "1. **Zero Exfiltration:** Never send `corp-confidential` or `corp-internal` data outside the approved Corporate LLM Gateway or local loopback model.\n"
        "2. **Provider License / ToS Guard:** Never route corporate data through a `personal-sub` alias unless `tos_allows_corp_use: true` and approved by InfoSec.\n"
        "3. **Read-Only MCP by Default:** Corporate MCP tools run read-only; any write action requires explicit human confirmation.\n"
        "4. **Zero Secrets in Git / Prompts:** Run `corp_edition.py scan` and `gitleaks` before commits or outbound messages.\n"
        "5. **Loopback Only:** Never expose local AIWA web panels via external tunnels on corporate devices.\n"
        "6. **Hybrid Isolation:** Never mount personal MCP servers (Gmail/Drive/Telegram/personal wiki) or personal tokens into a corporate agent session.\n"
    )


def _default_hybrid_gitconfig_example() -> str:
    return (
        "# Copy to .gitconfig-corp and include from ~/.gitconfig via:\n"
        "#   [includeIf \"gitdir:~/work/aiwa-corp/\"]\n"
        "#       path = ~/work/aiwa-corp/.gitconfig-corp\n"
        "[user]\n"
        "    name = Your Corporate Name\n"
        "    email = you@corp.example\n"
        "[core]\n"
        "    sshCommand = ssh -i ~/.ssh/id_ed25519_corp -o IdentitiesOnly=yes\n"
    )


def _default_hybrid_shell_env_example(target_dir: Path) -> str:
    return (
        "# Source this file (or copy to .envrc for direnv) when entering your corporate workspace.\n"
        "# Scrubs personal AIWA/consumer env vars so corporate and personal contours never mix.\n"
        "unset TELEGRAM_BOT_TOKEN TELEGRAM_CHAT_ID PERSONAL_GITHUB_TOKEN\n"
        "unset PERSONAL_OPENAI_API_KEY PERSONAL_ANTHROPIC_API_KEY PERSONAL_GEMINI_API_KEY\n"
        "unset AIWA_PERSONAL_TOKEN GMAIL_TOKEN GDRIVE_TOKEN\n\n"
        f"export AIWS_ROOT=\"{target_dir}\"\n"
        f"export AIWS_PROFILE=\"{target_dir}/corp-policy.json\"\n"
        f"export CLAUDE_CONFIG_DIR=\"{target_dir}/.agent-home/claude\"\n"
        f"export CODEX_HOME=\"{target_dir}/.agent-home/codex\"\n"
        "# export SSL_CERT_FILE=\"/path/to/corp-root-ca.pem\"\n"
        "# export HTTPS_PROXY=\"http://proxy.corp.example:8080\"\n"
        "# export CORP_LLM_GATEWAY_TOKEN=\"<load from corporate SSO / keychain>\"\n"
    )


def _default_hybrid_mcp_json() -> str:
    return json.dumps(
        {
            "_comment": "Project-scoped corporate MCP config (read-only). Never add personal Gmail/Drive/Telegram servers here.",
            "mcpServers": {},
        },
        ensure_ascii=False,
        indent=2,
    ) + "\n"


def init_corp_workspace(target_dir: Path, *, apply: bool = False, hybrid: bool = False) -> dict[str, Any]:
    """Scaffold an individual corporate AIWA workspace (dry-run by default)."""
    if _is_cloud_sync_path(target_dir):
        return {
            "ok": False,
            "applied": False,
            "error": "refusing_cloud_sync_path",
            "target_dir": str(target_dir),
        }

    planned = {
        "AGENTS.md": _default_corp_agents_md(),
        "corp-policy.json": json.dumps(_default_policy(), ensure_ascii=False, indent=2) + "\n",
        "corp-mcp.json": json.dumps(_default_mcp_catalog(), ensure_ascii=False, indent=2) + "\n",
    }
    if hybrid:
        planned[".gitconfig-corp.example"] = _default_hybrid_gitconfig_example()
        planned["corp-shell.env.example"] = _default_hybrid_shell_env_example(target_dir)
        planned[".mcp.json"] = _default_hybrid_mcp_json()

    written: list[str] = []
    skipped: list[str] = []
    if apply:
        target_dir.mkdir(parents=True, exist_ok=True)
        for name, content in planned.items():
            dst = target_dir / name
            if dst.exists():
                skipped.append(name)
                continue
            dst.write_text(content, encoding="utf-8")
            written.append(name)

    return {
        "ok": True,
        "applied": bool(apply),
        "hybrid": bool(hybrid),
        "target_dir": str(target_dir),
        "planned_files": sorted(planned.keys()),
        "written": written,
        "skipped": skipped,
    }


def run_demo(*, as_json: bool = False) -> int:
    """Zero-network end-to-end rehearsal of AIWA Corporate Edition."""
    with tempfile.TemporaryDirectory() as td:
        ws = Path(td) / "corp-aiwa"
        personal_ws = Path(td) / "personal-aiwa"
        personal_ws.mkdir(parents=True, exist_ok=True)
        init_res = init_corp_workspace(ws, apply=True, hybrid=True)
        policy = _load_json_doc(ws / "corp-policy.json")
        mcp = _load_json_doc(ws / "corp-mcp.json")
        doc_res = audit_policy(policy, mcp, ws)
        hybrid_res = audit_hybrid_isolation(
            ws,
            personal_dir=personal_ws,
            env={
                "AIWS_ROOT": str(ws),
                "CLAUDE_CONFIG_DIR": str(ws / ".agent-home" / "claude"),
                "CODEX_HOME": str(ws / ".agent-home" / "codex"),
            },
            mcp_catalog=mcp,
        )
        route_conf = select_route(policy, data_class="corp-confidential", task="coding", mcp_catalog=mcp)
        route_mcp_elevated = select_route(
            policy,
            data_class="public",
            task="analysis",
            mcp_catalog=mcp,
            require_mcp="corp-tracker",
        )
        only_personal = dict(policy)
        only_personal["routes"] = [r for r in policy["routes"] if r["tier"] == "personal-sub"]
        route_blocked = select_route(only_personal, data_class="corp-confidential", task="writing")
        dlp_res = scan_text_dlp(
            "Check token ghp_" + "A" * 24 + " and INTERNAL-SECRET-PROJECT",
            policy.get("dlp", {}).get("blocked_patterns"),
        )

        summary = {
            "ok": bool(
                init_res["ok"]
                and doc_res["ok"]
                and hybrid_res["ok"]
                and route_conf["ok"]
                and route_conf["selected"]["tier"] == "corp-managed"
                and route_mcp_elevated["ok"]
                and route_mcp_elevated["effective_class"] == "corp-confidential"
                and not route_blocked["ok"]
                and not dlp_res["ok"]
            ),
            "demo": True,
            "doctor_ok": doc_res["ok"],
            "hybrid_isolated": hybrid_res["ok"],
            "corp_confidential_route": route_conf.get("selected", {}).get("id"),
            "mcp_elevated_class": route_mcp_elevated.get("effective_class"),
            "personal_sub_fail_closed": not route_blocked["ok"],
            "dlp_findings": dlp_res["finding_count"],
        }
        if as_json:
            print(json.dumps(summary, ensure_ascii=False, indent=2))
        else:
            print(json.dumps(summary, ensure_ascii=False))
        return 0 if summary["ok"] else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="AIWA Corporate Edition (Individual Enterprise Mode)")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_init = sub.add_parser("init", help="Scaffold a corp-strict AIWA workspace (dry-run by default).")
    p_init.add_argument("target_dir", help="Target local directory outside cloud sync folders.")
    p_init.add_argument("--hybrid", action="store_true", help="Include hybrid coexistence isolation templates (.gitconfig-corp, corp-shell.env, .mcp.json).")
    p_init.add_argument("--apply", action="store_true", help="Actually create missing files.")
    p_init.add_argument("--json", action="store_true")

    p_doc = sub.add_parser("doctor", help="Audit corp-policy.json and corp-mcp.json for fail-closed compliance.")
    p_doc.add_argument("config_dir", help="Directory containing corp-policy.json (and optional corp-mcp.json).")
    p_doc.add_argument("--json", action="store_true")

    p_hyb = sub.add_parser("hybrid-check", help="Verify fail-closed isolation between Corporate and Personal AIWA contours.")
    p_hyb.add_argument("corp_dir", help="Corporate AIWA workspace directory.")
    p_hyb.add_argument("--personal-dir", default="", help="Optional Personal AIWA workspace directory to verify disjointness.")
    p_hyb.add_argument("--json", action="store_true")

    p_route = sub.add_parser("route", help="Select highest-priority compliant Corporate LLM Gateway route.")
    p_route.add_argument("policy_file", help="Path to corp-policy.json.")
    p_route.add_argument("--class", dest="data_class", required=True, choices=tuple(DATA_CLASS_ORDER.keys()))
    p_route.add_argument("--task", default="general")
    p_route.add_argument("--mcp-catalog", default="", help="Optional path to corp-mcp.json.")
    p_route.add_argument("--require-mcp", default="", help="MCP server ID whose data_class elevates routing.")
    p_route.add_argument("--json", action="store_true")

    p_scan = sub.add_parser("scan", help="Run pre-flight DLP & secret scan on a text file.")
    p_scan.add_argument("file", help="Text file to scan.")
    p_scan.add_argument("--policy", default="", help="Optional corp-policy.json for custom DLP patterns.")
    p_scan.add_argument("--json", action="store_true")

    p_demo = sub.add_parser("demo", help="Run offline zero-network rehearsal.")
    p_demo.add_argument("--json", action="store_true")

    args = parser.parse_args(argv)

    if args.cmd == "demo":
        return run_demo(as_json=bool(args.json))

    if args.cmd == "init":
        res = init_corp_workspace(Path(args.target_dir), apply=bool(args.apply), hybrid=bool(args.hybrid))
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0 if res["ok"] else 1

    if args.cmd == "doctor":
        cdir = Path(args.config_dir)
        policy = _load_json_doc(cdir / "corp-policy.json")
        mcp_path = cdir / "corp-mcp.json"
        mcp = _load_json_doc(mcp_path) if mcp_path.is_file() else None
        res = audit_policy(policy, mcp, cdir)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0 if res["ok"] else 1

    if args.cmd == "hybrid-check":
        cdir = Path(args.corp_dir)
        pdir = Path(args.personal_dir) if args.personal_dir else None
        res = audit_hybrid_isolation(cdir, personal_dir=pdir)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0 if res["ok"] else 1

    if args.cmd == "route":
        policy = _load_json_doc(Path(args.policy_file))
        mcp = _load_json_doc(Path(args.mcp_catalog)) if args.mcp_catalog else None
        res = select_route(
            policy,
            data_class=args.data_class,
            task=args.task,
            mcp_catalog=mcp,
            require_mcp=args.require_mcp,
        )
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0 if res["ok"] else 2

    if args.cmd == "scan":
        text = _read_regular_text(Path(args.file))
        extra = []
        if args.policy:
            pol = _load_json_doc(Path(args.policy))
            extra = list((pol.get("dlp") or {}).get("blocked_patterns") or [])
        res = scan_text_dlp(text, extra)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0 if res["ok"] else 2

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
