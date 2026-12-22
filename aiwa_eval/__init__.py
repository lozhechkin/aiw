"""AIWA Meta-Eval: Passive Prod-Eval, Active Golden-Suite Harness, Drift & Subscription ROI."""

from aiwa_eval.harness import (
    DEFAULT_STARTER_SUITE,
    EvalHarness,
    evaluate_oracle,
    load_suite,
)
from aiwa_eval.prod_eval import (
    DEFAULT_WORKFLOWS_DB,
    build_eval_executive_report,
    compute_prod_eval,
    recommend_router_weights,
    recommend_subscriptions,
)
from aiwa_eval.store import DEFAULT_EVAL_DB, EvalStore

__all__ = [
    "DEFAULT_EVAL_DB",
    "DEFAULT_STARTER_SUITE",
    "DEFAULT_WORKFLOWS_DB",
    "EvalHarness",
    "EvalStore",
    "build_eval_executive_report",
    "compute_prod_eval",
    "evaluate_oracle",
    "load_suite",
    "recommend_router_weights",
    "recommend_subscriptions",
]
