"""Subscriptions and other regular payments: what they cost a month, and what changed.

``contracts.detect_contracts`` finds them; this turns each one into a line the owner can read.
"""

from __future__ import annotations

import re

import pandas as pd

from kubera.contracts import FREQUENCIES, MAX_AMOUNT_SPREAD, detect_contracts

COLUMNS = ["Name", "Every", "Last amount", "Per month", "Next", "Note", "Category", "Last paid"]
COLUMNS += ["Currency", "Status"]
RUNNING, UNKNOWN, ENDED = "running", "unknown", "ended"
_STATEMENTS_OLD = 75  # days behind the newest booking: nobody can say whether the payment still runs
# a shop visited every three months is a habit, not a regular payment
_HABITS = {"Groceries", "Dining Out", "Shopping"}
_HABIT_PAIRS = {
    ("Car", "Fuel"),
    ("Car", "Parking"),
    ("Car", "Car Wash"),
    ("Banking", "Cash"),
    ("Mobility", "Taxi"),
}
_MONTH = FREQUENCIES["Monthly"][0]


def regular_payments(book: pd.DataFrame) -> pd.DataFrame:
    """One row per regular payment, the most expensive first. Own transfers and income are left out."""
    spent = book[(book["Amount (€)"] < 0) & ~book["Excluded from Disposable Income"]]
    if spent.empty:
        return pd.DataFrame(columns=COLUMNS)
    pairs = zip(spent["Main Category"], spent["Subcategory"], strict=True)
    spent = spent[[main not in _HABITS and (main, sub) not in _HABIT_PAIRS for main, sub in pairs]]
    if spent.empty:
        return pd.DataFrame(columns=COLUMNS)
    found = detect_contracts(spent)  # again over all runs: one run alone can be too short to see it
    seen_until = pd.to_datetime(book["Booking Date"]).groupby(book["Reference Account"]).max()
    rows = []
    for _, group in found[found["Contract"]].groupby("Contract ID"):
        rows.append(_line(group.sort_values("Booking Date"), seen_until, spent))
    table = pd.DataFrame(rows, columns=[*COLUMNS, "Key"])
    # two lines that lead to the same newest payment are one contract
    table = table.drop_duplicates(["Key", "Last paid", "Last amount", "Currency"]).drop(columns="Key")
    return table.sort_values(["Currency", "Per month"], ascending=[True, False], ignore_index=True)


def _newest(last: pd.Series, spent: pd.DataFrame) -> pd.Series:
    """The same payment later under a longer name ("Example Bank AG Loan 12"), or from another account."""
    name = _words(last["Payee"])
    amount = float(last["Amount (€)"])
    later = spent[
        (spent["Booking Date"] > last["Booking Date"])
        & (spent["Currency"] == last["Currency"])
        & ((spent["Amount (€)"].astype(float) - amount).abs() <= MAX_AMOUNT_SPREAD * abs(amount))
    ]
    later = later[[len(name) > 5 and name in _words(p) for p in later["Payee"]]]
    return later.sort_values("Booking Date").iloc[-1] if len(later) else last


def _words(name: object) -> str:
    words = re.findall(r"[^\W_]+", str(name).lower())
    return f" {' '.join(words)} "


def _line(group: pd.DataFrame, seen_until: pd.Series, spent: pd.DataFrame) -> dict[str, object]:
    every = str(group.iloc[-1]["Contract Frequency"])
    last = _newest(group.iloc[-1], spent)
    days, tolerance = FREQUENCIES[every]
    amount, before = -float(last["Amount (€)"]), -float(group["Amount (€)"].iloc[-2])
    due = pd.Timestamp(last["Booking Date"]) + pd.Timedelta(days=round(days))
    notes = []
    seen = seen_until[last["Reference Account"]]
    status = RUNNING
    if seen > due + pd.Timedelta(days=tolerance):
        status = ENDED
        notes.append("not paid since, maybe ended")
    elif seen < seen_until.max() - pd.Timedelta(days=_STATEMENTS_OLD):
        status = UNKNOWN
        notes.append(f"the statements of this account end on {seen:%Y-%m-%d}")
    if round(amount - before, 2):
        notes.append(f"{'more' if amount > before else 'less'} than last time ({before:,.2f})")
    category = (
        f"{last['Main Category']} > {last['Subcategory']}" if last["Main Category"] else "no category yet"
    )
    return {
        "Name": min(group["Payee"], key=len),  # not the long bank text with contract numbers
        "Category": category,
        "Every": {"Weekly": "week", "Monthly": "month", "Quarterly": "3 months", "Yearly": "year"}[every],
        "Last amount": amount,
        "Per month": round(amount * _MONTH / days, 2) if status == RUNNING else 0.0,
        "Currency": last["Currency"],
        "Last paid": str(last["Booking Date"]),
        "Next": due.strftime("%Y-%m-%d"),
        "Note": "; ".join(notes),
        "Status": status,
        "Key": str(last["tx_id"]),
    }
