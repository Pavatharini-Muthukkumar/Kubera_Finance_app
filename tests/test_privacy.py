"""Names of people in German transfers stay on this computer, with as few questions as possible."""

from __future__ import annotations

import json
import re

import pandas as pd
import pytest
from test_proven import spy

from kubera import rules
from kubera.answers import Answers, questions, title
from kubera.categorize import categorize, waiting_for_model
from kubera.config import Config
from kubera.extractors import deutsche_bank, dkb, n26
from kubera.extractors.common import to_frame
from kubera.privacy import is_organisation, is_private, organisation_name, shop_text
from kubera.transform import harmonize

DKB = [
    "Deutsche Kreditbank AG Kontoauszug",
    "IBAN DE89 3704 0044 0532 0130 00",
    "02.05.2025 Überweisung -50,00 Anna Example Ausflug Mai",
    "IBAN DE44500105175407324931",
    "03.05.2025 Lastschrift -54,90 Energie Nord Abschlag",
    "05.05.2025 Gutschrift 20,00 Ben Example Danke",
    "06.05.2025 Überweisung -80,00 Holzbau Muster GmbH Kleinteile",
    "07.05.2025 Kartenzahlung -12,30 Buchladen am Markt",
    "08.05.2025 Dauerauftrag -700,00 Carla Example Miete",
    "09.06.2025 Überweisung -30,00 Anna Example Tierarzt",
    "IBAN DE44500105175407324931",
]
N26 = [
    "N26 Bank GmbH  BIC: NTSBDEB1XXX",
    "Dora Example 03.06.2025 -25,00€",
    "IBAN: DE12 5001 0517 0000 0000 01",
    "Geburtstagskarte",
    "Finn Example 04.06.2025 -15,00€",
    "MoneyBeam",
    "Gustav Example 04.06.2025 -40,00€",
    "IBAN: AT61 1904 3002 3457 3201",
    "Hanna Example 04.06.2025 +12,00€",
    "Weinladen Nord 04.06.2025 -18,00€",
    "IBAN: DE89 3704 0044 0532 0130 00 BIC: NTSBDEB1XXX",
]
DB = [
    "Deutsche Bank Account statement IBAN DE89 3704 0044 0532 0130 00",
    "01-07- 01-07- SEPA Direct Debit Contract -30.00",
    "2025 1234 Fitness Nord",
    "03-07- 03-07- SEPA Credit Transfer 45.00",
    "2025 5678 Emil Example Refund",
]


def book(config: Config) -> pd.DataFrame:
    return harmonize(
        [
            dkb.parse_lines(DKB, "dkb.pdf", config).transactions,
            n26.parse_lines(N26, "n26.pdf", config).transactions,
            deutsche_bank.parse_lines(DB, "db.pdf", config).transactions,
        ],
        config,
    )


def test_no_persons_name_reaches_gemini_and_businesses_still_do(config: Config) -> None:
    prompts: list[str] = []
    categorize(book(config), config, spy(prompts))
    sent = "\n".join(prompts)
    assert "Example" not in sent
    for business in ("Energie Nord", "Holzbau Muster GmbH", "Buchladen", "Weinladen Nord", "Fitness Nord"):
        assert business in sent


def test_few_questions_one_per_person_and_none_for_a_clear_word(config: Config) -> None:
    out = categorize(book(config), config, spy([]))
    asked = [(title(k, key, g), len(g)) for k, key, g in questions(out)]
    # rent and the birthday card are clear from the purpose; Anna is one question for two transfers
    assert sorted(n for _, n in asked) == [1, 1, 1, 1, 1, 2]
    assert out.set_index("Payee").at["Carla Example Miete", "Subcategory"] == "Rent"
    assert out.set_index("Payee").at["Dora Example", "Categorised By"] == "note"
    assert not any(name.upper().startswith("DE") for name, _ in asked)


def test_a_person_is_remembered_by_account_although_dkb_changes_the_name(config: Config) -> None:
    out = categorize(book(config), config)
    anna = next(key for k, key, g in questions(out) if len(g) == 2)
    Answers(config).learn("names", anna, ("Leisure", "Travel"))
    again = categorize(book(config), config)
    rows = again[again["Payee"].str.startswith("Anna")]
    assert rows["Subcategory"].tolist() == ["Travel", "Travel"]


@pytest.mark.parametrize(
    ("payee", "organisation"),
    [
        ("Holzbau Muster GmbH", True),
        ("Sportverein Muster e.V.", True),
        ("Stadtwerke Musterstadt", True),
        ("MusterGmbH", True),  # Deutsche Bank prints no spaces
        ("M-USTER Aktiengesellschaft", True),
        ("FINANZKASSEMUSTERSTADT-SUED", True),
        ("Staatsoberkasse Musterland in Musterstadt", True),
        ("Finanzamt Musterstadt", True),
        ("Anna Example", False),
        ("Anna Example Kita Mai", False),  # DKB: the purpose follows the name
        ("Anna Example Rechnung von Holzbau Muster GmbH", False),
        ("Agnes Example", False),  # "ag" only as a word of its own
        ("", False),
    ],
)
def test_organisation(payee: str, organisation: bool) -> None:
    assert is_organisation(payee) is organisation


