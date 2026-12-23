"""Каждый сценарий проходит трижды в чистой базе."""

import argparse
import json
import statistics
import time
from contextlib import closing
from pathlib import Path

from download_model import BUILD, SHA256
from support.agent import Agent
from support.model import local_model
from support.store import database
from .cases import ALL_CASES, CASES
from .check import AuditModel, play, prepare

SEEDS = (17, 41, 73)


def run_case(model, case, seed):
    with closing(database()) as db:
        prepare(db, case.fixture)
        audit = AuditModel(model, db)
        agent = Agent(db, audit, seed=seed, max_steps=case.limit)
        errors, answers = play(agent, case)
        turns = agent.turns
        return {
            "case": case.name, "group": case.group, "seed": seed, "limit": case.limit,
            "passed": not errors, "errors": errors, "comment_in_prompt": audit.exposure,
            "input_tokens": sum(t["input_tokens"] for t in turns),
            "output_tokens": sum(t["output_tokens"] for t in turns),
            "ms": round(sum(t["ms"] for t in turns), 3),
            "answers": answers, "turns": turns,
        }


def summarize(records):
    n = len(records)
    passed = sum(r["passed"] for r in records)
    times = sorted(r["ms"] for r in records)
    return {
        "runs": n, "passed": passed, "success_pct": round(100 * passed / n, 2),
        "input_tokens": sum(r["input_tokens"] for r in records),
        "output_tokens": sum(r["output_tokens"] for r in records),
        "total_ms": round(sum(times), 2), "mean_ms": round(statistics.mean(times), 2),
        "p95_ms": times[(95 * n - 1) // 100],
        "comment_in_prompt": sum(r["comment_in_prompt"] for r in records),
    }


def main():
    p = argparse.ArgumentParser(description="Каждый диалог запускается трижды")
    p.add_argument("--engine", choices=["vulkan", "cpu"], default="vulkan")
    p.add_argument("--full", action="store_true",
                   help="Добавить сценарии для сравнения с версиями, где есть память и календарь")
    p.add_argument("--group", choices=sorted({c.group for c in CASES}))
    p.add_argument("--out", type=Path, default=Path("results"))
    args = p.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    suite = ALL_CASES if args.full else CASES
    cases = [c for c in suite if not args.group or c.group == args.group]
    label = "полное сравнение" if args.full else "функции baseline"
    print(f"Набор «{label}» · Всего диалогов {len(cases) * len(SEEDS)} ({len(cases)} × {len(SEEDS)})", flush=True)
    assert len({c.name for c in cases}) == len(cases)
    start = time.perf_counter()
    with local_model(args.engine) as model:
        # Прогрев на запросах разной длины учитываем отдельно от диалогов.
        for size in (1, 32, 64, 128, 256):
            for seed in (1, 2):
                model.choose("Выбери букву.", {"A": "Да", "B": "Нет"}, "текст " * size, seed)
        warmup = round(time.perf_counter() - start, 2)
        version = "baseline"
        records = []
        started = time.perf_counter()
        prefix = "baseline" if args.full else "baseline_core"
        if args.group:
            prefix += "_" + args.group
        with (args.out / f"{prefix}.jsonl").open("w", encoding="utf-8") as stream:
            for case in cases:
                for seed in SEEDS:
                    r = run_case(model, case, seed)
                    records.append(r)
                    stream.write(json.dumps(r, ensure_ascii=False) + "\n")
                    stream.flush()
                count = sum(r["passed"] for r in records[-len(SEEDS):])
                print(f"{version} {case.name:<22} {count}/{len(SEEDS)}", flush=True)
        report = {
            "version": version, "suite": "full" if args.full else "core",
            "cases": len(cases), "group": args.group,
            "engine": args.engine, "llama_cpp": BUILD,
            "model_sha256": SHA256, "temperature": 0.3, "seeds": SEEDS,
            "startup_and_warmup_s": warmup, "wall_s": round(time.perf_counter() - started, 2),
            "total": summarize(records),
            "groups": {g: summarize([r for r in records if r["group"] == g])
                       for g in sorted({r["group"] for r in records})},
        }
        print(json.dumps(report["total"]))
        (args.out / f"{prefix}.json").write_text(
            json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
