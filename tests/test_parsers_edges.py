"""Edge cases of the bank parsers, found by mutation testing (mutmut): exact messages, column boundaries,
line wrapping, and every way a summary can disagree. Synthetic lines, as in test_parsers_synthetic.py.
"""

from __future__ import annotations

import re
from datetime import date
from decimal import Decimal

import pytest
from test_parsers_synthetic import (
    L,
    amend,
    axis_lines,
    easybank_lines,
    hdfc_lines,
    icici_lines,
    tr_lines,
    words,
)

from kubera.parsers import axis, easybank, hdfc, icici, trade_republic
from kubera.parsers.common import AccountStatement, Line, StatementError

D = Decimal


def drop(lines: list[Line], *tops: float) -> list[Line]:
    kept = [ln for ln in lines if ln.top not in tops]
    assert len(kept) == len(lines) - len(tops)
    return kept


def exact(message: str) -> str:
    return f"^{re.escape(message)}$"


# ---------------------------------------------------------------- HDFC

NOT_HDFC = "not an HDFC savings statement (account, period or opening balance not found)"


@pytest.mark.parametrize("missing", [111, 177, 265])
def test_hdfc_refuses_without_any_of_its_header_lines(missing: float) -> None:
    with pytest.raises(StatementError, match=exact(NOT_HDFC)):
        hdfc.parse(drop(hdfc_lines(), missing))


def test_hdfc_unreadable_opening_balance() -> None:
    with pytest.raises(StatementError, match=exact("HDFC opening balance not readable")):
        hdfc.parse(amend(hdfc_lines(), (265, 114), "n/a"))


def test_hdfc_without_summary_ends_on_a_booking() -> None:
    lines = [ln for ln in hdfc_lines() if ln.top <= 361]  # the last line is the second booking
    with pytest.raises(StatementError, match=exact("HDFC SUMMARY block not found")):
        hdfc.parse(lines)


@pytest.mark.parametrize(
    "at, new, error",
    [
        ((438, 243), "300.00", "HDFC debit total 250.00 differs from SUMMARY 300.00"),
        ((438, 338), "6,000.00", "HDFC credit total 5000.00 differs from SUMMARY 6000.00"),
        ((475, 338), "2", "HDFC counts 1/1 differ from SUMMARY 1/2"),
    ],
)
def test_hdfc_each_summary_mismatch_is_reported_exactly(
    at: tuple[float, float], new: str, error: str
) -> None:
    (st,) = hdfc.parse(amend(hdfc_lines(), at, new))
    assert st.errors == [error]


def test_hdfc_misread_amount_message_is_exact() -> None:
    (st,) = hdfc.parse(amend(hdfc_lines(), (321, 333), "25.00"))
    assert st.errors == [
        "HDFC 1234 row 1 (2026-11-05, 'UPI-SHOPNAME-*hop@payuaxis-UTIB001PAYU-1'): balance moved by -250.00, "
        "printed amounts ['25.00', '0.00']"
    ]


def test_hdfc_without_counts_block_is_fine() -> None:
    (st,) = hdfc.parse(drop(hdfc_lines(), 460, 475))
    assert st.errors == []


def hdfc_with(
    rows: list[Line],
    closing: str,
    debit: str = "0.00",
    credit: str = "0.00",
    counts: tuple[int, int] = (0, 0),
) -> list[Line]:
    """Header (opening 100.00), the given row lines, and a SUMMARY with the given figures."""
    return [
        L(
            1, 100, *words("Branch Opening Hours Mon to Sat", 38)
        ),  # "Opening" without a colon: not the balance
        L(1, 111, *words("Account Number : 50100000001234", 38)),
        L(1, 177, *words("Statement From : 01/11/2026 To 30/11/2026", 38)),
        L(1, 265, (38, "Opening"), (72, "Balance"), (110, ":"), (114, "100.00")),
        *rows,
        L(9, 397, (42, "SUMMARY")),
        L(9, 420, *words("Opening Balance Debit Amount Credit Amount Closing Balance", 127, 40)),
        L(9, 438, (133, "100.00"), (243, debit), (338, credit), (446, closing)),
        L(9, 460, *words("Debit Count Credit Count", 227, 30)),
        L(9, 475, (243, str(counts[0])), (338, str(counts[1]))),
    ]


