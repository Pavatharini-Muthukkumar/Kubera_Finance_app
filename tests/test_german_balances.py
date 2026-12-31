"""German statements: a file whose bookings cannot be proven complete is refused, never half-read."""

from __future__ import annotations

from collections.abc import Callable
from io import BytesIO
from pathlib import Path

import pytest
from pypdf import PdfWriter
from test_parsers_synthetic import L, easybank_lines

import kubera.extractors as extractors
from kubera.config import Config
from kubera.extractors import deutsche_bank, dkb, extract_file, n26, proven
from kubera.parsers import easybank
from kubera.parsers.common import StatementError
from kubera.pipeline import run

DKB = [
    "Deutsche Kreditbank AG Kontoauszug",
    "IBAN DE89 3704 0044 0532 0130 00",
    "Kontostand am 02.05.2025, Auszug Nr. 4 1.000,00",
    "03.05.2025 Lastschrift -54,90 Energie Nord Abschlag",
    "05.05.2025 Gutschrift 20,00 Holzbau Muster GmbH",
    "Kontostand am 05.06.2025 um 08:15 Uhr 965,10",
    "Der Kontostand kann Buchungen mit spaeterer Wertstellung enthalten",
]
N26 = [
    "N26 Bank GmbH  BIC: NTSBDEB1XXX",
    "Weinladen Nord 04.06.2025 -18,00€",
    "Buchladen Sued 05.06.2025 -12,00€",
    "Dein alter Kontostand +100,00€",
    "Dein neuer Kontostand +70,00€",
]
DB = [
    "Deutsche Bank Account statement",
    "1 1 3 DE89370400440532013000 EUR +1,500.00",
    "01-07- 01-07- SEPA Direct Debit Contract -1,234.56",
    "2025 1234 Fitness Nord",
    "03-07- 03-07- SEPA Credit Transfer 45.00",
    "2025 5678 Holzbau Muster GmbH",
    "EUR +310.44",
]
MODULES = {"dkb": dkb, "n26": n26, "db": deutsche_bank}
LINES = {"dkb": DKB, "n26": N26, "db": DB}


@pytest.fixture
def read(monkeypatch: pytest.MonkeyPatch, config: Config, tmp_path: Path) -> Callable[[str, list[str]], int]:
    """Read made-up lines as if they came from that bank's PDF; gives the number of bookings."""

    def go(bank: str, lines: list[str]) -> int:
        monkeypatch.setattr(proven, "extract", lambda *a: None)
        for module in (extractors, MODULES[bank]):
            monkeypatch.setattr(module, "read_pdf_lines", lambda *a, **k: lines)
        found = extract_file(tmp_path / f"{bank}.pdf", config)
        assert found is not None
        return len(found[0].transactions)

    return go


@pytest.mark.parametrize("bank", ["dkb", "n26", "db"])
def test_complete_statement_is_accepted(bank: str, read: Callable[[str, list[str]], int]) -> None:
    assert read(bank, LINES[bank]) == 2


@pytest.mark.parametrize(
    ("bank", "lost", "gap"), [("dkb", 3, "-54.90"), ("n26", 1, "-18.00"), ("db", 2, "-1234.56")]
)
def test_a_lost_booking_refuses_the_file_and_names_the_gap(
    bank: str, lost: int, gap: str, read: Callable[[str, list[str]], int]
) -> None:
    with pytest.raises(StatementError, match=f"do not add up.*1 bookings read, {gap} EUR missing"):
        read(bank, LINES[bank][:lost] + LINES[bank][lost + 1 :])


@pytest.mark.parametrize(
    ("bank", "balance"), [("dkb", 2), ("dkb", 5), ("n26", 3), ("n26", 4), ("db", 1), ("db", 6)]
)
def test_without_both_balances_nothing_is_taken(
    bank: str, balance: int, read: Callable[[str, list[str]], int]
) -> None:
    with pytest.raises(StatementError, match="no old and new balance found"):
        read(bank, LINES[bank][:balance] + LINES[bank][balance + 1 :])


def test_dkb_web_export_is_refused_with_a_hint(read: Callable[[str, list[str]], int]) -> None:
    web = ["Page 1 of 10", "DKB AG", "Date Payee EUR", "09.09.2024 Shop -10.00", "10.09.2024 Zinsen 1,00"]
    with pytest.raises(StatementError, match="monthly statement"):
        read("dkb", web)


def test_pdf_without_text_is_reported_and_the_run_goes_on(config: Config, tmp_path: Path) -> None:
    pdf, out = PdfWriter(), BytesIO()
    pdf.add_blank_page(200, 200)
    pdf.write(out)
    inbox = tmp_path / "in"
    inbox.mkdir()
    # stray bytes before the header, as in one real file
    (inbox / "Kontoauszug_scan.pdf").write_bytes(b'"\xd7\xa6' + out.getvalue())
    result = run(inbox, config)
    assert len(result.skipped) == 1 and "no readable text" in result.skipped[0]


def test_card_statement_from_before_the_renaming_is_the_same_account() -> None:
    lines = easybank_lines()
    old = [
        L(ln.page, ln.top, *((w.x0, w.text.replace("easybank.de", "Barclays Kreditkarte")) for w in ln.words))
        for ln in lines
    ]
    assert not any("easybank" in ln.text for ln in old)
    (before,), (after,) = easybank.parse(old), easybank.parse(lines)
    assert not before.errors and before.account == after.account and before.bank == after.bank
