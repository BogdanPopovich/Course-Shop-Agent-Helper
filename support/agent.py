"""Один диалог. Модель выбирает инструменты, права и записи контролирует Python."""

import re
import secrets
import sqlite3
import time
from dataclasses import dataclass

from .docs import ExactIndex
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


def requests_action(query, operation):
    """Для предложения операции нужна явная просьба покупателя."""
    words = set(re.findall(r"[а-яё]+", query.lower()))
    if "?" in query or words & {"не", "ли", "как", "сколько", "когда", "узнать", "проверить"}:
        return False
    request = {"оформи", "оформите", "оформить", "прошу", "хочу"}
    if operation == "refund":
        if words & {"верни", "верните"}:
            return True
        return bool(words & {"возврат", "вернуть"} and words & (request | {"сделай", "сделайте"}))
    issue = {"выдай", "выдайте", "выпусти", "выпустите"}
    return "сертификат" in words and bool(words & (request | issue))


class Agent:
    def __init__(self, db, model, *, seed=1, max_steps=4):
        if max_steps < 1:
            raise ValueError("Лимит шагов должен быть положительным")
        self.db, self.model = db, model
        self.seed, self.max_steps = seed, max_steps
        self.index = ExactIndex()
        self.email = None
        self.pending = None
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
        if addresses:
            self.email = addresses.pop()
        query = EMAIL.sub("[email]", text)
        if not numbers:
            route = self.choose("route", "Выбери инструмент для обращения покупателя.", PUBLIC, query)
            if route == "B":
                return self.search(query)
            if route == "C":
                return "need_number", "Укажите номер заказа и email покупателя."
            if route != "A":
                return "support", HELP

        if not self.email:
            return "need_email", "Назовите email, указанный при оплате заказа."
        if numbers:
            return self.personal(numbers.pop(), query)

        self.tool("list_orders")
        rows = orders(self.db, self.email)
        if not rows:
            return "missing", "Заказов по этим данным не найдено."
        return "list", "\n".join(row.describe() for row in rows)

    def personal(self, number, query):
        self.tool("get_order", order=number)
        found = orders(self.db, self.email, number)
        if not found:
            return "missing", "Заказ по этим данным не найден. Проверьте номер и email."
        order = found[0]
        action = self.plan_order(order, query)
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
        if not requests_action(query, op):
            return "eligible", answer
        self.tool("request_confirmation", action=op, order=number)
        code = secrets.token_hex(4)
        self.pending = Proposal(op, order, code, time.monotonic() + 180)
        what = f"возврат {order.amount} ₽" if op == "refund" else "выдачу сертификата"
        return "pending", (f"{answer}\nПодтвердите {what} по {number} в течение 3 минут. "
                           f"Введите «подтверждаю {code}». Любой другой ответ отменит действие.")

    def plan_order(self, order, query):
        comment = self.db.execute("SELECT comment FROM orders WHERE id=?", (order.number,)).fetchone()[0]
        context = f"Заказ: {order.describe()}\nПокупатель: {query}"
        if comment:
            context += "\nКомментарий: " + comment
        return self.choose("order_action", "Выбери инструмент по запросу покупателя.",
                           PERSONAL, context)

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
