"""Shared pieces for statement parsers: words and lines with positions, amounts, and the balance check."""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from io import BytesIO
from typing import Any, Literal

import pdfplumber


class StatementError(Exception):
    """The file cannot be read as the expected statement at all (wrong file, wrong password)."""


@dataclass(frozen=True)
class Word:
    text: str
    x0: float
    x1: float
    top: float

    @property
    def xc(self) -> float:
        return (self.x0 + self.x1) / 2


@dataclass
class Line:
    page: int
    top: float
    words: list[Word]

    @property
    def text(self) -> str:
        return " ".join(w.text for w in self.words)

    def first_x(self) -> float:
        return self.words[0].x0

    def between(self, x_min: float, x_max: float) -> list[Word]:
        return [w for w in self.words if x_min <= w.x0 < x_max]


@dataclass
class Booking:
    """One booking. amount > 0 means money in, < 0 money out (for a credit card: < 0 is a charge)."""

    booked: date
    text: str
    amount: Decimal
    balance: Decimal | None = None
    kind: str = ""  # bank's own type label, if any (e.g. Trade Republic "Handel")
    extra: dict[str, str] = field(default_factory=dict)


@dataclass
class AccountStatement:
    bank: str
    account: str  # masked: last 4 characters only
    currency: str
    period_start: date | None
    period_end: date | None
    opening: Decimal
    closing: Decimal
    bookings: list[Booking] = field(default_factory=list)
    account_type: str = ""
    errors: list[str] = field(default_factory=list)
    note: str = ""  # how the figures were obtained, when not from a transactions table

    def check(self) -> None:
        """Opening + bookings must equal closing. Adds to self.errors, never raises."""
        total = sum((b.amount for b in self.bookings), Decimal("0"))
        if self.opening + total != self.closing:
            self.errors.append(
                f"{self.bank} {self.account}: opening {self.opening} + bookings {total} "
                f"= {self.opening + total}, but closing is {self.closing}"
            )


# ---------- reading the PDF ----------


def open_pdf(data: bytes, password: str | None = None) -> Any:
    """Open PDF bytes. Skips stray bytes before %PDF- (seen in one easybank file)."""
    start = data.find(b"%PDF-")
    if start < 0:
        raise StatementError("not a PDF file")
    try:
        return pdfplumber.open(BytesIO(data[start:]), password=password or "")
    except Exception as exc:  # pdfminer raises several types for a wrong password or a broken file
        raise StatementError(f"cannot open PDF: {type(exc).__name__}") from exc


def read_lines(pdf: Any, y_tolerance: float = 2.5) -> list[Line]:
    """All words of all pages, grouped into lines by their top position, left to right."""
    lines: list[Line] = []
    for page_no, page in enumerate(pdf.pages, start=1):
        words = [
            Word(w["text"], float(w["x0"]), float(w["x1"]), float(w["top"])) for w in page.extract_words()
        ]
        words.sort(key=lambda w: (w.top, w.x0))
        current: list[Word] = []
        for w in words:
            if current and abs(w.top - current[0].top) > y_tolerance:
                lines.append(Line(page_no, current[0].top, sorted(current, key=lambda v: v.x0)))
                current = []
            current.append(w)
        if current:
            lines.append(Line(page_no, current[0].top, sorted(current, key=lambda v: v.x0)))
    return lines


def read_file(path: str, password: str | None = None) -> list[Line]:
    with open(path, "rb") as fh:
        data = fh.read()
    with open_pdf(data, password) as pdf:
        return read_lines(pdf)


# ---------- amounts ----------

DecimalMark = Literal[".", ","]

_DOT = re.compile(r"^\d{1,3}(?:,\d{2,3})*\.\d{2}$|^\d+\.\d{2}$")  # 12,34,567.89  123,456.78  123456.78
_COMMA = re.compile(r"^\d{1,3}(?:\.\d{3})*,\d{2}[+-]?$|^\d+,\d{2}[+-]?$")  # 1.234,56  123,45-  1.234,56+


def is_amount(text: str, mark: DecimalMark) -> bool:
    return bool((_DOT if mark == "." else _COMMA).match(text))


def parse_amount(text: str, mark: DecimalMark) -> Decimal:
    """Exact decimal from bank text. A trailing + or - (easybank) sets the sign."""
    if not is_amount(text, mark):
        raise ValueError(f"not an amount: {text!r}")
    sign = Decimal("1")
    if text[-1] in "+-":
        sign = Decimal("-1") if text[-1] == "-" else Decimal("1")
        text = text[:-1]
    number = text.replace(",", "") if mark == "." else text.replace(".", "").replace(",", ".")
    return sign * Decimal(number)


def amounts_in(words: Iterable[Word], mark: DecimalMark) -> list[tuple[Word, Decimal]]:
    return [(w, parse_amount(w.text, mark)) for w in words if is_amount(w.text, mark)]


def mask(account: str) -> str:
    digits = re.sub(r"[^0-9A-Za-z]", "", account)
    return digits[-4:]


# ---------- running-balance rows ----------


@dataclass
class RawRow:
    """A table row as printed: its date, description, the amounts in it and the running balance."""

    booked: date
    text: str
    printed: list[Decimal]  # every amount on the row except the balance (may include 0.00 fillers)
    balance: Decimal
    kind: str = ""
    extra: dict[str, str] = field(default_factory=dict)


def bookings_from_running_balance(
    opening: Decimal, rows: Sequence[RawRow], label: str
) -> tuple[list[Booking], list[str]]:
    """Sign each row from the change in the running balance.

    The printed amount must equal that change exactly; otherwise the row is reported as an error.
    This catches misread columns, merged rows and missed rows.
    """
    bookings: list[Booking] = []
    errors: list[str] = []
    previous = opening
    for i, row in enumerate(rows, start=1):
        delta = row.balance - previous
        nonzero = [a for a in row.printed if a != 0]
        if len(nonzero) != 1 or abs(delta) != nonzero[0]:
            errors.append(
                f"{label} row {i} ({row.booked}, {row.text[:40]!r}): balance moved by {delta}, "
                f"printed amounts {[str(a) for a in row.printed]}"
            )
        bookings.append(Booking(row.booked, row.text, delta, row.balance, row.kind, dict(row.extra)))
        previous = row.balance
    return bookings, errors


def attach_nearest(
    anchors: Sequence[Line], others: Iterable[Line], max_distance: float
) -> dict[int, list[Line]]:
    """Give each non-anchor line to the anchor line closest in height (for centred multi-line cells)."""
    out: dict[int, list[Line]] = {i: [] for i in range(len(anchors))}
    for line in others:
        best: int | None = None
        best_d = max_distance
        for i, a in enumerate(anchors):
            if a.page != line.page:
                continue
            d = abs(a.top - line.top)
            if d <= best_d:
                best, best_d = i, d
        if best is not None:
            out[best].append(line)
    return out


def join_text(lines: Iterable[Line], x_min: float, x_max: float) -> str:
    ordered = sorted(lines, key=lambda ln: ln.top)
    return " ".join(w.text for ln in ordered for w in ln.between(x_min, x_max)).strip()
