"""Portable Multi-Provider Dynamic Workflow Engine (Public Beta, Python stdlib + SQLite 0600 WAL).

Key invariants:
  - Shadow Mode by default (zero side effects until explicit `mode="opt-in"`).
  - Fail-closed execution: refuses to fake success when `step_runner` is None unless `dry_run=True`.
  - No-PAYG: rejects paid API providers even if explicitly pinned in custom DAGs.
  - Privacy gates: `confidential` routes strictly to `local_ollama` and blocks fail-closed if offline.
  - Cross-model critic: enforces `critic_provider != implementer_provider` on planning and failover.
  - Parallel DAG execution via `ThreadPoolExecutor` with Kahn's cycle check, pause/resume/crash
    recovery, strict idempotency, and secret redaction.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
import contextlib
import copy
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import sqlite3
import stat
import threading
from typing import Any, Callable, Iterator
import uuid

VALID_MODES = frozenset({"shadow", "opt-in"})
VALID_PRIVACY = frozenset({"public", "personal", "confidential"})
VALID_STEP_KINDS = frozenset({"research", "research_optional", "implement", "execute", "critic"})
ROUTINE_LOCAL_CAPABILITIES = frozenset({"summarize", "classify", "draft", "writing", "research", "audit", "critic"})
MAX_DECOMPOSITION_DEPTH = 3

REGIME_POLICIES: dict[str, dict[str, Any]] = {
    "Abundance": {"max_parallel_workers": 4, "prefer_local_offload": False},
    "Balanced": {"max_parallel_workers": 3, "prefer_local_offload": True},
    "Constrained": {"max_parallel_workers": 2, "prefer_local_offload": True},
    "Critical": {"max_parallel_workers": 1, "prefer_local_offload": True},
}

DEFAULT_PROVIDER_CATALOG: dict[str, dict[str, Any]] = {
    "codex": {
        "tier": "subscription",
        "no_payg": True,
        "capabilities": ["coding", "refactor", "testing", "critic", "research"],
        "privacy_max": "personal",
    },
    "claude": {
        "tier": "subscription",
        "no_payg": True,
        "capabilities": ["reasoning", "architecture", "coding", "writing", "critic", "research"],
        "privacy_max": "personal",
    },
    "gemini": {
        "tier": "subscription",
        "no_payg": True,
        "capabilities": ["reasoning", "architecture", "coding", "research", "critic"],
        "privacy_max": "personal",
    },
    "local_ollama": {
        "tier": "local",
        "no_payg": True,
        "capabilities": ["summarize", "classify", "draft", "writing", "research", "audit", "confidential", "coding_light", "critic"],
        "privacy_max": "confidential",
    },
}

SECRET_RE = re.compile(
    r"(?:"
    r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]*?(?:-----END [A-Z0-9 ]*PRIVATE KEY-----|\Z)"
    r"|\bgh[pousr]_[A-Za-z0-9]{20,}\b"
    r"|\bgithub_pat_[A-Za-z0-9_]{20,}\b"
    r"|\bsk-(?:proj-|ant-api\d+-)?[A-Za-z0-9_-]{20,}\b"
    r"|\bAIza[0-9A-Za-z_-]{30,}\b"
    r"|\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"
    r"|\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b"
    r"|\bBearer\s+(?=[A-Za-z0-9._~+/=-]*(?:[0-9._~+/=-]|(?-i:[A-Z])))[A-Za-z0-9._~+/=-]{12,}\b"
    r"|(?<![A-Za-z0-9])(?:api[_-]?key|access[_-]?token|refresh[_-]?token|client[_-]?secret|password|passwd)\s*[:=]\s*['\"]?[^\s'\"]{8,}"
    r")",
    re.IGNORECASE,
)

StepRunnerFn = Callable[[dict[str, Any], dict[str, Any]], dict[str, Any]]
_UMASK_LOCK = threading.Lock()


def utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def has_secret(text: str) -> bool:
    return bool(SECRET_RE.search(str(text or "")))


def redact_secrets(text: str) -> str:
    return SECRET_RE.sub("[REDACTED]", str(text or ""))


def evaluate_quotas(
    live_quotas: dict[str, Any] | None = None,
    *,
    catalog: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Classify provider and fleet FinOps regimes from a quota snapshot (No-PAYG enforced)."""
    cat = dict(catalog or DEFAULT_PROVIDER_CATALOG)
    raw_provs = (live_quotas or {}).get("providers") if isinstance(live_quotas, dict) else {}
    if not isinstance(raw_provs, dict):
        raw_provs = {}

    providers_out: dict[str, dict[str, Any]] = {}
    cloud_rems: list[float] = []
    for pname, meta in cat.items():
        if not isinstance(meta, dict):
            continue
        tier = str(meta.get("tier") or "").strip().lower()
        if meta.get("no_payg") is not True or tier not in {"local", "subscription"}:
            continue
        pinfo = raw_provs.get(pname) if isinstance(raw_provs.get(pname), dict) else {}
        if tier == "local":
            nodes = pinfo.get("nodes") if isinstance(pinfo.get("nodes"), list) else []
            online = [str(n.get("id") or "node") for n in nodes if isinstance(n, dict) and str(n.get("state") or "").lower() == "online"]
            if not nodes and str(pinfo.get("status") or "").lower() == "ok":
                online = ["local"]
            rem = 100.0 if online else 0.0
            regime = "Abundance" if online else "Critical"
            providers_out[pname] = {
                "provider": pname,
                "tier": "local",
                "no_payg": True,
                "online_nodes": online,
                "remaining_pct": rem,
                "regime": regime,
                "surplus_opportunity": bool(online),
                "capabilities": list(meta.get("capabilities") or []),
            }
            continue

        status = str(pinfo.get("status") or "unknown").lower()
        used = pinfo.get("used_percent")
        if used is None and isinstance(pinfo.get("windows"), list) and pinfo["windows"]:
            used_vals = [float(w["used_percent"]) for w in pinfo["windows"] if isinstance(w, dict) and isinstance(w.get("used_percent"), (int, float))]
            used = max(used_vals) if used_vals else None
        if status == "error":
            rem = 0.0
            regime = "Critical"
        elif isinstance(used, (int, float)):
            rem = round(max(0.0, 100.0 - float(used)), 2)
            regime = "Abundance" if rem >= 65.0 else ("Balanced" if rem >= 35.0 else ("Constrained" if rem >= 15.0 else "Critical"))
            cloud_rems.append(rem)
        else:
            rem = None
            regime = "Balanced"
        providers_out[pname] = {
            "provider": pname,
            "tier": "subscription",
            "no_payg": True,
            "remaining_pct": rem,
            "regime": regime,
            "surplus_opportunity": bool(pinfo.get("surplus_opportunity")),
            "capabilities": list(meta.get("capabilities") or []),
        }

    if cloud_rems:
        top = sorted(cloud_rems)[-2:]
        fleet_rem = round(sum(top) / len(top), 2)
        fleet_regime = "Abundance" if fleet_rem >= 65.0 else ("Balanced" if fleet_rem >= 35.0 else ("Constrained" if fleet_rem >= 15.0 else "Critical"))
    else:
        fleet_rem = None
        fleet_regime = "Balanced"

    return {
        "ok": True,
        "no_payg_enforced": True,
        "fleet_regime": fleet_regime,
        "fleet_remaining_pct": fleet_rem,
        "policy": dict(REGIME_POLICIES[fleet_regime]),
        "providers": providers_out,
    }


