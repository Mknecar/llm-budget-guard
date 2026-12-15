import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from llm_budget_guard import BudgetExceeded, Ledger, Rates, Usage, at_hour


class Tests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "ledger.sqlite"
        self.book = Ledger(self.path, 100)

    def test_usage(self):
        a = Usage.deepseek(dict(prompt_tokens=10, completion_tokens=4,
                                prompt_cache_hit_tokens=3))
        b = Usage.gemini(dict(promptTokenCount=10, candidatesTokenCount=3,
                              thoughtsTokenCount=1, cachedContentTokenCount=3))
        self.assertEqual(a, b)
        self.assertEqual(Rates(2, 4, 1).cost(a), 33)

    def test_invalid(self):
        for n in (True, 1.5, -1, 0):
            with self.assertRaises(ValueError):
                self.book.reserve(n)
        with self.assertRaises(ValueError):
            Usage(2, 0, 3)
        with self.assertRaises(KeyError):
            Usage.deepseek({})

    def test_peak(self):
        for h in range(24):
            r = at_hour(h, start=22, end=5, peak=Rates(2, 2, 1),
                        offpeak=Rates(1, 1, 1))
            self.assertEqual(r.input, 2 if h >= 22 or h < 5 else 1)

    def test_race(self):
        def one(_):
            try:
                return self.book.reserve(10)
            except BudgetExceeded:
                return None
        with ThreadPoolExecutor(8) as pool:
            tickets = list(filter(None, pool.map(one, range(40))))
        self.assertEqual(len(set(tickets)), 10)
        self.assertEqual(Ledger(self.path, 100).summary()["pending"], 100)

    def test_retries(self):
        ticket = self.book.reserve(90)
        self.book.settle(ticket, 55)
        self.book.settle(ticket, 55)
        with self.assertRaises(ValueError):
            self.book.settle(ticket, 54)
        with self.assertRaises(KeyError):
            self.book.settle("missing", 0)
        self.assertEqual(self.book.summary(), dict(spent=55, pending=0, remaining=45))

    def test_overrun(self):
        self.book.settle(self.book.reserve(50), 120)
        self.assertEqual(self.book.summary()["remaining"], -20)
        with self.assertRaises(BudgetExceeded):
            self.book.reserve(1)

    def test_rollover(self):
        with patch.object(self.book, "_month", return_value="2025-12"):
            ticket = self.book.reserve(100)
        reopened = Ledger(self.path, 100)
        self.assertEqual(reopened.pending(), [(ticket, "2025-12", 100)])
        with patch.object(reopened, "_month", return_value="2026-01"):
            reopened.settle(ticket, 80)
            reopened.settle(reopened.reserve(100), 0)
            self.assertEqual(reopened.summary()["remaining"], 100)
            self.assertEqual(reopened.summary("2025-12")["spent"], 80)
        self.assertEqual(reopened.pending(), [])


if __name__ == "__main__":
    unittest.main()
