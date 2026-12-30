"""The balance-checked readers inside the pipeline: bank recognition, passwords, currency, privacy."""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from io import BytesIO
from pathlib import Path

import pandas as pd
import pytest
from pypdf import PdfWriter
from test_parsers_synthetic import axis_lines, easybank_lines, hdfc_lines, icici_lines, tr_lines

from kubera import cli, passwords, rules
from kubera.categorize import categorize, rule_agreement
from kubera.config import Config
from kubera.extractors import proven
from kubera.extractors.common import to_frame
from kubera.parsers.common import Line
from kubera.pipeline import run
from kubera.transform import harmonize
from kubera.upload import upload

READERS: list[tuple[str, Callable[[], list[Line]], str]] = [
    ("HDFC", hdfc_lines, "INR"),
    ("ICICI", icici_lines, "INR"),
    ("Axis", axis_lines, "INR"),
    ("Trade Republic", tr_lines, "EUR"),
    ("easybank", easybank_lines, "EUR"),
]


def pdf(password: str | None = None, owner: str | None = None) -> bytes:
    writer = PdfWriter()
    writer.add_blank_page(100, 100)
    if password is not None:
        writer.encrypt(password, owner_password=owner)
    out = BytesIO()
    writer.write(out)
    return out.getvalue()


@pytest.fixture
def inbox(tmp_path: Path) -> Path:
    folder = tmp_path / "in"
    folder.mkdir()
    return folder


def showing(monkeypatch: pytest.MonkeyPatch, lines: list[Line]) -> None:
    """Every PDF opened from now on contains these lines."""
    monkeypatch.setattr(proven, "read_lines", lambda _pdf: lines)


def spy(prompts: list[str]) -> Callable[[str], str]:
    def generate(prompt: str) -> str:
        prompts.append(prompt)
        ids = [int(m) for m in re.findall(r"^(\d+): ", prompt, flags=re.M)]
        return json.dumps([{"id": i, "main_category": "Shopping", "subcategory": "Household"} for i in ids])

    return generate