@pytest.mark.parametrize(
    ("payee", "name"),
    [
        ("Holzbau Muster GmbH - Anna Example Miete", "Holzbau Muster GmbH"),
        ("Bundeskasse Musterstadt 123 - Anna Example", "Bundeskasse Musterstadt"),
        ("Stadtwerke - Anna", "Stadtwerke"),
        ("MusterGmbH", "MusterGmbH"),
    ],
)
def test_only_the_organisations_name_is_sent(payee: str, name: str) -> None:
    assert organisation_name(payee) == name


def test_owner_name_is_removed_from_what_gemini_reads(config: Config) -> None:
    lines = [
        *DKB[:2],
        "03.05.2025 Lastschrift -54,90 Energie Nord Vertrag Jane Doe",
        "04.05.2025 Überweisung -10,00 Bundeskasse Musterstadt 123 - Jane Doe",
    ]
    prompts: list[str] = []
    df = harmonize([dkb.parse_lines(lines, "a", config).transactions], config)
    out = categorize(df, config, spy(prompts))
    assert "Energie Nord" in prompts[0] and "Bundeskasse Musterstadt" in prompts[0]
    assert "Doe" not in prompts[0]
    assert set(out["Categorised By"]) == {"gemini"}  # both are bills, not transfers to oneself


def test_own_name_without_a_space_is_a_self_transfer(config: Config) -> None:
    lines = [
        DB[0],
        "03-07- 03-07- SEPA Credit Transfer 45.00",
        "2025 5678 DoeJane",
    ]
    df = harmonize([deutsche_bank.parse_lines(lines, "a", config).transactions], config)
    assert df["Subcategory"].tolist() == ["Self Transfer"]


def test_empty_table(config: Config) -> None:
    assert is_private(book(config).iloc[:0]).empty


COMPANY = [
    *DKB[:2],
    "03.05.2025 Überweisung -80,00 Holzbau Muster GmbH Regal",
    "04.05.2025 Gutschrift 120,00 Holzbau Muster GmbH Erstattung Reisekosten",
    "05.05.2025 Gutschrift 40,00 Holzbau Muster GmbH Danke",
    "06.05.2025 Überweisung -15,00 Holzbau Muster GmbH Kleinteile",
    "08.05.2025 Gutschrift 90,00 FINANZKASSEMUSTERSTADT",
    "07.05.2025 Überweisung -20,00 Regal Muster GmbH Kleinteile",
]


def company_book(config: Config) -> pd.DataFrame:
    return harmonize([dkb.parse_lines(COMPANY, "a", config).transactions], config)


def test_clear_purpose_of_a_company_transfer_is_read_here(config: Config) -> None:
    prompts: list[str] = []
    out = categorize(company_book(config), config, spy(prompts)).set_index("Amount (€)")
    assert out.at[-80.0, "Subcategory"] == "Furniture" and out.at[-80.0, "Categorised By"] == "note"
    assert out.at[120.0, "Subcategory"] == "Refunds" and out.at[120.0, "Categorised By"] == "note"
    assert out.at[90.0, "Subcategory"] == "Taxes"
    assert out.at[40.0, "needs_manual_input"]  # why it paid is not in its name: ask, never guess
    assert out.at[-15.0, "Categorised By"] == "gemini"
    assert out.at[-20.0, "Categorised By"] == "gemini"  # "Regal" in the company's own name proves nothing
    for word in ("Erstattung", "Danke", "Kleinteile"):
        assert word not in prompts[0]


def test_answer_for_money_from_a_company_does_not_touch_what_is_bought_there(config: Config) -> None:
    lines = [
        *DKB[:2],
        "05.05.2025 Gutschrift 40,00 Holzbau Muster GmbH",
        "06.05.2025 Überweisung -15,00 Holzbau Muster GmbH",
    ]
    df = harmonize([dkb.parse_lines(lines, "a", config).transactions], config)
    out = categorize(df, config)
    keys = {float(g["Amount (€)"].iloc[0]): key for _, key, g in questions(out)}
    Answers(config).learn("names", keys[40.0], ("Income", "Other Income"))
    again = categorize(df, config).set_index("Amount (€)")
    assert again.at[40.0, "Subcategory"] == "Other Income"
    assert again.at[-15.0, "needs_manual_input"]


def rupees(kind: str, payee: str, amount: float = -500.0, note: str = "") -> dict[str, object]:
    row = {"Booking Date": "2026-07-24", "Amount (€)": amount, "Payee": payee, "IBAN": "", "Purpose": note}
    return row | {"Currency": "INR", "Transaction Type": kind}


