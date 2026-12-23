"""Локальный чат. Запуск из корня проекта командой python -m support."""


import argparse
import json
from contextlib import closing

from .agent import Agent
from .model import local_model
from .store import database


def main():
    parser = argparse.ArgumentParser(description="Поддержка магазина онлайн-курсов")
    parser.add_argument("--engine", choices=["cpu", "vulkan"], default="vulkan")
    parser.add_argument("--demo", action="store_true", help="Режим в памяти включён всегда")
    parser.add_argument("--seed", type=int, default=17)
    parser.add_argument("--max-steps", type=int, default=4)
    parser.add_argument("--trace", action="store_true", help="Показать вызовы и метрики в чате")
    args = parser.parse_args()
    if args.max_steps < 1:
        parser.error("--max-steps должен быть не меньше 1")
    print("Загрузка локальной модели…", flush=True)
    with closing(database()) as db, local_model(args.engine) as planner:
        print("Магазин онлайн-курсов  ·  15 декабря 2026")
        print("Учебная база в памяти. Изменения сохраняются до выхода.")
        print("Спросите о курсе или укажите email и заказ. /new — новый диалог, /exit — выход.")
        while True:
            agent = Agent(db, planner, max_steps=args.max_steps, seed=args.seed)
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
                if args.trace:
                    print(json.dumps(trace, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