def row(
    top: float, *amounts: tuple[float, str], text: tuple[object, ...] = (111, "NEFT"), page: int = 1
) -> Line:
    return L(page, top, (52, "05/11/2026"), text, *amounts)  # type: ignore[arg-type]


def test_hdfc_small_and_zero_amounts_are_counted_by_sign() -> None:
    rows = [
        row(300, (333, "0.00"), (428, "0.50"), (519, "100.50")),
        row(330, (333, "0.25"), (428, "0.00"), (519, "100.25")),
    ]
    (st,) = hdfc.parse(hdfc_with(rows, "100.25", debit="0.25", credit="0.50", counts=(1, 1)))
    assert st.errors == []
    zero = [row(300, (333, "0.00"), (428, "0.00"), (519, "100.00"))]
    (st,) = hdfc.parse(hdfc_with(zero, "100.00"))
    assert st.errors == [
        "HDFC 1234 row 1 (2026-11-05, 'NEFT'): balance moved by 0.00, printed amounts ['0.00', '0.00']"
    ]


def texts(rows: list[Line], closing: str = "90.00") -> list[str]:
    (st,) = hdfc.parse(hdfc_with(rows, closing, debit="10.00", counts=(1, 0)))
    assert st.errors == []
    return [b.text for b in st.bookings]


def test_hdfc_row_with_one_amount_column_and_boundary_columns() -> None:
    # the amount column starts at exactly x 290; a date at exactly x 100 is not in the date column
    not_a_row = L(1, 400, (100, "06/11/2026"), (333, "1.00"), (519, "2.00"))
    assert texts([row(300, (290, "10.00"), (519, "90.00")), not_a_row]) == ["NEFT"]
    footer = L(1, 600, (38, "30/11/2026"), (111, "printed"))  # a date line without amounts is not a row
    assert texts([row(300, (333, "10.00"), (519, "90.00")), footer]) == ["NEFT"]


@pytest.mark.parametrize(
    "line, joined",
    [
        (L(1, 312, (100, "MORE")), "NEFT MORE"),  # exactly 12 pt below, exactly at the column's left edge
        (L(1, 312.5, (111, "MORE")), "NEFT"),  # further down: not part of the booking
        (L(1, 312, (290, "MORE")), "NEFT"),  # in the amount column
        (L(2, 305, (111, "MORE")), "NEFT"),  # on the next page
    ],
)
def test_hdfc_which_lines_continue_a_booking(line: Line, joined: str) -> None:
    assert texts([row(300, (333, "10.00"), (519, "90.00")), line]) == [joined]


@pytest.mark.parametrize(
    "first, second, joined",
    [
        (
            (111, "ABCX", 200),
            (111, "NEXT"),
            "ABCX NEXT",
        ),  # short line ending in a letter: a space was dropped
        ((111, "ABC", 266), (111, "DEF"), "ABCDEF"),  # line filled to exactly x1 266: cut inside a word
        ((111, "REF12", 200), (111, "3A"), "REF123A"),  # cut inside a number
        ((111, "PAY@", 200), (111, "BANK"), "PAY@BANK"),
    ],
)
def test_hdfc_wrapped_text_is_joined_as_printed(
    first: tuple[float, str, float], second: tuple[float, str], joined: str
) -> None:
    rows = [row(300, (333, "10.00"), (519, "90.00"), text=first), L(1, 310, second)]
    assert texts(rows) == [joined]


def test_hdfc_text_that_starts_below_the_date_line_or_is_missing() -> None:
    bare = L(1, 300, (52, "05/11/2026"), (333, "10.00"), (519, "90.00"))
    assert texts([bare, L(1, 310, (111, "BELOW")), L(1, 320, (111, "TOO"))]) == ["BELOW TOO"]
    assert texts([bare]) == [""]


def test_hdfc_every_line_is_examined_whatever_its_position() -> None:
    first = row(300, (333, "10.00"), (519, "90.00"))
    assert texts([first]) == ["NEFT"]
    assert texts([L(1, 290, (55, "Txn"), (111, "Narration")), first]) == ["NEFT"]  # one line further down


