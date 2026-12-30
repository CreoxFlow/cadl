#!/usr/bin/env python3
"""CADL compiler thin CLI launcher.

Delegates to the modular `compiler` package while preserving full compatibility
with direct invocation (`python bin/cadlc.py`), `cadlc lsp`, and PyInstaller /
Nuitka standalone single-file builds.
"""
import os
import sys

if not getattr(sys, "frozen", False):
    _REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    if _REPO_ROOT not in sys.path:
        sys.path.insert(0, _REPO_ROOT)

from compiler.cli import main  # noqa: E402


if __name__ == "__main__":
    main()
