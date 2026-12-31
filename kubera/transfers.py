"""Money moved between the owners' own accounts: who sent it, who received it, from where to where.

A transfer is usually printed twice, as money out in one statement and money in in the other. The two
are matched (same currency and amount, at most five days apart), so every transfer counts once. ICICI
adds its IMPS fee to the amount that leaves; the amount that arrives is the one shown.
"""

from __future__ import annotations

from typing import Any

import pandas as pd

from kubera.config import Config
from kubera.schema import IMPS

_MAX_DAYS = 5
_MAX_IMPS_FEE = 17.70  # rupees: 15 plus 18% tax
UNKNOWN = "?"
Row = dict[Any, Any]
COLUMNS = ["Date", "Month", "From", "From account", "To", "To account", "Amount", "Currency", "Bank text"]


def own_transfers(book: pd.DataFrame, config: Config) -> pd.DataFrame:
    """One row per transfer. A side whose statement is missing has an empty account."""
    own = book[(book["Main Category"] == "Banking") & (book["Subcategory"] == "Self Transfer")]
    names = dict(zip(book["Reference Account"], book["Reference Account Name"], strict=True))
    rows = own.assign(_date=pd.to_datetime(own["Booking Date"], errors="coerce")).to_dict("records")
    sent = [r for r in rows if r["Amount (€)"] < 0]
    received = [r for r in rows if r["Amount (€)"] > 0]

    for back in [r for r in received if "FAILED" in r["Payee"].upper()]:  # came back: it never moved
        for o in sent:
            days = (back["_date"] - o["_date"]).days
            if o["Reference Account"] == back["Reference Account"] and _fee(o, back) == 0 and 0 <= days <= 10:
                sent.remove(o)
                received.remove(back)
                break

    near = sorted(
        (_fee(o, i), abs((i["_date"] - o["_date"]).days), a, b)
        for a, o in enumerate(sent)
        for b, i in enumerate(received)
        if o["Currency"] == i["Currency"]
        and 0 <= _fee(o, i) <= (_MAX_IMPS_FEE if o["Transaction Type"] == IMPS else 0)
        and o["Reference Account"] != i["Reference Account"]
        and _fits(o, i, config)
        and abs((i["_date"] - o["_date"]).days) <= _MAX_DAYS
    )
    partner: dict[int, int] = {}
    for _, _, a, b in near:  # equal amounts and closest dates first, each booking used once
        if a not in partner and b not in partner.values():
            partner[a] = b

    out = []
    for a, o in enumerate(sent):
        if a in partner:
            i = received[partner[a]]
            out.append(_row(o, _holder(o, config), o, _holder(i, config), i))
        else:
            out.append(_row(o, _holder(o, config), o, _other(o, config), None, names))
    used = set(partner.values())
    for b, i in enumerate(received):
        if b not in used:
            out.append(_row(i, _other(i, config), None, _holder(i, config), i, names))
    return pd.DataFrame(out, columns=COLUMNS).sort_values("Date", ignore_index=True)


def _fee(sent: Row, received: Row) -> float:
    return round(float(-sent["Amount (€)"] - received["Amount (€)"]), 2)


def _holder(row: Row, config: Config) -> str:
    return config.holder(row["Reference Account"], row["Reference Account Name"]) or UNKNOWN


def _other(row: Row, config: Config) -> str:
    """The person on the other side: named in the booking, owner of the IBAN, or the holder ("Self").

    Anything else stays unknown: a surname alone can belong to a relative.
    """
    named = config.person_in(row["Payee"])
    by_account = config.holder(row["IBAN"], "") if row["IBAN"] else ""
    is_self = str(row["Payee"]).lower().rstrip().endswith("/self")
    return named or by_account or (_holder(row, config) if is_self else UNKNOWN)


def _fits(sent: Row, received: Row, config: Config) -> bool:
    """A name printed on either side must not contradict the holder of the other account."""
    for a, b in ((sent, received), (received, sent)):
        named, holder = config.person_in(a["Payee"]), _holder(b, config)
        if named and UNKNOWN not in (named, holder) and named != holder:
            return False
    return True


def _row(
    booking: Row,
    sender: str,
    out: Row | None,
    receiver: str,
    into: Row | None,
    names: Row | None = None,
) -> Row:
    other = (names or {}).get(booking["IBAN"], "")  # the other side's IBAN is one of the known accounts
    return {
        "Date": booking["Booking Date"],
        "Month": booking["Month"],
        "From": sender,
        "From account": out["Reference Account Name"] if out else other,
        "To": receiver,
        "To account": into["Reference Account Name"] if into else other,
        "Amount": abs((into or booking)["Amount (€)"]),
        "Currency": booking["Currency"],
        "Bank text": booking["Payee"],
    }


def month_transfers(transfers: pd.DataFrame, month: str) -> pd.DataFrame:
    """How much each person sent to whom in one month, euros and rupees apart."""
    rows = transfers[transfers["Month"] == month]
    return rows.groupby(["From", "To", "Currency"], as_index=False).agg(
        Amount=("Amount", "sum"), Transfers=("Amount", "size")
    )