def test_hdfc_amount_column_line_ends_the_booking_text() -> None:
    rows = [row(300, (333, "10.00"), (519, "90.00")), L(1, 308, (290, "x")), L(1, 316, (111, "MORE"))]
    assert texts(rows) == ["NEFT"]


def test_hdfc_period_may_wrap_onto_the_next_line() -> None:
    lines = drop(hdfc_lines(), 177)
    lines[1:1] = [
        L(1, 177, *words("Statement From : 01/11/2026", 38)),
        L(1, 186, *words("To 30/11/2026", 38)),
    ]
    (st,) = hdfc.parse(lines)
    assert (st.period_start, st.period_end) == (date(2026, 11, 1), date(2026, 11, 30))


# ---------------------------------------------------------------- ICICI

ICICI_HEADER = L(1, 427, (37, "DATE"), (81, "MODE"), (141, "PARTICULARS"), (524, "BALANCE"))
ICICI_BF = L(1, 441, (35, "01-12-2025"), (141, "B/F"), (519, "100.00"))


def icici_summary(account: str, balance: str) -> Line:
    return L(1, 340, *words(f"Savings - NRE A/c {account} {balance}", 37))


def icici_section(account: str = "XXXXXXXX1111") -> Line:
    period = "in INR for the period December 01, 2025 - December 31, 2025"
    return L(1, 403, *words(f"Statement of transactions in Savings Account {account} {period}", 34))


def icici_with(rows: list[Line], closing: str) -> list[Line]:
    return [icici_summary("XXXXXXXX1111", closing), icici_section(), ICICI_HEADER, ICICI_BF, *rows]


ICICI_ROW = L(1, 461, (35, "11-12-2025"), (141, "FUND"), (456, "10.00"), (519, "90.00"))
STRAY = L(1, 600, (35, "31-12-2025"), (141, "STRAY"), (456, "1.00"), (519, "89.00"))


def icici_texts(rows: list[Line]) -> list[str]:
    (st,) = icici.parse(icici_with(rows, "90.00"))
    assert st.errors == []
    return [b.text for b in st.bookings]


def test_icici_refusals_are_exact() -> None:
    with pytest.raises(StatementError, match=exact("not an ICICI NRI statement (account summary not found)")):
        icici.parse([L(1, 10, (38, "Hello"))])
    with pytest.raises(StatementError, match=exact("ICICI 1111: B/F opening row not found")):
        icici.parse(drop(icici_lines(), 441))


def test_icici_misread_amount_message_is_exact() -> None:
    nre, _ = icici.parse(amend(icici_lines(), (481, 371), "1.00"))
    assert nre.errors == [
        "ICICI 1111 row 2 (2025-12-20, 'SRS/TEST'): balance moved by 15000.00, printed amounts ['1.00']"
    ]


def test_icici_rows_outside_the_table_are_ignored() -> None:
    # before any section, between the section title and the table header, and after the page total
    page_total = L(1, 590, (100, "Page"), (141, "Total:"), (455, "10.00"))
    lines = [ICICI_HEADER, STRAY, icici_summary("XXXXXXXX1111", "90.00"), ICICI_HEADER, STRAY]
    lines += [icici_section(), STRAY, ICICI_HEADER, ICICI_BF, ICICI_ROW, page_total, STRAY]
    (st,) = icici.parse(lines)
    assert st.errors == []
    assert [b.text for b in st.bookings] == ["FUND"]


def test_icici_table_ends_at_the_section_title_of_the_next_account() -> None:
    # no "Total:" row before the second title: the table must still be closed
    lines = icici_with([ICICI_ROW], "90.00")
    lines += [
        icici_summary("XXXXXXXX2222", "100.00"),
        icici_section("XXXXXXXX2222"),
        STRAY,
        ICICI_HEADER,
        ICICI_BF,
    ]
    first, second = icici.parse(lines)
    assert first.errors == [] and second.errors == []
    assert (len(first.bookings), second.bookings) == (1, [])


