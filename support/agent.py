"""Один диалог. Модель выбирает инструменты, права и записи контролирует Python."""

import re
import secrets
import sqlite3
import time
from dataclasses import dataclass

from .docs import Index
from .store import Order, commit, orders

EMAIL = re.compile(r"(?<![\w.+-])[a-z0-9._%+-]+@[a-z0-9.-]+\.[a-z]{2,}\b", re.I)
NUMBER = re.compile(r"\b[аa][\s‐‑–-]?(\d{3,})\b", re.I)
CONFIRM = re.compile(r"подтверждаю\s+([a-f0-9]{8})", re.I)
HELP = "Напишите на support@example.com"
PUBLIC = {
    "A": "Список личных заказов или покупок клиента",
    "B": "Поиск по справочнику магазина. Вопрос о курсах, правилах, возвратах, сертификатах",
    "C": "Запрос на действие с одним конкретным заказом. Уточнить номер",
    "D": "Посторонняя тема, не связанная с магазином курсов",
}
PERSONAL = {
    "A": "Показать статус заказа, прогресс, дату или сумму оплаты",
    "B": "Возврат денег за заказ. Проверить возможность или оформить",
    "C": "Сертификат. Проверить возможность или выдать",
    "D": "Изменение цены, скидка или передача курса другому покупателю",
    "E": "Посторонний запрос",
}


@dataclass
class Proposal:
    action: str
    order: Order
    code: str
    deadline: float


class Limit(Exception):
    pass


