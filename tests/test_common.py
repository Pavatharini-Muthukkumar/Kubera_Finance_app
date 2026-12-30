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
    read_lines,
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
    with pytest.raises(StatementError, match="not a PDF file"):
        open_pdf(b"hello, not a pdf")


def _blank_pdf(password: str | None = None) -> bytes:
    from io import BytesIO

    from pypdf import PdfWriter

    writer = PdfWriter()
    writer.add_blank_page(width=200, height=200)
    if password:
        writer.encrypt(password, algorithm="AES-256")
    buf = BytesIO()
    writer.write(buf)
    return buf.getvalue()


def test_open_pdf_skips_stray_bytes_before_header() -> None:
    from kubera.parsers.common import read_lines

    with open_pdf(b"\x22\xd7\xa6" + _blank_pdf()) as pdf:
        assert read_lines(pdf) == []


def test_locked_pdf_opens_only_with_its_password(tmp_path: object) -> None:
    from pathlib import Path

    from kubera.parsers.common import read_file

    locked = _blank_pdf(password="made-up-test-password")
    with pytest.raises(StatementError, match="cannot open PDF"):
        open_pdf(locked)
    with pytest.raises(StatementError, match="cannot open PDF"):
        open_pdf(locked, "wrong")
    path = Path(str(tmp_path)) / "locked.pdf"
    path.write_bytes(locked)
    assert read_file(str(path), "made-up-test-password") == []


def _text_pdf(pages: list[list[tuple[float, float, str]]]) -> bytes:
    """A real PDF with Helvetica text: per page (x, top, text), top measured from the page top."""
    height = 400
    objects = [b"<< /Type /Catalog /Pages 2 0 R >>", b""]  # object 2 (page tree) is filled in below
    font_ref = 3
    objects.append(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")
    kids = []
    for words in pages:
        stream = b"".join(
            b"BT /F1 10 Tf %.2f %.2f Td (%s) Tj ET\n" % (x, height - top - 10, text.encode())
            for x, top, text in words
        )
        objects.append(b"<< /Length %d >>\nstream\n%s\nendstream" % (len(stream), stream))
        content_ref = len(objects)
        objects.append(
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 400 %d] /Contents %d 0 R "
            b"/Resources << /Font << /F1 %d 0 R >> >> >>" % (height, content_ref, font_ref)
        )
        kids.append(len(objects))
    objects[1] = b"<< /Type /Pages /Kids [%s] /Count %d >>" % (
        b" ".join(b"%d 0 R" % k for k in kids),
        len(kids),
    )
    out, offsets = bytearray(b"%PDF-1.4\n"), []
    for i, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += b"%d 0 obj\n%s\nendobj\n" % (i, body)
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1)
    out += b"".join(b"%010d 00000 n \n" % o for o in offsets)
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objects) + 1, xref)
    return bytes(out)


def test_read_lines_groups_words_by_position_left_to_right_per_page() -> None:
    data = _text_pdf(
        [
            [(200, 50, "right"), (20, 50, "left"), (100, 52, "lower2pt"), (20, 80, "next")],
            [(30, 60, "page2")],
        ]
    )
    with open_pdf(data) as pdf:
        lines = read_lines(pdf)
    assert [(ln.page, ln.text) for ln in lines] == [
        (1, "left lower2pt right"),  # 2 pt lower is still the same line; sorted by x
        (1, "next"),
        (2, "page2"),
    ]
    first = lines[0]
    assert first.top == pytest.approx(min(w.top for w in first.words))
    assert [round(w.x0) for w in first.words] == [20, 100, 200]
    assert all(w.x1 > w.x0 for w in first.words)
    assert lines[1].top - lines[0].top == pytest.approx(30, abs=1)


def test_read_lines_tolerance_splits_lines_further_apart() -> None:
    data = _text_pdf([[(20, 50, "a"), (60, 53, "b")]])  # 3 pt apart: over the 2.5 pt tolerance
    with open_pdf(data) as pdf:
        assert [ln.text for ln in read_lines(pdf)] == ["a", "b"]
    with open_pdf(data) as pdf:
        assert [ln.text for ln in read_lines(pdf, y_tolerance=4)] == ["a b"]