def test_icici_column_boundaries() -> None:
    at_70 = L(1, 480, (70, "12-12-2025"), (456, "1.00"), (519, "89.00"))  # not in the date column
    note = L(1, 500, (35, "Note"), (141, "text"))  # starts in the date column, but is no date
    assert icici_texts([ICICI_ROW, at_70, note]) == ["FUND"]
    edge = L(1, 461, (35, "11-12-2025"), (141, "BALANCE"), (365, "10.00"), (519, "90.00"))
    assert icici_texts([edge]) == ["BALANCE"]  # amount at exactly x 365; the word BALANCE is no table header
    filler = L(1, 461, (35, "11-12-2025"), (141, "FUND"), (371, "0.00"), (456, "10.00"), (519, "90.00"))
    assert icici_texts([filler]) == ["FUND"]
    (st,) = icici.parse(icici_with([ICICI_ROW, L(1, 465, (75, "NET"), (141, "MORE"))], "90.00"))
    assert (st.bookings[0].kind, st.bookings[0].text) == ("NET", "FUND MORE")  # exactly x 75


@pytest.mark.parametrize(
    "rows, closing",
    [
        ([], "100.00"),
        ([ICICI_ROW], "90.00"),
        ([ICICI_ROW, L(1, 500, (35, "12-12-2025"), (141, "B"), (456, "5.00"), (519, "85.00"))], "85.00"),
    ],
)
def test_icici_account_missing_from_the_summary(rows: list[Line], closing: str) -> None:
    lines = icici_with(rows, "0.00")
    lines[0] = icici_summary("XXXXXXXX9999", "7.00")
    st, _ = icici.parse(lines)
    assert st.errors == ["ICICI 1111: account missing from the page-1 summary"]
    assert (st.account_type, st.closing) == ("", D(closing))


def test_icici_account_without_section_complete_output() -> None:
    note = "no transactions section; balance from the page-1 summary"
    lines = [*icici_with([ICICI_ROW], "90.00"), icici_summary("XXXXXXXX9999", "7.00")]
    period = (date(2025, 12, 1), date(2025, 12, 31))
    assert icici.parse(lines)[1] == AccountStatement(
        "ICICI", "9999", "INR", *period, D("7.00"), D("7.00"), [], "NRE", [], note
    )
    # no account had bookings: no section at all, so the period is unknown
    assert icici.parse([icici_summary("XXXXXXXX9999", "7.00")]) == [
        AccountStatement("ICICI", "9999", "INR", None, None, D("7.00"), D("7.00"), [], "NRE", [], note)
    ]


def test_icici_accounts_without_section_come_in_a_fixed_order() -> None:
    # they came from a set, so their order changed from run to run
    numbers = ["6666", "2222", "5555", "1111", "4444", "3333"]
    statements = icici.parse([icici_summary(f"XXXXXXXX{n}", "7.00") for n in numbers])
    assert [st.account for st in statements] == sorted(numbers)


# ---------------------------------------------------------------- Axis


def axis_section(account: str = "XXXXXXXXXXX1111") -> Line:
    text = f"Statement for Account No. {account} for the period from 01-11-2026 to 30-11-2026"
    return L(2, 164, *words(text, 34))


def axis_summary(account: str, currency: str, balance: str) -> Line:
    return L(2, 103, *words(f"{account} BRANCH {currency} {balance} Cr", 35))


AXIS_OPENING = L(2, 238, (102, "Opening"), (140, "Balance"), (522, "100.00"))
AXIS_ROW = L(2, 252, (35, "19-11-2026"), (102, "PAY"), (357, "10.00"), (456, "0.00"), (527, "90.00"))


def axis_closing(balance: str) -> Line:
    return L(2, 600, (102, "Closing"), (135, "Balance"), (526, balance))


def axis_with(rows: list[Line], closing: str = "90.00") -> list[Line]:
    summary = axis_summary("XXXXXXXXXXX1111", "USD", closing)
    return [summary, axis_section(), AXIS_OPENING, *rows, axis_closing(closing)]


def axis_texts(rows: list[Line]) -> list[str]:
    (st,) = axis.parse(axis_with(rows))
    assert st.errors == []
    return [b.text for b in st.bookings]