@pytest.mark.parametrize(("bank", "make", "currency"), READERS)
def test_each_bank_is_recognised_by_its_content(
    bank: str,
    make: Callable[[], list[Line]],
    currency: str,
    inbox: Path,
    config: Config,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    showing(monkeypatch, make())
    (inbox / "statement.pdf").write_bytes(pdf())
    result = run(inbox, config)
    mine, other = result.transactions, result.transactions_inr
    accounts, other_accounts = result.accounts, result.accounts_inr
    if currency == "INR":
        mine, other, accounts, other_accounts = other, mine, other_accounts, accounts
    assert result.skipped == []
    assert set(accounts["bank"]) == {bank} and len(mine) > 0
    assert set(mine["Currency"]) == {currency}
    assert len(other) == 0 and len(other_accounts) == 0


def test_a_statement_that_does_not_add_up_is_refused_whole(
    inbox: Path, config: Config, monkeypatch: pytest.MonkeyPatch
) -> None:
    from test_parsers_synthetic import _icici_wrong_summary

    showing(monkeypatch, _icici_wrong_summary())
    (inbox / "a.pdf").write_bytes(pdf())
    result = run(inbox, config)
    assert len(result.transactions_inr) == 0 and len(result.accounts_inr) == 0
    assert "do not add up" in result.skipped[0]


def test_locked_pdf_opens_with_the_typed_password(
    inbox: Path, config: Config, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    showing(monkeypatch, hdfc_lines())
    (inbox / "a.pdf").write_bytes(pdf("TEST0101"))
    (inbox / "b.pdf").write_bytes(pdf("TEST0101"))
    typed = iter(["", "wrong", "TEST0101"])  # a stray Enter does not skip; the second file is not asked
    monkeypatch.setattr(passwords.getpass, "getpass", lambda _prompt: next(typed))
    result = run(inbox, config, ask_password=passwords.PasswordPrompt())
    assert result.skipped == [] and len(result.transactions_inr) > 0
    assert "TEST0101" not in capsys.readouterr().out


@pytest.mark.parametrize("answers", [["", ""], ["no", "no", "no"]])
def test_locked_pdf_without_a_working_password_is_skipped(
    answers: list[str], inbox: Path, config: Config, monkeypatch: pytest.MonkeyPatch
) -> None:
    (inbox / "a.pdf").write_bytes(pdf("TEST0101"))
    typed = iter(answers)
    monkeypatch.setattr(passwords.getpass, "getpass", lambda _prompt: next(typed))
    assert "locked" in run(inbox, config, ask_password=passwords.PasswordPrompt()).skipped[0]
    assert "locked" in run(inbox, config).skipped[0]  # a scheduled run: nobody to ask


def test_pdf_locked_only_against_editing_needs_no_password(
    inbox: Path, config: Config, monkeypatch: pytest.MonkeyPatch
) -> None:
    showing(monkeypatch, hdfc_lines())
    (inbox / "a.pdf").write_bytes(pdf("", owner="TEST0101"))
    assert run(inbox, config).skipped == []


def private_rows(config: Config) -> pd.DataFrame:
    def frame(rows: list[dict[str, object]], account: str) -> pd.DataFrame:
        base = {"Booking Date": "2026-11-05", "Amount (€)": -500.0}
        return to_frame([{**base, **r} for r in rows], iban=account, account_name=account, source=account)

    return harmonize(
        [
            frame(
                [
                    {"Payee": "PRIYA EXAMPLE", "Currency": "INR", "Transaction Type": "UPI"},
                    {"Payee": "IMPS RAVI EXAMPLE", "Currency": "INR", "Transaction Type": "Other"},
                    {"Payee": "ZEPTO", "Currency": "INR", "Transaction Type": "UPI"},
                ],
                "HDFC-1111",
            ),
            frame(
                [
                    {"Payee": "Outgoing transfer for Anna Example", "Transaction Type": "Private Transfer"},
                    {"Payee": "Fahrradladen Meier", "Transaction Type": "Card Payment"},
                ],
                "TR-2222",
            ),
        ],
        config,
    )


def test_names_of_people_never_reach_gemini(config: Config) -> None:
    prompts: list[str] = []
    out = categorize(private_rows(config), config, spy(prompts)).set_index("Payee")
    assert len(prompts) == 1 and "Fahrradladen Meier" in prompts[0]
    assert "EXAMPLE" not in prompts[0].upper()
    assert out["Categorised By"].to_dict() == {
        "PRIYA EXAMPLE": "",
        "IMPS RAVI EXAMPLE": "",
        "ZEPTO": "rule",
        "Outgoing transfer for Anna Example": "",
        "Fahrradladen Meier": "gemini",
    }


def test_rule_audit_leaves_private_rows_out(config: Config) -> None:
    df = private_rows(config)
    df["Categorised By"] = "rule"
    prompts: list[str] = []
    df = df[df["Payee"] != "Fahrradladen Meier"]
    assert rule_agreement(df, config, spy(prompts)).empty and prompts == []


def test_rupee_accounts_have_their_own_rules() -> None:
    assert rules.match("Norma Example") == ("Groceries", "Supermarket")  # the German supermarket
    assert rules.match("Norma Example", "INR") is None  # in India, a person
    assert rules.match("Uber India Systems", "INR") == ("Mobility", "Taxi")


def test_rupees_are_never_uploaded_as_euros(config: Config) -> None:
    with pytest.raises(ValueError, match="rupee"):
        upload(private_rows(config), pd.DataFrame(), sb=object())


def test_command_line_writes_rupees_to_their_own_files(
    inbox: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.chdir(inbox.parent)
    monkeypatch.setenv("KUBERA_STATE_DIR", ".state")
    showing(monkeypatch, hdfc_lines())
    (inbox / "a.pdf").write_bytes(pdf())
    assert cli.main(["run", "--input", "in", "--out", "out", "--no-llm"]) == 0
    euros = pd.read_csv("out/transactions.csv")
    rupees = pd.read_csv("out/transactions_inr.csv")
    assert len(euros) == 0 and len(rupees) > 0
    assert "Amount (₹)" in rupees and "Amount (€)" not in rupees
    assert Path("out/accounts_inr.csv").exists()
    assert "rupee transactions, kept apart" in capsys.readouterr().out


@pytest.mark.parametrize(
    ("note", "category"),
    [
        ("cab", ("Mobility", "Taxi")),
        ("Cab to airport", ("Mobility", "Taxi")),
        ("RESTAURANT", ("Dining Out", "Restaurant")),
        ("dinner then cab", ("Dining Out", "Restaurant")),  # the first known word counts
        ("vegetables", ("Groceries", "Supermarket")),
        ("UPI", None),  # what the statement prints when there is no note
        ("UPIIntent", None),
        ("Pay via Razorpay", None),
        ("auto pay", None),  # a standing payment, not an auto rickshaw
        ("cabinet", None),
        ("", None),
    ],
)
def test_category_from_the_owners_note(note: str, category: tuple[str, str] | None) -> None:
    assert rules.from_note(note) == category


def test_note_decides_upi_spending_and_outranks_the_shop_rule(config: Config) -> None:
    base = {"Booking Date": "2026-11-05", "Currency": "INR", "Transaction Type": "UPI"}
    rows: list[dict[str, object]] = [
        {**base, "Amount (€)": -180.0, "Payee": "DRIVER ONE", "Purpose": "cab"},
        {**base, "Amount (€)": -220.0, "Payee": "DRIVER TWO", "Purpose": "cab home"},
        {**base, "Amount (€)": -90.0, "Payee": "ZEPTO", "Purpose": "medicine"},
        {**base, "Amount (€)": 500.0, "Payee": "FRIEND", "Purpose": "dinner"},  # money in: not spending
        {**base, "Amount (€)": -50.0, "Payee": "STRANGER", "Purpose": "UPI"},
    ]
    out = categorize(harmonize([to_frame(rows, iban="H", account_name="H", source="a")], config), config)
    assert out[out["Subcategory"] == "Taxi"]["Amount (€)"].sum() == -400.0
    assert out.set_index("Payee")["Categorised By"].to_dict() == {
        "DRIVER ONE": "note",
        "DRIVER TWO": "note",
        "ZEPTO": "note",
        "FRIEND": "",
        "STRANGER": "",
    }


def test_note_in_an_hdfc_narration_is_read() -> None:
    from kubera.parsers.upi import split_hdfc_upi

    text = (
        "UPI-DRIVER ONE-**river@okaxis-UTIB0000001-123456789012-cab to office"
        " Value Dt 05/11/2026 Ref 123456789012"
    )
    fields = split_hdfc_upi(text)
    assert fields is not None and rules.from_note(fields.remark) == ("Mobility", "Taxi")


@pytest.mark.parametrize(
    ("text", "payee"),
    [
        ("MPS/DEMO CLINIC/612345678901/123456/DEMOCITY", "DEMO CLINIC"),
        ("MPS/DEMO GR FL /612345678901/123456/DEMOCITY", "DEMO GR FL"),
        ("IPS/SHOP 24/612345678901/202611051234/DEMOCITY", "SHOP 24"),
        ("MOB IMPS/ 612345678901/ RAVI EXAMPLE", "MOB IMPS/ / RAVI EXAMPLE"),
        ("123456789012: Int.Pd: 01- 07- 2026 to 30- 09- 2026", ": Int.Pd: to"),
        ("612345678901", "612345678901"),  # nothing else to go by
    ],
)
def test_payee_stays_the_same_when_only_the_reference_changes(text: str, payee: str) -> None:
    assert proven.payee_of(text) == payee
    assert proven.payee_of(text.replace("612345678901", "698765432109")) in (payee, "698765432109")


@pytest.mark.parametrize(
    ("text", "category"),
    [
        ("123456789012:WTax.Pd:01-07-2026to 30-09-2026", ("Government", "Taxes")),
        ("123456789012: Int.Pd: 01- 07- 2026 to 30- 09- 2026", ("Income", "Other Income")),
        ("MPS/DEMO CLINIC/1/2/DEMOCITY", ("Health", "Doctor")),
        ("MPS/A B EYE CEN/1/2/DEMOCITY", ("Health", "Doctor")),
        ("MPS/METRO BRAND/1/2/DEMOCITY", ("Shopping", "Clothing")),
        ("MPS/EXAMPLE STO/1/2/DEMOCITY", None),  # sells everything: the owner decides
        ("NFS/ CASH WDL/ 1/ X", None),  # nobody knows what cash was spent on
    ],
)
def test_icici_booking_texts(text: str, category: tuple[str, str] | None) -> None:
    assert rules.match(text, "INR") == category


def test_a_shop_answered_once_is_known_next_month(config: Config) -> None:
    from kubera.answers import Answers

    Answers(config).learn("names", "EXAMPLE STO", ("Shopping", "Household"))
    df = harmonize(
        [
            to_frame(
                [
                    {
                        "Booking Date": f"2026-{m}-05",
                        "Amount (€)": -900.0,
                        "Payee": proven.payee_of(f"MPS/EXAMPLE STO/6123456789{m}/1234{m}/DEMOCITY"),
                        "Currency": "INR",
                    }
                    for m in (10, 11)
                ],
                iban="ICICI-1",
                account_name="ICICI",
                source="a",
            )
        ],
        config,
    )
    assert set(categorize(df, config)["Categorised By"]) == {"you"}


@pytest.mark.parametrize(
    ("text", "payee", "note"),
    [
        ("MMT/IMPS/612345678901/Family/RAVIEXAMPL/ABCD0001234/chgRs5.00GSTRs0.90", "RAVIEXAMPL", "Family"),
        ("MMT/IMPS/612345678901/RAVIEXAMPL/ABCD000123 4/chgRs15.00GSTRs2.70", "RAVIEXAMPL", ""),
        ("Ravi MMT/IMPS/612345678901/Ravi /ABCD0001234/chgRs5.00", "Ravi", ""),
    ],
)
def test_icici_transfer_gives_name_and_note(text: str, payee: str, note: str) -> None:
    from datetime import date
    from decimal import Decimal

    from kubera.parsers.common import Booking

    row = proven._row(Booking(date(2026, 11, 5), text, Decimal("-500")), "INR")
    assert (row["Payee"], row["Purpose"], row["Transaction Type"]) == (payee, note, "IMPS")


@pytest.mark.parametrize(
    ("text", "category"),
    [
        ("INT ON SB AC [1234.00] TAX[385.00]", ("Income", "Other Income")),
        ("Interest paid till 30-JUN-2026", ("Income", "Other Income")),
        ("DR CARD CHARGES GST ANNUAL 1234XXXXXXXX5678", ("Banking", "Bank Fees")),
        ("AMC PINS CHARGES FY 2026+GST", ("Banking", "Bank Fees")),
        ("RAVI INTERESTING CHARGES", None),
    ],
)
def test_interest_and_charges(text: str, category: tuple[str, str] | None) -> None:
    assert rules.match(text, "INR") == category
