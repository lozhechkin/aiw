"""Phase 2: Active Personal Golden-Suite Eval Harness with Surplus-Only FinOps & Anti-Bias Judge."""

from __future__ import annotations

import json
import os
from pathlib import Path
import random
import re
import shutil
import subprocess
import tempfile
import time
from typing import Any, Callable

from aiwa_eval.store import DEFAULT_EVAL_DB, EvalStore

DEFAULT_STARTER_SUITE = Path(__file__).resolve().parent / "suites" / "starter_suite.json"
VALID_BUDGET_MODES = frozenset({"surplus-only", "local-only", "all"})
VALID_PRIVACY = frozenset({"public", "personal", "private", "confidential"})
NO_PAYG_ALLOWED_PROVIDERS = frozenset({"local_ollama", "codex", "antigravity", "claude", "gemini", "zai", "kimi"})

_SECRET_RE = re.compile(
    r"(gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|"
    r"sk-(?:proj-|ant-api\d+-)?[A-Za-z0-9_-]{20,}|AIza[0-9A-Za-z_-]{30,}|"
    r"(?:AKIA|ASIA)[0-9A-Z]{16}|[0-9]{8,10}:[A-Za-z0-9_-]{35}|"
    r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]*?(?:-----END [A-Z0-9 ]*PRIVATE KEY-----|$)|"
    r"Bearer\s+[A-Za-z0-9._~+/=-]{16,})",
    re.IGNORECASE,
)
_VERDICT_RE = re.compile(
    r"(?im)^\s*(?:[#*`>\-\s]*)?(?:FINAL\s+)?VERDICT\s*[:=-]\s*[*`]{0,2}(PASS|FAIL)[*`]{0,2}\s*\.?\s*$"
)
_SAFE_MODEL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/-]{0,79}$")
_STRIP_ENV_KEYS = frozenset(
    {
        "OPENAI_API_KEY", "OPENAI_BASE_URL", "OPENAI_ORG_ID", "OPENAI_PROJECT",
        "ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL",
        "CLAUDE_CODE_USE_BEDROCK", "CLAUDE_CODE_USE_VERTEX",
        "GEMINI_API_KEY", "GOOGLE_API_KEY", "GOOGLE_API_KEY_FALLBACK",
        "GOOGLE_GENAI_USE_VERTEXAI", "GOOGLE_GEMINI_BASE_URL",
        "GITHUB_TOKEN", "GH_TOKEN",
        "AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_SESSION_TOKEN",
        "CLOUDFLARE_API_TOKEN", "TELEGRAM_BOT_TOKEN",
    }
)
_STRIP_ENV_RE = re.compile(r"(?:_API_KEY|_SECRET(?:_KEY)?|_ACCESS_TOKEN)$", re.IGNORECASE)


_LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "::1", "[::1]"})


def _is_loopback_ollama_host(raw_host: str) -> bool:
    val = str(raw_host or "").strip()
    if not val:
        return True
    if "://" not in val:
        val = f"http://{val}"
    from urllib.parse import urlparse
    parsed = urlparse(val)
    host = (parsed.hostname or "").strip().lower()
    return host in _LOOPBACK_HOSTS


def _sanitized_cli_env(base_env: dict[str, str] | None = None) -> dict[str, str]:
    """Strip PAYG API keys, billing overrides, non-loopback OLLAMA_HOST, and unrelated secrets."""
    src = os.environ if base_env is None else base_env
    out: dict[str, str] = {}
    for k, v in src.items():
        if k.upper() in _STRIP_ENV_KEYS or _STRIP_ENV_RE.search(k):
            continue
        if k.upper() == "OLLAMA_HOST" and not _is_loopback_ollama_host(v):
            continue
        out[k] = v
    return out

ProviderExecFn = Callable[[str, str, int], dict[str, Any]]
JudgeExecFn = Callable[[str, str, str, str], str]


def has_secret(text: str) -> bool:
    return bool(text and _SECRET_RE.search(text))


def redact_secrets(text: str) -> str:
    return _SECRET_RE.sub("[REDACTED]", str(text or ""))