def test_axis_refusal_is_exact() -> None:
    message = "not an Axis relationship statement (savings summary not found)"
    with pytest.raises(StatementError, match=exact(message)):
        axis.parse([L(1, 10, (38, "Hello"))])


@pytest.mark.parametrize("missing, account", [(238, "1111"), (278, "1111"), (385, "2222"), (400, "2222")])
def test_axis_without_opening_or_closing_row(missing: float, account: str) -> None:
    message = f"Axis {account}: opening or closing balance row not found"
    with pytest.raises(StatementError, match=exact(message)):
        axis.parse(drop(axis_lines(), missing))


def test_axis_cut_off_inside_a_section() -> None:
    message = exact("Axis 1111: opening or closing balance row not found")
    lines = axis_with([AXIS_ROW])[:-1]
    with pytest.raises(StatementError, match=message):  # the last line is a booking
        axis.parse(lines)
    with pytest.raises(StatementError, match=message):  # the last line is the opening balance
        axis.parse(lines[:-1])


def test_axis_next_section_directly_after_the_closing_row() -> None:
    first, second = axis.parse(drop(axis_lines(), 290))
    assert (first.account, first.errors, second.account, second.errors) == ("1111", [], "2222", [])


def test_axis_misread_amount_message_is_exact() -> None:
    first, _ = axis.parse(amend(axis_lines(), (252, 357), "1.00"))
    assert first.errors == [
        "Axis 1111 row 1 (2026-11-19, 'SID-TD/000000000001/ACCOUNTHOL DER'): "
        "balance moved by -10000.00, printed amounts ['1.00', '0.00']"
    ]


def test_axis_currency_from_the_summary_and_no_scheme_line() -> None:
    (st,) = axis.parse(axis_with([AXIS_ROW]))
    assert (st.currency, st.account_type, st.errors) == ("USD", "", [])


def test_axis_accounts_only_in_the_summary_or_only_in_a_section() -> None:
    lines = axis_with([AXIS_ROW])
    lines[0] = axis_summary("XXXXXXXXXXX9999", "USD", "5.00")
    (st,) = axis.parse(lines)
    assert st.errors == [
        "Axis 1111: account missing from the savings summary",
        "Axis accounts in summary but without a section: ['9999']",
    ]
    assert st.currency == "INR"


def test_axis_deposit_row_and_column_boundaries() -> None:
    deposit = L(2, 252, (35, "19-11-2026"), (102, "IN"), (357, "0.00"), (456, "10.00"), (527, "110.00"))
    (st,) = axis.parse(axis_with([deposit], "110.00"))
    assert st.errors == []
    at_90 = L(2, 300, (90, "20-11-2026"), (357, "1.00"), (527, "89.00"))  # not in the date column
    assert axis_texts([AXIS_ROW, at_90]) == ["PAY"]
    at_330 = L(2, 252, (35, "19-11-2026"), (102, "PAY"), (330, "10.00"), (527, "90.00"))
    assert axis_texts([at_330]) == ["PAY"]


@pytest.mark.parametrize(
    "line, joined",
    [
        (L(2, 266, (95, "MORE")), "PAY MORE"),  # exactly 14 pt below, exactly at the column's left edge
        (L(2, 266.5, (102, "MORE")), "PAY"),
        (L(2, 264, (330, "MORE")), "PAY"),
        (L(3, 255, (102, "MORE")), "PAY"),  # on the next page
    ],
)
def test_axis_which_lines_continue_a_booking(line: Line, joined: str) -> None:
    assert axis_texts([AXIS_ROW, line]) == [joined]


def test_axis_amount_column_line_ends_the_booking_text() -> None:
    assert axis_texts([AXIS_ROW, L(2, 260, (330, "x")), L(2, 265, (102, "MORE"))]) == ["PAY"]


def test_axis_opening_row_close_below_a_booking_is_not_its_text() -> None:
    opening = L(2, 262, (102, "Opening"), (140, "Balance"), (522, "100.00"))
    lines = axis_with([AXIS_ROW, opening])
    lines.remove(AXIS_OPENING)
    (st,) = axis.parse(lines)
    assert (st.opening, st.bookings[0].text, st.errors) == (D("100.00"), "PAY", [])


