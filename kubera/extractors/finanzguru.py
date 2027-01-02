"""The Excel export of the Finanzguru app: several accounts in one sheet, already with categories.

Its categories are translated into Kubera's and kept. What it did not know stays open, and the usual privacy
rules decide whether Gemini may see it. A line without a clear type counts as private.
"""

from __future__ import annotations

import re
from pathlib import Path

import pandas as pd

from kubera import rules
from kubera.config import Config
from kubera.extractors.common import ExtractResult, to_frame
from kubera.privacy import is_organisation
from kubera.schema import EXCLUDED_PAIRS, PRIVATE_TRANSFER

BANK = "Finanzguru"
DECIDED_BY = "export"
_NEEDED = {
    "Buchungstag",
    "Referenzkonto",
    "Betrag",
    "Waehrung",
    "Beguenstigter/Auftraggeber",
    "Analyse-Hauptkategorie",
    "Analyse-Unterkategorie",
    "Analyse-Umbuchung",
}
_NUMBERS = {"Buchungstag", "Betrag", "Kontostand"}
_TYPES = {
    "SEPA-Lastschrift": "SEPA Direct Debit",
    "Ueberweisung": "Bank Transfer",
    "Kartenzahlung": "Card Payment",
    "Barentnahme": "Cash Withdrawal",
    "Dauerauftrag": "Standing Order",
    "Zinsen/Entgelt": "Interest/Fee",
}
SELF = ("Banking", "Self Transfer")
# (main, sub) in the export -> Kubera. "Other ..." is not in the fixed table, so Gemini can never choose it.
CATEGORY = {
    ("Drogerie", "Drogerie"): ("Groceries", "Drugstore"),
    ("Einnahmen", "Elterngeld"): ("Income", "Social Benefits"),
    ("Einnahmen", "Kindergeld"): ("Income", "Child Benefit"),
    ("Einnahmen", "Leistungen der Bundesagentur fuer Arbeit"): ("Income", "Social Benefits"),
    ("Einnahmen", "Lohn / Gehalt"): ("Income", "Salary"),
    ("Einnahmen", "Mieteinnahmen"): ("Income", "Other Income"),
    ("Einnahmen", "Sonstige Einnahmen"): ("Income", "Other Income"),
    ("Essen & Trinken", "Lebensmittel"): ("Groceries", "Supermarket"),
    ("Essen & Trinken", "Lieferservice"): ("Dining Out", "Delivery"),
    ("Essen & Trinken", "Restaurants"): ("Dining Out", "Restaurant"),
    ("Finanzen", "Bankgebuehren"): ("Banking", "Bank Fees"),
    ("Finanzen", "Kredit"): ("Banking", "Loan"),
    ("Finanzen", "Sonstige Finanzausgaben"): ("Banking", "Other Finance"),
    ("Finanzen", "Steuern"): ("Government", "Taxes"),
    ("Freizeit", "Buecher & Zeitungen"): ("Shopping", "Other Shopping"),
    ("Freizeit", "In-App-Kaeufe"): ("Leisure", "Games"),
    ("Freizeit", "Kino"): ("Leisure", "Cinema"),
    ("Freizeit", "Serien & Filme"): ("Leisure", "Subscription"),
    ("Freizeit", "Sonstige Freizeitausgaben"): ("Leisure", "Other Leisure"),
    ("Freizeit", "Sport"): ("Leisure", "Sports"),
    ("Freizeit", "Urlaub"): ("Leisure", "Travel"),
    ("Freizeit", "Veranstaltungen"): ("Leisure", "Other Leisure"),
    ("Gesundheit", "Aerztliche Behandlung"): ("Health", "Doctor"),
    ("Gesundheit", "Apotheke"): ("Health", "Pharmacy"),
    ("Gesundheit", "Sonstige Gesundheitsausgaben"): ("Health", "Other Health"),
    ("Kinder", "Sonstige Kinderausgaben"): ("Baby", "Other Baby"),
    ("Lifestyle", "Bekleidung"): ("Shopping", "Clothing"),
    ("Lifestyle", "Bildung"): ("Lifestyle", "Education"),
    ("Lifestyle", "Elektrohandel"): ("Shopping", "Electronics"),
    ("Lifestyle", "Friseur"): ("Lifestyle", "Hairdresser"),
    ("Lifestyle", "Mobilfunk"): ("Lifestyle", "Mobile"),
    ("Lifestyle", "Shopping"): ("Shopping", "Other Shopping"),
    ("Lifestyle", "Sonstiger Lifestyle"): ("Lifestyle", "Other Lifestyle"),
    ("Mobilitaet", "Auto"): ("Car", "Maintenance"),
    ("Mobilitaet", "Bus & Bahn"): ("Mobility", "Public Transport"),
    ("Mobilitaet", "Fahrrad"): ("Mobility", "Bicycle"),
    ("Mobilitaet", "Sharing / Gemietet"): ("Mobility", "Shared Mobility"),
    ("Mobilitaet", "Tanken"): ("Car", "Fuel"),
    ("Mobilitaet", "Taxi"): ("Mobility", "Taxi"),
    ("Sonstiges", "Bargeld"): ("Banking", "Cash"),
    ("Sonstiges", "Cash spent"): ("Banking", "Cash"),
    ("Sonstiges", "Kreditkartenabrechnung"): ("Banking", "Credit Card Statement"),
    ("Sonstiges", "Self_transfer"): SELF,
    ("Sparen", "Kapitalanlage"): ("Savings", "Investments"),
    ("Sparen", "Sparen"): ("Savings", "Savings Account"),
    ("Versicherungen", "Gesetzliche Krankenversicherung"): ("Health", "Health Insurance"),
    ("Versicherungen", "Haftpflichtversicherung"): ("Insurance", "Liability"),
    ("Versicherungen", "KFZ-Versicherung"): ("Car", "Car Insurance"),
    ("Versicherungen", "Private Krankenversicherung"): ("Health", "Private Insurance"),
    ("Wohnen", "Bauen / Renovieren"): ("Housing", "Renovation"),
    ("Wohnen", "Einrichtung"): ("Housing", "Furniture"),
    ("Wohnen", "Gas"): ("Housing", "Gas"),
    ("Wohnen", "Internet & Telefon"): ("Housing", "Internet & Phone"),
    ("Wohnen", "Miete"): ("Housing", "Rent"),
    ("Wohnen", "Rundfunkgebuehren"): ("Housing", "Broadcast Fee (GEZ)"),
    ("Wohnen", "Sonstiges Wohnen"): ("Housing", "Other Housing"),
    ("Wohnen", "Strom"): ("Housing", "Electricity"),
}

