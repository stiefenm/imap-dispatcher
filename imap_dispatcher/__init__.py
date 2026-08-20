from __future__ import annotations

# This literal must stay AST-readable (no f-string, no computation) —
# setuptools reads it via ast.literal_eval at build time.
__version__ = "2.0.0"
