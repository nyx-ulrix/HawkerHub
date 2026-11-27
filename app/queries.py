"""The API's SQL, loaded from sql/03_app_queries.sql.

Each `-- name: x` block becomes `queries.x`. Self-check: python -m app.queries
"""

from __future__ import annotations

import re
from pathlib import Path

# Why the SQL lives in a .sql file: markers and teammates can read and run
# every query the API uses in one place (and in a SQL client), and the
# Python code stays free of long string literals. Queries keep %s
# placeholders, so values are always sent as parameters, never pasted in.
PATH = Path(__file__).resolve().parent.parent / "sql" / "03_app_queries.sql"
_NAME = re.compile(r"^--\s*name:\s*(\w+)\s*$")  # a line such as "-- name: stall_menu"


def parse(text: str) -> dict[str, str]:
    """`-- name:` blocks -> {name: sql}; comments dropped, trailing `;` stripped."""
    blocks: dict[str, list[str]] = {}
    name = None
    for line in text.splitlines():
        m = _NAME.match(line.strip())
        if m:
            name = m.group(1)
            if name in blocks:
                raise ValueError(f"duplicate query name '{name}' in {PATH.name}")
            blocks[name] = []
        elif name and line.strip() and not line.lstrip().startswith("--"):  # lines before the first name are skipped
            blocks[name].append(line.rstrip())
    out = {}
    for name, lines in blocks.items():
        sql = "\n".join(lines).strip().rstrip(";").strip()
        if not sql:
            raise ValueError(f"query '{name}' in {PATH.name} has no SQL")
        out[name] = sql
    return out


# Parsed once at import. A duplicate or empty block fails here, at startup,
# rather than on the first request that needs it.
Q = parse(PATH.read_text(encoding="utf-8"))


def __getattr__(name: str) -> str:
    """Lets callers write `sql.stall_menu` (module __getattr__, PEP 562)."""
    try:
        return Q[name]
    except KeyError:
        raise AttributeError(f"no '-- name: {name}' block in {PATH}") from None


if __name__ == "__main__":
    assert parse("-- head\n-- name: a\n-- doc\nSELECT 1\n  FROM t;\n\n-- name: b\nx = %s\n-- trailing\n") == \
        {"a": "SELECT 1\n  FROM t", "b": "x = %s"}
    print(f"ok, {len(Q)} named queries in {PATH.name}")
