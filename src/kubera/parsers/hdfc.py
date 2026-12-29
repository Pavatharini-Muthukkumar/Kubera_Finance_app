"""HDFC Bank savings account statement (monthly e-statement PDF).

Layout (checked on a Nov 2026 statement): one account; date column at the left, narration wraps
3 to 5 lines BELOW the date line; Withdrawals, Deposits, Closing Balance on the date line;
SUMMARY block on the last page with opening, debit/credit totals, closing and counts.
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
    Word,
    amounts_in,
    bookings_from_running_balance,
    mask,
)
from kubera.parsers.upi import split_hdfc_upi

BANK = "HDFC"
_DATE = re.compile(r"^\d{2}/\d{2}/\d{4}$")
_DATE_X_MAX = 100.0  # date column
_TEXT_X = (100.0, 290.0)  # narration column
_AMOUNT_X_MIN = 290.0
_CONTINUATION_GAP = 12.0
_FULL_LINE_X1 = 266.0  # narration lines cut inside a word end at x1 >= 266 (Nov 2026 sample: 266.6 to 269.3)


def _join_wrapped(lines: list[list[Word]]) -> str:
    """Join narration lines. The column breaks at a space (dropped), after "@" or "-", inside a number,
    or, on a full line, inside a word. Only the first case needs a space back."""
    out = ""
    prev: Word | None = None
    for words in lines:
        if not words:
            continue
        text = " ".join(w.text for w in words)
        if prev is None:
            out = text
        else:
            a, b = prev.text[-1], text[0]
            glued = a in "@-" or (a.isdigit() and b.isdigit()) or (prev.x1 >= _FULL_LINE_X1 and a.isalpha())
            out += text if glued else " " + text
        prev = words[-1]
    return out


def _upi_extra(text: str) -> dict[str, str]:
    f = split_hdfc_upi(text)
    if f is None:
        return {}
    extra = {
        "upi_payee": f.payee,
        "upi_vpa": f.vpa,
        "upi_ifsc": f.ifsc,
        "upi_ref": f.ref,
        "upi_remark": f.remark,
    }
    if f.value_date:
        extra["value_date"] = f.value_date.isoformat()
    return extra


def _d(text: str) -> date:
    return datetime.strptime(text, "%d/%m/%Y").date()


def parse(lines: list[Line]) -> list[AccountStatement]:
    text = "\n".join(ln.text for ln in lines)

    m_acc = re.search(r"Account Number\s*:\s*(\d+)", text)
    m_period = re.search(r"Statement From\s*:\s*(\d{2}/\d{2}/\d{4})\s+To\s+(\d{2}/\d{2}/\d{4})", text)
    opening_line = next(
        (ln for ln in lines if "Opening" in ln.text and "Balance" in ln.text and ":" in ln.text), None
    )
    if not (m_acc and m_period and opening_line):
        raise StatementError("not an HDFC savings statement (account, period or opening balance not found)")
    opening_amounts = amounts_in(opening_line.words, ".")
    if not opening_amounts:
        raise StatementError("HDFC opening balance not readable")
    opening = opening_amounts[0][1]

    rows: list[RawRow] = []
    i = 0
    while i < len(lines):
        ln = lines[i]
        first = ln.words[0]
        amounts = [a for a in amounts_in(ln.words, ".") if a[0].x0 >= _AMOUNT_X_MIN]
        if _DATE.match(first.text) and first.x0 < _DATE_X_MAX and len(amounts) >= 2:
            parts = [ln.between(*_TEXT_X)]
            prev_top = ln.top
            j = i + 1
            while j < len(lines):
                nxt = lines[j]
                if (
                    nxt.page != ln.page
                    or nxt.top - prev_top > _CONTINUATION_GAP
                    or not (_TEXT_X[0] <= nxt.first_x() < _TEXT_X[1])
                ):
                    break
                parts.append(nxt.between(*_TEXT_X))
                prev_top = nxt.top
                j += 1
            balance = amounts[-1][1]
            printed = [a for _, a in amounts[:-1]]
            text = _join_wrapped(parts)
            rows.append(RawRow(_d(first.text), text, printed, balance, extra=_upi_extra(text)))
            i = j
        else:
            i += 1

    # SUMMARY block: labels line, then a line with exactly 4 amounts; then counts
    closing: Decimal | None = None
    debit_total: Decimal | None = None
    credit_total: Decimal | None = None
    counts: tuple[int, int] | None = None
    for k, ln in enumerate(lines):
        words = {w.text for w in ln.words}
        if {"Debit", "Credit", "Closing"} <= words and "Amount" in words:
            for nxt in lines[k + 1 : k + 4]:
                vals = amounts_in(nxt.words, ".")
                if len(vals) == 4:
                    _, debit_total, credit_total, closing = (v for _, v in vals)
                    break
        if {"Debit", "Count"} <= words:
            for nxt in lines[k + 1 : k + 3]:
                nums = [w.text for w in nxt.words if w.text.isdigit()]
                if len(nums) == 2:
                    counts = (int(nums[0]), int(nums[1]))
                    break
    if closing is None:
        raise StatementError("HDFC SUMMARY block not found")

    bookings, errors = bookings_from_running_balance(opening, rows, f"{BANK} {mask(m_acc.group(1))}")
    st = AccountStatement(
        bank=BANK,
        account=mask(m_acc.group(1)),
        currency="INR",
        period_start=_d(m_period.group(1)),
        period_end=_d(m_period.group(2)),
        opening=opening,
        closing=closing,
        bookings=bookings,
        account_type="savings",
        errors=errors,
    )
    st.check()
    out_total = -sum((b.amount for b in bookings if b.amount < 0), Decimal("0"))
    in_total = sum((b.amount for b in bookings if b.amount > 0), Decimal("0"))
    if debit_total is not None and out_total != debit_total:
        st.errors.append(f"HDFC debit total {out_total} differs from SUMMARY {debit_total}")
    if credit_total is not None and in_total != credit_total:
        st.errors.append(f"HDFC credit total {in_total} differs from SUMMARY {credit_total}")
    if counts is not None:
        n_out = sum(1 for b in bookings if b.amount < 0)
        n_in = sum(1 for b in bookings if b.amount > 0)
        if (n_out, n_in) != counts:
            st.errors.append(f"HDFC counts {n_out}/{n_in} differ from SUMMARY {counts[0]}/{counts[1]}")
    return [st]
