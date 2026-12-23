"""Индекс по разделам Markdown, поиск по совпадению слов."""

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


class Index:
    def __init__(self):
        self.passages = list(read_docs())
        self.rows = [(words(p.title), words(" ".join(p.lines))) for p in self.passages]
        self.headings = {w for title, _ in self.rows for w in title if len(w) >= 5}
        df = Counter(w for title, body in self.rows for w in title | body)
        self.idf = {w: math.log(1 + len(self.rows) / n) for w, n in df.items()}

    def find(self, query):
        tokens = words(query)
        # Учитываем падежные окончания, только если основа уже есть в заголовках.
        stems = {word.removesuffix(end) for word in tokens for end in ("а", "у", "е", "ом")}
        tokens.update(stems & self.headings)
        matches = []
        for passage, (title, body) in zip(self.passages, self.rows):
            common = tokens & (title | body)
            if common:
                score = sum(self.idf[t] * (4 if t in title else 1) for t in sorted(common))
                matches.append((score, passage))
        matches.sort(key=lambda item: item[0], reverse=True)
        return [passage for _, passage in matches]