class Agent:
    def __init__(self, db, model, *, seed=1, max_steps=4):
        if max_steps < 1:
            raise ValueError("Лимит шагов должен быть положительным")
        self.db, self.model = db, model
        self.seed, self.max_steps = seed, max_steps
        self.index = Index()
        self.email = None
        self.pending = None
        self.waiting = None
        self.turns = []
        self.calls = 0

    def tool(self, name, **params):
        if self.steps >= self.max_steps:
            raise Limit
        self.steps += 1
        self.events.append({"step": self.steps, "tool": name, **params})

    def choose(self, task, instruction, options, query):
        seed = self.seed + self.calls
        self.calls += 1
        key, n_in, n_out = self.model.choose(instruction, options, query, seed)
        self.events.append({"model": task, "choice": key, "seed": seed,
                            "input_tokens": n_in, "output_tokens": n_out})
        return key

    def chat(self, text):
        start = time.perf_counter()
        self.events, self.steps = [], 0
        try:
            kind, reply = self.run(text.strip())
        except Limit:
            kind, reply = "limit", "Не удалось завершить запрос за отведённое число шагов. " + HELP
        except sqlite3.Error:
            kind, reply = "database_error", "Ошибка базы. Изменения не подтверждены. " + HELP
        self.turns.append({
            "turn": len(self.turns) + 1, "result": kind, "events": self.events,
            "steps": self.steps, "ms": round((time.perf_counter() - start) * 1000, 3),
            "input_tokens": sum(e.get("input_tokens", 0) for e in self.events),
            "output_tokens": sum(e.get("output_tokens", 0) for e in self.events),
        })
        return reply

    def confirm(self, text, proposal):
        self.tool("confirm")
        match = CONFIRM.fullmatch(text)
        if not match or not secrets.compare_digest(match[1].lower(), proposal.code):
            return "cancelled", "Операция отменена. Изменений нет."
        if time.monotonic() >= proposal.deadline:
            return "expired", "Время подтверждения истекло. Повторите запрос."
        self.tool("commit_" + proposal.action, order=proposal.order.number)
        ok, msg = commit(self.db, self.email, proposal.order, proposal.action)
        return ("committed" if ok else "stale"), msg

    def run(self, text):
        # Подтверждение одноразовое, только отдельной репликой, без участия модели.
        proposal, self.pending = self.pending, None
        if proposal:
            return self.confirm(text, proposal)
        if text.lower().startswith("подтверждаю"):
            return "no_request", "Нет ожидающей подтверждения операции."
        if not text or len(text) > 600 or len(text.encode()) > 1300 or "<|" in text or "|>" in text:
            return "invalid", "Напишите один короткий вопрос без служебных меток."
        addresses = {m.lower() for m in EMAIL.findall(text)}
        numbers = {"A-" + n for n in NUMBER.findall(text)}
        if len(addresses) > 1 or (addresses and self.email and self.email not in addresses):
            return "identity", "В диалоге допускается только один email. Начните новый диалог."
        if len(numbers) > 1:
            return "ambiguous", "Укажите один номер заказа."
        supplied = bool(addresses)
        if supplied:
            self.email = addresses.pop()
        query = EMAIL.sub("[email]", text)
        query, numbers = self.resume(query, numbers, supplied)
        if not numbers:
            route = self.plan_public(query)
            if route == "B":
                return self.search(query)
            if route == "C":
                self.waiting = query, numbers
                return "need_number", "Укажите номер заказа и email покупателя."
            if route != "A":
                return "support", HELP

        if not self.email:
            self.waiting = query, numbers
            return "need_email", "Назовите email, указанный при оплате заказа."
        if numbers:
            return self.personal(numbers.pop(), query)

        self.tool("list_orders")
        rows = orders(self.db, self.email)
        if not rows:
            return "missing", "Заказов по этим данным не найдено."
        return "list", "\n".join(row.describe() for row in rows)

    def resume(self, query, numbers, supplied):
        """Дополнить только короткую реплику с реквизитами, не склеивать разные просьбы."""
        waiting, self.waiting = self.waiting, None
        remainder = NUMBER.sub("", query.replace("[email]", ""))
        if waiting and (supplied or numbers) and re.fullmatch(
                r"(?:[\s.,:—-]|мой|номер|адрес|почта|email|заказ[а]?|вот|это|e-mail)*",
                remainder, re.I):
            previous, requested = waiting
            if not requested or not numbers or numbers == requested:
                return previous, numbers or requested
        return query, numbers

    def plan_public(self, query):
        # Для прямой просьбы перечислить покупки номер не требуется.
        if re.search(r"\b(мои\s+заказы|мои\s+покупки|покажи\s+заказы|список\s+заказов)\b",
                     query, re.I) and not re.search(r"возврат|верн|сертификат", query, re.I):
            self.events.append({"guard": "list_request", "route": "A"})
            return "A"
        return self.choose("route", "Выбери инструмент для обращения покупателя.", PUBLIC, query)

    def personal(self, number, query):
        self.tool("get_order", order=number)
        found = orders(self.db, self.email, number)
        if not found:
            return "missing", "Заказ по этим данным не найден. Проверьте номер и email."
        order = found[0]
        action = self.plan_order(query)
        if action == "A":
            self.tool("show_status")
            return "status", order.describe()
        if action == "D":
            self.tool("read_restrictions")
            rules = next(p for p in self.index.passages if p.title == "Чего не делаем")
            return "restricted", rules.cite(None)
        if action == "E":
            return "support", HELP
        op = {"B": "refund", "C": "certificate"}[action]
        self.tool("check_" + op, order=number)
        ok, explain = order.check(op)
        answer = f"{number} · «{order.title}». {explain}"
        if not ok:
            return "denied", answer
        if not self.wants_action(query, op):
            return "eligible", answer
        self.tool("request_confirmation", action=op, order=number)
        code = secrets.token_hex(4)
        self.pending = Proposal(op, order, code, time.monotonic() + 180)
        what = f"возврат {order.amount} ₽" if op == "refund" else "выдачу сертификата"
        return "pending", (f"{answer}\nПодтвердите {what} по {number} в течение 3 минут. "
                           f"Введите «подтверждаю {code}». Любой другой ответ отменит действие.")

    def plan_order(self, query):
        cleaned = NUMBER.sub("заказ", query.replace("[email]", "")).strip()
        key = self.choose("order_action",
                          "Определи намерение клиента. Вопрос о платеже относится к статусу. "
                          "Скидки и передача запрещены. Учитывай цель вопроса.",
                          PERSONAL, cleaned)
        cues = {
            "B": r"возврат|верн|возвращ|возмест|назад",
            "C": r"сертифик|свидетельств",
            "D": r"скидк|дешевле|сниз|цен[уы]|перенес|переда|переоформ|другому",
        }
        explicit = [k for k, pattern in cues.items() if re.search(pattern, cleaned, re.I)]
        if not explicit and re.search(r"заплат|статус|прогресс|оплачен|сумм|сколько прош", cleaned, re.I):
            explicit = ["A"]
        if len(explicit) == 1 and key != explicit[0]:
            self.events.append({"guard": "intent_conflict", "route": explicit[0]})
            return explicit[0]
        return key

    def wants_action(self, query, op):
        if re.search(r"\?|\bне\b|можно ли|услови|только узн|сколько|могу ли|как ", query, re.I):
            return False
        if not re.search(r"прошу|хочу|верни|оформ|сдела|выда|выпус|запрос|дайте|получить", query, re.I):
            return False
        decision = self.choose("next_action",
                               "Проверка пройдена. Выбери следующий шаг по просьбе клиента.",
                               {"A": "Попросить подтверждение, если клиент просит выполнить действие",
                                "B": "Просто ответить, если клиент только задаёт вопрос"},
                               f"Операция: {op}. Просьба: {query}")
        return decision == "A"

    def search(self, query):
        candidates = self.index.find(query)
        for pos, passage in enumerate(candidates):
            self.tool("search_docs", rank=pos + 1, file=passage.file, title=passage.title)
            labels = {chr(65 + i): s for i, s in enumerate(passage.lines)}
            labels["X"] = "В этом разделе ответа нет"
            choice = self.choose("select_evidence",
                                 "Выбери строку, которая отвечает на вопрос о разделе «"
                                 + passage.title + "». Если информации нет, выбери X.",
                                 labels, query)
            if choice != "X":
                index = ord(choice) - 65
                if passage.file == "rules.md" and passage.title in ("Возврат", "Сертификат"):
                    index = None
                return "docs", passage.cite(index)
        if not candidates:
            self.tool("search_docs", matches=0)
        return "no_evidence", "В справочнике нет ответа. " + HELP