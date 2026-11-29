"""Typed, read-only access to derive's CSV output.

Depends on nothing in the package but derive/schema.py (tests/test_architecture.py
checks this), so it works on a copy of the derived folder alone. schema_markdown and
NOTES (the hand-written table, for error messages) are re-exported so that callers of
this layer need nothing from derive.
"""

from ..derive.schema import NOTES, schema_markdown
from .health import Freshness, HealthData, Night, Run

__all__ = ["NOTES", "Freshness", "HealthData", "Night", "Run", "schema_markdown"]
