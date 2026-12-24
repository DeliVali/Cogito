"""Imports the Neo4j driver without numpy and pandas, which it loads when they are installed
only to accept their types as query parameters. Nothing here sends one, and numpy alone took
80 ms of every start (2026-12-24)."""

import sys

_HELD = [name for name in ("numpy", "pandas") if name not in sys.modules]
for _name in _HELD:
    sys.modules[_name] = None  # type: ignore[assignment]  # an import of it fails, as if absent
try:
    import neo4j  # noqa: F401
    import neo4j.vector  # noqa: F401
finally:
    for _name in _HELD:
        sys.modules.pop(_name, None)
