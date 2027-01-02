"""Payments the bank sent back: the money never left, so the payment and its return cancel each other.

Seen so far: HDFC prints a returned UPI payment as "UPIRET-<day>-<number>" without a name, ICICI a failed
NEFT transfer as "NEFT FAILED-<number of the transfer>-<reason>".
"""

from __future__ import annotations

import re
from typing import Any

import pandas as pd

from kubera.schema import UPI

DECIDED_BY = "returned"
_MAX_DAYS = 10
_UPI_BACK = re.compile(r"^UPIRET\b", re.I)
_FAILED = re.compile(r"^NEFT FAILED\b", re.I)
_NUMBER = re.compile(r"\d{10,}")


def is_return(purpose: str) -> bool:
    return bool(_UPI_BACK.match(purpose) or _FAILED.match(purpose))


def returned(book: pd.DataFrame) -> dict[Any, Any]:
    """Index of every returned amount -> index of the payment it belongs to.

    Same account, same amount, at most ten days earlier; a failed transfer also repeats its number.
    When payments of different categories fit, the return is left out: then only the owner can know.
    """
    text = book["Purpose"].astype(str)
    backs = book[(book["Amount (€)"].astype(float) > 0) & text.map(is_return).astype(bool)]
    if backs.empty:
        return {}
    days = pd.to_datetime(book["Booking Date"], errors="coerce")
    found: dict[Any, Any] = {}
    for idx, back in backs.sort_values(["Booking Date", "tx_id"]).iterrows():
        age = (pd.Timestamp(str(back["Booking Date"])) - days).dt.days
        fits = (
            (book["Reference Account"] == back["Reference Account"])
            & (book["Currency"] == back["Currency"])
            & ((book["Amount (€)"].astype(float) + float(back["Amount (€)"])).abs() < 0.005)
            & age.between(0, _MAX_DAYS)
            & ~book.index.isin(list(found.values()))
        )
        if _UPI_BACK.match(str(back["Purpose"])):
            fits &= book["Transaction Type"] == UPI
        else:
            numbers = _NUMBER.findall(str(back["Purpose"]))
            fits &= text.map(lambda t, known=numbers: any(n in t for n in known))
        sent = book[fits]
        if len(sent) and len(sent[["Main Category", "Subcategory"]].drop_duplicates()) == 1:
            found[idx] = age[fits].idxmin()
    return found


def take_category(book: pd.DataFrame) -> pd.DataFrame:
    """A return gets the category of its payment, so both add up to nothing. An answer of the owner stays."""
    for back, sent in returned(book).items():
        if book.at[back, "Categorised By"] != "you" and book.at[sent, "Main Category"]:
            columns = ["Main Category", "Subcategory", "Internal Transfer"]
            book.loc[back, columns] = book.loc[sent, columns]
            book.at[back, "Categorised By"] = DECIDED_BY
    return book
