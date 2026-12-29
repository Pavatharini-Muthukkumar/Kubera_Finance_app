"""Trade Republic cash account statement ("Kontoauszug" / Account statement PDF, German).

Layout (checked on a 1 Nov to 16 Dec 2026 statement): overview line
"Cashkonto <opening> <in> <out> <closing>"; table DATUM | TYP | BESCHREIBUNG | ZAHLUNGSEINGANG |
ZAHLUNGSAUSGANG | SALDO with a running SALDO on every row. The date is split over three lines
("01" / "Nov." / "2026") and long descriptions are centred, so lines are attached to the nearest
balance line. The type word can be glued to the description ("KartentransaktionSHOPNAME").
The period is chosen in the app, so statements can overlap: duplicates are removed later, not here.
"""

from __future__ import annotations

import re
from datetime import date
from decimal import Decimal

from kubera.parsers.common import (
    AccountStatement,
    Line,
    RawRow,
    StatementError,
    amounts_in,
    attach_nearest,
    bookings_from_running_balance,
    mask,
)

BANK = "Trade Republic"
_MONTHS = {
    "Jan.": 1,
    "Feb.": 2,
    "März": 3,
    "Mär.": 3,
    "Apr.": 4,
    "Mai": 5,
    "Juni": 6,
    "Jun.": 6,
    "Juli": 7,
    "Jul.": 7,
    "Aug.": 8,
    "Sep.": 9,
    "Sept.": 9,
    "Okt.": 10,
    "Nov.": 11,
    "Dez.": 12,
}
_TYPES = [
    "Kartentransaktion",
    "Überweisung",
    "Lastschrift",
    "Handel",
    "Zinsen",
    "Bonus",
    "Ertrag",
    "Steuern",
    "Gebühr",
]
_DATE_X_MAX = 98.0
_TYPE_X = (98.0, 158.0)
_DESC_X = (98.0, 370.0)
_AMOUNT_X = (370.0, 470.0)
_BALANCE_X_MIN = 470.0
_NEAREST = 15.0
_PERIOD = re.compile(r"DATUM (\d{1,2}) (\S+) (\d{4}) - (\d{1,2}) (\S+) (\d{4})")


def _de_date(day: str, month: str, year: str) -> date:
    if month not in _MONTHS:
        raise StatementError(f"Trade Republic: unknown month {month!r}")
    return date(int(year), _MONTHS[month], int(day))


def _split_type(words: list[str]) -> tuple[str, list[str]]:
    """Separate the TYP column from the description, also when the two are glued into one word."""
    if not words:
        return "", []
    first = words[0]
    for t in _TYPES:
        if first == t:
            return t, words[1:]
        if first.startswith(t):
            return t, [first[len(t) :], *words[1:]]
    return "", words


def parse(lines: list[Line]) -> list[AccountStatement]:
    text = "\n".join(ln.text for ln in lines)
    overview = next((ln for ln in lines if ln.words[0].text == "Cashkonto"), None)
    m_period = _PERIOD.search(text)
    m_iban = re.search(r"IBAN (DE\d{20})", text)
    if overview is None or m_period is None or m_iban is None:
        raise StatementError("not a Trade Republic statement (overview, period or IBAN not found)")
    ov = [a for _, a in amounts_in(overview.words, ",")]
    if len(ov) != 4:
        raise StatementError("Trade Republic overview line not readable")
    opening, total_in, total_out, closing = ov

    anchors: list[Line] = []
    others: list[Line] = []
    in_table = False
    for ln in lines:
        words = [w.text for w in ln.words]
        if "BARMITTELÜBERSICHT" in words:
            break
        if "DATUM" in words and "SALDO" in words:
            in_table = True
            continue
        if not in_table:
            continue
        if any(w.x0 >= _BALANCE_X_MIN for w, _ in amounts_in(ln.words, ",")):
            anchors.append(ln)
        else:
            others.append(ln)

    attached = attach_nearest(anchors, others, _NEAREST)
    rows: list[RawRow] = []
    errors: list[str] = []
    for i, anchor in enumerate(anchors):
        cell = sorted([anchor, *attached[i]], key=lambda ln: ln.top)
        date_words = [w.text for ln in cell for w in ln.words if w.x0 < _DATE_X_MAX]
        if len(date_words) != 3:
            errors.append(f"Trade Republic row near {anchor.text[:40]!r}: date not readable {date_words}")
            continue
        booked = _de_date(*date_words)
        type_words = [w.text for ln in cell for w in ln.between(*_TYPE_X)]
        kind, rest = _split_type(type_words)
        desc = rest + [w.text for ln in cell for w in ln.between(_TYPE_X[1], _DESC_X[1]) if w.text != "€"]
        amounts = [a for w, a in amounts_in(anchor.words, ",") if _AMOUNT_X[0] <= w.x0 < _AMOUNT_X[1]]
        balance = [a for w, a in amounts_in(anchor.words, ",") if w.x0 >= _BALANCE_X_MIN][-1]
        rows.append(RawRow(booked, " ".join(desc), amounts, balance, kind=kind))

    account = mask(m_iban.group(1))
    bookings, row_errors = bookings_from_running_balance(opening, rows, f"{BANK} {account}")
    st = AccountStatement(
        bank=BANK,
        account=account,
        currency="EUR",
        period_start=_de_date(m_period.group(1), m_period.group(2), m_period.group(3)),
        period_end=_de_date(m_period.group(4), m_period.group(5), m_period.group(6)),
        opening=opening,
        closing=closing,
        bookings=bookings,
        account_type="cash account",
        errors=errors + row_errors,
    )
    st.check()
    got_in = sum((b.amount for b in bookings if b.amount > 0), Decimal("0"))
    got_out = -sum((b.amount for b in bookings if b.amount < 0), Decimal("0"))
    if got_in != total_in:
        st.errors.append(f"Trade Republic money in {got_in} differs from overview {total_in}")
    if got_out != total_out:
        st.errors.append(f"Trade Republic money out {got_out} differs from overview {total_out}")
    return [st]
