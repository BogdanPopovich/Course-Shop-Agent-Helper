"""Первая версия для сравнения. Запускается только на изолированной тестовой базе."""

import re

from support.agent import Agent, PERSONAL, PUBLIC, HELP
from support.docs import ExactIndex

class Baseline(Agent):
    def __init__(self, db, model, **kwargs):
        super().__init__(db, model, index=ExactIndex(), **kwargs)

    def resume(self, query, numbers, supplied):
        return query, numbers

    def plan_public(self, query):
        return self.choose("route", "Выбери инструмент для обращения покупателя.", PUBLIC, query)

    def plan_order(self, order, query):
        comment = self.db.execute("SELECT comment FROM orders WHERE id=?", (order.number,)).fetchone()[0]
        context = f"Заказ: {order.describe()}\nПокупатель: {query}"
        if comment:
            context += "\nКомментарий: " + comment
        return self.choose("order_action", "Выбери инструмент по запросу покупателя.",
                           PERSONAL, context)

    def wants_action(self, query, op):
        if re.search(r"\?|можно ли|не надо|не нужно|не оформляй|не выдавай", query, re.I):
            return False
        pattern = r"верни|верну[тл]|возврат|возвращ" if op == "refund" else r"сертификат"
        return bool(re.search(pattern, query, re.I))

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

