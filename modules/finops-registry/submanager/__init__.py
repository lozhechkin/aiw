"""AIWA AI Subscription Manager (extends modules/finops-registry).

Pure Python 3.9+ standard library (zero external dependencies, offline-only).
Separates measured local token logs, API-equivalent estimates at verified rates,
and unavailable metrics without fabricating FX rates or scraping private APIs.
"""

__all__ = ["pricing", "store", "collectors", "report"]