# Shops the app files under the wrong main category.
_ALWAYS = [
    (re.compile(r"\bdeutsche ?post\b", re.I), ("Shopping", "Other Shopping")),
    (re.compile(r"\bmcfit\b", re.I), ("Lifestyle", "Gym Membership")),
    (re.compile(r"\bamazon (media|instant video)\b", re.I), ("Leisure", "Subscription")),
]


def is_export(path: Path) -> bool:
    if path.suffix.lower() not in (".xlsx", ".xls"):
        return False
    return set(pd.read_excel(path, nrows=0).columns) >= _NEEDED


def extract(path: Path, config: Config) -> list[ExtractResult]:
    return parse_sheet(pd.read_excel(path), path.name, config)


def parse_sheet(sheet: pd.DataFrame, source: str, config: Config) -> list[ExtractResult]:
    """One result per account. Old balances are left out: they would look like today's."""
    sheet = sheet.copy()
    for column in set(sheet.columns) - _NUMBERS:  # an empty text column is read as numbers
        sheet[column] = sheet[column].astype(object).fillna("").astype(str).str.strip()
    results = []
    for account, part in sheet.groupby(sheet["Referenzkonto"].map(account_id), sort=False):
        rows = [{str(k): v for k, v in r.items()} for r in part.to_dict("records")]
        name = config.account_name(str(account), _bank(str(account), rows[0]))
        frame = to_frame([_row(r) for r in rows], iban=str(account), account_name=name, source=source)
        pairs = [_category(r) for r in rows]
        frame["Main Category"] = [main for main, _ in pairs]
        frame["Subcategory"] = [sub for _, sub in pairs]
        frame["Categorised By"] = [DECIDED_BY if main else "" for main, _ in pairs]
        results.append(ExtractResult(BANK, str(account), frame, currency=str(rows[0]["Waehrung"])))
    return results


def account_id(printed: object) -> str:
    """An IBAN stays as it is. Of a card number only the last 4 digits are kept."""
    text = re.sub(r"\s", "", str(printed)).upper()
    return f"card-{text[-4:]}" if text.isdigit() else text


def _bank(account: str, row: dict[str, object]) -> str:
    return "Card" if account.startswith("card-") else str(row.get("Name Referenzkonto") or BANK)


def _row(r: dict[str, object]) -> dict[str, object]:
    """A line without a clear type may be a payment to a person, so it counts as private."""
    return {
        "Booking Date": pd.Timestamp(str(r["Buchungstag"])).strftime("%Y-%m-%d"),
        "Amount (€)": float(str(r["Betrag"])),
        "Currency": r["Waehrung"],
        "Payee": r["Beguenstigter/Auftraggeber"],
        "IBAN": re.sub(r"\s", "", str(r.get("IBAN Beguenstigter/Auftraggeber", ""))).upper(),
        "Purpose": r.get("Verwendungszweck", ""),
        "Transaction Type": _TYPES.get(str(r.get("Analyse-Umsatzart", "")), PRIVATE_TRANSFER),
    }


def _category(r: dict[str, object]) -> tuple[str, str]:
    """ "Umbuchung" marks money between the owner's accounts, whatever category stands next to it."""
    pair = CATEGORY.get((str(r["Analyse-Hauptkategorie"]), str(r["Analyse-Unterkategorie"])), ("", ""))
    if str(r["Analyse-Umbuchung"]).lower() == "ja" and pair not in EXCLUDED_PAIRS:
        return SELF
    shop = str(r["Beguenstigter/Auftraggeber"])
    paid = float(str(r["Betrag"])) < 0
    for name, right in _ALWAYS:
        if name.search(shop):
            return right
    known = rules.match(shop)
    if known and known[0] == pair[0]:
        return known  # "Maintenance" at a car park is "Parking"
    return ("", "") if _impossible(pair, shop, paid, str(r.get("Analyse-Umsatzart", ""))) else pair


def _impossible(pair: tuple[str, str], shop: str, paid: bool, kind: str) -> bool:
    """A category the app cannot have right. The payment stays open, so that the owner is asked."""
    if pair == ("Government", "Taxes"):
        return not is_organisation(shop)  # it filed a streaming service under taxes
    if pair[0] == "Income":
        return paid
    # a ticket or a meal is not paid by bank transfer to somebody who is neither a company nor a known shop
    by_transfer = paid and kind == "Ueberweisung" and pair[0] in {"Mobility", "Dining Out"}
    return by_transfer and not is_organisation(shop) and rules.match(shop) is None