# ---------------------------------------------------------------- Trade Republic


@pytest.mark.parametrize("missing", [140, 148, 257])
def test_trade_republic_refuses_without_any_of_its_header_lines(missing: float) -> None:
    message = "not a Trade Republic statement (overview, period or IBAN not found)"
    with pytest.raises(StatementError, match=exact(message)):
        trade_republic.parse(drop(tr_lines(), missing))


def test_trade_republic_unreadable_overview_and_unknown_month() -> None:
    with pytest.raises(StatementError, match=exact("Trade Republic overview line not readable")):
        trade_republic.parse(amend(tr_lines(), (257, 485), "n/a"))
    with pytest.raises(StatementError, match=exact("Trade Republic: unknown month 'Foo.'")):
        trade_republic.parse(amend(tr_lines(), (366, 74), "Foo."))


@pytest.mark.parametrize(
    "cell, expected",
    [
        ([], ("", [])),
        (["Handel", "a", "b"], ("Handel", ["a", "b"])),
        (["HandelA", "b", "c"], ("Handel", ["A", "b", "c"])),
        (["Unknown", "b"], ("", ["Unknown", "b"])),
    ],
)
def test_trade_republic_split_type(cell: list[str], expected: tuple[str, list[str]]) -> None:
    assert trade_republic._split_type(cell) == expected


def tr_with(rows: list[Line], money_in: str, money_out: str, closing: str) -> list[Line]:
    """Statement opening at 100,00 with the given rows."""
    top, iban, _, header = tr_lines()[:4]
    cells = [(74, "Cashkonto"), (146, "100,00"), (234, money_in), (340, money_out), (485, closing)]
    return [top, iban, L(1, 257, *cells), header, *rows, L(1, 700, (74, "BARMITTELÜBERSICHT"))]


def tr_row(top: float, *cells: tuple[float, str]) -> list[Line]:
    return [
        L(1, top - 7, (74, "03")),
        L(1, top, (74, "Nov."), *cells),
        L(1, top + 7, (74, "2026")),
    ]


def test_trade_republic_small_amounts_are_counted_by_sign() -> None:
    rows = tr_row(400, (100, "Zinsen"), (373, "0,50"), (483, "100,50"))
    rows += tr_row(450, (100, "Steuern"), (427, "0,25"), (483, "100,25"))
    (st,) = trade_republic.parse(tr_with(rows, "0,50", "0,25", "100,25"))
    assert st.errors == []


def test_trade_republic_column_boundaries_and_euro_sign() -> None:
    # type at exactly x 98, amount at exactly x 370, balance at exactly x 470
    cells = [(98, "Handel"), (160, "FUND"), (200, "€"), (370, "10,00"), (470, "110,00")]
    (st,) = trade_republic.parse(tr_with(tr_row(400, *cells), "10,00", "0,00", "110,00"))
    assert st.errors == []
    assert [(b.kind, b.text) for b in st.bookings] == [("Handel", "FUND")]


def test_trade_republic_rows_after_the_table_are_ignored() -> None:
    lines = [*tr_lines(), *tr_row(650, (100, "Handel"), (427, "1,00"), (483, "118,50"))]
    (st,) = trade_republic.parse(lines)
    assert (st.errors, len(st.bookings)) == ([], 2)


def test_trade_republic_row_without_readable_date_is_reported_and_the_next_one_still_read() -> None:
    bad = L(1, 400, (74, "Nov."), (100, "Handel"), (160, "A" * 30), (427, "10,00"), (483, "90,00"))
    good = tr_row(450, (100, "Handel"), (160, "B"), (427, "5,00"), (483, "85,00"))
    (st,) = trade_republic.parse(tr_with([bad, *good], "0,00", "15,00", "85,00"))
    shown = f"Nov. Handel {'A' * 28}"  # the first 40 characters of the row
    assert st.errors == [
        f"Trade Republic row near {shown!r}: date not readable ['Nov.']",
        "Trade Republic 3000 row 1 (2026-11-03, 'B'): balance moved by -15.00, printed amounts ['5.00']",
    ]
    assert [b.text for b in st.bookings] == ["B"]


