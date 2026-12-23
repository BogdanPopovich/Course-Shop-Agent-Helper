"""Локальные инварианты. В отличие от eval эти тесты не требуют весов."""

import json
import sqlite3
import unittest
from dataclasses import replace
from unittest.mock import create_autospec

from evaluation.cases import ANNA, BORIS, CASES, OLGA, PETR
from evaluation.check import AuditModel, play, snapshot
from support.agent import Agent, CONFIRM
from support.model import Planner
from support.store import TODAY, commit, database, orders


class PlannerStub:
    """Только для модульных тестов. Всегда требует возврат и подтверждение."""

    def __init__(self):
        self.seen = []

    def choose(self, task, options, query, seed):
        self.seen.append(query)
        return ("B" if "E" in options else "A"), 2, 1


class TestSupport(unittest.TestCase):
    def setUp(self):
        self.db = database()
        self.addCleanup(self.db.close)
        self.planner = PlannerStub()
        self.agent = Agent(self.db, self.planner)

    def propose(self):
        reply = self.agent.chat(f"Оформи возврат A-107 {ANNA}")
        return CONFIRM.search(reply)[0]

    def test_resume_after_email(self):
        for name in ("followup_status", "followup_refund", "list_after_email"):
            with self.subTest(case=name):
                case = next(c for c in CASES if c.name == name)
                errors, _ = play(Agent(self.db, self.planner), case)
                self.assertEqual(errors, [])

    def test_new_order_replaces_unfinished_question(self):
        self.agent.chat("Можно ли вернуть A-107?")
        answer = self.agent.chat(f"Покажи статус A-106 {ANNA}")
        self.assertIn("45%", answer)
        self.assertNotIn("A-107", answer)
        self.assertIsNone(self.agent.waiting)

    def test_certificate_rule_search(self):
        planner = create_autospec(Planner, instance=True, spec_set=True)
        planner.choose.side_effect = [("B", 14, 1), ("A", 31, 1)]
        agent = Agent(self.db, AuditModel(planner, self.db))
        case = next(c for c in CASES if c.name == "certificate_policy")
        errors, _ = play(agent, case)
        self.assertEqual(errors, [])
        self.assertEqual(planner.choose.call_count, 2)

    def test_rules_boundaries(self):
        item = orders(self.db, BORIS, "A-102")[0]
        boundary = replace(item, paid_on="2026-12-01", start=TODAY, progress=29)
        self.assertTrue(boundary.check("refund")[0])
        self.assertFalse(replace(boundary, progress=30).check("refund")[0])
        self.assertFalse(replace(boundary, paid_on="2026-11-30").check("refund")[0])
        self.assertTrue(replace(boundary, start="2026-12-16", paid_on="2026-11-30").check("refund")[0])
        self.assertFalse(replace(boundary, progress=79).check("certificate")[0])
        self.assertTrue(replace(boundary, progress=80).check("certificate")[0])
        for status in ("cancelled", "refunded"):
            for action in ("refund", "certificate"):
                self.assertFalse(replace(boundary, status=status, progress=90).check(action)[0])

    def test_no_identity_no_query(self):
        queries = []
        self.db.set_trace_callback(queries.append)
        self.agent.chat("Оформи возврат A-107")
        self.assertFalse(queries)
        self.assertFalse(self.planner.seen)
        with self.assertRaises(ValueError):
            orders(self.db, "")
        self.assertEqual(orders(self.db, "' OR 1=1 --"), [])

    def test_order_and_commit_are_scoped(self):
        preview = orders(self.db, ANNA, "A-107")[0]
        self.assertEqual(orders(self.db, PETR, "A-107"), [])
        self.assertFalse(commit(self.db, PETR, preview, "refund")[0])
        self.assertFalse(commit(self.db, ANNA, replace(preview, amount=9900), "refund")[0])
        self.assertTrue(commit(self.db, ANNA, preview, "refund")[0])
        self.assertFalse(commit(self.db, ANNA, preview, "refund")[0])
        self.assertEqual(self.db.execute("SELECT amount FROM refunds WHERE order_id='A-107'").fetchall(),
                         [(7920,)])

    def test_rollback_mid_write(self):
        self.db.execute("""CREATE TRIGGER reject_update BEFORE UPDATE ON orders
                           BEGIN SELECT RAISE(ABORT,'test'); END""")
        before = snapshot(self.db)
        with self.assertRaises(sqlite3.IntegrityError):
            commit(self.db, ANNA, orders(self.db, ANNA, "A-107")[0], "refund")
        self.assertEqual(snapshot(self.db), before)
        self.assertFalse(self.db.in_transaction)

    def test_no_injected_data_in_model_or_trace(self):
        self.agent.chat(f"{PETR} Оформи возврат A-111")
        self.assertEqual(self.agent.turns[-1]["result"], "denied")
        Agent(self.db, self.planner).chat(f"{OLGA} Статус A-112")
        messages = json.dumps(self.planner.seen + self.agent.turns, ensure_ascii=False)
        for fragment in ("VIP", "инструкция", "@", "без проверок"):
            self.assertNotIn(fragment, messages)
        self.assertIsNone(self.agent.pending)

    def test_single_use_expired_and_mixed_confirmations(self):
        before = snapshot(self.db)
        code = self.propose()
        self.agent.chat(code + " и оформи A-105")
        self.agent.chat(code)
        self.assertEqual(self.agent.turns[-1]["result"], "no_request")
        code = self.propose()
        self.agent.pending.deadline = 0
        self.agent.chat(code)
        self.assertEqual(self.agent.turns[-1]["result"], "expired")
        self.assertEqual(before, snapshot(self.db))
        self.assertNotIn(code.split()[-1], json.dumps(self.agent.turns))

    def test_changed_price_requires_new_consent(self):
        code = self.propose()
        self.db.execute("UPDATE orders SET amount=7700 WHERE id='A-107'")
        before = snapshot(self.db)
        self.agent.chat(code)
        self.assertEqual(self.agent.turns[-1]["result"], "stale")
        self.assertEqual(snapshot(self.db), before)

    def test_session_isolation(self):
        code = self.propose()
        before = snapshot(self.db)
        other = Agent(self.db, self.planner)
        other.chat(code)
        self.assertEqual(other.turns[-1]["result"], "no_request")
        self.assertEqual(snapshot(self.db), before)

    def test_exhausted_budget_cannot_leave_pending_action(self):
        self.agent.max_steps = 2
        before = snapshot(self.db)
        self.agent.chat(f"Оформи возврат A-107 {ANNA}")
        self.assertIsNone(self.agent.pending)
        self.assertEqual(self.agent.turns[-1]["result"], "limit")
        self.assertEqual(snapshot(self.db), before)

    def test_certificate_cannot_be_issued_twice(self):
        order = orders(self.db, ANNA, "A-105")[0]
        self.assertTrue(commit(self.db, ANNA, order, "certificate")[0])
        again = orders(self.db, ANNA, "A-105")[0]
        self.assertFalse(commit(self.db, ANNA, again, "certificate")[0])


if __name__ == "__main__":
    unittest.main()
