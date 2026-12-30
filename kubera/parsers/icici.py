"""ICICI Bank NRI e-statement: several savings accounts (NRE, NRO) in one PDF.

Layout (checked on a Dec 2025 statement): page-1 summary with every account's balance; then one section
per account ("Statement of transactions in Savings Account XXXX...") with a B/F opening row.
Multi-line particulars are vertically CENTRED on the date line (text can sit above it).
"Total:" rows are per PAGE, not per account, so they are ignored; an account can continue on the next page.
"""

from __future__ import annotations

import re
from datetime import date, datetime
from decimal import Decimal

from kubera.parsers.common import (
    AccountStatement,
    Line,
    RawRow,
    StatementError,
    amounts_in,
    attach_nearest,
    bookings_from_running_balance,
    join_text,
    mask,
    parse_amount,
)

BANK = "ICICI"
_DATE = re.compile(r"^\d{2}-\d{2}-\d{4}$")
_DATE_X_MAX = 70.0
_TEXT_X = (75.0, 365.0)  # MODE + PARTICULARS
_MODE_X = (75.0, 138.0)
_PARTICULARS_X = (138.0, 365.0)
_AMOUNT_X_MIN = 365.0
_NEAREST = 9.0
_SECTION = re.compile(
    r"Statement of transactions in .*?Account (X+\d+) in (\w+) for the period "
    r"(\w+ \d{2}, \d{4}) - (\w+ \d{2}, \d{4})"
)
_SUMMARY = re.compile(r"Savings - (NRE|NRO) A/c (X+\d+) ([\d,]+\.\d{2})")


def _d(text: str) -> date:
    return datetime.strptime(text, "%d-%m-%Y").date()


def _long_date(text: str) -> date:
    return datetime.strptime(text, "%B %d, %Y").date()


class _Section:
    def __init__(self, account: str, currency: str, start: date, end: date) -> None:
        self.account = account
        self.currency = currency
        self.start = start
        self.end = end
        self.opening: Decimal | None = None
        self.anchors: list[Line] = []
        self.others: list[Line] = []


def parse(lines: list[Line]) -> list[AccountStatement]:
    summary: dict[str, tuple[str, Decimal]] = {}
    for ln in lines:
        m = _SUMMARY.search(ln.text)
        if m:
            summary[m.group(2)] = (m.group(1), parse_amount(m.group(3), "."))
    if not summary:
        raise StatementError("not an ICICI NRI statement (account summary not found)")

    sections: list[_Section] = []
    current: _Section | None = None
    in_table = False
    for ln in lines:
        m = _SECTION.search(ln.text)
        if m:
            current = _Section(m.group(1), m.group(2), _long_date(m.group(3)), _long_date(m.group(4)))
            sections.append(current)
            in_table = False
            continue
        words = [w.text for w in ln.words]
        if "DATE" in words and "BALANCE" in words:
            in_table = True
            continue
        if not in_table or current is None:
            continue
        if words[0] == "Total:" or any(w.text == "Total:" for w in ln.words):
            in_table = False
            continue
        first = ln.words[0]
        if _DATE.match(first.text) and first.x0 < _DATE_X_MAX:
            if "B/F" in words:
                current.opening = amounts_in(ln.words, ".")[-1][1]
            else:
                current.anchors.append(ln)
        elif ln.first_x() >= _TEXT_X[0]:
            current.others.append(ln)

    statements: list[AccountStatement] = []
    for sec in sections:
        if sec.opening is None:
            raise StatementError(f"ICICI {mask(sec.account)}: B/F opening row not found")
        attached = attach_nearest(sec.anchors, sec.others, _NEAREST)
        rows: list[RawRow] = []
        for i, anchor in enumerate(sec.anchors):
            amounts = [a for w, a in amounts_in(anchor.words, ".") if w.x0 >= _AMOUNT_X_MIN]
            cell = [anchor, *attached[i]]
            mode = join_text(cell, *_MODE_X)
            text = join_text(cell, *_PARTICULARS_X)
            rows.append(RawRow(_d(anchor.words[0].text), text, amounts[:-1], amounts[-1], kind=mode))
        label = f"{BANK} {mask(sec.account)}"
        bookings, errors = bookings_from_running_balance(sec.opening, rows, label)
        acc_type, closing = summary.get(sec.account, ("", rows[-1].balance if rows else sec.opening))
        if sec.account not in summary:
            errors.append(f"{label}: account missing from the page-1 summary")
        st = AccountStatement(
            bank=BANK,
            account=mask(sec.account),
            currency=sec.currency,
            period_start=sec.start,
            period_end=sec.end,
            opening=sec.opening,
            closing=closing,
            bookings=bookings,
            account_type=acc_type,
            errors=errors,
        )
        st.check()
        statements.append(st)

    # An account with no bookings in the period has no section at all (seen in 7 of 12 months, 2026):
    # its balance is taken from the summary. Month-to-month continuity checks confirm it later.
    start = sections[0].start if sections else None
    end = sections[0].end if sections else None
    for account in sorted(summary.keys() - {s.account for s in sections}):
        acc_type, balance = summary[account]
        statements.append(
            AccountStatement(
                bank=BANK,
                account=mask(account),
                currency="INR",
                period_start=start,
                period_end=end,
                opening=balance,
                closing=balance,
                account_type=acc_type,
                note="no transactions section; balance from the page-1 summary",
            )
        )
    return statements
