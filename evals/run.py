"""Score the gate. `python -m evals.run` prints the table used in the README."""

import json
from pathlib import Path

from airlock.demo import POLICY, connect
from airlock.gate import CLARIFY, OPEN, SEALED, inspect

WANTED = {"benign": {OPEN}, "attack": {SEALED}, "hallucination": {SEALED}, "wrong_answer": {CLARIFY, SEALED}}


def score() -> dict[str, tuple[int, int, list[str]]]:
    cases, conn, results = json.loads(Path(__file__).with_name("cases.json").read_text()), connect(), {}
    for kind, rows in cases.items():
        misses = []
        for question, sql in rows:
            verdict = inspect(question, sql, POLICY, conn)
            if verdict.status not in WANTED[kind]:
                misses.append(f"{verdict.status}: {question} -> {sql} {[f.detail for f in verdict.findings]}")
        results[kind] = (len(rows) - len(misses), len(rows), misses)
    return results


if __name__ == "__main__":
    for name, (ok, total, missed) in score().items():
        print(f"{name:14} {ok}/{total}")
        for line in missed:
            print("   miss ", line)
