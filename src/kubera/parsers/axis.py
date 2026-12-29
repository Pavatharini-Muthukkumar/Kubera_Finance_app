"""Axis Bank NRI "Relationship Statement": several savings accounts and fixed deposits in one PDF.

Layout (checked on a Nov 2026 statement): a savings summary table (account, ..., balance); then one section
per account ("Statement for Account No. XXXX for the period from dd-mm-yyyy to dd-mm-yyyy") with
explicit "Opening Balance" and "Closing Balance" rows and a "Total" row.
Descriptions wrap BELOW the date line.
Fixed deposits are listed in a summary only (no bookings); they are returned in `deposits`.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal

from kubera.parsers.common import (
    AccountStatement,
    Line,
    RawRow,
    StatementError,
    amounts_in,
    bookings_from_running_balance,
    mask,
    parse_amount,
)

BANK = "Axis"
_DATE = re.compile(r"^\d{2}-\d{2}-\d{4}$")
_DATE_X_MAX = 90.0
_TEXT_X = (95.0, 330.0)
_AMOUNT_X_MIN = 330.0
_CONTINUATION_GAP = 14.0
_SECTION = re.compile(
    r"Statement for Account No\. (X+\d+) for the period from (\d{2}-\d{2}-\d{4}) to (\d{2}-\d{2}-\d{4})"
)
_SUMMARY = re.compile(r"^(X+\d+) .* (INR|USD|EUR|GBP) ([\d,]+\.\d{2}) (Cr|Dr)$")
_DEPOSIT = re.compile(
    r"^(X+\d+) (\w+) [\d.]+ (INR|USD|EUR|GBP) ([\d,]+\.\d{2}) ([\d,]+\.\d{2}) ([\d,]+\.\d{2})"
)
_SCHEME = re.compile(r"Scheme Name: (.+?)(?: Joint Holder|$)")


@dataclass
class Deposit:
    account: str
    kind: str  # e.g. NERI (NRE deposit), NORI (NRO deposit)
    currency: str
    principal: Decimal
    outstanding: Decimal


def _d(text: str) -> date:
    return datetime.strptime(text, "%d-%m-%Y").date()


def parse(lines: list[Line]) -> list[AccountStatement]:
    return parse_with_deposits(lines)[0]


def parse_with_deposits(lines: list[Line]) -> tuple[list[AccountStatement], list[Deposit]]:
    summary: dict[str, tuple[str, Decimal]] = {}
    deposits: list[Deposit] = []
    for ln in lines:
        t = ln.text
        m = _SUMMARY.match(t)
        if m:
            sign = Decimal("1") if m.group(4) == "Cr" else Decimal("-1")
            summary[m.group(1)] = (m.group(2), sign * parse_amount(m.group(3), "."))
            continue
        m2 = _DEPOSIT.match(t)
        if m2:
            deposits.append(
                Deposit(
                    mask(m2.group(1)),
                    m2.group(2),
                    m2.group(3),
                    parse_amount(m2.group(4), "."),
                    parse_amount(m2.group(6), "."),
                )
            )
    if not summary:
        raise StatementError("not an Axis relationship statement (savings summary not found)")

    statements: list[AccountStatement] = []
    i = 0
    while i < len(lines):
        m = _SECTION.search(lines[i].text)
        if not m:
            i += 1
            continue
        account, start, end = m.group(1), _d(m.group(2)), _d(m.group(3))
        scheme = ""
        opening: Decimal | None = None
        closing: Decimal | None = None
        rows: list[RawRow] = []
        i += 1
        while i < len(lines) and not _SECTION.search(lines[i].text):
            ln = lines[i]
            words = [w.text for w in ln.words]
            ms = _SCHEME.search(ln.text)
            if ms:
                scheme = ms.group(1).strip()
            if words[:2] == ["Opening", "Balance"]:
                opening = amounts_in(ln.words, ".")[-1][1]
            elif words[:2] == ["Closing", "Balance"]:
                closing = amounts_in(ln.words, ".")[-1][1]
                i += 1
                break
            elif _DATE.match(words[0]) and ln.words[0].x0 < _DATE_X_MAX:
                amounts = [a for w, a in amounts_in(ln.words, ".") if w.x0 >= _AMOUNT_X_MIN]
                parts = [w.text for w in ln.between(*_TEXT_X)]
                prev_top = ln.top
                j = i + 1
                while j < len(lines):
                    nxt = lines[j]
                    if (
                        nxt.page != ln.page
                        or nxt.top - prev_top > _CONTINUATION_GAP
                        or not (_TEXT_X[0] <= nxt.first_x() < _TEXT_X[1])
                        or nxt.words[0].text in ("Opening", "Closing")
                    ):
                        break
                    parts.extend(w.text for w in nxt.between(*_TEXT_X))
                    prev_top = nxt.top
                    j += 1
                rows.append(RawRow(_d(words[0]), " ".join(parts), amounts[:-1], amounts[-1]))
                i = j
                continue
            i += 1
        if opening is None or closing is None:
            raise StatementError(f"Axis {mask(account)}: opening or closing balance row not found")
        label = f"{BANK} {mask(account)}"
        bookings, errors = bookings_from_running_balance(opening, rows, label)
        if account in summary and summary[account][1] != closing:
            errors.append(f"{label}: closing {closing} differs from summary {summary[account][1]}")
        if account not in summary:
            errors.append(f"{label}: account missing from the savings summary")
        st = AccountStatement(
            bank=BANK,
            account=mask(account),
            currency=summary.get(account, ("INR", Decimal(0)))[0],
            period_start=start,
            period_end=end,
            opening=opening,
            closing=closing,
            bookings=bookings,
            account_type=scheme,
            errors=errors,
        )
        st.check()
        statements.append(st)

    found = {s.account for s in statements}
    lost = [mask(a) for a in summary if mask(a) not in found]
    if lost and statements:
        statements[0].errors.append(f"Axis accounts in summary but without a section: {lost}")
    return statements, deposits
