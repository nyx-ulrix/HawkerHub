"""The API's SQL, loaded from sql/03_app_queries.sql (the single source of truth).

Where this file sits: app/routes.py and app/admin.py import it as `sql` and write `sql.stall_menu`
etc.; this module reads the .sql file once at import time and hands back the matching text.

Why a separate .sql file: every query the website runs can be read, tested and marked in one
place (and pasted into a SQL client as is), instead of being scattered through Python strings.

Each `-- name: x` block in that file becomes `queries.x`; asking for a name the file does not
define raises AttributeError naming the file. Self-check: python -m app.queries
"""

from __future__ import annotations

import re
from pathlib import Path

PATH = Path(__file__).resolve().parent.parent / "sql" / "03_app_queries.sql"
_NAME = re.compile(r"^--\s*name:\s*(\w+)\s*$")  # a line such as "-- name: stall_menu"


def parse(text: str) -> dict[str, str]:
    """`-- name:` blocks -> {name: sql}; comment lines dropped, trailing `;` stripped.

    A block runs from its `-- name:` line to the next one. Lines before the first name (the file
    header) are ignored. A duplicate or empty block is an error, so a typo fails at start-up.
    """
    blocks: dict[str, list[str]] = {}
    name = None
    for line in text.splitlines():
        m = _NAME.match(line.strip())
        if m:
            name = m.group(1)
            if name in blocks:
                raise ValueError(f"duplicate query name '{name}' in {PATH.name}")
            blocks[name] = []
        elif name and line.strip() and not line.lstrip().startswith("--"):
            blocks[name].append(line.rstrip())
    out = {}
    for name, lines in blocks.items():
        sql = "\n".join(lines).strip().rstrip(";").strip()
        if not sql:
            raise ValueError(f"query '{name}' in {PATH.name} has no SQL")
        out[name] = sql
    return out


Q = parse(PATH.read_text(encoding="utf-8"))


def __getattr__(name: str) -> str:
    """Called by Python for `queries.<name>` when <name> is not a normal attribute (PEP 562).

    This is what lets callers write `sql.stall_menu` instead of `sql.Q["stall_menu"]`.
    """
    try:
        return Q[name]
    except KeyError:
        raise AttributeError(f"no '-- name: {name}' block in {PATH}") from None


if __name__ == "__main__":
    assert parse("-- head\n-- name: a\n-- doc\nSELECT 1\n  FROM t;\n\n-- name: b\nx = %s\n-- trailing\n") == \
        {"a": "SELECT 1\n  FROM t", "b": "x = %s"}
    print(f"ok, {len(Q)} named queries in {PATH.name}")
