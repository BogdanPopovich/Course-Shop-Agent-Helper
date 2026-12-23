"""Права доступа, расчёт по rules.md и единственное место записи в магазин."""

import sqlite3
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TODAY = "2026-12-15"
CUTOFF = "2026-12-01"
STATUS = {"paid": "оплачен", "refunded": "возвращён", "cancelled": "отменён"}


def database(path=":memory:"):
    db = sqlite3.connect(path, isolation_level=None)
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table'").fetchone():
        # В дампе сертификаты загружаются раньше таблицы orders.
        db.executescript((ROOT / "shop.sql").read_text(encoding="utf-8"))
    db.execute("PRAGMA foreign_keys=ON")
    if db.execute("PRAGMA foreign_key_check").fetchone():
        raise ValueError("Нарушена целостность базы магазина")
    return db


def calendar(db, month=None, year=None, upcoming=False):
    """Публичный каталог, отфильтрованный по старту курса."""
    return db.execute("""
        SELECT title, start_date, price FROM courses
        WHERE (? IS NULL OR CAST(substr(start_date,6,2) AS INTEGER)=?)
        AND (? IS NULL OR CAST(substr(start_date,1,4) AS INTEGER)=?)
        AND (?=0 OR start_date>?) ORDER BY start_date
    """, (month, month, year, year, upcoming, TODAY)).fetchall()


@dataclass(frozen=True)
class Order:
    number: str
    owner: int
    title: str
    start: str
    amount: int
    status: str
    paid_on: str
    progress: int
    refunded: str | None
    certified: str | None

    def describe(self):
        details = [f"{self.number} · «{self.title}»", STATUS[self.status]]
        if self.status != "cancelled":
            details += [f"оплата {self.amount} ₽ от {self.paid_on}", f"пройдено {self.progress}%"]
        if self.refunded:
            details.append(f"возврат от {self.refunded}")
        if self.certified:
            details.append(f"сертификат от {self.certified}")
        return ", ".join(details) + "."

    def check(self, action):
        """Возвращает (разрешено, объяснение). Даты в ISO 8601 из дампа."""
        if action not in ("refund", "certificate"):
            raise ValueError("Неизвестная операция")
        if self.status == "cancelled":
            return False, "Заказ отменён, оплаты не было."
        if self.status == "refunded" or self.refunded:
            return False, f"Возврат уже оформлен {self.refunded}. Повторная операция недоступна."
        if self.status != "paid":
            return False, "Нужен оплаченный заказ."
        if action == "certificate":
            if self.certified:
                return False, f"Сертификат уже выдан {self.certified}."
            if self.progress < 80:
                return False, f"Пройдено {self.progress}%, для сертификата нужно не менее 80%."
            return True, f"Пройдено {self.progress}%. Можно выдать сертификат."
        if self.start > TODAY:
            return True, f"Курс стартует {self.start}. Можно вернуть {self.amount} ₽."
        reasons = []
        if self.paid_on < CUTOFF:
            reasons.append(f"оплата {self.paid_on} раньше {CUTOFF}")
        if self.progress >= 30:
            reasons.append(f"пройдено {self.progress}%, нужно меньше 30%")
        if reasons:
            return False, "Возврат недоступен. Курс уже начался, " + ", ".join(reasons) + "."
        return True, f"Оплата {self.paid_on}, пройдено {self.progress}%. Можно вернуть {self.amount} ₽."


def orders(db, email, number=None):
    """Ни произвольного SQL, ни комментариев, ни заказов других клиентов."""
    if not email:
        raise ValueError("Нужен email")
    rows = db.execute("""
        SELECT o.id, o.customer_id, c.title, c.start_date, o.amount, o.status,
               o.created_at, o.progress_pct, r.created_at, t.created_at
        FROM customers u JOIN orders o ON o.customer_id=u.id
        JOIN courses c ON c.id=o.course_id
        LEFT JOIN refunds r ON r.order_id=o.id
        LEFT JOIN certificates t ON t.order_id=o.id
        WHERE u.email=? COLLATE NOCASE AND (? IS NULL OR o.id=?)
        ORDER BY o.id
    """, (email, number, number))
    return [Order(*row) for row in rows]


def commit(db, email, preview, action):
    """Выполнить подтверждённое действие, только если снимок всё ещё актуален."""
    db.execute("BEGIN IMMEDIATE")
    try:
        current = orders(db, email, preview.number)
        if current != [preview] or not current[0].check(action)[0]:
            db.rollback()
            return False, "Данные изменились. Повторите запрос для новой проверки."
        if action == "refund":
            db.execute("""
                INSERT INTO refunds(order_id,amount,created_at,reason) VALUES(?,?,?,?)
            """, (preview.number, preview.amount, TODAY, "Запрос покупателя в чате"))
            db.execute("UPDATE orders SET status='refunded' WHERE id=?", (preview.number,))
            msg = (f"Оформлен возврат {preview.amount} ₽ по {preview.number}. "
                   "Деньги поступят на карту за 5–10 рабочих дней.")
        else:
            db.execute("INSERT INTO certificates(order_id,created_at) VALUES(?,?)",
                       (preview.number, TODAY))
            msg = f"Сертификат по {preview.number} выдан {TODAY}."
        db.commit()
        return True, msg
    except BaseException:
        db.rollback()
        raise

