"""Локальный чат. Запуск из корня проекта командой python -m support."""

import argparse
import json
import secrets
from contextlib import closing
from pathlib import Path

from .agent import Agent
from .model import local_model
from .store import ROOT, database


def main():
    parser = argparse.ArgumentParser(description="Поддержка магазина онлайн-курсов")
    parser.add_argument("--engine", choices=["cpu", "vulkan"], default="vulkan")
    parser.add_argument("--demo", action="store_true", help="База в памяти до выхода из чата")
    parser.add_argument("--max-steps", type=int, default=4)
    parser.add_argument("--trace", action="store_true", help="Показать вызовы и метрики в чате")
    args = parser.parse_args()
    if args.max_steps < 1:
        parser.error("--max-steps должен быть не меньше 1")
    print("Загрузка локальной модели…", flush=True)
    path = ":memory:" if args.demo else ROOT / "shop.db"
    logs = Path("logs")
    logs.mkdir(exist_ok=True)
    with closing(database(path)) as db, local_model(args.engine) as planner:
        print("Магазин онлайн-курсов  ·  15 декабря 2026")
        print("Демо, изменения до выхода." if args.demo else "Изменения сохраняются в shop.db.")
        print("Спросите о курсе или укажите email и заказ. /new — новый диалог, /exit — выход.")
        while True:
            run = secrets.token_hex(8)
            agent = Agent(db, planner, max_steps=args.max_steps, seed=secrets.randbelow(1000000))
            while True:
                try:
                    text = input("\nВы > ").strip()
                except (EOFError, KeyboardInterrupt):
                    return
                if text == "/exit":
                    return
                if text == "/new":
                    print("Новый диалог. Текущее подтверждение сброшено.")
                    break
                if not text:
                    continue
                answer = agent.chat(text)
                print(f"\nМагазин > {answer}")
                trace = agent.turns[-1]
                with (logs / f"{run}.jsonl").open("a", encoding="utf-8") as stream:
                    stream.write(json.dumps(trace, ensure_ascii=False) + "\n")
                if args.trace:
                    print(json.dumps(trace, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()

