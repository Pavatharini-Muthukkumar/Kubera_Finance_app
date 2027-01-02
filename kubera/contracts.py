"""Recurring payments (rent, subscriptions, insurance) from the booking history."""

from __future__ import annotations

import hashlib

import pandas as pd

# frequency -> (typical gap in days, allowed deviation in days)
FREQUENCIES = {
    "Weekly": (7, 2),
    "Monthly": (30.4, 5),
    "Quarterly": (91, 10),
    "Yearly": (365, 20),
}
MIN_OCCURRENCES = 3
MIN_REGULAR_SHARE = 0.75  # share of gaps that must sit inside the band
MAX_AMOUNT_SPREAD = 0.25  # amounts may vary by 25% around what was paid at that time (e.g. electricity)
_NEIGHBOURS = 5  # payments that say what was usual at that time


def _frequency(days: list[float]) -> str:
    """Which schedule the payment days follow, if any.

    Each payment is compared with the schedule's grid (every 30.4 days, ...),
    not with the previous payment: one late payment then counts as ONE miss,
    instead of spoiling two gaps (one too long, the next too short).
    """
    gaps = pd.Series(days).diff().dropna()
    for name, (period, tol) in FREQUENCIES.items():
        if abs(gaps.median() - period) > max(tol, 0.25 * period):
            continue
        if len(days) < MIN_REGULAR_SHARE * ((max(days) - min(days)) / period + 1):
            continue  # too few payments for the time they cover: twice a month is not weekly
        offsets = [d % period for d in days]
        # misses of the grid that fits most payments (each payment tried as the grid's anchor)
        best = min(sum(_off_grid(o, anchor, period, tol) for o in offsets) for anchor in offsets)
        if 1 - best / len(days) >= MIN_REGULAR_SHARE:
            return name
    return ""


def _off_grid(offset: float, anchor: float, period: float, tol: float) -> bool:
    """True if a payment is more than `tol` days from the grid, measured around the cycle
    (day 29 and day 1 of a 30.4-day cycle are 2.4 days apart, not 28)."""
    distance = abs(offset - anchor)
    return min(distance, period - distance) > tol


def _usual(amounts: pd.Series) -> pd.Series:
    """Which payments (oldest first) fit the ones around them. A deposit or a part payment does not; a rent
    that went up does, because the later payments are as high."""
    around = amounts.rolling(_NEIGHBOURS, center=True, min_periods=(_NEIGHBOURS + 1) // 2).median()
    return (amounts - around).abs() <= MAX_AMOUNT_SPREAD * around


def detect_contracts(df: pd.DataFrame) -> pd.DataFrame:
    """Mark groups of same-account, same-counterparty, same-direction payments
    that repeat at a steady interval with a steady amount."""
    df = df.copy()
    df["Contract"] = False
    df["Contract Frequency"] = ""
    df["Contract ID"] = ""
    dates = pd.to_datetime(df["Booking Date"], errors="coerce")
    counterparty = df["IBAN"].where(df["IBAN"] != "", df["Payee"].str.lower().str.strip())
    keys = pd.DataFrame(
        {
            "account": df["Reference Account"],
            "party": counterparty,
            "sign": df["Amount (€)"] > 0,
        }
    )
    for key, group in df.groupby([keys["account"], keys["party"], keys["sign"]]):
        if len(group) < MIN_OCCURRENCES or not key[1]:
            continue
        order = dates[group.index].dropna().sort_values()
        if len(order) < MIN_OCCURRENCES:
            continue
        usual = _usual(group["Amount (€)"].astype(float).abs()[order.index])
        if usual.mean() < MIN_REGULAR_SHARE or usual.sum() < MIN_OCCURRENCES:
            continue
        order = order[usual]
        freq = _frequency([(d - order.iloc[0]).days for d in order])
        if not freq:
            continue
        cid = hashlib.sha1("|".join(map(str, key)).encode()).hexdigest()[:10]
        df.loc[order.index, "Contract"] = True
        df.loc[order.index, "Contract Frequency"] = freq
        df.loc[order.index, "Contract ID"] = cid
    return df
