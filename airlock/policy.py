"""What may run, for whom, at what cost, and what the business words mean."""

from __future__ import annotations

import json
from dataclasses import dataclass, field, fields
from fnmatch import fnmatchcase
from pathlib import Path

DIALECTS = ("sqlite", "postgres", "bigquery", "snowflake", "duckdb")


@dataclass(frozen=True)
class Role:
    tables: frozenset[str] | None = None  # None: every table in the schema
    blocked_columns: frozenset[str] = frozenset()  # added to the policy's own
    row_filters: dict[str, str] = field(default_factory=dict)  # {"orders": "region = :region"}
    max_rows: int | None = None
    max_gb: float | None = None


@dataclass(frozen=True)
class Metric:
    """What a business word means. The check looks at how a query behaves, so any correct way to write it passes."""

    table: str
    words: tuple[str, ...]
    where: str = ""  # the rows that count
    time: str = ""  # the column that decides which period a row belongs to
    once_per: str = ""  # count each of these once, however many rows it has
    means: str = ""  # one sentence for people


@dataclass(frozen=True)
class Stats:
    rows: int
    bytes_per_row: dict[str, float] = field(default_factory=dict)  # by column; 8 when missing


@dataclass(frozen=True)
class Policy:
    schema: dict[str, dict[str, str]]  # {"orders": {"id": "INT"}}, or "project.dataset.orders". A name may end in *
    blocked_columns: frozenset[str] = frozenset()  # "table.column"
    max_rows: int = 1000
    dialect: str = "sqlite"
    functions: frozenset[str] = frozenset()  # your own functions that are safe to call
    metrics: dict[str, Metric] = field(default_factory=dict)
    roles: dict[str, Role] = field(default_factory=dict)
    stats: dict[str, Stats] = field(default_factory=dict)
    max_gb: float | None = None
    keys: dict[str, tuple[str, ...]] = field(default_factory=dict)
    foreign_keys: dict[str, str] = field(default_factory=dict)  # {"orders.customer_id": "customers.id"}
    examples: dict[str, list] = field(default_factory=dict)  # {"orders.status": ["paid", "refunded"]}

    def __post_init__(self):
        if self.dialect not in DIALECTS:
            raise ValueError(f"unknown dialect {self.dialect!r}. Use one of: {', '.join(DIALECTS)}")
        for name, m in self.metrics.items():
            for column in filter(None, (m.time, m.once_per)):
                if column not in self.schema.get(m.table, {}):
                    raise ValueError(f"metric {name!r}: there is no column {m.table}.{column}")
            if m.table not in self.schema:
                raise ValueError(f"metric {name!r}: there is no table {m.table}")
        for role, r in self.roles.items():
            for table in [*(r.tables or ()), *r.row_filters]:
                if table not in self.schema:
                    raise ValueError(f"role {role!r}: there is no table {table}")
        for full in self.blocked_columns | {c for r in self.roles.values() for c in r.blocked_columns}:
            table, _, column = full.rpartition(".")
            if column.lower() not in {c.lower() for t, cols in self.schema.items() if t.lower() == table.lower() for c in cols}:
                raise ValueError(f"blocked column {full} does not exist, so blocking it would protect nothing")

    @classmethod
    def load(cls, path: str | Path) -> Policy:
        """Read a JSON file with the same names as the fields above."""
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
        unknown = set(raw) - {f.name for f in fields(cls)}
        if unknown:
            raise ValueError(f"unknown setting: {', '.join(sorted(unknown))}")

        def frozen(d: dict) -> dict:
            return {k: frozenset(v) if k in ("tables", "blocked_columns", "functions") and v is not None else tuple(v) if k == "words" else v
                    for k, v in d.items()}

        raw = frozen(raw)
        raw["metrics"] = {k: Metric(**frozen(v)) for k, v in raw.get("metrics", {}).items()}
        raw["roles"] = {k: Role(**frozen(v)) for k, v in raw.get("roles", {}).items()}
        raw["stats"] = {k: Stats(**v) for k, v in raw.get("stats", {}).items()}
        raw["keys"] = {k: tuple(v) for k, v in raw.get("keys", {}).items()}
        return cls(**raw)

    def find(self, parts: list[str]) -> str | None:
        """The table a name refers to. `sales.orders` finds `shop.sales.orders` if only one table ends that way."""
        name = [p.lower() for p in parts]
        found = []
        for key in self.schema:
            have = key.lower().split(".")
            if len(name) <= len(have) and all(a == b or b.endswith("*") and fnmatchcase(a, b) for a, b in zip(name, have[-len(name):])):
                found.append(key)
        return found[0] if len(found) == 1 else None