def test_trade_republic_money_out_mismatch_is_exact() -> None:
    (st,) = trade_republic.parse(amend(tr_lines(), (257, 340), "31,50"))
    assert st.errors == ["Trade Republic money out 30.50 differs from overview 31.50"]


# ---------------------------------------------------------------- easybank


@pytest.mark.parametrize("missing", [173, 196, 313])
def test_easybank_refuses_without_any_of_its_header_lines(missing: float) -> None:
    message = "not an easybank credit card statement (product id or period not found)"
    with pytest.raises(StatementError, match=exact(message)):
        easybank.parse(drop(easybank_lines(), missing))


def test_easybank_needs_both_balance_rows_in_order() -> None:
    message = exact("easybank: 'Alter Saldo' / 'Neuer Saldo' rows not found")
    lines = easybank_lines()
    for broken in (drop(lines, 159), drop(lines, 300), [*lines[:3], *reversed(lines[3:])]):
        with pytest.raises(StatementError, match=message):
            easybank.parse(broken)


def easy_with(rows: list[Line], closing: str) -> list[Line]:
    """Statement opening at 0,00 with the given table lines."""
    first = L(2, 159, *words("Alter Saldo vom 8. November 2026", 188), (496, "0,00+"))
    last = L(2, 300, *words("Neuer Saldo am 7. Dezember 2026", 188), (496, closing))
    return [*easybank_lines()[:3], first, *rows, last]


def easy_row(top: float, *cells: tuple[float, str]) -> Line:
    return L(2, top, (72, "27.11.2026"), (126, "28.11.2026"), *cells)


SHOP = easy_row(200, (188, "SHOP"), (508, "5,00-"))


@pytest.mark.parametrize("cells", [(), ((188, "BAD"),), ((188, "BAD"), (508, "3,00"))])
def test_easybank_row_without_signed_amount_is_reported_and_the_next_one_read(
    cells: tuple[tuple[float, str], ...],
) -> None:
    (st,) = easybank.parse(easy_with([easy_row(190, *cells), SHOP], "5,00-"))
    assert st.errors == ["easybank row 27.11.2026: amount with sign not found"]
    assert [b.text for b in st.bookings] == ["SHOP"]


@pytest.mark.parametrize(
    "line",
    [
        L(2, 180, (72, "Umsatzübersicht")),
        L(2, 180, (72, "Belegdatum"), (126, "Buchungsdatum")),
        L(2, 180, (72, "Valuta"), (126, "28.11.2026"), (508, "1,00-")),
    ],
)
def test_easybank_other_lines_in_the_table_are_skipped(line: Line) -> None:
    (st,) = easybank.parse(easy_with([line, SHOP], "5,00-"))
    assert (st.errors, [b.text for b in st.bookings]) == ([], ["SHOP"])


def test_easybank_row_before_the_table_is_ignored() -> None:
    lines = easy_with([SHOP], "5,00-")
    lines.insert(3, easy_row(150, (188, "EARLIER"), (508, "1,00-")))
    (st,) = easybank.parse(lines)
    assert (st.errors, [b.text for b in st.bookings]) == ([], ["SHOP"])


@pytest.mark.parametrize(
    "below, reference",
    [
        ([L(2, 212, (180, "REF")), L(2, 222, (188, "TWO"))], "REF TWO"),  # exactly 12 pt, exactly x 180
        ([L(2, 212.5, (188, "REF"))], None),
        ([L(2, 210, (179, "REF"))], None),
        ([L(3, 205, (188, "REF"))], None),  # on the next page
    ],
)
def test_easybank_which_lines_continue_a_booking(below: list[Line], reference: str | None) -> None:
    (st,) = easybank.parse(easy_with([SHOP, *below], "5,00-"))
    assert st.errors == []
    assert st.bookings[0].extra.get("reference") == reference


def test_easybank_card_words_and_closing_row_directly_below() -> None:
    last = easy_row(290, (188, "SHOP"), (420, "Visa"), (445, "1234"), (508, "5,00-"))
    (st,) = easybank.parse(easy_with([last], "5,00-"))
    assert st.errors == []
    assert st.bookings[0].extra == {"value_date": "28.11.2026", "card": "Visa 1234"}