def test_of_rupee_payments_only_shops_and_companies_are_sent(config: Config) -> None:
    rows = [
        rupees("DEBIT CARD", "LAMP CORNER", note="for Anna Example"),
        rupees("Other", "BIL/ONL/000123456/National A/EXAMPLE AIRLINES_CICI"),
        rupees("UPI", "GREEN HOTEL", note="with Ben Example"),
        rupees("UPI", "ANNA EXAMPLE"),
        rupees("UPI", "ANNA HOTELWALA"),
        rupees("IMPS", "MMT/IMPS/123456/Ben Example"),
        rupees("DEBIT CARD", "REFUND SHOP", 500.0),
        rupees("Other", "SID-TD/ /JANE DOE"),
    ]
    df = harmonize([to_frame(rows, iban="H", account_name="H", source="a")], config)
    prompts: list[str] = []
    categorize(df, config, spy(prompts))
    sent = [line.split(": ", 1)[1] for line in "\n".join(prompts).split("\n") if re.match(r"\d+: ", line)]
    assert sorted(sent) == ["EXAMPLE AIRLINES CICI (India)", "GREEN HOTEL (India)", "LAMP CORNER (India)"]


def test_what_waits_for_gemini_is_exactly_what_is_sent(config: Config) -> None:
    config.state_dir.mkdir(parents=True, exist_ok=True)
    df = categorize(book(config), config)
    waiting, prompts = waiting_for_model(df, config), []
    categorize(df, config, spy(prompts))
    sent = [line.split(": ", 1)[1] for line in "\n".join(prompts).split("\n") if re.match(r"\d+: ", line)]
    assert waiting and sorted(sent) == waiting


def test_the_owner_can_allow_names_but_never_for_upi(config: Config) -> None:
    config.send_names = True
    rows = [
        rupees("UPI", "ANNA EXAMPLE", note="lamp"),
        rupees("IMPS", "MMT/IMPS/123456/Ben Example", note="school book"),
        rupees("Other", "NEFT/Carla Example", 900.0),
    ]
    india = harmonize([to_frame(rows, iban="H", account_name="H", source="a")], config)
    prompts: list[str] = []
    for df in (book(config), company_book(config), india):
        categorize(df, config, spy(prompts))
    sent = "\n".join(prompts)
    assert "Anna Example Tierarzt" in sent and "MMT IMPS Ben Example school book (India)" in sent
    assert "Carla Example (India) (money received)" in sent
    assert "Holzbau Muster GmbH Danke (money received)" in sent
    assert "ANNA EXAMPLE" not in sent and "lamp" not in sent
    assert not re.search(r"\d{4}", sent)


def test_money_that_went_out_is_never_income(config: Config) -> None:
    def generate(prompt: str) -> str:
        return json.dumps([{"id": i, "main_category": "Income", "subcategory": "Salary"} for i in range(20)])

    config.send_names = True
    out = categorize(book(config), config, generate)
    salary = out[out["Main Category"] == "Income"]
    assert len(salary) and (salary["Amount (€)"] > 0).all()
    assert waiting_for_model(out, config) == []  # refused, but not offered to Gemini again and again


@pytest.mark.parametrize(
    ("text", "currency", "category"),
    [
        ("Verfügung Geldautomat Muster", "EUR", ("Banking", "Cash")),
        ("NFS CASH WDL MUSTER", "INR", ("Banking", "Cash")),
        ("BIL ONL AIRINDIA_X", "INR", ("Leisure", "Travel")),
        ("MALABAR GOL", "INR", ("Shopping", "Other Shopping")),
        ("SID-TD/ /JANE DOE", "INR", ("Savings", "Savings Account")),
    ],
)
def test_clear_words_need_no_model(text: str, currency: str, category: tuple[str, str]) -> None:
    assert rules.match(text, currency) == category


def test_gemini_cannot_make_a_payment_vanish_as_self_transfer(config: Config) -> None:
    def generate(prompt: str) -> str:
        return json.dumps(
            [{"id": i, "main_category": "Banking", "subcategory": "Self Transfer"} for i in range(9)]
        )

    out = categorize(book(config), config, generate)
    assert "Self Transfer" not in set(out["Subcategory"])


def test_numbers_and_a_page_footer_are_not_sent() -> None:
    text = "Gas Nord AG Kd. 342985-34 RG-Nr.F25005621764 Abschlag Gläubiger-ID: DE38ZZZ Girokonto 1076379302"
    assert shop_text(text) == "Gas Nord AG Kd. Abschlag"
    assert shop_text("NordGmbH 02-12- 02-12- Lastschrift 03.12.25 Abo 7") == "NordGmbH Lastschrift Abo 7"
    assert len(shop_text("word " * 100)) <= 100
