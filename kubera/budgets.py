"""Monthly limits per category, kept on this computer next to the owner's answers."""

from __future__ import annotations

import json
from dataclasses import dataclass

import pandas as pd

from kubera.answers import month_totals
from kubera.backup import copy_of_the_day
from kubera.config import Config

WARN_AT = 0.8


@dataclass(frozen=True)
class Status:
    category: str
    currency: str
    limit: float
    spent: float

    @property
    def share(self) -> float:
        return self.spent / self.limit

    @property
    def left(self) -> float:
        return round(self.limit - self.spent, 2)

    @property
    def level(self) -> str:
        """Compared in cents, so spending exactly the limit is not "over"."""
        if self.left < 0:
            return "over"
        return "warning" if self.share >= WARN_AT else "fine"


class Budgets:
    """``{"EUR": {"Dining Out": 200.0, "Dining Out > Cafe": 30.0}}``"""

    def __init__(self, config: Config) -> None:
        self.path = config.state_dir / "budgets.json"
        self.backup_dir = config.backup_dir
        self.data: dict[str, dict[str, float]] = {}
        if self.path.exists():
            self.data = json.loads(self.path.read_text(encoding="utf-8"))

    def set(self, currency: str, category: str, limit: float) -> None:
        if limit <= 0:
            raise ValueError("a limit must be more than 0")
        self.data.setdefault(currency, {})[category] = round(limit, 2)
        self._save()

    def remove(self, currency: str, category: str) -> None:
        self.data.get(currency, {}).pop(category, None)
        self._save()

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.data, ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(self.path)
        self.backup()

    def backup(self) -> bool:
        return copy_of_the_day(self.path, self.backup_dir)

    def status(self, book: pd.DataFrame, month: str) -> list[Status]:
        """Every limit against the month's spending, the fullest first."""
        found = []
        for currency, limits in self.data.items():
            totals, _ = month_totals(book[book["Currency"] == currency], month)
            for category, limit in limits.items():
                found.append(Status(category, currency, limit, spent_on(totals, category)))
        return sorted(found, key=lambda s: -s.share)


def spent_on(totals: pd.Series, category: str) -> float:
    """A main category counts all its subcategories."""
    hit = (totals.index == category) | totals.index.str.startswith(f"{category} > ")
    return round(float(totals[hit].sum()), 2)


def usual(book: pd.DataFrame, currency: str, category: str, month: str) -> float | None:
    """Average of up to three months before ``month`` that have bookings: a hint for choosing a limit."""
    rows = book[book["Currency"] == currency]
    before = sorted(m for m in rows["Month"].unique() if m < month)[-3:]
    if not before:
        return None
    return round(sum(spent_on(month_totals(rows, m)[0], category) for m in before) / len(before), 2)
