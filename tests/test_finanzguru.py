"""The Finanzguru export, with made-up bookings."""

import pandas as pd
import pytest

from kubera.book import load_book
from kubera.extractors import extract_file, finanzguru
from kubera.pipeline import run
from kubera.privacy import is_private
from kubera.schema import EXCLUDED_PAIRS
from kubera.transform import harmonize

OWN = "DE89370400440532013000"
CARD = "4111111111111111"


def booking(**changes):
    row = {
        "Buchungstag": pd.Timestamp("2023-05-02"),
        "Referenzkonto": OWN,
        "Name Referenzkonto": "Main",
        "Betrag": -12.30,
        "Kontostand": 900.0,
        "Waehrung": "EUR",
        "Beguenstigter/Auftraggeber": "REWE Markt",
        "IBAN Beguenstigter/Auftraggeber": None,
        "Verwendungszweck": "Einkauf",
        "Analyse-Hauptkategorie": "Essen & Trinken",
        "Analyse-Unterkategorie": "Lebensmittel",
        "Analyse-Umbuchung": "nein",
        "Analyse-Umsatzart": "Kartenzahlung",
    }
    return row | changes


def read(config, *rows):
    found = finanzguru.parse_sheet(pd.DataFrame(rows), "export.xlsx", config)
    return harmonize([r.transactions for r in found], config)


def test_the_file_is_recognised_and_its_categories_are_translated_and_kept(tmp_path, config):
    pd.DataFrame([booking()]).to_excel(tmp_path / "export.xlsx", index=False)
    assert extract_file(tmp_path / "export.xlsx", config)[0].bank == "Finanzguru"
    row = run(tmp_path, config).transactions.iloc[0]
    assert (row["Main Category"], row["Subcategory"]) == ("Groceries", "Supermarket")
    assert row["Categorised By"] == "export"
    assert not row["needs_manual_input"]


def test_another_excel_file_is_not_taken_for_the_export(tmp_path):
    pd.DataFrame([{"Buchungstag": "x", "Betrag": 1}]).to_excel(tmp_path / "other.xlsx", index=False)
    assert not finanzguru.is_export(tmp_path / "other.xlsx")
    assert not finanzguru.is_export(tmp_path / "statement.pdf")


def test_each_account_is_separate_without_an_old_balance_or_a_full_card_number(config):
    rows = [booking(), booking(Referenzkonto=CARD)]
    found = finanzguru.parse_sheet(pd.DataFrame(rows), "export.xlsx", config)
    assert [r.account_iban for r in found] == [OWN, "card-1111"]
    assert all(r.balance is None for r in found)
    assert not any(CARD in str(v) for r in found for v in r.transactions.to_numpy().ravel())


def test_money_between_own_accounts_is_not_spending(config):
    table = read(
        config,
        booking(**{"Analyse-Umbuchung": "ja"}),
        booking(
            **{
                "Betrag": -400.0,
                "Analyse-Umbuchung": "ja",
                "Analyse-Hauptkategorie": "Sonstiges",
                "Analyse-Unterkategorie": "Kreditkartenabrechnung",
            }
        ),
    )
    assert set(table["Subcategory"]) == {"Self Transfer", "Credit Card Statement"}
    assert table["Excluded from Disposable Income"].all()


def test_unknown_stays_open_and_a_line_without_a_type_is_private(config):
    unknown = {"Analyse-Hauptkategorie": "Sonstiges", "Analyse-Unterkategorie": "Unkategorisiert"}
    table = read(
        config, booking(**unknown, **{"Analyse-Umsatzart": None, "Beguenstigter/Auftraggeber": "Ben Example"})
    )
    assert table["needs_manual_input"].all()
    assert table["Categorised By"].tolist() == [""]
    assert is_private(table).all()


