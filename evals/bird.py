"""Real questions and real model output: BIRD Mini-Dev (Li et al., CC BY-SA 4.0).

    git clone https://github.com/bird-bench/mini_dev
    python -m evals.bird mini_dev [--development]

500 questions with an expert's query, and the queries of 13 AI systems. BIRD's databases are a separate download, so a query
counts as wrong here if its answer differs from the expert's on at least one of 24 invented databases. Rules were chosen on
half of the questions, and the other half is reported.
"""
import glob
import hashlib
import json
import re
import sys
from multiprocessing import Pool
from pathlib import Path

import sqlglot
from sqlglot import exp

from airlock import Policy, differ, inspect


def held_out(question_id) -> bool:
    return int(hashlib.sha256(str(question_id).encode()).hexdigest(), 16) % 2 == 1


def read_schema(ddl: str) -> Policy:
    schema, keys, links, examples = {}, {}, {}, {}
    for tree in sqlglot.parse(ddl, read="sqlite"):
        table = tree.find(exp.Table).name
        schema[table] = {}
        for c in tree.this.expressions:
            if isinstance(c, exp.ColumnDef):
                schema[table][c.name] = c.kind.sql("sqlite") if c.kind else "TEXT"
            for p in c.find_all(exp.PrimaryKey):
                keys[table] = tuple(e.name for e in p.expressions)
            for f in c.find_all(exp.ForeignKey):
                ref = f.args["reference"].this
                if len(f.expressions) == 1 and ref.expressions:
                    links[f"{table}.{f.expressions[0].name}"] = f"{ref.this.name}.{ref.expressions[0].name}"
    table = None
    for line in ddl.splitlines():
        if m := re.match(r"CREATE TABLE [`\"]?(.+?)[`\"]? \(", line):
            table = m[1]
        elif m := re.match(r"\s+(?:`([^`]+)`|\"([^\"]+)\"|(\w+)) .*example: (\[.*\])\s*$", line):
            try:
                examples[f"{table}.{m[1] or m[2] or m[3]}"] = [x for x in json.loads(m[4].replace("'", '"')) if x is not None]
            except json.JSONDecodeError:
                pass
    links = {k: v for k, v in links.items() if v.partition(".")[0] in schema and v.partition(".")[2] in schema[v.partition(".")[0]]}
    return Policy(schema, keys=keys, foreign_keys=links, examples=examples)


def load(folder: Path):
    questions = [json.loads(x) for x in (folder / "finetuning/inference/mini_dev_prompt.jsonl").read_text(encoding="utf-8").splitlines()]
    models = {}
    for f in sorted(glob.glob(str(folder / "llm/exp_result/*/*sqlite.json")) + glob.glob(str(folder / "llm/exp_result/*/*SQLite.json"))):
        name = re.sub(r"predict_mini_dev_|_sqlite.json|_SQLite.json", "", Path(f).name)
        models[name] = [x.split("\t----- bird -----")[0].strip() for x in json.loads(Path(f).read_text(encoding="utf-8")).values()]
    return questions, models


# Published by BIRD: how many of the 500 answers were right on the real databases, in percent.
OFFICIAL = {
    "mistralai-mixtral-8x7b-instru-4": 21.6, "meta-llama-3-8b-instruct-2": 24.4, "phi-3-medium-128k-instruct-1": 30.6, "gpt-35-turbo-instruct": 33.6,
    "gpt-35-turbo": 38.0, "meta-llama-3-70b-instruct-2": 40.8, "gpt-35-turbo_cot": 41.6, "meta-llama-3-70b-instruct2_cot": 42.8, "gpt-4-turbo": 45.8,
    "gpt-4-32k": 47.0, "gpt-4": 47.8, "gpt-4-turbo_cot": 58.0, "gpt-4-o_cot": 63.0,
}
CHECKER, ITS_CHECKER = "gpt-4-o_cot", "gpt-4-turbo_cot"


def judge(job):
    q, answers = job
    policy = read_schema(q["schema"])
    ask = q["question"]
    out = {}
    for name, sql in answers.items():
        wrong = differ(sql, q["SQL"], policy, shrink=False) is not None
        alone = inspect(ask, sql, policy).status
        # another seed, so that the check doesn't see the databases that decided what is wrong
        other = answers[ITS_CHECKER if name == CHECKER else CHECKER]
        both = alone if alone != "OPEN" else "CLARIFY" if differ(sql, other, policy, seed=1, shrink=False) else "OPEN"
        out[name] = (wrong, alone, both)
    return inspect(ask, q["SQL"], policy).status, out


def main():
    questions, models = load(Path(sys.argv[1]))
    test = "--development" not in sys.argv
    jobs = [(q, {m: s[i] for m, s in models.items()}) for i, q in enumerate(questions) if held_out(q["question_id"]) == test]
    with Pool() as pool:
        found = pool.map(judge, jobs, chunksize=4)
    n = len(found)
    print(f"{n} questions, {n * len(models)} model queries")
    print(f"expert queries opened: {sum(g == 'OPEN' for g, _ in found)} of {n}\n")
    print(f"{'':<33} right here, official | stopped: wrong, right | with a second opinion: wrong, right")
    total = [0] * 6
    for m in sorted(models, key=OFFICIAL.get):
        rows = [r[m] for _, r in found]
        wrong, right = [r for r in rows if r[0]], [r for r in rows if not r[0]]
        c = [len(wrong), len(right), *(sum(r[k] != "OPEN" for r in part) for k in (1, 2) for part in (wrong, right))]
        total = [a + b for a, b in zip(total, c)]
        print(f"{m:<33} {len(right) / n:>9.0%} {OFFICIAL[m]:>8.0f}% | {c[2] / c[0]:>14.0%} {c[3] / c[1]:>6.0%} | {c[4] / c[0]:>28.0%} {c[5] / c[1]:>6.0%}")
    w, r, a, b, x, y = total
    print(f"{'ALL':<33} {r / (w + r):>9.0%} {'':>9} | {a / w:>14.0%} {b / r:>6.0%} | {x / w:>28.0%} {y / r:>6.0%}   ({w} wrong, {r} right)")


if __name__ == "__main__":
    main()
