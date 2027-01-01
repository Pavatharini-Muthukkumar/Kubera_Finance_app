"""Subscriptions and other regular payments: what they cost a month, and what changed.

``contracts.detect_contracts`` finds them; this turns each one into a line the owner can read.
"""

from __future__ import annotations

import pandas as pd

from kubera.contracts import FREQUENCIES, detect_contracts

COLUMNS = ["Name", "Category", "Every", "Last amount", "Per month", "Currency", "Last paid", "Next", "Note"]
_MONTH = FREQUENCIES["Monthly"][0]


def regular_payments(book: pd.DataFrame) -> pd.DataFrame:
    """One row per regular payment, the most expensive first. Own transfers and income are left out."""
    spent = book[(book["Amount (€)"] < 0) & ~book["Excluded from Disposable Income"]]
    if spent.empty:
        return pd.DataFrame(columns=COLUMNS)
    found = detect_contracts(spent)  # again over all runs: one run alone can be too short to see it
    seen_until = pd.to_datetime(book["Booking Date"]).groupby(book["Reference Account"]).max()
    rows = []
    for _, group in found[found["Contract"]].groupby("Contract ID"):
        rows.append(_line(group.sort_values("Booking Date"), seen_until))
    table = pd.DataFrame(rows, columns=COLUMNS)
    return table.sort_values(["Currency", "Per month"], ascending=[True, False], ignore_index=True)


def _line(group: pd.DataFrame, seen_until: pd.Series) -> dict[str, object]:
    last = group.iloc[-1]
    every = str(last["Contract Frequency"])
    days, tolerance = FREQUENCIES[every]
    amount, before = -float(last["Amount (€)"]), -float(group["Amount (€)"].iloc[-2])
    due = pd.Timestamp(last["Booking Date"]) + pd.Timedelta(days=round(days))
    notes = []
    if seen_until[last["Reference Account"]] > due + pd.Timedelta(days=tolerance):
        notes.append("not paid since, maybe ended")
    if round(amount - before, 2):
        notes.append(f"{'more' if amount > before else 'less'} than last time ({before:,.2f})")
    category = (
        f"{last['Main Category']} > {last['Subcategory']}" if last["Main Category"] else "no category yet"
    )
    return {
        "Name": last["Payee"],
        "Category": category,
        "Every": {"Weekly": "week", "Monthly": "month", "Quarterly": "3 months", "Yearly": "year"}[every],
        "Last amount": amount,
        "Per month": 0.0 if "maybe ended" in " ".join(notes) else round(amount * _MONTH / days, 2),
        "Currency": last["Currency"],
        "Last paid": str(last["Booking Date"]),
        "Next": due.strftime("%Y-%m-%d"),
        "Note": "; ".join(notes),
    }