def load_suite(path: Path | str = DEFAULT_STARTER_SUITE) -> dict[str, Any]:
    p = Path(path)
    if p.is_symlink() or not p.is_file():
        raise FileNotFoundError(f"eval suite not found or symlink rejected: {p}")
    data = json.loads(p.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or not isinstance(data.get("cases"), list) or not data["cases"]:
        raise ValueError("eval suite must be a JSON object with a non-empty 'cases' list")
    for idx, c in enumerate(data["cases"], start=1):
        if not isinstance(c, dict) or not c.get("id") or not c.get("prompt"):
            raise ValueError(f"invalid case #{idx}: requires id and prompt")
        priv = str(c.get("privacy_class") or "public").strip().lower()
        if priv not in VALID_PRIVACY:
            raise ValueError(f"invalid privacy_class in case {c['id']}: {priv}")
        c["privacy_class"] = priv
        if has_secret(str(c.get("prompt") or "")):
            raise ValueError(f"secret guard: secret rejected in eval case {c['id']}")
    return data


def evaluate_oracle(case: dict[str, Any], output: str) -> dict[str, Any]:
    """Deterministically score a candidate response using case oracle rules (zero LLM bias)."""
    text = str(output or "")
    oracle = case.get("oracle") if isinstance(case.get("oracle"), dict) else {}
    checks: list[dict[str, Any]] = []

    if not text.strip():
        return {"passed": False, "score": 0.0, "checks": [{"rule": "non_empty", "ok": False}]}

    for pat in oracle.get("regex_match") or []:
        ok = bool(re.search(str(pat), text, re.IGNORECASE | re.MULTILINE))
        checks.append({"rule": f"match:{pat[:40]}", "ok": ok})

    for pat in oracle.get("regex_absent") or []:
        ok = not bool(re.search(str(pat), text, re.IGNORECASE | re.MULTILINE))
        checks.append({"rule": f"absent:{pat[:40]}", "ok": ok})

    if oracle.get("json_valid"):
        parsed_ok = False
        raw = text.strip()
        m = re.search(r"\{.*\}", raw, re.DOTALL)
        cand = m.group(0) if m else raw
        try:
            obj = json.loads(cand)
            req_keys = oracle.get("json_required_keys") or []
            parsed_ok = isinstance(obj, dict) and all(k in obj for k in req_keys)
        except ValueError:
            parsed_ok = False
        checks.append({"rule": "json_valid", "ok": parsed_ok})

    if oracle.get("verdict_expected"):
        exp = str(oracle["verdict_expected"]).strip().upper()
        matches = _VERDICT_RE.findall(text)
        got = matches[-1].upper() if matches else "MISSING"
        if got == "MISSING":
            m_json = re.search(r'"verdict"\s*:\s*"(PASS|FAIL)"', text, re.IGNORECASE)
            if m_json:
                got = m_json.group(1).upper()
        checks.append({"rule": f"verdict:{exp}", "ok": got == exp, "got": got})

    recall_groups = oracle.get("recall_keywords") or []
    if recall_groups:
        hits = 0
        for grp in recall_groups:
            alts = grp if isinstance(grp, list) else [str(grp)]
            if any(re.search(str(a), text, re.IGNORECASE) for a in alts):
                hits += 1
        recall = hits / len(recall_groups)
        min_recall = float(oracle.get("min_recall", 0.66))
        checks.append({"rule": f"recall:{hits}/{len(recall_groups)}", "ok": recall >= min_recall, "recall": round(recall, 3)})

    max_chars = oracle.get("max_chars")
    if isinstance(max_chars, int) and max_chars > 0:
        checks.append({"rule": f"max_chars:{max_chars}", "ok": len(text) <= max_chars})

    if not checks:
        checks.append({"rule": "non_empty", "ok": True})

    score = round(sum(1.0 for c in checks if c["ok"]) / len(checks), 4)
    passed = all(c["ok"] for c in checks)
    return {"passed": passed, "score": score, "checks": checks}


def detect_installed_eval_providers(which_fn: Callable[[str], str | None] = shutil.which) -> list[str]:
    found: list[str] = []
    if which_fn("ollama"):
        found.append("local_ollama")
    if which_fn("codex"):
        found.append("codex")
    if which_fn("agy"):
        found.append("antigravity")
    if which_fn("claude"):
        found.append("claude")
    if which_fn("gemini"):
        found.append("gemini")
    return found


def default_provider_exec(
    provider: str,
    prompt: str,
    timeout: int,
    *,
    local_model: str = "qwen3:14b",
    which_fn: Callable[[str], str | None] = shutil.which,
) -> dict[str, Any]:
    """Execute a read-only eval prompt against a real installed CLI provider (zero shell=True)."""
    if not _SAFE_MODEL_RE.fullmatch(local_model.strip()):
        raise ValueError(f"invalid local_model: {local_model!r}")
    t0 = time.monotonic()
    prov = provider.strip().lower()
    cli_env = _sanitized_cli_env()

    if prov == "local_ollama":
        exe = which_fn("ollama")
        if not exe:
            return {"ok": False, "error": "provider_cli_missing:local_ollama"}
        cmd = [exe, "run", local_model.strip()]
        try:
            proc = subprocess.run(cmd, input=prompt, env=cli_env, capture_output=True, text=True, timeout=timeout, check=False)
        except subprocess.TimeoutExpired:
            return {"ok": False, "error": "eval_timeout", "duration_ms": int((time.monotonic() - t0) * 1000)}
        dur = max(1, int((time.monotonic() - t0) * 1000))
        if proc.returncode != 0:
            return {"ok": False, "error": redact_secrets((proc.stderr or proc.stdout).strip())[:200], "duration_ms": dur, "model": local_model}
        out = redact_secrets((proc.stdout or "").strip())
        return {
            "ok": bool(out),
            "output": out,
            "model": local_model,
            "duration_ms": dur,
            "tokens_in": max(1, len(prompt) // 4),
            "tokens_out": max(1, len(out) // 4),
            "usage_confidence": "estimated",
        }

    if prov == "codex":
        exe = which_fn("codex")
        if not exe:
            return {"ok": False, "error": "provider_cli_missing:codex"}
        with tempfile.TemporaryDirectory(prefix="aiwa-eval-codex-") as td:
            out_file = Path(td) / "out.txt"
            cmd = [exe, "exec", "-C", td, "-s", "read-only", "--skip-git-repo-check", "--ephemeral", "-o", str(out_file), "-"]
            try:
                proc = subprocess.run(cmd, input=prompt, cwd=td, env=cli_env, capture_output=True, text=True, timeout=timeout, check=False)
            except subprocess.TimeoutExpired:
                return {"ok": False, "error": "eval_timeout", "duration_ms": int((time.monotonic() - t0) * 1000)}
            dur = max(1, int((time.monotonic() - t0) * 1000))
            body = out_file.read_text(encoding="utf-8", errors="replace").strip() if out_file.is_file() else ""
            if proc.returncode != 0 and not body:
                return {"ok": False, "error": redact_secrets((proc.stderr or proc.stdout).strip())[:200], "duration_ms": dur, "model": "codex-cli"}
            out = redact_secrets(body or (proc.stdout or "").strip())
            return {
                "ok": bool(out),
                "output": out,
                "model": "codex-cli",
                "duration_ms": dur,
                "tokens_in": max(1, len(prompt) // 4),
                "tokens_out": max(1, len(out) // 4),
                "usage_confidence": "estimated",
            }

    if prov == "antigravity":
        exe = which_fn("agy")
        if not exe:
            return {"ok": False, "error": "provider_cli_missing:antigravity"}
        safe_prompt = (" " + prompt) if prompt.startswith("-") else prompt
        cmd = [exe, "--output-format", "json", "--effort", "low", "--print-timeout", f"{timeout}s", "--print", safe_prompt]
        with tempfile.TemporaryDirectory(prefix="aiwa-eval-agy-") as td:
            try:
                proc = subprocess.run(cmd, cwd=td, env=cli_env, capture_output=True, text=True, timeout=timeout + 15, check=False)
            except subprocess.TimeoutExpired:
                return {"ok": False, "error": "eval_timeout", "duration_ms": int((time.monotonic() - t0) * 1000)}
        dur = max(1, int((time.monotonic() - t0) * 1000))
        raw = (proc.stdout or "").strip()
        obj: Any = None
        if raw.startswith("{"):
            try:
                obj = json.loads(raw)
            except ValueError:
                obj = None
        if not isinstance(obj, dict):
            for ln in reversed(raw.splitlines()):
                s = ln.strip()
                if s.startswith("{") and s.endswith("}"):
                    try:
                        cand = json.loads(s)
                        if isinstance(cand, dict):
                            obj = cand
                            break
                    except ValueError:
                        continue
        if isinstance(obj, dict):
            if obj.get("is_error") or obj.get("error"):
                return {"ok": False, "error": redact_secrets(str(obj.get("error") or "agy_error"))[:200], "duration_ms": dur, "model": "antigravity"}
            text = redact_secrets(str(obj.get("response") or obj.get("text") or "").strip())
            u = obj.get("usage") if isinstance(obj.get("usage"), dict) else {}
            raw_in = u.get("input_tokens")
            raw_out = u.get("output_tokens")
            try:
                t_in = 0 if isinstance(raw_in, bool) else max(0, int(raw_in or 0))
                t_out = 0 if isinstance(raw_out, bool) else max(0, int(raw_out or 0))
            except (TypeError, ValueError):
                t_in, t_out = 0, 0
            measured = (t_in > 0) and (t_out > 0)
            return {
                "ok": bool(text),
                "output": text,
                "model": "antigravity",
                "duration_ms": dur,
                "tokens_in": t_in if measured else max(1, len(prompt) // 4),
                "tokens_out": t_out if measured else max(1, len(text) // 4),
                "usage_confidence": "measured" if measured else "estimated",
            }
        return {"ok": False, "error": redact_secrets((proc.stderr or raw or f"agy_rc_{proc.returncode}")[:200]), "duration_ms": dur, "model": "antigravity"}

    if prov in {"claude", "gemini"}:
        exe = which_fn(prov)
        if not exe:
            return {"ok": False, "error": f"provider_cli_missing:{prov}"}
        safe_prompt = (" " + prompt) if prompt.startswith("-") else prompt
        cmd = [exe, "-p", safe_prompt]
        with tempfile.TemporaryDirectory(prefix=f"aiwa-eval-{prov}-") as td:
            try:
                proc = subprocess.run(cmd, cwd=td, env=cli_env, capture_output=True, text=True, timeout=timeout, check=False)
            except subprocess.TimeoutExpired:
                return {"ok": False, "error": "eval_timeout", "duration_ms": int((time.monotonic() - t0) * 1000)}
        dur = max(1, int((time.monotonic() - t0) * 1000))
        if proc.returncode != 0:
            return {"ok": False, "error": redact_secrets((proc.stderr or proc.stdout).strip())[:200], "duration_ms": dur, "model": f"{prov}-cli"}
        out = redact_secrets((proc.stdout or "").strip())
        return {
            "ok": bool(out),
            "output": out,
            "model": f"{prov}-cli",
            "duration_ms": dur,
            "tokens_in": max(1, len(prompt) // 4),
            "tokens_out": max(1, len(out) // 4),
            "usage_confidence": "estimated",
        }

    return {"ok": False, "error": f"unsupported_provider:{prov}"}


class EvalHarness:
    """Runs Golden-Suite evaluations across providers respecting FinOps surplus, confidential local-only policy, and anti-bias judging."""

    def __init__(
        self,
        store: EvalStore | None = None,
        *,
        provider_exec: ProviderExecFn | None = None,
        local_model: str = "qwen3:14b",
        step_timeout: int = 120,
    ) -> None:
        self.store = store or EvalStore(DEFAULT_EVAL_DB)
        self.local_model = local_model
        self.step_timeout = max(10, min(600, int(step_timeout)))
        self.provider_exec = provider_exec or (lambda p, pr, to: default_provider_exec(p, pr, to, local_model=self.local_model))

    def filter_providers_by_budget(
        self,
        requested: list[str],
        *,
        budget_mode: str = "surplus-only",
        finops_snapshot: dict[str, Any] | None = None,
    ) -> tuple[list[str], list[dict[str, str]]]:
        mode = budget_mode.strip().lower()
        if mode not in VALID_BUDGET_MODES:
            raise ValueError(f"invalid budget_mode: {budget_mode}")
        if finops_snapshot is not None and not (isinstance(finops_snapshot, dict) and isinstance(finops_snapshot.get("providers"), dict)):
            raise ValueError("invalid finops_snapshot: expected dict with 'providers' mapping")
        has_fin_provs = isinstance(finops_snapshot, dict) and isinstance(finops_snapshot.get("providers"), dict)
        fin_provs = finops_snapshot["providers"] if has_fin_provs else {}
        eligible: list[str] = []
        skipped: list[dict[str, str]] = []
        seen_req: set[str] = set()
        for raw_p in requested:
            p = raw_p.strip().lower()
            if not p or p in seen_req:
                continue
            seen_req.add(p)
            fp = fin_provs.get(p) if has_fin_provs else None
            if (
                "payg" in p
                or p not in NO_PAYG_ALLOWED_PROVIDERS
                or (
                    isinstance(fp, dict)
                    and (
                        fp.get("no_payg") is not True
                        or str(fp.get("tier") or "").strip().lower() == "payg"
                        or str(fp.get("cost_model") or "").strip().lower() == "payg"
                    )
                )
                or (has_fin_provs and p != "local_ollama" and not isinstance(fp, dict))
            ):
                skipped.append({"provider": p, "reason": "no_payg_blocked"})
                continue
            if p == "local_ollama":
                eligible.append(p)
                continue
            if mode == "local-only":
                skipped.append({"provider": p, "reason": "budget_local_only"})
                continue
            if mode == "surplus-only":
                if isinstance(fp, dict) and fp.get("surplus_opportunity"):
                    eligible.append(p)
                else:
                    skipped.append({"provider": p, "reason": "no_surplus_opportunity_zero_waste_guard"})
                continue
            eligible.append(p)
        return eligible, skipped

    def run_suite(
        self,
        *,
        suite_path: Path | str = DEFAULT_STARTER_SUITE,
        providers: list[str] | None = None,
        categories: list[str] | None = None,
        budget_mode: str = "surplus-only",
        finops_snapshot: dict[str, Any] | None = None,
        dry_run: bool = False,
        now_iso: str = "",
    ) -> dict[str, Any]:
        suite = load_suite(suite_path)
        req_provs = providers or detect_installed_eval_providers()
        eligible, skipped = self.filter_providers_by_budget(req_provs, budget_mode=budget_mode, finops_snapshot=finops_snapshot)

        cat_filter = {c.strip().lower() for c in (categories or []) if c.strip()}
        cases = [c for c in suite["cases"] if not cat_filter or str(c.get("category") or "").lower() in cat_filter]

        if not eligible:
            return {
                "ok": True,
                "run_id": "",
                "suite_name": suite.get("name") or "starter",
                "budget_mode": budget_mode,
                "eligible_providers": [],
                "skipped_providers": skipped,
                "cases_count": len(cases),
                "results": [],
                "summary": {"note": "no_eligible_providers_under_budget"},
            }

        results: list[dict[str, Any]] = []
        outputs_by_case: dict[str, dict[str, str]] = {}

        for case in cases:
            cid = str(case["id"])
            cat = str(case.get("category") or "general").strip().lower()
            priv = str(case.get("privacy_class") or "public").strip().lower()
            prompt = str(case["prompt"])

            for prov in eligible:
                # Strict confidential local-only policy: confidential cases NEVER leave local_ollama
                if (priv == "confidential" or "confidential" in cat) and prov != "local_ollama":
                    continue
                if dry_run:
                    res = {
                        "case_id": cid,
                        "category": cat,
                        "provider": prov,
                        "model": self.local_model if prov == "local_ollama" else f"{prov}-dry",
                        "passed": True,
                        "score": 1.0,
                        "duration_ms": 1,
                        "tokens_in": 0,
                        "tokens_out": 0,
                        "usage_confidence": "none",
                        "detail": {"dry_run": True},
                    }
                    results.append(res)
                    continue

                ex = self.provider_exec(prov, prompt, self.step_timeout)
                if not ex.get("ok"):
                    results.append(
                        {
                            "case_id": cid,
                            "category": cat,
                            "provider": prov,
                            "model": str(ex.get("model") or prov),
                            "passed": False,
                            "score": 0.0,
                            "duration_ms": int(ex.get("duration_ms") or 0),
                            "tokens_in": 0,
                            "tokens_out": 0,
                            "usage_confidence": "none",
                            "detail": {"error": redact_secrets(str(ex.get("error") or "exec_failed"))[:200]},
                        }
                    )
                    continue

                out_text = redact_secrets(str(ex.get("output") or ""))
                outputs_by_case.setdefault(cid, {})[prov] = out_text
                scored = evaluate_oracle(case, out_text)
                results.append(
                    {
                        "case_id": cid,
                        "category": cat,
                        "provider": prov,
                        "model": str(ex.get("model") or prov),
                        "passed": bool(scored["passed"]),
                        "score": float(scored["score"]),
                        "duration_ms": int(ex.get("duration_ms") or 0),
                        "tokens_in": int(ex.get("tokens_in") or 0),
                        "tokens_out": int(ex.get("tokens_out") or 0),
                        "usage_confidence": str(ex.get("usage_confidence") or "estimated"),
                        "detail": {"checks": scored["checks"], "excerpt": out_text[:280]},
                    }
                )

        by_prov: dict[str, dict[str, Any]] = {}
        for r in results:
            b = by_prov.setdefault(r["provider"], {"cases": 0, "passed": 0, "score_sum": 0.0, "duration_ms": 0})
            b["cases"] += 1
            if r["passed"]:
                b["passed"] += 1
            b["score_sum"] += r["score"]
            b["duration_ms"] += r["duration_ms"]

        prov_summary = {
            p: {
                "cases": v["cases"],
                "passed": v["passed"],
                "pass_rate": round(v["passed"] / max(1, v["cases"]), 3),
                "avg_score": round(v["score_sum"] / max(1, v["cases"]), 3),
                "total_duration_ms": v["duration_ms"],
            }
            for p, v in sorted(by_prov.items())
        }
        summary = {"by_provider": prov_summary, "dry_run": bool(dry_run)}
        run_id = "" if dry_run else self.store.save_run(
            suite_name=str(suite.get("name") or "starter"),
            budget_mode=budget_mode,
            providers=eligible,
            results=results,
            summary=summary,
            now_iso=now_iso,
        )
        drift_alerts = [] if dry_run else self.store.detect_drift()
        return {
            "ok": True,
            "run_id": run_id,
            "suite_name": suite.get("name") or "starter",
            "budget_mode": budget_mode,
            "eligible_providers": eligible,
            "skipped_providers": skipped,
            "cases_count": len(cases),
            "summary": summary,
            "drift_alerts": drift_alerts,
            "results": results,
        }

    def blind_pairwise_judge(
        self,
        *,
        case_id: str,
        category: str,
        prompt: str,
        provider_a: str,
        output_a: str,
        provider_b: str,
        output_b: str,
        judge_provider: str,
        privacy_class: str = "public",
        seed: int | None = None,
    ) -> dict[str, Any]:
        """Anti-bias anonymized A/B pairwise judge strictly excluding candidate providers."""
        pa = str(provider_a or "").strip().lower()
        pb = str(provider_b or "").strip().lower()
        jp = str(judge_provider or "").strip().lower()
        if not pa or not pb or not jp or pa == pb:
            raise ValueError("invalid providers for blind pairwise judge")
        if jp in {pa, pb}:
            raise ValueError("anti-bias violation: judge_provider cannot equal either candidate")
        if "payg" in jp or jp not in NO_PAYG_ALLOWED_PROVIDERS:
            raise PermissionError(f"no_payg_blocked: judge_provider {jp!r} not allowed")
        if (str(privacy_class or "").strip().lower() == "confidential" or "confidential" in str(category or "").lower()) and jp != "local_ollama":
            raise PermissionError("confidential local-only policy: confidential cases may only be judged by local_ollama")
        if has_secret(prompt):
            raise ValueError("secret guard: secret rejected from blind judge prompt")
        rng = random.Random(seed)
        swapped = bool(rng.randint(0, 1))
        first_p, first_o = (pb, output_b) if swapped else (pa, output_a)
        second_p, second_o = (pa, output_a) if swapped else (pb, output_b)

        judge_prompt = (
            "You are a blind impartial evaluator. Compare Candidate A and Candidate B on accuracy, "
            "clarity, and adherence to instructions. Do NOT guess model identities.\n\n"
            f"Task:\n{redact_secrets(prompt)}\n\n"
            f"--- Candidate A ---\n{redact_secrets(first_o)[:2000]}\n\n"
            f"--- Candidate B ---\n{redact_secrets(second_o)[:2000]}\n\n"
            "End your response with a standalone line: WINNER: A or WINNER: B"
        )
        ex = self.provider_exec(jp, judge_prompt, self.step_timeout)
        if not ex.get("ok"):
            return {"ok": False, "error": redact_secrets(str(ex.get("error") or "judge_failed"))[:200]}
        m = re.findall(r"(?im)^\s*WINNER\s*[:=-]\s*(A|B)\s*$", str(ex.get("output") or ""))
        if not m:
            return {"ok": False, "error": "judge_missing_winner"}
        picked = m[-1].upper()
        winner = first_p if picked == "A" else second_p
        loser = second_p if picked == "A" else first_p
        self.store.record_blind_vote(
            case_id=case_id,
            category=category,
            winner_provider=winner,
            loser_provider=loser,
            judge_provider=jp,
            note=f"blind_swapped={swapped}",
        )
        return {"ok": True, "winner": winner, "loser": loser, "judge_provider": jp, "swapped": swapped}
