"""Pieces every bank extractor shares."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pandas as pd

from kubera.parsers.common import StatementError, open_pdf
from kubera.schema import EXTRACTED_COLUMNS


@dataclass
class ExtractResult:
    """One statement's transactions plus the account it belongs to."""

    bank: str
    account_iban: str
    transactions: pd.DataFrame
    balance: float | None = None
    balance_date: str | None = None  # YYYY-MM-DD of the closing balance
    warnings: list[str] = field(default_factory=list)
    currency: str = "EUR"
    opening: float | None = None  # the old balance, needed to prove that no booking is missing
    period_start: str | None = None  # YYYY-MM-DD, if the statement prints it


def read_pdf_lines(path: str | Path, max_pages: int | None = None) -> list[str]:
    lines: list[str] = []
    with open_pdf(Path(path).read_bytes()) as pdf:
        for page in pdf.pages[:max_pages]:
            text = page.extract_text()
            if text:
                lines.extend(text.split("\n"))
    return lines


def check_balance(result: ExtractResult) -> None:
    """Old balance + bookings must equal the new balance, to the cent. Otherwise refuse the file."""
    if result.opening is None or result.balance is None:
        raise StatementError(
            f"no old and new balance found, so {result.bank} bookings cannot be checked and nothing was "
            "taken from it. Please use the bank's monthly statement (Kontoauszug), not a list of transactions"
        )
    total = result.transactions["Amount (€)"].astype(float).sum()
    gap = round(result.balance - result.opening - total, 2)
    if gap:
        raise StatementError(
            f"figures do not add up, nothing was taken from it: {len(result.transactions)} bookings read, "
            f"{gap:+.2f} EUR missing"
        )


# German booking words -> transaction type. First match wins, so the order matters.
_TYPE_KEYWORDS = [
    (("geldautomat", "bargeld"), "Cash Withdrawal"),
    (("dauerauftrag", "standing order"), "Standing Order"),
    (("lastschrift", "direct debit"), "SEPA Direct Debit"),
    (
        ("überweisung", "ueberweisung", "credit transfer", "gutschrift", "lohn", "gehalt", "rente"),
        "Bank Transfer",
    ),
    (("zins", "gebühr", "entgelt", "interest"), "Interest/Fee"),
    (("kartenzahlung", "debitk", "karte", "visa"), "Card Payment"),
]


def transaction_type(text: str) -> str:
    low = (text or "").lower()
    for words, kind in _TYPE_KEYWORDS:
        if any(w in low for w in words):
            return kind
    return "Other"


def to_frame(rows: list[dict[str, Any]], *, iban: str, account_name: str, source: str) -> pd.DataFrame:
    """Rows -> DataFrame with exactly EXTRACTED_COLUMNS, account fields filled in."""
    df = pd.DataFrame(rows)
    for col in EXTRACTED_COLUMNS:
        if col not in df.columns:
            df[col] = None
    df["Reference Account"] = iban
    df["Reference Account Name"] = account_name
    df["Currency"] = df["Currency"].fillna("EUR")
    df["Source File"] = source
    if "Transaction Type" in df:
        df["Transaction Type"] = df["Transaction Type"].fillna(df["Purpose"].fillna("").map(transaction_type))
    return df[EXTRACTED_COLUMNS]
