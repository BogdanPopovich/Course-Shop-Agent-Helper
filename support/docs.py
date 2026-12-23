"""Индекс по разделам Markdown, ранжирование по словам и выбор цитаты."""

import math
import re
from collections import Counter
from dataclasses import dataclass

from .store import ROOT


@dataclass(frozen=True)
class Passage:
    file: str
    title: str
    lines: tuple[str, ...]

    def cite(self, index):
        body = self.lines[index] if index is not None else "\n".join(self.lines)
        return self.render(body)

    def render(self, body):
        return f"«{self.title}»\n{body}\nИсточник — {self.file}, раздел «{self.title}»."


def read_docs():
    for name in ("rules.md", "courses.md"):
        raw = (ROOT / name).read_text(encoding="utf-8")
        for section in raw.split("\n## ")[1:]:
            title, *body = section.splitlines()
            lines = tuple(line[2:].strip() for line in body if line.startswith("- "))
            yield Passage(name, title, lines)


def words(text):
    return {w for w in re.findall(r"[а-яa-z0-9]+", text.lower().replace("ё", "е"))
            if len(w) >= 2 and w not in {"из", "при", "на", "до", "по", "что", "ли", "для",
                                        "как", "не", "за", "от", "или", "об", "во", "мне"}}


class ExactIndex:
    terms = staticmethod(words)

    def __init__(self):
        self.passages = list(read_docs())
        self.rows = [(self.terms(p.title), self.terms(" ".join(p.lines))) for p in self.passages]
        df = Counter(w for title, body in self.rows for w in title | body)
        self.idf = {w: math.log(1 + len(self.rows) / n) for w, n in df.items()}

    def find(self, query):
        tokens = self.terms(query)

        def score(i):
            title, body = self.rows[i]
            return sum(self.idf[t] * (4 if t in title else 1)
                       for t in sorted(tokens & (title | body)))

        return [self.passages[i] for i in sorted(range(len(self.rows)), key=score, reverse=True)
                if score(i) > 0]


class Index(ExactIndex):
    @staticmethod
    def terms(text):
        # Приближение для короткого русскоязычного каталога, без внешнего словаря.
        return {w[:5] for w in words(text)} - {
            "какой", "когда", "сколь", "нужно", "какие", "нужна", "какая", "есть", "через",
            "напиш", "расск", "пожал", "можно", "скажи", "будет", "очень", "кто", "могу",
        }

    def relevant(self, query):
        return bool(self.terms(query) & self.idf.keys())


def evidence(model_call, query, passage):
    """Сузить кандидатов по полю, затем разрешить модели выбрать цитату или продолжить."""
    q = query.lower().replace("ё", "е")
    fields = [
        (r"телефон|аудитори|парковк|адрес|общежити", r"телефон|аудитори|парковк|адрес|общежити"),
        (r"кто вед|кто препода|преподавател|лектор", r"преподаватель"),
        (r"длится|продолжительн", r"недель"),
        (r"старт|начн|начал|законч|оконч", r"старт|окончание"),
        (r"нагруз|сколько часов|стоит|стоимость", r"нагрузка|цена"),
        (r"запис|доступ к лекц", r"записи"),
        (r"каникул|перерыв|праздник", r"каникул|лекций нет"),
        (r"компьютер|видеокарт|памяти|технич", r"гб|видеокарт|компьютер"),
        (r"программ|изуч|темы", r"программа"),
        (r"для кого|кому подойд", r"для кого"),
        (r"заранее|предварител", r"заранее"),
    ]
    targets = [target for pattern, target in fields if re.search(pattern, q)]
    # Если в источнике нет запрошенного реквизита, не заменяем его другим полем.
    if any(not re.search(target, " ".join(passage.lines), re.I) for target in targets):
        return None
    indices = [i for i, s in enumerate(passage.lines)
               if not targets or any(re.search(t, s, re.I) for t in targets)]
    if not indices:
        return None
    terms = Index.terms(q) - Index.terms(passage.title)
    indices.sort(key=lambda i: -len(terms & Index.terms(passage.lines[i])))
    lines = [passage.lines[n] for n in indices[:4]]
    selected = model_call(passage.title, lines, query)
    # При однозначном совпадении можно привести первоисточник и при отказе модели.
    title_match = Index.terms(q) & Index.terms(passage.title)
    if not selected and targets and len(lines) == 1 and (title_match or terms & Index.terms(lines[0])):
        selected = lines
    if passage.file == "rules.md" and passage.title in ("Возврат", "Сертификат"):
        broad = title_match and re.search(r"услови|правил|порог|критери|процент", q)
        if broad or (selected and not re.search(r"дней|карт|срок|когда придут", q)):
            return passage.cite(None)
    if not selected:
        return None
    return passage.render("\n".join(selected))

