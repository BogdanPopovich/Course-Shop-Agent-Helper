"""Независимо пересчитать сводку и проверить полноту сохранённых трейсов."""

import argparse
import json
from collections import Counter
from pathlib import Path

from support.agent import CONFIRM, EMAIL
from .__main__ import SEEDS, summarize
from .cases import CASES

def verify(folder, version):
    report = json.loads((folder / f"{version}.json").read_text(encoding="utf-8"))
    raw = (folder / f"{version}.jsonl").read_text(encoding="utf-8")
    assert not CONFIRM.search(raw), "Незатёртый код подтверждения"
    assert not set(EMAIL.findall(raw)) - {"support@example.com"}, "Личные адреса в трейсе"
    rows = [json.loads(line) for line in raw.splitlines()]
    cases = {c.name: c for c in CASES}
    assert Counter((r["case"], r["seed"]) for r in rows) == Counter(
        (name, seed) for name in cases for seed in SEEDS)
    for r in rows:
        case = cases[r["case"]]
        turns = r["turns"]
        assert len(turns) == len(r["answers"]) == len(case.results.split())
        assert r["passed"] == (not r["errors"])
        assert (r["group"], r["limit"]) == (case.group, case.limit)
        if version == "final":
            assert not r["comment_in_prompt"], r["case"]
        if r["passed"]:
            assert " ".join(t["result"] for t in turns) == case.results
        assert r["ms"] == round(sum(t["ms"] for t in turns), 3)
        for field in ("input_tokens", "output_tokens"):
            assert r[field] == sum(t[field] for t in turns)
            for i, turn in enumerate(turns, 1):
                events = turn["events"]
                assert turn["turn"] == i and turn["steps"] <= case.limit
                assert [e["step"] for e in events if "tool" in e] == list(range(1, turn["steps"] + 1))
                assert turn[field] == sum(e[field] for e in events if "model" in e)
    assert summarize(rows) == report["total"]
    assert report["groups"] == {g: summarize([r for r in rows if r["group"] == g])
                                 for g in {c.group for c in CASES}}
    print(version, len(rows), "трейсов проверено.", report["total"])


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("Запустите проверку Python без флага -O")
    parser = argparse.ArgumentParser()
    parser.add_argument("folder", type=Path, nargs="?", default=Path("evidence"))
    parser.add_argument("--version", choices=["baseline", "final", "both"], default="both")
    args = parser.parse_args()
    for item in ["baseline", "final"]:
        if args.version in ("both", item):
            verify(args.folder, item)

