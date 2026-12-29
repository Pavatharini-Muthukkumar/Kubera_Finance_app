"""Unit tests on synthetic values: amounts, masking, and the checks that must catch misreads."""

from datetime import date
from decimal import Decimal

import pytest

from kubera.parsers.common import (
    AccountStatement,
    RawRow,
    StatementError,
    bookings_from_running_balance,
    is_amount,
    mask,
    open_pdf,
    parse_amount,
)


@pytest.mark.parametrize(
    ("text", "mark", "expected"),
    [
        ("12,34,567.89", ".", Decimal("1234567.89")),  # Indian lakh grouping (ICICI, HDFC)
        ("123,456.78", ".", Decimal("123456.78")),  # Axis
        ("123456.78", ".", Decimal("123456.78")),  # HDFC summary, no grouping
        ("0.00", ".", Decimal("0.00")),
        ("1.234,56", ",", Decimal("1234.56")),  # German (Trade Republic)
        ("123,45-", ",", Decimal("-123.45")),  # easybank: sign after the amount
        ("1.234,56+", ",", Decimal("1234.56")),
        ("2,40", ",", Decimal("2.40")),
    ],
)
def test_parse_amount(text: str, mark: str, expected: Decimal) -> None:
    assert parse_amount(text, mark) == expected  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("text", "mark"),
    [("30-12-2025", "."), ("123456789012", "."), ("2026", ","), ("1.0", "."), ("ALDI", ",")],
)
def test_not_amounts(text: str, mark: str) -> None:
    assert not is_amount(text, mark)  # type: ignore[arg-type]


def test_mask_keeps_last_four_only() -> None:
    assert mask("XXXXXXXX5748") == "5748"
    assert mask("DE00 1234 5678 9012 3456 78") == "5678"


def _row(day: int, printed: list[str], balance: str) -> RawRow:
    return RawRow(date(2026, 1, day), "x", [Decimal(p) for p in printed], Decimal(balance))


def test_running_balance_signs_from_balance_change() -> None:
    rows = [_row(1, ["10.00", "0.00"], "90.00"), _row(2, ["0.00", "25.50"], "115.50")]
    bookings, errors = bookings_from_running_balance(Decimal("100.00"), rows, "t")
    assert errors == []
    assert [b.amount for b in bookings] == [Decimal("-10.00"), Decimal("25.50")]


def test_running_balance_flags_printed_amount_mismatch() -> None:
    # balance fell by 10.00 but the row says 1.00: a misread must be reported, not accepted
    rows = [_row(1, ["1.00"], "90.00")]
    _, errors = bookings_from_running_balance(Decimal("100.00"), rows, "t")
    assert len(errors) == 1


def test_running_balance_flags_missing_row() -> None:
    # the 10.00 row was lost: the next row's balance change no longer matches its amount
    rows = [_row(2, ["5.00"], "85.00")]
    _, errors = bookings_from_running_balance(Decimal("100.00"), rows, "t")
    assert errors


def test_statement_check_flags_wrong_closing() -> None:
    st = AccountStatement("B", "1234", "EUR", None, None, Decimal("100"), Decimal("50"))
    st.check()
    assert st.errors


def test_open_pdf_rejects_non_pdf() -> None:
    with pytest.raises(StatementError):
        open_pdf(b"hello, not a pdf")
