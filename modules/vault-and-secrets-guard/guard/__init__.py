"""AIWA Vault & Secrets Guard (pure Python 3.9+ stdlib + optional age binary).

Three security primitives with zero personal data and zero secret-value logging:
- `auditor`: read-only host .env/key permission, duplicate-fingerprint & Git-leak audit.
- `vault`: zero-custom-crypto `age` encrypted vault + secret-free metadata index.
- `search_stage`: fail-closed sanitized Markdown mirror for local FTS/MCP/RAG search.
"""

__all__ = ["patterns", "auditor", "vault", "search_stage"]