def select_executor(
    *,
    capability: str,
    privacy_class: str,
    finops: dict[str, Any],
    exclude_providers: set[str] | None = None,
    available_providers: set[str] | None = None,
    prefer_local: bool = False,
) -> tuple[str, str]:
    """Select best No-PAYG executor respecting privacy bounds, availability, and FinOps regime."""
    providers = finops.get("providers") if isinstance(finops.get("providers"), dict) else {}
    excluded = {p.lower() for p in (exclude_providers or set())}
    allowed = {p.lower() for p in available_providers} if available_providers is not None else None

    if privacy_class == "confidential":
        loc = providers.get("local_ollama")
        if loc and loc.get("online_nodes") and (allowed is None or "local_ollama" in allowed):
            return "local_ollama", "privacy_confidential_local_only"
        return "blocked_confidential_local_offline", "privacy_fail_closed_no_local_node"

    candidates: list[tuple[float, str, str]] = []
    fleet_policy = finops.get("policy") or REGIME_POLICIES["Balanced"]
    want_local = prefer_local or bool(fleet_policy.get("prefer_local_offload"))

    for pname, info in providers.items():
        if pname.lower() in excluded or not info.get("no_payg", False):
            continue
        if allowed is not None and pname.lower() not in allowed:
            continue
        caps = set(info.get("capabilities") or [])
        tier = info.get("tier")
        regime = str(info.get("regime") or "Balanced")
        rem = info.get("remaining_pct")

        if tier == "local":
            if not info.get("online_nodes"):
                continue
            cap_match = 1.0 if (capability in caps or capability in ROUTINE_LOCAL_CAPABILITIES) else 0.35
            bonus = 40.0 if (want_local and capability in ROUTINE_LOCAL_CAPABILITIES) else 8.0
            candidates.append((50.0 * cap_match + bonus, pname, "local_zero_cost"))
            continue

        penalty = -60.0 if (regime == "Critical" and (rem is None or float(rem) < 15.0)) else (-15.0 if regime == "Constrained" else 0.0)
        cap_match = 1.0 if capability in caps else 0.45
        rem_score = float(rem) * 0.4 if isinstance(rem, (int, float)) else 20.0
        surplus_bonus = 18.0 if info.get("surplus_opportunity") else 0.0
        reason = "surplus_before_reset" if surplus_bonus > 0 else f"regime_{regime.lower()}"
        candidates.append((50.0 * cap_match + rem_score + surplus_bonus + penalty, pname, reason))

    if not candidates:
        return "deferred_quota_wait", "no_healthy_provider"
    candidates.sort(key=lambda x: (-x[0], x[1]))
    if candidates[0][0] < 0:
        return "deferred_quota_wait", "all_providers_critical_owner_reserve"
    return candidates[0][1], candidates[0][2]


