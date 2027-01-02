#!/usr/bin/env python3
"""Zero-install CLI launcher shim for AIWA (delegates to the `aiwa` package)."""

from aiwa.aiworkspace import VERSION, main

__all__ = ["VERSION", "main"]

if __name__ == "__main__":
    raise SystemExit(main())
