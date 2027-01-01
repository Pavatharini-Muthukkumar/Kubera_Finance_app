"""Bring the balance-checked statement readers (``kubera/parsers``) into the pipeline.

Each reader accepts only its own bank's layout and refuses every other file, so the bank is found
by asking them in turn. A statement whose figures do not add up is refused as a whole.
"""

from __future__ import annotations

import re
from pathlib import Path

from kubera.config import Config
from kubera.extractors.common import ExtractResult, to_frame, transaction_type
from kubera.parsers import axis, easybank, hdfc, icici, trade_republic
from kubera.parsers.common import AccountStatement, Booking, Line, StatementError, open_pdf, read_lines
from kubera.passwords import AskPassword, is_locked, opens
from kubera.schema import IMPS, PRIVATE_TRANSFER, UPI

_READERS = (hdfc, icici, axis, trade_republic, easybank)
_KINDS = {"Kartentransaktion": "Card Payment", "Kreditkarte": "Card Payment", "Überweisung": PRIVATE_TRANSFER}


def recognise(lines: list[Line]) -> list[AccountStatement] | None:
    """The statements in this document, or None if no reader knows it."""
    for reader in _READERS:
        try:
            statements: list[AccountStatement] = reader.parse(lines)
            return statements
        except StatementError:
            continue
    return None


# ICICI debit card: MPS/<shop, cut at 11 characters>/<reference>/<number>/<city>
_CARD = re.compile(r"^[A-Z]{3}/\s*(?P<shop>[^/]*[^/\s])\s*/\s*\d+\s*/\s*\d+\s*/")
# ICICI transfer: MMT/IMPS/<reference>/<note, if any>/<name, cut at 10 characters>/<bank code>/...
_IMPS = re.compile(
    r"\bMMT/\s*IMPS/\s*\d+\s*/(?:\s*(?P<note>[^/]*?)\s*/)?\s*(?P<name>[^/]*[^/\s])\s*/\s*[A-Z]{4}\d"
)
_REFERENCE = re.compile(r"\d{6,}|\d{2}-\s?\d{2}-\s?\d{2,4}")  # new in every booking: references and dates


def payee_of(text: str) -> str:
    """The part of an Indian booking text that stays the same next time, so an answer can be remembered."""
    if card := _CARD.match(text):
        return card["shop"]
    return " ".join(_REFERENCE.sub(" ", text).split()) or text


def _row(b: Booking, currency: str) -> dict[str, object]:
    upi = b.extra.get("upi_payee")
    imps = _IMPS.search(b.text) if currency == "INR" else None
    kind = UPI if upi else IMPS if imps else _KINDS.get(b.kind) or b.kind or transaction_type(b.text)
    if imps:
        payee, purpose = imps["name"], imps["note"] or ""
    elif upi:
        payee, purpose = upi, b.extra.get("upi_remark", "")
    elif currency == "INR":
        payee, purpose = payee_of(b.text), b.text
    else:
        payee, purpose = b.text, ""
    return {
        "Booking Date": b.booked.isoformat(),
        "Amount (€)": float(b.amount),  # in the account's own currency, see the Currency column
        "Balance (€)": None if b.balance is None else float(b.balance),
        "Payee": payee,
        "Purpose": purpose,
        "Transaction Type": kind,
    }


def to_result(st: AccountStatement, source: str, config: Config) -> ExtractResult:
    account = f"{st.bank}-{st.account[-4:]}"
    rows = [{**_row(b, st.currency), "Currency": st.currency} for b in st.bookings]
    return ExtractResult(
        bank=st.bank,
        account_iban=account,
        transactions=to_frame(
            rows, iban=account, account_name=config.account_name(account, st.bank), source=source
        ),
        balance=float(st.closing),
        balance_date=st.period_end.isoformat() if st.period_end else None,
        currency=st.currency,
        opening=float(st.opening),
        period_start=st.period_start.isoformat() if st.period_start else None,
    )


def extract(
    path: Path, config: Config, ask_password: AskPassword | None = None
) -> list[ExtractResult] | None:
    """One result per account in the file, or None if it is not from one of these banks."""
    data = path.read_bytes()
    password = None
    if is_locked(data) and not opens(data, ""):  # "" opens a file locked only against editing
        password = ask_password(path.name, data) if ask_password else None
        if password is None:
            raise StatementError("locked, and no working password was given")
    return _read(path, data, password, config)


def _read(path: Path, data: bytes, password: str | None, config: Config) -> list[ExtractResult] | None:
    with open_pdf(data, password) as pdf:
        lines = read_lines(pdf)
    statements = recognise(lines)
    if statements is None:
        return None
    errors = [e for st in statements for e in st.errors]
    if errors:
        raise StatementError("figures do not add up, nothing was taken from it: " + "; ".join(errors))
    return [to_result(st, path.name, config) for st in statements]
