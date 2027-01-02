"""All bookings of all earlier runs together, with the owner's latest answers applied."""

from __future__ import annotations

from pathlib import Path

import pandas as pd

from kubera.categorize import categorize
from kubera.config import Config
from kubera.schema import COLUMNS, RENAMED
from kubera.transform import apply_self_transfers, drop_export_copies
from kubera.upload import typed

SYMBOLS = {"EUR": "€", "INR": "₹"}
_REDECIDE = (
    "you",
    "note",
    "rule",
    "own-account rule",
    "returned",
)  # decided on this computer, so a changed answer must show at once


def read_table(path: Path) -> pd.DataFrame:
    df = pd.read_csv(path, keep_default_na=False)
    for (main, old), (_, new) in RENAMED.items():
        df.loc[(df["Main Category"] == main) & (df["Subcategory"] == old), "Subcategory"] = new
    return typed(df.rename(columns={"Amount (₹)": "Amount (€)", "Balance (₹)": "Balance (€)"}))


def is_spending(book: pd.DataFrame) -> pd.Series:
    """Money that left the household: no own transfers, no income, and no unsorted money that came in."""
    counts = ~book["Excluded from Disposable Income"].astype(bool) & (book["Main Category"] != "Income")
    return counts & ~((book["Main Category"] == "") & (book["Amount (€)"].astype(float) > 0))


def load_book(out: Path, config: Config) -> pd.DataFrame:
    """Every transactions file in ``out`` and its bank folders; a booking found twice counts once."""
    files = sorted([*out.glob("transactions*.csv"), *out.glob("*/transactions*.csv")])
    tables = [t for t in map(read_table, files) if len(t)]
    if not tables:
        return pd.DataFrame(columns=COLUMNS)
    df = pd.concat(tables, ignore_index=True).drop_duplicates("tx_id", ignore_index=True)
    df = drop_export_copies(df).reset_index(drop=True)
    again = df["Categorised By"].isin(_REDECIDE)
    df.loc[again, ["Main Category", "Subcategory", "Categorised By"]] = ""
    df["Internal Transfer"] = False
    df = apply_self_transfers(df, config)  # names added to kubera.toml later count for earlier runs too
    return categorize(df, config).sort_values(["Booking Date", "tx_id"], ignore_index=True)