def validate_custom_dag(custom_steps: Any) -> list[dict[str, Any]]:
    """Validate custom DAG schema, kinds, depths, secret guards, and acyclicity (Kahn's algorithm)."""
    if not isinstance(custom_steps, list) or not custom_steps or len(custom_steps) > 24:
        raise ValueError("custom_steps must be a list of 1 to 24 step dicts")
    normalized: list[dict[str, Any]] = []
    ids: list[str] = []
    seen: set[str] = set()
    deps_map: dict[str, list[str]] = {}
    for idx, st in enumerate(custom_steps, start=1):
        if not isinstance(st, dict):
            raise ValueError(f"custom step #{idx} must be a dict")
        key = str(st.get("key") or st.get("id") or f"s{idx}").strip()
        if not key or key in seen:
            raise ValueError(f"duplicate or empty step key: {key!r}")
        title = str(st.get("title") or key).strip()
        kind = str(st.get("kind") or "execute").strip().lower()
        if kind not in VALID_STEP_KINDS:
            raise ValueError(f"unsupported step kind: {kind!r}")
        cap = str(st.get("capability") or ("critic" if kind == "critic" else ("research" if "research" in kind else "coding"))).strip().lower()
        pin = str(st.get("provider") or "").strip().lower()
        for field in (key, title, kind, cap, pin):
            if has_secret(field):
                raise ValueError("secret rejected from custom step definition")
        depth = int(st.get("depth") if st.get("depth") is not None else 1)
        if depth < 1 or depth > MAX_DECOMPOSITION_DEPTH:
            raise ValueError(f"step depth must be between 1 and {MAX_DECOMPOSITION_DEPTH}")
        raw_deps = st.get("depends_on") if st.get("depends_on") is not None else []
        if not isinstance(raw_deps, list):
            raise ValueError(f"depends_on must be a list in step {key!r}")
        dedup_deps = list(dict.fromkeys(str(d).strip() for d in raw_deps if str(d).strip()))
        seen.add(key)
        ids.append(key)
        deps_map[key] = dedup_deps
        normalized.append({**st, "key": key, "title": title, "kind": kind, "capability": cap, "provider": pin, "depth": depth, "depends_on": dedup_deps})

    for key, deps in deps_map.items():
        for d in deps:
            if d not in seen:
                raise ValueError(f"unknown dependency {d!r} in step {key!r}")
    in_deg = {k: len(deps_map[k]) for k in ids}
    queue = [k for k in ids if in_deg[k] == 0]
    visited = 0
    while queue:
        cur = queue.pop(0)
        visited += 1
        for k in ids:
            if cur in deps_map[k]:
                in_deg[k] -= 1
                if in_deg[k] == 0:
                    queue.append(k)
    if visited != len(ids):
        raise ValueError("cycle detected in custom_steps DAG")
    return normalized


