"""Unit tests on synthetic values: amounts, masking, and the checks that must catch misreads."""

from datetime import date
from decimal import Decimal

import pytest

from kubera.parsers.common import (
    AccountStatement,
    Booking,
    Line,
    RawRow,
    StatementError,
    Word,
    attach_nearest,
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


# ---------- edges found by mutation testing (exact messages, boundaries, ties) ----------


def test_line_between_includes_left_edge_excludes_right_edge() -> None:
    ln = Line(1, 0.0, [Word("a", 10, 15, 0), Word("b", 20, 25, 0), Word("c", 30, 35, 0)])
    assert [w.text for w in ln.between(10, 30)] == ["a", "b"]


def test_statement_check_message_states_the_sum() -> None:
    st = AccountStatement("B", "1234", "EUR", None, None, Decimal("100"), Decimal("50"))
    st.bookings = [Booking(date(2026, 1, 1), "x", Decimal("-30"))]
    st.check()
    assert st.errors == ["B 1234: opening 100 + bookings -30 = 70, but closing is 50"]


def test_open_pdf_messages_are_exact() -> None:
    with pytest.raises(StatementError, match=r"^not a PDF file$"):
        open_pdf(b"hello, not a pdf")
    with pytest.raises(StatementError, match=r"^cannot open PDF: PdfminerException$"):
        open_pdf(_blank_pdf(password="made-up-test-password"), "wrong")


def test_open_pdf_starts_at_the_first_header() -> None:
    # a later "%PDF-" (here a trailing comment) must not be taken as the start
    with open_pdf(b"\x22\xd7\xa6" + _blank_pdf() + b"%PDF-1.4 trailing comment\n") as pdf:
        assert len(pdf.pages) == 1


def test_open_pdf_without_password_opens_owner_only_lock() -> None:
    from io import BytesIO

    from pypdf import PdfWriter

    writer = PdfWriter()
    writer.add_blank_page(width=200, height=200)
    writer.encrypt(user_password="", owner_password="owner-only", algorithm="RC4-128")
    buf = BytesIO()
    writer.write(buf)
    with open_pdf(buf.getvalue()) as pdf:
        assert len(pdf.pages) == 1


class _FakePage:
    def __init__(self, words: list[tuple[str, float]]) -> None:
        self._words = words

    def extract_words(self) -> list[dict[str, object]]:
        return [
            {"text": t, "x0": i * 10.0, "x1": i * 10.0 + 5, "top": top}
            for i, (t, top) in enumerate(self._words)
        ]


class _FakePdf:
    def __init__(self, *pages: _FakePage) -> None:
        self.pages = list(pages)


def test_read_lines_word_exactly_at_tolerance_stays_on_the_line() -> None:
    pdf = _FakePdf(_FakePage([("a", 50.0), ("b", 52.5), ("c", 52.6)]))
    assert [ln.text for ln in read_lines(pdf)] == ["a b", "c"]


def test_parse_amount_error_names_the_text() -> None:
    with pytest.raises(ValueError, match=r"^not an amount: 'ALDI'$"):
        parse_amount("ALDI", ",")


def test_mask_keeps_letters_of_either_case() -> None:
    assert mask("acc-12Ab") == "12Ab"
    assert mask("XYZW") == "XYZW"


def test_running_balance_error_message_is_exact() -> None:
    text = "A" * 39 + "BC"  # 41 characters: the message shows the first 40
    rows = [_row(1, ["10.00"], "90.00"), RawRow(date(2026, 1, 2), text, [Decimal("1.00")], Decimal("80.00"))]
    _, errors = bookings_from_running_balance(Decimal("100.00"), rows, "t")
    assert errors == [
        f"t row 2 (2026-01-02, {'A' * 39 + 'B'!r}): balance moved by -10.00, printed amounts ['1.00']"
    ]


def _line(page: int, top: float) -> Line:
    return Line(page, top, [Word(f"{page}:{top}", 0, 1, top)])


def test_attach_nearest_skips_other_pages_drops_far_lines_and_ties_go_to_the_later_anchor() -> None:
    anchors = [_line(1, 100), _line(2, 100), _line(2, 110)]
    near_p2, tie_p2, edge_p2, far_p2 = _line(2, 101), _line(2, 105), _line(2, 113), _line(2, 114)
    out = attach_nearest(anchors, [near_p2, tie_p2, edge_p2, far_p2], max_distance=3)
    assert out == {0: [], 1: [near_p2], 2: [edge_p2]}  # tie at 5 is beyond 3; 113 is exactly 3 away
    out = attach_nearest(anchors, [tie_p2], max_distance=5)
    assert out == {0: [], 1: [], 2: [tie_p2]}  # equal distance: the later anchor wins
