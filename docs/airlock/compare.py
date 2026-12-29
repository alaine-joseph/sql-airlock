"""Do two queries mean the same? Look for a small database on which their answers differ."""

from __future__ import annotations

import random
from dataclasses import dataclass

import sqlglot
from sqlglot import exp
from sqlglot.errors import SqlglotError

from .worlds import CannotRun, Runner, World, make, same


@dataclass
class Difference:
    world: World  # only the rows that matter
    first: list[tuple]
    second: list[tuple]
    failed: str = ""  # one of the queries could not run


def differ(first: str, second: str, policy, tries: int = 24, seed: int = 0, shrink: bool = True) -> Difference | None:
    """The smallest example found where the answers differ. None means that no difference was found, not that there is none."""
    try:
        trees = [sqlglot.parse_one(s, read=policy.dialect) for s in (first, second)]
    except SqlglotError as err:
        return Difference({}, [], [], str(err).splitlines()[0])
    used = {t.name.lower() for tree in trees for t in tree.find_all(exp.Table)}
    schema = {t: c for t, c in policy.schema.items() if t.lower() in used}
    rng, asked = random.Random(seed), ([first, second] if policy.dialect == "sqlite" else trees)

    def answers(world: World):
        db = Runner(schema, world, policy.dialect)
        try:
            return [db.run(q) for q in asked]
        finally:
            db.close()

    broken = 0
    for i in range(tries):
        world = make(schema, rng, trees=trees, keys=policy.keys, foreign_keys=policy.foreign_keys, examples=policy.examples,
                     rows=(4, 10, 25)[i % 3], nulls=(0, 0.08)[i % 2])
        try:
            a, b = answers(world)
        except CannotRun as err:
            broken += 1
            if broken > 2:
                return Difference({}, [], [], str(err))
            continue
        if not same(a, b):
            if shrink:
                world, a, b = _shrink(world, answers, a, b)
            return Difference({t: r for t, r in world.items() if r}, a, b)
    return None


def _shrink(world: World, answers, a, b):
    """Drop rows while the answers still differ."""
    size = max(map(len, world.values()), default=0)
    while size:
        for table in world:
            i = 0
            while i < len(world[table]):
                smaller = {**world, table: world[table][:i] + world[table][i + size:]}
                try:
                    x, y = answers(smaller)
                except CannotRun:
                    x = y = []
                if (x or y) and not same(x, y):
                    world, a, b = smaller, x, y
                else:
                    i += size
        size //= 2
    return world, a, b
