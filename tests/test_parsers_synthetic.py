"""Every bank parser on a small synthetic statement.

The words sit at the column positions measured on the real statements; names, account numbers and amounts
are made up. These tests run everywhere (also on GitHub), unlike tests/test_real_statements.py, which needs
the private sample PDFs.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import date
from decimal import Decimal

import pytest

from kubera.parsers import axis, easybank, hdfc, icici, trade_republic
from kubera.parsers.common import AccountStatement, Line, StatementError, Word

D = Decimal


def L(page: int, top: float, *words: tuple[float, str] | tuple[float, str, float]) -> Line:
    """A line from (x0, text) or (x0, text, x1) pairs; x1 defaults to 5 points per character."""
    out = []
    for w in words:
        x0, text = w[0], w[1]
        x1 = w[2] if len(w) == 3 else x0 + 5.0 * len(text)  # type: ignore[misc]
        out.append(Word(text, x0, x1, top))
    return Line(page, top, out)


def words(text: str, x0: float, step: float = 0.0) -> list[tuple[float, str]]:
    """Split a phrase into words placed left to right from x0."""
    out, x = [], x0
    for t in text.split():
        out.append((x, t))
        x += step or 5.0 * len(t) + 3.0
    return out


def amend(lines: list[Line], at: tuple[float, float], new: str) -> list[Line]:
    """The same statement with the word at (top, x0) replaced: a simulated misread."""
    out, found = [], 0
    for ln in lines:
        ws = []
        for w in ln.words:
            if (w.top, w.x0) == at:
                found += 1
                w = replace(w, text=new)
            ws.append(w)
        out.append(Line(ln.page, ln.top, ws))
    assert found == 1, f"no word at {at}"
    return out


# ---------------------------------------------------------------- HDFC


def hdfc_lines() -> list[Line]:
    return [
        L(1, 111, *words("Account Number : 50100000001234", 38)),
        L(1, 177, *words("Statement From : 01/11/2026 To 30/11/2026", 38)),
        L(1, 265, (38, "Opening"), (72, "Balance"), (110, ":"), (114, "1,00,000.00")),
        L(1, 308, *words("Txn Date Narration Withdrawals Deposits Closing Balance", 55)),
        # UPI row; the narration wraps through a word ("UP" + "IIntent") on a full line
        L(
            1,
            321,
            (52, "05/11/2026"),
            (111, "UPI-SHOPNAME-*hop@", 200),
            (333, "250.00"),
            (428, "0.00"),
            (519, "99,750.00"),
        ),
        L(1, 330, (111, "payuaxis-UTIB001PAYU-123456789012-UP", 269)),
        L(1, 339, *words("IIntent Value Dt 05/11/2026 Ref", 111)),
        L(1, 348, (111, "123456789012")),
        L(
            1,
            361,
            (52, "10/11/2026"),
            (111, "NEFT"),
            (140, "CR-EMPLOYER"),
            (333, "0.00"),
            (428, "5,000.00"),
            (519, "1,04,750.00"),
        ),
        L(1, 397, (42, "SUMMARY")),
        L(1, 420, *words("Opening Balance Debit Amount Credit Amount Closing Balance", 127, 40)),
        L(1, 438, (133, "1,00,000.00"), (243, "250.00"), (338, "5,000.00"), (446, "1,04,750.00")),
        L(1, 460, *words("Debit Count Credit Count", 227, 30)),
        L(1, 475, (243, "1"), (338, "1")),
    ]


def test_hdfc() -> None:
    (st,) = hdfc.parse(hdfc_lines())
    assert st.errors == []
    assert (st.account, st.period_start, st.period_end) == ("1234", date(2026, 11, 1), date(2026, 11, 30))
    assert (st.opening, st.closing) == (D("100000.00"), D("104750.00"))
    assert [b.amount for b in st.bookings] == [D("-250.00"), D("5000.00")]
    upi = st.bookings[0].extra
    assert (upi["upi_payee"], upi["upi_vpa"], upi["upi_remark"]) == ("SHOPNAME", "*hop@payuaxis", "UPIIntent")
    assert "upi_payee" not in st.bookings[1].extra


def test_hdfc_misread_amount_is_reported() -> None:
    (st,) = hdfc.parse(amend(hdfc_lines(), (321, 333), "25.00"))
    assert st.errors


def test_hdfc_summary_mismatch_is_reported() -> None:
    (st,) = hdfc.parse(amend(hdfc_lines(), (475, 243), "2"))  # debit count
    assert any("counts" in e for e in st.errors)


@pytest.mark.parametrize(
    "parse, message",
    [
        (hdfc.parse, "not an HDFC savings statement"),
        (icici.parse, "not an ICICI NRI statement"),
        (axis.parse, "not an Axis relationship statement"),
        (trade_republic.parse, "not a Trade Republic statement"),
        (easybank.parse, "not an easybank credit card statement"),
    ],
)
def test_each_parser_refuses_other_documents_and_says_which(parse: object, message: str) -> None:
    with pytest.raises(StatementError, match=message):
        parse([L(1, 10, (38, "Hello"))])  # type: ignore[operator]


# ---------------------------------------------------------------- ICICI


def icici_lines() -> list[Line]:
    header = [
        (37, "DATE"),
        (81, "MODE"),
        (141, "PARTICULARS"),
        (371, "DEPOSITS"),
        (428, "WITHDRAWALS"),
        (524, "BALANCE"),
    ]
    period = "in INR for the period December 01, 2025 - December 31, 2025"
    return [
        L(
            1,
            340,
            (37, "Savings"),
            (64, "-"),
            (69, "NRE"),
            (85, "A/c"),
            (97, "XXXXXXXX1111"),
            (407, "1,10,000.00"),
        ),
        L(
            1,
            352,
            (37, "Savings"),
            (64, "-"),
            (69, "NRO"),
            (86, "A/c"),
            (99, "XXXXXXXX2222"),
            (421, "1,008.00"),
        ),
        L(1, 403, *words(f"Statement of transactions in Savings Account XXXXXXXX1111 {period}", 34)),
        L(1, 427, *header),
        L(1, 441, (35, "01-12-2025"), (141, "B/F"), (519, "1,00,000.00")),
        # particulars centred on the date line: one line above, one below
        L(1, 457, (141, "BIL/BPAY/000000000001/FUND")),
        L(1, 461, (35, "11-12-2025"), (81, "NET"), (95, "BANKING"), (456, "5,000.00"), (519, "95,000.00")),
        L(1, 465, (141, "SOME"), (170, "FUND")),
        L(
            1,
            481,
            (35, "20-12-2025"),
            (81, "REMITTANCE"),
            (120, "IN"),
            (141, "SRS/TEST"),
            (371, "15,000.00"),
            (519, "1,10,000.00"),
        ),
        L(1, 505, (141, "Total:"), (369, "15,000.00"), (455, "5,000.00"), (517, "1,10,000.00")),
        L(1, 526, *words(f"Statement of transactions in Savings Account XXXXXXXX2222 {period}", 34)),
        L(1, 550, *header),
        L(1, 565, (35, "01-12-2025"), (141, "B/F"), (532, "1,000.00")),
        L(1, 580, (35, "31-12-2025"), (141, "INTEREST"), (389, "10.00"), (532, "1,010.00")),
        L(1, 600, (141, "Total:"), (389, "10.00"), (473, "0.00"), (531, "1,010.00")),
        # the account continues on page 2 under a new header, without a section line
        L(2, 74, *header),
        L(2, 90, (35, "31-12-2025"), (141, "TAX"), (470, "2.00"), (532, "1,008.00")),
        L(2, 110, (141, "Total:"), (389, "0.00"), (473, "2.00"), (531, "1,008.00")),
    ]


def test_icici() -> None:
    nre, nro = icici.parse(icici_lines())
    assert nre.errors == [] and nro.errors == []
    assert (nre.account, nre.account_type, nre.closing) == ("1111", "NRE", D("110000.00"))
    assert [b.amount for b in nre.bookings] == [D("-5000.00"), D("15000.00")]
    assert nre.bookings[0].text == "BIL/BPAY/000000000001/FUND SOME FUND"
    assert nre.bookings[0].kind == "NET BANKING"
    assert [b.amount for b in nro.bookings] == [D("10.00"), D("-2.00")]


def test_icici_closing_must_match_summary() -> None:
    nre, _ = icici.parse(_icici_wrong_summary())
    assert nre.errors


def _icici_wrong_summary() -> list[Line]:
    lines = icici_lines()
    lines[0] = L(
        1,
        340,
        (37, "Savings"),
        (64, "-"),
        (69, "NRE"),
        (85, "A/c"),
        (97, "XXXXXXXX1111"),
        (407, "1,20,000.00"),
    )
    return lines


# ---------------------------------------------------------------- Axis


def axis_lines() -> list[Line]:
    header = words("Date Transaction Details Chq No. Withdrawal Deposits Balance", 35, 64)
    return [
        L(
            2,
            103,
            (35, "XXXXXXXXXXX1111"),
            (128, "BRANCH"),
            (266, "UTIB0000001"),
            (349, "600000000"),
            (417, "INR"),
            (485, "90,000.00"),
            (543, "Cr"),
        ),
        L(
            2,
            116,
            (35, "XXXXXXXXXXX2222"),
            (128, "BRANCH"),
            (266, "UTIB0000001"),
            (349, "600000000"),
            (417, "INR"),
            (490, "500.00"),
            (543, "Cr"),
        ),
        L(
            2,
            164,
            *words(
                "Statement for Account No. XXXXXXXXXXX1111 for the period from 01-11-2026 to 30-11-2026", 34
            ),
        ),
        L(
            2,
            185,
            *words("Scheme Name: NRE PRIME", 35),
            (320, "Joint"),
            (341, "Holder"),
            (370, ":"),
            (376, "-"),
        ),
        L(2, 226, *header),
        L(2, 238, (102, "Opening"), (140, "Balance"), (522, "1,00,000.00")),
        L(
            2,
            252,
            (35, "19-11-2026"),
            (102, "SID-TD/000000000001/ACCOUNTHOL"),
            (357, "10,000.00"),
            (456, "0.00"),
            (527, "90,000.00"),
        ),
        L(2, 264, (102, "DER")),
        L(2, 278, (102, "Closing"), (135, "Balance"), (526, "90,000.00")),
        L(2, 290, (288, "Total"), (354, "10,000.00"), (455, "0.00")),
        L(
            2,
            311,
            *words(
                "Statement for Account No. XXXXXXXXXXX2222 for the period from 01-11-2026 to 30-11-2026", 34
            ),
        ),
        L(2, 332, *words("Scheme Name: NRO PRIME", 35)),
        L(2, 373, *header),
        L(2, 385, (102, "Opening"), (140, "Balance"), (527, "500.00")),
        L(2, 400, (102, "Closing"), (135, "Balance"), (526, "500.00")),
        L(2, 412, (288, "Total"), (382, "0.00"), (455, "0.00")),
        L(
            2,
            653,
            (32, "XXXXXXXXXXX3333"),
            (122, "NERI"),
            (181, "6.60"),
            (216, "INR"),
            (266, "10,000.00"),
            (336, "11,000.00"),
            (415, "10,000.00"),
            (468, "27/0"),
            (509, "19-02-2029"),
        ),
    ]


def test_axis() -> None:
    (nre, nro), deposits = axis.parse_with_deposits(axis_lines())
    assert nre.errors == [] and nro.errors == []
    assert (nre.account, nre.account_type) == ("1111", "NRE PRIME")
    assert [(b.amount, b.text) for b in nre.bookings] == [
        (D("-10000.00"), "SID-TD/000000000001/ACCOUNTHOL DER")
    ]
    assert (nro.opening, nro.closing, nro.bookings) == (D("500.00"), D("500.00"), [])
    assert [(d.account, d.kind, d.principal) for d in deposits] == [("3333", "NERI", D("10000.00"))]


def test_axis_closing_must_match_summary() -> None:
    nre, _ = axis.parse(_axis_wrong_summary())
    assert any("summary" in e for e in nre.errors)


def _axis_wrong_summary() -> list[Line]:
    lines = axis_lines()
    lines[0] = L(
        2, 103, (35, "XXXXXXXXXXX1111"), (128, "BRANCH"), (417, "INR"), (485, "91,000.00"), (543, "Cr")
    )
    return lines


# ---------------------------------------------------------------- Trade Republic


def tr_lines() -> list[Line]:
    return [
        L(1, 140, (75, "TEST"), (103, "PERSON"), *words("DATUM 01 Nov. 2026 - 30 Nov. 2026", 389)),
        L(1, 148, (389, "IBAN"), (425, "DE89370400440532013000")),
        L(
            1,
            257,
            (74, "Cashkonto"),
            (146, "100,00"),
            (178, "€"),
            (234, "50,00"),
            (270, "€"),
            (340, "30,50"),
            (371, "€"),
            (485, "119,50"),
            (517, "€"),
        ),
        L(
            1,
            343,
            (74, "DATUM"),
            (100, "TYP"),
            (160, "BESCHREIBUNG"),
            (373, "ZAHLUNGSEINGANGZAHLUNGSAUSGANG"),
            (501, "SALDO"),
        ),
        # card payment; the type word is glued to the shop name
        L(1, 358, (74, "03")),
        L(
            1,
            366,
            (74, "Nov."),
            (100, "KartentransaktionSHOP"),
            (189, "NAME"),
            (427, "30,50"),
            (448, "€"),
            (483, "69,50"),
            (515, "€"),
        ),
        L(1, 373, (74, "2026")),
        # incoming transfer; the description is centred around the balance line
        L(1, 476, (74, "05")),
        L(1, 480, (160, "Incoming"), (200, "transfer")),
        L(
            1,
            484,
            (74, "Nov."),
            (100, "Überweisung"),
            (373, "50,00"),
            (390, "€"),
            (483, "119,50"),
            (515, "€"),
        ),
        L(1, 487, (160, "from"), (185, "someone")),
        L(1, 491, (74, "2026")),
        L(1, 600, (74, "BARMITTELÜBERSICHT")),
    ]


def test_trade_republic() -> None:
    (st,) = trade_republic.parse(tr_lines())
    assert st.errors == []
    assert (st.account, st.period_start, st.period_end) == ("3000", date(2026, 11, 1), date(2026, 11, 30))
    got = [(b.booked, b.amount, b.kind, b.text) for b in st.bookings]
    assert got == [
        (date(2026, 11, 3), D("-30.50"), "Kartentransaktion", "SHOP NAME"),
        (date(2026, 11, 5), D("50.00"), "Überweisung", "Incoming transfer from someone"),
    ]


def test_trade_republic_overview_totals_must_match() -> None:
    (st,) = trade_republic.parse(amend(tr_lines(), (257, 234), "60,00"))  # overview "money in"
    assert any("overview" in e for e in st.errors)


# ---------------------------------------------------------------- easybank


def easybank_lines() -> list[Line]:
    return [
        L(1, 173, (355, "easybank.de")),
        L(1, 196, (355, "Produkt"), (388, "ID:"), (401, "1234567890")),
        L(1, 313, (75, "Abrechnungszeitraum:"), (185, "09.11.2026"), (232, "-"), (238, "07.12.2026")),
        L(2, 159, *words("Alter Saldo vom 8. November 2026", 188), (496, "100,00-")),
        L(
            2,
            197,
            (72, "27.11.2026"),
            (126, "28.11.2026"),
            (188, "SHOP"),
            (270, "CITY"),
            (420, "Visa"),
            (508, "25,00-"),
        ),
        L(2, 207, *words("ORIGINAL UMSATZ INR 2.500,00", 188)),
        L(2, 217, *words("WECHSELKURS 1 EUR = 100,000 INR", 188)),
        L(
            2,
            236,
            (72, "05.12.2026"),
            (126, "05.12.2026"),
            *words("Per Lastschrift dankend erhalten", 188),
            (508, "100,00+"),
        ),
        L(2, 246, (188, "MANDATE-REF")),
        L(2, 300, *words("Neuer Saldo am 7. Dezember 2026", 188), (496, "25,00-")),
    ]


def test_easybank() -> None:
    (st,) = easybank.parse(easybank_lines())
    assert st.errors == []
    assert (st.account, st.opening, st.closing) == ("7890", D("-100.00"), D("-25.00"))
    charge, payment = st.bookings
    assert (charge.amount, charge.text) == (D("-25.00"), "SHOP CITY")
    assert charge.extra["original_amount"] == "2.500,00" and charge.extra["rate_per_eur"] == "100,000"
    assert (payment.amount, payment.extra["reference"]) == (D("100.00"), "MANDATE-REF")


def test_easybank_misread_amount_is_reported() -> None:
    (st,) = easybank.parse(amend(easybank_lines(), (236, 508), "90,00+"))  # a payment misread
    assert st.errors


def test_icici_account_without_transactions_has_no_section() -> None:
    # ICICI leaves out the section of an account with no bookings that month; the summary still lists it
    lines = [ln for ln in icici_lines() if ln.page == 1 and ln.top < 526]
    nre, nro = icici.parse(lines)
    assert nre.errors == [] and nro.errors == []
    assert (nro.account, nro.bookings, nro.opening, nro.closing) == ("2222", [], D("1008.00"), D("1008.00"))
    assert "summary" in nro.note


# ---- complete output: every field of every statement and booking --------------------------
# The tests above check what matters most; these pin everything else (dates, kinds, balances per
# row, currency, period), so a change anywhere in a parser's output shows up (mutation testing
# found such changes going unnoticed).


def full(st: AccountStatement) -> tuple[object, ...]:
    head = (st.bank, st.account, st.account_type, st.currency, st.period_start, st.period_end)
    rows = [(b.booked, b.amount, b.balance, b.kind, b.text, b.extra) for b in st.bookings]
    return (*head, st.opening, st.closing, st.note, st.errors, rows)


def test_hdfc_complete_output() -> None:
    upi = {
        "upi_payee": "SHOPNAME", "upi_vpa": "*hop@payuaxis", "upi_ifsc": "UTIB001PAYU",
        "upi_ref": "123456789012", "upi_remark": "UPIIntent", "value_date": "2026-11-05",
    }  # fmt: skip
    text = (
        "UPI-SHOPNAME-*hop@payuaxis-UTIB001PAYU-123456789012-UPIIntent Value Dt 05/11/2026 Ref 123456789012"
    )
    (st,) = hdfc.parse(hdfc_lines())
    assert full(st) == (
        "HDFC", "1234", "savings", "INR", date(2026, 11, 1), date(2026, 11, 30),
        D("100000.00"), D("104750.00"), "", [],
        [
            (date(2026, 11, 5), D("-250.00"), D("99750.00"), "", text, upi),
            (date(2026, 11, 10), D("5000.00"), D("104750.00"), "", "NEFT CR-EMPLOYER", {}),
        ],
    )  # fmt: skip


def test_icici_complete_output() -> None:
    nre, nro = icici.parse(icici_lines())
    dec = (date(2025, 12, 1), date(2025, 12, 31))
    assert full(nre) == (
        "ICICI", "1111", "NRE", "INR", *dec, D("100000.00"), D("110000.00"), "", [],
        [
            (date(2025, 12, 11), D("-5000.00"), D("95000.00"), "NET BANKING",
             "BIL/BPAY/000000000001/FUND SOME FUND", {}),
            (date(2025, 12, 20), D("15000.00"), D("110000.00"), "REMITTANCE IN", "SRS/TEST", {}),
        ],
    )  # fmt: skip
    assert full(nro) == (
        "ICICI", "2222", "NRO", "INR", *dec, D("1000.00"), D("1008.00"), "", [],
        [
            (date(2025, 12, 31), D("10.00"), D("1010.00"), "", "INTEREST", {}),
            (date(2025, 12, 31), D("-2.00"), D("1008.00"), "", "TAX", {}),
        ],
    )  # fmt: skip


def test_axis_complete_output() -> None:
    (nre, nro), deposits = axis.parse_with_deposits(axis_lines())
    nov = (date(2026, 11, 1), date(2026, 11, 30))
    assert full(nre) == (
        "Axis", "1111", "NRE PRIME", "INR", *nov, D("100000.00"), D("90000.00"), "", [],
        [(date(2026, 11, 19), D("-10000.00"), D("90000.00"), "", "SID-TD/000000000001/ACCOUNTHOL DER", {})],
    )  # fmt: skip
    assert full(nro) == ("Axis", "2222", "NRO PRIME", "INR", *nov, D("500.00"), D("500.00"), "", [], [])
    assert [(d.account, d.kind, d.currency, d.principal, d.outstanding) for d in deposits] == [
        ("3333", "NERI", "INR", D("10000.00"), D("10000.00"))
    ]


def test_axis_debit_summary_balance_is_negative() -> None:
    # the NRO summary says 500.00 Dr (overdrawn) while the section closes at +500.00: must not pass
    lines = amend(axis_lines(), at=(116, 543), new="Dr")
    _, nro = axis.parse(lines)
    assert any("summary" in e for e in nro.errors)


def test_trade_republic_complete_output() -> None:
    (st,) = trade_republic.parse(tr_lines())
    assert full(st) == (
        "Trade Republic", "3000", "cash account", "EUR", date(2026, 11, 1), date(2026, 11, 30),
        D("100.00"), D("119.50"), "", [],
        [
            (date(2026, 11, 3), D("-30.50"), D("69.50"), "Kartentransaktion", "SHOP NAME", {}),
            (date(2026, 11, 5), D("50.00"), D("119.50"), "Überweisung", "Incoming transfer from someone", {}),
        ],
    )  # fmt: skip


def test_easybank_complete_output() -> None:
    charge = {
        "value_date": "28.11.2026", "card": "Visa", "original_currency": "INR",
        "original_amount": "2.500,00", "rate_per_eur": "100,000",
    }  # fmt: skip
    payment = {"value_date": "05.12.2026", "reference": "MANDATE-REF"}
    (st,) = easybank.parse(easybank_lines())
    assert full(st) == (
        "easybank", "7890", "Visa credit card", "EUR", date(2026, 11, 9), date(2026, 12, 7),
        D("-100.00"), D("-25.00"), "", [],
        [
            (date(2026, 11, 27), D("-25.00"), None, "Kreditkarte", "SHOP CITY", charge),
            (date(2026, 12, 5), D("100.00"), None, "Kreditkarte",
             "Per Lastschrift dankend erhalten", payment),
        ],
    )  # fmt: skip
