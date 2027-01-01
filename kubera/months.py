"""Month to month: each statement must open at the balance the one before it closed with.

One statement can be read perfectly and a whole month still be missing. Then the next statement
opens at another balance, and that is what this check finds.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pandas as pd

from kubera.extractors.common import ExtractResult

COLUMNS = ["account", "name", "currency", "start", "end", "opening", "closing"]


def statements_table(results: list[ExtractResult]) -> pd.DataFrame:
    """One row per statement that prints an old and a new balance. ``start`` is empty if not printed."""
    rows = [
        {
            "account": r.account_iban,
            "name": r.transactions["Reference Account Name"].iloc[0] if len(r.transactions) else r.bank,
            "currency": r.currency,
            "start": r.period_start or "",
            "end": r.balance_date,
            "opening": r.opening,
            "closing": r.balance,
        }
        for r in results
        if r.balance_date and r.opening is not None and r.balance is not None
    ]
    return pd.DataFrame(rows, columns=COLUMNS)


def load_statements(out: Path) -> pd.DataFrame:
    """The statements of all earlier runs, from ``out`` and its bank folders."""
    files = sorted([*out.glob("statements.csv"), *out.glob("*/statements.csv")])
    tables = [t for f in files if len(t := pd.read_csv(f, keep_default_na=False))]
    return pd.concat(tables, ignore_index=True) if tables else pd.DataFrame(columns=COLUMNS)


def find_gaps(statements: pd.DataFrame) -> list[str]:
    """One sentence per place where a statement seems to be missing."""
    found = []
    for _, group in statements.groupby("account"):
        rows = group.drop_duplicates(["end", "opening", "closing"]).sort_values(["end", "start"])
        before = None
        for now in rows.to_dict("records"):
            if before is not None:
                gap = _gap(before, now)
                if gap:
                    found.append(f"{now['name']}: {gap}")
            before = now
    return found


def _gap(before: dict[Any, Any], now: dict[Any, Any]) -> str:
    end, start = str(before["end"]), str(now["start"])
    if start and start <= end:
        return ""  # the periods overlap: the balances belong to different days, and no day is missing
    closing, opening = float(before["closing"]), float(now["opening"])
    until = start or str(now["end"])
    if round(closing - opening, 2):
        return (
            f"a statement seems to be missing between {end} and {until} "
            f"(closed at {closing:,.2f}, the next one opens at {opening:,.2f} {now['currency']})"
        )
    if start and (pd.Timestamp(start) - pd.Timestamp(end)).days > 1:
        return f"no statement for the days between {end} and {start} (the balance did not change)"
    return ""
