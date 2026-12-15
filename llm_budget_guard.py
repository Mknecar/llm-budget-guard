"""Local monthly LLM budgets. All monetary amounts are integer nanounits."""
from __future__ import annotations

import sqlite3
from contextlib import closing, contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from uuid import uuid4


class BudgetExceeded(Exception):
    """The requested reservation exceeds the remaining monthly budget."""


def _count(n: int) -> int:
    if type(n) is not int or n < 0:
        raise ValueError("expected a nonnegative integer")
    return n


@dataclass(frozen=True)
class Usage:
    inputs: int
    outputs: int
    cached: int = 0

    def __post_init__(self):
        _count(self.outputs)
        if _count(self.cached) > _count(self.inputs):
            raise ValueError("cached tokens exceed input tokens")

    @classmethod
    def deepseek(cls, usage):
        return cls(usage["prompt_tokens"], usage["completion_tokens"],
                   usage.get("prompt_cache_hit_tokens", 0))

    @classmethod
    def gemini(cls, metadata):
        generated = (_count(metadata["candidatesTokenCount"])
                     + _count(metadata.get("thoughtsTokenCount", 0)))
        return cls(metadata["promptTokenCount"], generated,
                   metadata.get("cachedContentTokenCount", 0))


@dataclass(frozen=True)
class Rates:
    """Nanounits per token for ordinary input, output and cached input."""
    input: int
    output: int
    cached: int

    def __post_init__(self):
        for rate in (self.input, self.output, self.cached):
            _count(rate)

    def cost(self, usage: Usage) -> int:
        return ((usage.inputs - usage.cached) * self.input
                + usage.outputs * self.output + usage.cached * self.cached)


def at_hour(hour: int, *, peak: Rates, offpeak: Rates,
            start: int, end: int) -> Rates:
    """Select a rate for the half-open peak window, including overnight."""
    if any(_count(x) >= 24 for x in (hour, start, end)) or start == end:
        raise ValueError("use distinct boundaries and hours from 0 to 23")
    return peak if (hour - start) % 24 < (end - start) % 24 else offpeak


class Ledger:
    """One local database per budget. Reservations stay in their original month."""

    def __init__(self, path, limit: int, *, tz=timezone.utc):
        if not path or str(path) == ":memory:":
            raise ValueError("a persistent database path is required")
        self.path, self.limit, self.tz = path, _count(limit), tz
        with self._write() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS calls (
                id TEXT PRIMARY KEY, month TEXT NOT NULL,
                reserved INTEGER NOT NULL, actual INTEGER)""")
            db.execute("CREATE INDEX IF NOT EXISTS by_month ON calls(month)")

    @contextmanager
    def _write(self):
        with closing(sqlite3.connect(self.path, timeout=15)) as db, db:
            # 先取得写锁，防止两个调用同时看到同一笔可用余额。
            db.execute("BEGIN IMMEDIATE")
            yield db

    def _month(self):
        return datetime.now(self.tz).strftime("%Y-%m")

    @staticmethod
    def _used(db, month):
        row = db.execute("""SELECT COALESCE(SUM(actual), 0),
            COALESCE(SUM(CASE WHEN actual IS NULL THEN reserved END), 0)
            FROM calls WHERE month=?""", (month,)).fetchone()
        return row

    def summary(self, month=None):
        with closing(sqlite3.connect(self.path)) as db:
            spent, pending = self._used(db, month or self._month())
        return dict(spent=spent, pending=pending, remaining=self.limit-spent-pending)

    def reserve(self, maximum: int) -> str:
        if _count(maximum) == 0:
            raise ValueError("reservation must be positive")
        ticket = uuid4().hex
        with self._write() as db:
            month = self._month()
            if sum(self._used(db, month)) + maximum > self.limit:
                raise BudgetExceeded(month)
            db.execute("INSERT INTO calls VALUES (?, ?, ?, NULL)",
                       (ticket, month, maximum))
        return ticket

    def settle(self, ticket: str, actual: int):
        """Record actual spend even if underestimated. Identical retries are safe."""
        _count(actual)
        with self._write() as db:
            row = db.execute("SELECT actual FROM calls WHERE id=?", (ticket,)).fetchone()
            if row is None:
                raise KeyError(ticket)
            if row[0] is not None and row[0] != actual:
                raise ValueError("conflicting settlement")
            db.execute("UPDATE calls SET actual=? WHERE id=?", (actual, ticket))

    def pending(self):
        """Return unresolved (ticket, month, amount) tuples across all months."""
        with closing(sqlite3.connect(self.path)) as db:
            return db.execute(
                "SELECT id, month, reserved FROM calls WHERE actual IS NULL"
            ).fetchall()
