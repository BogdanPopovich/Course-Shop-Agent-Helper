"""Один диалог. Модель выбирает инструменты, права и записи контролирует Python."""

import re
import secrets
import sqlite3
import time
from dataclasses import dataclass

from .docs import Index, evidence
from .store import Order, calendar, commit, orders

EMAIL = re.compile(r"(?<![\w.+-])[a-z0-9._%+-]+@[a-z0-9.-]+\.[a-z]{2,}\b", re.I)
NUMBER = re.compile(r"\b[аa][\s‐‑–-]?(\d{3,})\b", re.I)
CONFIRM = re.compile(r"подтверждаю\s+([a-f0-9]{8})", re.I)
HELP = "Напишите на support@example.com"
MONTHS = ("январ", "феврал", "март", "апрел", "ма[йея]", "июн", "июл",
          "август", "сентябр", "октябр", "ноябр", "декабр")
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
    def __init__(self, db, model, *, seed=1, max_steps=4, index=None):
        if max_steps < 1:
            raise ValueError("Лимит шагов должен быть положительным")
        self.db, self.model = db, model
        self.seed, self.max_steps = seed, max_steps
        self.index = index or Index()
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

    def quote(self, title, lines, query):
        seed = self.seed + self.calls
        self.calls += 1
        answer, n_in, n_out = self.model.quote(title, lines, query, seed)
        # Даже при прерывании декодирования не выдаём неполное условие или число.
        selected = list(dict.fromkeys(answer.splitlines()))
        if any(s not in lines for s in selected):
            selected = []
        self.events.append({"model": "quote", "seed": seed, "input_tokens": n_in,
                            "output_tokens": n_out, "selected": [lines.index(s) for s in selected]})
        return selected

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
        if numbers:
            if not self.email:
                self.waiting = query, numbers
                return "need_email", "Назовите email, указанный при оплате заказа."
            return self.personal(numbers.pop(), query)
        route = self.plan_public(query)
        if route == "A":
            if not self.email:
                self.waiting = query, numbers
                return "need_email", "Назовите email, указанный при оплате заказа."
            self.tool("list_orders")
            rows = orders(self.db, self.email)
            if not rows:
                return "missing", "Заказов по этим данным не найдено."
            return "list", "\n".join(row.describe() for row in rows)
        if route == "C":
            self.waiting = query, numbers
            return "need_number", "Укажите номер заказа и email покупателя."
        if route == "B":
            return self.search(query)
        return "support", HELP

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
        # Поисковый индекс даёт подсказки о предметной области без доступа к заказам.
        hits = self.index.find(query)
        hints = ", ".join(p.title for p in hits[:2]) or "нет совпадений"
        menu = {"B": PUBLIC["B"], "D": PUBLIC["D"]}
        if re.search(r"заказ|покуп|оплат|купил|приобр|\[email\]", query, re.I):
            menu["A"] = PUBLIC["A"]
        if re.search(r"оформ|выда|верни|хочу|выпус|заказ|перене|статус", query, re.I):
            menu["C"] = PUBLIC["C"]
        choice = self.choose("route",
                             "Ты диспетчер магазина курсов. Выбери функцию. "
                             "Общие условия и сведения об обучении ищи в справочнике.",
                             menu, f"Темы справочника: {hints}.\nЗапрос: {query}")
        if choice == "D" and hits and self.index.relevant(query):
            self.events.append({"guard": "catalog_match", "route": "B"})
            return "B"
        if choice == "B" and not hits and not re.search(r"курс|заказ|обуч|магазин", query, re.I):
            return "D"
        return choice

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
        if not self.wants_action(query, op):
            return "eligible", answer
        self.tool("request_confirmation", action=op, order=number)
        code = secrets.token_hex(4)
        self.pending = Proposal(op, order, code, time.monotonic() + 180)
        what = f"возврат {order.amount} ₽" if op == "refund" else "выдачу сертификата"
        return "pending", (f"{answer}\nПодтвердите {what} по {number} в течение 3 минут. "
                           f"Введите «подтверждаю {code}». Любой другой ответ отменит действие.")

    def plan_order(self, order, query):
        # Сумма, статус и комментарии не нужны для маршрутизации запроса.
        # Проверяем соответствие категории явным терминам предметной области.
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
        q = query.lower()
        if re.search(r"\bкурс(ы|ов)\b", q) and re.search(r"начн|старт|ближай|предсто|открыт", q):
            month = next((i for i, pattern in enumerate(MONTHS, 1) if re.search(r"\b" + pattern, q)), None)
            year = re.search(r"\b20\d\d\b", q)
            year = int(year[0]) if year else None
            future = bool(re.search(r"начн|ближай|предсто|открыт|стартуют", q))
            self.tool("course_calendar", month=month, year=year, upcoming=future)
            rows = calendar(self.db, month, year, future)
            if not rows:
                return "no_evidence", "В каталоге нет курсов с таким сроком старта."
            return "calendar", "\n".join(f"{day} · «{title}» · {price} ₽" for title, day, price in rows)
        candidates = self.index.find(query)
        for pos, passage in enumerate(candidates):
            self.tool("search_docs", rank=pos + 1, file=passage.file, title=passage.title)
            answer = evidence(self.quote, query, passage)
            if answer:
                return "docs", answer
        if not candidates:
            self.tool("search_docs", matches=0)
        return "no_evidence", "В справочнике нет ответа. " + HELP

