"""easybank (BAWAG, ex Barclays) Visa credit card statement ("Kontoauszug zu Ihrer easybank Kreditkarte").
Statements from before the renaming say "Barclays Kreditkarte" and have the same layout and product id, so
they belong to the same account.

Layout (checked on a Dec 2026 statement): "Umsatzübersicht" table from "Alter Saldo vom ..." to
"Neuer Saldo am ..."; rows: Belegdatum, Buchungs-/Valutadatum, Beschreibung, Karte, Betrag with the sign
AFTER the amount ("123,45-" = charge, "1.234,56+" = payment or refund). Foreign payments carry two extra
lines: "ORIGINAL UMSATZ INR 12.345,00" and "WECHSELKURS 1 EUR = 100,000 INR". No running balance, so the
check is old balance + bookings = new balance. Page 3 repeats some rows in a "Zahlplan" offer: ignored.
"""

from __future__ import annotations

import re
from datetime import date, datetime

from kubera.parsers.common import (
    AccountStatement,
    Booking,
    Line,
    StatementError,
    amounts_in,
    mask,
)

BANK = "easybank"
_DATE = re.compile(r"^\d{2}\.\d{2}\.\d{4}$")
_DESC_X = (180.0, 415.0)
_CARD_X = (415.0, 470.0)
_CONTINUATION_GAP = 12.0
_ORIGINAL = re.compile(r"ORIGINAL UMSATZ (\w{3}) ([\d.]+,\d{2})")
_RATE = re.compile(r"WECHSELKURS 1 EUR = ([\d.]+,\d+) (\w{3})")


def _d(text: str) -> date:
    return datetime.strptime(text, "%d.%m.%Y").date()


def parse(lines: list[Line]) -> list[AccountStatement]:
    text = "\n".join(ln.text for ln in lines)
    m_id = re.search(r"Produkt ID: (\d+)", text)
    m_period = re.search(r"(\d{2}\.\d{2}\.\d{4}) - (\d{2}\.\d{2}\.\d{4})", text)
    if not (m_id and m_period and re.search(r"easybank|Barclays Kreditkarte", text)):
        raise StatementError("not an easybank credit card statement (product id or period not found)")

    start = next((k for k, ln in enumerate(lines) if "Alter Saldo vom" in ln.text), None)
    end = next((k for k, ln in enumerate(lines) if "Neuer Saldo am" in ln.text), None)
    if start is None or end is None or end <= start:
        raise StatementError("easybank: 'Alter Saldo' / 'Neuer Saldo' rows not found")
    opening = amounts_in(lines[start].words, ",")[-1][1]
    closing = amounts_in(lines[end].words, ",")[-1][1]

    bookings: list[Booking] = []
    errors: list[str] = []
    k = start + 1
    while k < end:
        ln = lines[k]
        words = [w.text for w in ln.words]
        if len(words) >= 2 and _DATE.match(words[0]) and _DATE.match(words[1]):
            amounts = amounts_in(ln.words, ",")
            if not amounts or amounts[-1][0].text[-1] not in "+-":
                errors.append(f"easybank row {words[0]}: amount with sign not found")
                k += 1
                continue
            desc = [w.text for w in ln.between(*_DESC_X)]
            card = " ".join(w.text for w in ln.between(*_CARD_X))
            extra: dict[str, str] = {"value_date": words[1]}
            if card:
                extra["card"] = card
            prev_top = ln.top
            j = k + 1
            while j < end:
                nxt = lines[j]
                if (
                    nxt.page != ln.page
                    or nxt.top - prev_top > _CONTINUATION_GAP
                    or nxt.first_x() < _DESC_X[0]
                ):
                    break
                t = nxt.text
                mo = _ORIGINAL.search(t)
                mr = _RATE.search(t)
                if mo:
                    extra["original_currency"] = mo.group(1)
                    extra["original_amount"] = mo.group(2)
                elif mr:
                    extra["rate_per_eur"] = mr.group(1)
                else:
                    extra["reference"] = (extra.get("reference", "") + " " + t).strip()
                prev_top = nxt.top
                j += 1
            bookings.append(Booking(_d(words[0]), " ".join(desc), amounts[-1][1], None, "Kreditkarte", extra))
            k = j
            continue
        k += 1

    st = AccountStatement(
        bank=BANK,
        account=mask(m_id.group(1)),
        currency="EUR",
        period_start=_d(m_period.group(1)),
        period_end=_d(m_period.group(2)),
        opening=opening,
        closing=closing,
        bookings=bookings,
        account_type="Visa credit card",
        errors=errors,
    )
    st.check()
    return [st]