class WorkflowStore:
    """Symlink-safe 0600 SQLite WAL store for portable Dynamic Workflows."""

    def __init__(self, db_path: Path | str) -> None:
        self.db_path = Path(db_path)
        self._lock = threading.RLock()
        self._ensure_schema()

    def _assert_not_symlink(self) -> None:
        if self.db_path.parent.is_symlink():
            raise OSError(f"refusing symlinked workflow db parent: {self.db_path.parent}")
        for suffix in ("", "-wal", "-shm", "-journal"):
            cand = Path(f"{self.db_path}{suffix}")
            if cand.is_symlink():
                raise OSError(f"refusing symlinked workflow db path: {cand}")
            if cand.exists() and not stat.S_ISREG(cand.lstat().st_mode):
                raise OSError(f"refusing non-regular workflow db path: {cand}")

    @contextlib.contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        self._assert_not_symlink()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with _UMASK_LOCK:
            old_umask = os.umask(0o077)
            try:
                conn = sqlite3.connect(str(self.db_path), timeout=10.0)
                conn.row_factory = sqlite3.Row
                conn.execute("PRAGMA journal_mode=WAL")
                conn.execute("PRAGMA busy_timeout=5000")
            finally:
                os.umask(old_umask)
        for suffix in ("", "-wal", "-shm"):
            cand = Path(f"{self.db_path}{suffix}")
            if cand.exists() and not cand.is_symlink() and stat.S_ISREG(cand.lstat().st_mode):
                try:
                    os.chmod(cand, 0o600)
                except OSError:
                    pass
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    def _ensure_schema(self) -> None:
        with self._lock, self.connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS workflows (
                    id TEXT PRIMARY KEY,
                    project TEXT NOT NULL,
                    goal TEXT NOT NULL,
                    mode TEXT NOT NULL,
                    privacy_class TEXT NOT NULL,
                    status TEXT NOT NULL,
                    critic_result_json TEXT NOT NULL DEFAULT '{}',
                    plan_history_json TEXT NOT NULL DEFAULT '[]',
                    evidence_json TEXT NOT NULL DEFAULT '[]',
                    usage_json TEXT NOT NULL DEFAULT '{}',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS workflow_steps (
                    id TEXT PRIMARY KEY,
                    workflow_id TEXT NOT NULL,
                    seq INTEGER NOT NULL,
                    title TEXT NOT NULL,
                    kind TEXT NOT NULL,
                    required_capability TEXT NOT NULL,
                    assigned_provider TEXT NOT NULL,
                    selection_reason TEXT NOT NULL DEFAULT '',
                    depends_on_json TEXT NOT NULL DEFAULT '[]',
                    status TEXT NOT NULL,
                    attempts INTEGER NOT NULL DEFAULT 0,
                    output_summary TEXT NOT NULL DEFAULT '',
                    error TEXT NOT NULL DEFAULT ''
                );
                """
            )


class PortableWorkflowEngine:
    """Self-contained multi-provider Dynamic Workflow DAG orchestrator."""

    def __init__(
        self,
        store: WorkflowStore,
        *,
        step_runner: StepRunnerFn | None = None,
        catalog: dict[str, dict[str, Any]] | None = None,
        available_providers: set[str] | None = None,
    ) -> None:
        self.store = store
        self.step_runner = step_runner
        self.catalog = dict(catalog or DEFAULT_PROVIDER_CATALOG)
        self.available_providers = {p.lower() for p in available_providers} if available_providers is not None else None

    def plan_workflow(
        self,
        *,
        project: str,
        goal: str,
        mode: str = "shadow",
        privacy_class: str = "personal",
        custom_steps: list[dict[str, Any]] | None = None,
        live_quotas: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        mode_s = str(mode or "shadow").strip().lower()
        if mode_s not in VALID_MODES:
            raise PermissionError(f"unsupported mode {mode_s!r}; allowed: shadow, opt-in")
        priv = str(privacy_class or "personal").strip().lower()
        if priv not in VALID_PRIVACY:
            raise ValueError(f"invalid privacy_class: {priv!r}")
        if has_secret(project) or has_secret(goal):
            raise ValueError("secret rejected from workflow goal or project")

        finops = evaluate_quotas(live_quotas, catalog=self.catalog)
        elig = finops["providers"]
        raw_steps = custom_steps or [
            {"key": "research", "title": "Research & architecture", "kind": "research", "capability": "research", "depends_on": []},
            {"key": "implement", "title": "Implement & test", "kind": "implement", "capability": "coding", "depends_on": ["research"]},
            {"key": "critic", "title": "Independent cross-model critic", "kind": "critic", "capability": "critic", "depends_on": ["implement"]},
        ]
        norm = validate_custom_dag(raw_steps)

        wf_id = f"wf_{uuid.uuid4().hex[:10]}"
        assigned: dict[str, tuple[str, str]] = {}
        impl_provs: set[str] = set()

        for cs in norm:
            if cs["kind"] == "critic":
                continue
            pin = cs["provider"]
            if pin and priv != "confidential":
                if pin not in elig or not elig[pin].get("no_payg", False):
                    raise ValueError(f"No-PAYG or unknown provider rejected: {pin}")
                prov, reason = (pin, "explicit_pin") if (self.available_providers is None or pin in self.available_providers) else (f"deferred_provider_unavailable:{pin}", "pinned_provider_unavailable")
            else:
                prov, reason = select_executor(
                    capability=cs["capability"],
                    privacy_class=priv,
                    finops=finops,
                    available_providers=self.available_providers,
                )
            assigned[cs["key"]] = (prov, reason)
            if cs["kind"] in {"implement", "execute"}:
                impl_provs.add(prov)

        for cs in norm:
            if cs["kind"] != "critic":
                continue
            pin = cs["provider"]
            excl = set(impl_provs) if priv != "confidential" else set()
            if pin and priv != "confidential":
                if pin not in elig or not elig[pin].get("no_payg", False):
                    raise ValueError(f"No-PAYG or unknown provider rejected: {pin}")
                if pin in impl_provs:
                    raise ValueError(f"cross-model critic violation: critic pin {pin!r} matches implementer")
                if self.available_providers is not None and pin not in self.available_providers:
                    prov, reason = f"deferred_provider_unavailable:{pin}", "pinned_provider_unavailable"
                else:
                    prov, reason = pin, "explicit_pin"
            else:
                prov, reason = select_executor(
                    capability="critic",
                    privacy_class=priv,
                    finops=finops,
                    exclude_providers=excl,
                    available_providers=self.available_providers,
                )
            assigned[cs["key"]] = (prov, reason)

        id_map = {cs["key"]: f"{wf_id}_{cs['key']}" for cs in norm}
        any_blocked = any(p.startswith("blocked_") for p, _ in assigned.values())
        any_deferred = any(p.startswith("deferred_") for p, _ in assigned.values())
        wf_status = "blocked" if any_blocked else ("deferred" if any_deferred else ("shadow" if mode_s == "shadow" else "planned"))
        step_status = "blocked" if any_blocked else ("deferred" if any_deferred else ("shadow" if mode_s == "shadow" else "pending"))
        now = utc_now()
        plan_hist = [{"ts": now, "trigger": "initial_plan", "regime": finops["fleet_regime"], "mode": mode_s}]

        with self.store._lock, self.store.connect() as conn:
            conn.execute(
                """INSERT INTO workflows
                   (id, project, goal, mode, privacy_class, status, plan_history_json, created_at, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (wf_id, project.strip(), goal.strip(), mode_s, priv, wf_status, json.dumps(plan_hist), now, now),
            )
            for seq, cs in enumerate(norm, start=1):
                prov, reason = assigned[cs["key"]]
                deps = [id_map[d] for d in cs["depends_on"]]
                conn.execute(
                    """INSERT INTO workflow_steps
                       (id, workflow_id, seq, title, kind, required_capability, assigned_provider, selection_reason, depends_on_json, status)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (id_map[cs["key"]], wf_id, seq, cs["title"], cs["kind"], cs["capability"], prov, reason, json.dumps(deps), step_status),
                )
        return self.get_workflow(wf_id)

    def get_workflow(self, wf_id: str) -> dict[str, Any]:
        with self.store._lock, self.store.connect() as conn:
            w = conn.execute("SELECT * FROM workflows WHERE id = ?", (wf_id,)).fetchone()
            if not w:
                raise KeyError(f"workflow not found: {wf_id}")
            rows = conn.execute("SELECT * FROM workflow_steps WHERE workflow_id = ? ORDER BY seq ASC", (wf_id,)).fetchall()
        return {
            "id": w["id"],
            "project": w["project"],
            "goal": w["goal"],
            "mode": w["mode"],
            "privacy_class": w["privacy_class"],
            "status": w["status"],
            "critic_result": json.loads(w["critic_result_json"] or "{}"),
            "plan_history": json.loads(w["plan_history_json"] or "[]"),
            "evidence": json.loads(w["evidence_json"] or "[]"),
            "usage": json.loads(w["usage_json"] or "{}"),
            "created_at": w["created_at"],
            "updated_at": w["updated_at"],
            "steps": [
                {
                    "id": r["id"],
                    "seq": r["seq"],
                    "title": r["title"],
                    "kind": r["kind"],
                    "required_capability": r["required_capability"],
                    "assigned_provider": r["assigned_provider"],
                    "selection_reason": r["selection_reason"],
                    "depends_on": json.loads(r["depends_on_json"] or "[]"),
                    "status": r["status"],
                    "attempts": r["attempts"],
                    "output_summary": r["output_summary"],
                    "error": r["error"],
                }
                for r in rows
            ],
        }

    def list_workflows(self, limit: int = 20) -> list[dict[str, Any]]:
        with self.store._lock, self.store.connect() as conn:
            rows = conn.execute("SELECT id FROM workflows ORDER BY created_at DESC LIMIT ?", (max(1, min(100, limit)),)).fetchall()
        return [self.get_workflow(r["id"]) for r in rows]

    def pause(self, wf_id: str) -> dict[str, Any]:
        wf = self.get_workflow(wf_id)
        if wf["status"] in {"completed", "failed", "cancelled", "blocked", "deferred", "shadow"}:
            return wf
        with self.store._lock, self.store.connect() as conn:
            conn.execute("UPDATE workflows SET status = 'paused', updated_at = ? WHERE id = ?", (utc_now(), wf_id))
        return self.get_workflow(wf_id)

    def resume(self, wf_id: str) -> dict[str, Any]:
        wf = self.get_workflow(wf_id)
        if wf["status"] != "paused":
            return wf
        with self.store._lock, self.store.connect() as conn:
            conn.execute("UPDATE workflows SET status = 'planned', updated_at = ? WHERE id = ?", (utc_now(), wf_id))
        return self.get_workflow(wf_id)

    def cancel(self, wf_id: str) -> dict[str, Any]:
        with self.store._lock, self.store.connect() as conn:
            conn.execute("UPDATE workflows SET status = 'cancelled', updated_at = ? WHERE id = ?", (utc_now(), wf_id))
            conn.execute("UPDATE workflow_steps SET status = 'cancelled' WHERE workflow_id = ? AND status IN ('pending', 'running')", (wf_id,))
        return self.get_workflow(wf_id)

    def recover_after_restart(self) -> dict[str, int]:
        """Reset crashed `running` workflows and steps cleanly without losing completed work."""
        now = utc_now()
        with self.store._lock, self.store.connect() as conn:
            r_steps = conn.execute(
                "UPDATE workflow_steps SET status = 'pending', attempts = CASE WHEN attempts > 0 THEN attempts - 1 ELSE 0 END WHERE status = 'running'"
            ).rowcount
            r_wfs = conn.execute("UPDATE workflows SET status = 'planned', updated_at = ? WHERE status = 'running'", (now,)).rowcount
        return {"recovered_workflows": int(r_wfs or 0), "recovered_steps": int(r_steps or 0)}

    def _prior_step_providers(self, wf: dict[str, Any], step: dict[str, Any]) -> set[str]:
        tried = {str(step.get("assigned_provider") or "").lower()}
        sid = step["id"]
        for entry in wf.get("plan_history") or []:
            if isinstance(entry, dict) and entry.get("step_id") == sid:
                for k in ("from", "to"):
                    val = str(entry.get(k) or "").strip().lower()
                    if val:
                        tried.add(val)
        return {p for p in tried if p}

    def _deconflict_pending_critics(self, wf: dict[str, Any], new_impl_prov: str, finops: dict[str, Any]) -> bool:
        """Ensure no pending critic shares a provider with an implement/execute step (non-confidential)."""
        if wf["privacy_class"] == "confidential":
            return True
        impl_provs = {new_impl_prov.lower()}
        for s in wf["steps"]:
            if s["kind"] in {"implement", "execute"} and s["status"] not in {"cancelled", "skipped"}:
                impl_provs.add(s["assigned_provider"].lower())
        for c in wf["steps"]:
            if c["kind"] != "critic" or c["status"] != "pending":
                continue
            if c["assigned_provider"].lower() not in impl_provs:
                continue
            excl = impl_provs | self._prior_step_providers(wf, c)
            alt, reason = select_executor(
                capability=c["required_capability"],
                privacy_class=wf["privacy_class"],
                finops=finops,
                exclude_providers=excl,
                available_providers=self.available_providers,
            )
            if alt.startswith(("blocked_", "deferred_")) or alt.lower() in impl_provs:
                return False
            hist = list(wf["plan_history"]) + [
                {"ts": utc_now(), "trigger": "critic_deconflict", "step_id": c["id"], "from": c["assigned_provider"], "to": alt}
            ]
            with self.store._lock, self.store.connect() as conn:
                conn.execute(
                    "UPDATE workflow_steps SET assigned_provider = ?, selection_reason = ? WHERE id = ?",
                    (alt, f"deconflict:{reason}", c["id"]),
                )
                conn.execute("UPDATE workflows SET plan_history_json = ?, updated_at = ? WHERE id = ?", (json.dumps(hist), utc_now(), wf["id"]))
            wf = self.get_workflow(wf["id"])
        return True

    def _escalate_step(self, wf: dict[str, Any], step: dict[str, Any], trigger: str, finops: dict[str, Any]) -> bool:
        excl = self._prior_step_providers(wf, step)
        if step["kind"] == "critic" and wf["privacy_class"] != "confidential":
            for s in wf["steps"]:
                if s["kind"] in {"implement", "execute"} and s["status"] not in {"cancelled", "skipped"}:
                    excl.add(s["assigned_provider"].lower())
        new_prov, reason = select_executor(
            capability=step["required_capability"],
            privacy_class=wf["privacy_class"],
            finops=finops,
            exclude_providers=excl,
            available_providers=self.available_providers,
        )
        if new_prov.startswith(("blocked_", "deferred_")) or new_prov.lower() in excl:
            return False
        hist = list(wf["plan_history"]) + [{"ts": utc_now(), "trigger": trigger, "step_id": step["id"], "from": step["assigned_provider"], "to": new_prov}]
        with self.store._lock, self.store.connect() as conn:
            conn.execute(
                "UPDATE workflow_steps SET assigned_provider = ?, selection_reason = ?, status = 'pending', error = '' WHERE id = ?",
                (new_prov, f"failover:{reason}", step["id"]),
            )
            conn.execute("UPDATE workflows SET plan_history_json = ?, updated_at = ? WHERE id = ?", (json.dumps(hist), utc_now(), wf["id"]))
        if step["kind"] in {"implement", "execute"}:
            return self._deconflict_pending_critics(self.get_workflow(wf["id"]), new_prov, finops)
        return True

    def run_workflow(
        self,
        wf_id: str,
        *,
        live_quotas: dict[str, Any] | None = None,
        dry_run: bool = False,
    ) -> dict[str, Any]:
        wf = self.get_workflow(wf_id)
        if wf["mode"] == "shadow":
            return {"ok": False, "code": "shadow_no_execution", "workflow": wf}
        if wf["status"] in {"blocked", "deferred", "cancelled", "paused", "failed", "completed"}:
            return {"ok": False, "code": f"workflow_{wf['status']}", "workflow": wf}
        if not dry_run and self.step_runner is None:
            return {"ok": False, "code": "no_step_runner_configured", "workflow": wf}

        finops = evaluate_quotas(live_quotas, catalog=self.catalog)
        max_workers = int(finops["policy"].get("max_parallel_workers", 2))
        with self.store._lock, self.store.connect() as conn:
            conn.execute("UPDATE workflows SET status = 'running', updated_at = ? WHERE id = ?", (utc_now(), wf_id))

        providers_used: list[str] = list(wf["usage"].get("providers_used") or [])
        evidence: list[dict[str, Any]] = list(wf["evidence"])
        critic_res: dict[str, Any] = dict(wf["critic_result"])
        parallel_batches = int(wf["usage"].get("parallel_batches") or 0)
        max_conc = int(wf["usage"].get("max_observed_concurrency") or 0)

        while True:
            wf = self.get_workflow(wf_id)
            if wf["status"] in {"paused", "cancelled"}:
                return {"ok": False, "code": f"workflow_{wf['status']}", "workflow": wf}

            completed_ids = {s["id"] for s in wf["steps"] if s["status"] == "completed"}
            ready = [s for s in wf["steps"] if s["status"] == "pending" and set(s["depends_on"]).issubset(completed_ids)]
            if not ready:
                break

            # Pre-execution cross-model critic invariant guard
            if wf["privacy_class"] != "confidential":
                impl_provs = {s["assigned_provider"].lower() for s in wf["steps"] if s["kind"] in {"implement", "execute"} and s["status"] not in {"cancelled", "skipped"}}
                for st in ready:
                    if st["kind"] == "critic" and st["assigned_provider"].lower() in impl_provs:
                        if not self._escalate_step(wf, st, "critic_deconflict", finops):
                            with self.store._lock, self.store.connect() as conn:
                                conn.execute("UPDATE workflow_steps SET status = 'failed', error = 'cross_model_critic_unavailable' WHERE id = ?", (st["id"],))
                                conn.execute("UPDATE workflows SET status = 'failed', updated_at = ? WHERE id = ?", (utc_now(), wf_id))
                            return {"ok": False, "code": "workflow_failed", "workflow": self.get_workflow(wf_id)}
                wf = self.get_workflow(wf_id)
                completed_ids = {s["id"] for s in wf["steps"] if s["status"] == "completed"}
                ready = [s for s in wf["steps"] if s["status"] == "pending" and set(s["depends_on"]).issubset(completed_ids)]

            batch = ready[:max_workers]
            if len(batch) > 1:
                parallel_batches += 1
            max_conc = max(max_conc, len(batch))

            with self.store._lock, self.store.connect() as conn:
                for st in batch:
                    conn.execute("UPDATE workflow_steps SET status = 'running', attempts = attempts + 1 WHERE id = ?", (st["id"],))
                    st["attempts"] = int(st.get("attempts") or 0) + 1
                    st["status"] = "running"

            wf_snap = copy.deepcopy(wf)

            def _exec(step_obj: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
                if dry_run:
                    return step_obj, {"ok": True, "summary": f"dry-run ok ({step_obj['assigned_provider']})", "verdict": "PASS", "dry_run": True}
                assert self.step_runner is not None
                try:
                    res = self.step_runner(copy.deepcopy(wf_snap), copy.deepcopy(step_obj))
                    if not isinstance(res, dict):
                        return step_obj, {"ok": False, "error": "invalid_step_runner_response"}
                    return step_obj, res
                except Exception as exc:  # noqa: BLE001
                    return step_obj, {"ok": False, "error": f"runner_exception:{redact_secrets(str(exc))[:180]}"}

            batch_outcomes: list[tuple[dict[str, Any], dict[str, Any]]] = []
            if len(batch) == 1:
                batch_outcomes.append(_exec(batch[0]))
            else:
                with ThreadPoolExecutor(max_workers=len(batch)) as pool:
                    futs = [pool.submit(_exec, st) for st in batch]
                    for fut in as_completed(futs):
                        batch_outcomes.append(fut.result())

            failed_hard = False
            for st, res in batch_outcomes:
                prov = st["assigned_provider"]
                if prov not in providers_used:
                    providers_used.append(prov)
                ok = bool(res.get("ok"))
                qual_rej = bool(res.get("quality_rejected"))
                err = redact_secrets(str(res.get("error") or ""))
                summary = redact_secrets(str(res.get("summary") or ""))

                if not ok or qual_rej:
                    trigger = "quality_rejected" if qual_rej else ("executor_stuck" if "timeout" in err.lower() else "step_failed")
                    if st["attempts"] < 2 and self._escalate_step(self.get_workflow(wf_id), st, trigger, finops):
                        continue
                    with self.store._lock, self.store.connect() as conn:
                        conn.execute("UPDATE workflow_steps SET status = 'failed', error = ? WHERE id = ?", (err or trigger, st["id"]))
                    failed_hard = True
                    continue

                with self.store._lock, self.store.connect() as conn:
                    conn.execute("UPDATE workflow_steps SET status = 'completed', output_summary = ?, error = '' WHERE id = ?", (summary, st["id"]))
                evidence.append({"step_id": st["id"], "provider": prov, "summary": summary, "dry_run": bool(res.get("dry_run"))})
                if st["kind"] == "critic":
                    verdict = str(res.get("verdict") or "FAIL").upper()
                    prev_v = str(critic_res.get("verdict") or "").upper()
                    if not prev_v or prev_v == "PASS":
                        critic_res = {"verdict": verdict, "provider": prov}
                    if verdict != "PASS":
                        failed_hard = True

            usage = {
                "providers_used": providers_used,
                "parallel_batches": parallel_batches,
                "max_observed_concurrency": max_conc,
                "dry_run": bool(dry_run),
            }
            with self.store._lock, self.store.connect() as conn:
                conn.execute(
                    "UPDATE workflows SET critic_result_json = ?, evidence_json = ?, usage_json = ?, updated_at = ? WHERE id = ?",
                    (json.dumps(critic_res), json.dumps(evidence), json.dumps(usage), utc_now(), wf_id),
                )
            if failed_hard:
                with self.store._lock, self.store.connect() as conn:
                    conn.execute("UPDATE workflows SET status = 'failed', updated_at = ? WHERE id = ?", (utc_now(), wf_id))
                return {"ok": False, "code": "workflow_failed", "workflow": self.get_workflow(wf_id)}

        final_wf = self.get_workflow(wf_id)
        if final_wf["status"] in {"paused", "cancelled"}:
            return {"ok": False, "code": f"workflow_{final_wf['status']}", "workflow": final_wf}
        all_done = all(s["status"] == "completed" for s in final_wf["steps"])
        final_status = "completed" if all_done else "failed"
        with self.store._lock, self.store.connect() as conn:
            conn.execute("UPDATE workflows SET status = ?, updated_at = ? WHERE id = ?", (final_status, utc_now(), wf_id))
        final_wf = self.get_workflow(wf_id)
        return {"ok": final_status == "completed", "code": final_status, "workflow": final_wf}