def test_a_booking_that_is_also_in_a_bank_pdf_counts_once(config):
    export = finanzguru.parse_sheet(pd.DataFrame([booking(), booking(Betrag=-5.0)]), "export.xlsx", config)[
        0
    ].transactions
    pdf = export.iloc[[0]].assign(**{"Source File": "bank.pdf", "Payee": "REWE SAGT DANKE"})
    table = harmonize([export, pdf], config)
    assert sorted(table["Amount (€)"]) == [-12.30, -5.0]
    assert table.loc[table["Amount (€)"] == -12.30, "Source File"].tolist() == ["bank.pdf"]


@pytest.mark.parametrize("target", sorted(set(finanzguru.CATEGORY.values())))
def test_every_translation_names_a_main_and_a_sub_category(target):
    assert all(target)
    assert finanzguru.SELF in EXCLUDED_PAIRS


@pytest.mark.parametrize(
    ("shop", "given", "amount", "expected"),
    [
        ("Amazon Media EU", ("Finanzen", "Steuern"), -22.99, ("Leisure", "Subscription")),
        ("Stadt Musterstadt", ("Finanzen", "Steuern"), -58.0, ("Government", "Taxes")),
        (
            "Deutsche Bahn Connect",
            ("Mobilitaet", "Sharing / Gemietet"),
            -9.0,
            ("Mobility", "Shared Mobility"),
        ),
        ("EasyPark", ("Mobilitaet", "Auto"), -3.0, ("Car", "Parking")),
        ("Tiefgarage Nord", ("Mobilitaet", "Auto"), -3.0, ("Car", "Parking")),
        ("Deutsche Post", ("Mobilitaet", "Bus & Bahn"), -9.0, ("Shopping", "Other Shopping")),
        ("McFit", ("Freizeit", "Sport"), -20.0, ("Lifestyle", "Gym Membership")),
        ("N-Ergie", ("Wohnen", "Sonstiges Wohnen"), 102.0, ("Housing", "Electricity")),  # paid back
        ("PayPal", ("Einnahmen", "Sonstige Einnahmen"), -100.0, ("", "")),
        ("Example Bank", ("Finanzen", "Kredit"), -845.71, ("Banking", "Loan")),
        ("Aldi Sued", ("Sonstiges", "Bargeld"), -50.0, ("Banking", "Cash")),  # cash at the till: stays
        ("Yello Strom", ("Einnahmen", "Sonstige Einnahmen"), 40.0, ("Income", "Other Income")),
    ],
)
def test_clearly_wrong_or_vague_categories_are_corrected(config, tmp_path, shop, given, amount, expected):
    main, sub = given
    row = booking(
        **{
            "Beguenstigter/Auftraggeber": shop,
            "Betrag": amount,
            "Analyse-Hauptkategorie": main,
            "Analyse-Unterkategorie": sub,
        }
    )
    pd.DataFrame([row]).to_excel(tmp_path / "export.xlsx", index=False)
    found = run(tmp_path, config).transactions.iloc[0]
    assert (found["Main Category"], found["Subcategory"]) == expected


def test_the_old_name_of_a_loan_is_still_read(tmp_path, config):
    table = read(config, booking()).assign(**{"Main Category": "Banking", "Subcategory": "Credit"})
    table.to_csv(tmp_path / "transactions.csv", index=False)
    assert load_book(tmp_path, config)["Subcategory"].tolist() == ["Loan"]


def test_a_bank_transfer_to_a_person_is_no_ticket(config, tmp_path):
    ticket = {"Analyse-Hauptkategorie": "Mobilitaet", "Analyse-Unterkategorie": "Bus & Bahn"}
    paid = {**ticket, "Beguenstigter/Auftraggeber": "Ben Example", "Betrag": -900.0, "Verwendungszweck": ""}
    rows = [booking(**paid, **{"Analyse-Umsatzart": kind}) for kind in ("Ueberweisung", "Kartenzahlung")]
    pd.DataFrame(rows).to_excel(tmp_path / "export.xlsx", index=False)
    found = run(tmp_path, config).transactions.set_index("Transaction Type")["Subcategory"]
    assert found.to_dict() == {"Bank Transfer": "", "Card Payment": "Public Transport"}
