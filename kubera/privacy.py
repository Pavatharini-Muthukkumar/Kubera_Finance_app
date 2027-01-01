"""Which bookings may name a private person. Their text never leaves this computer.

Card payments and direct debits name a business. A transfer can go to anyone, so it stays private
unless its payee is clearly an organisation. When in doubt it is private: a question to the owner
costs a moment, a name that was sent cannot be taken back.

Rupee payments are stricter, because most go to people by UPI: only the payee of a debit card payment, or
of one with a clear business word, may be sent. Never the note, and never money that came in.

The owner can allow more with ``send_names`` in kubera.toml: then only UPI payments stay this strict.
"""

from __future__ import annotations

import re

import pandas as pd

from kubera.config import Config
from kubera.schema import PRIVATE_TYPES, UPI

_TRANSFER_WORDS = re.compile(
    r"überweisung|ueberweisung|credit transfer|dauerauftrag|standing order|moneybeam", re.I
)
_TRANSFER_TYPES = {"Bank Transfer", "Standing Order"}
_LEGAL_FORM = re.compile(
    # Deutsche Bank prints names without spaces: "MusterGmbH"
    r"(gmbh|aktiengesellschaft|s\.c\.a)\b|\b(mbh|ag|se|kg|kgaa|ohg|ug|eg|e\.\s?v|ltd|limited|inc|llc|plc|sarl|b\.v|n\.v)\b",
    re.I,
)
# The first word of an organisation's name. Later words do not count: DKB prints the purpose right
# after the name, so "Anna Example Kita Mai" is still a person.
_ORGANISATION = re.compile(
    r"^(\w*finanzkasse\w*|\w*oberkasse|stadtwerke|stadtkasse|stadt|gemeinde|landkreis|landeshauptstadt|landesjustizkasse|finanzamt|"
    r"familienkasse|bundes\w+|rundfunk|beitragsservice|deutsche rentenversicherung|\w*versicherung\w*|"
    r"\w*krankenkasse|\w*sparkasse|hausverwaltung|wohnungsbau\w*|universität\w*|studentenwerk|"
    r"studierendenwerk|paypal|klarna|techniker krankenkasse)\b",
    re.I,
)


_MAX_TEXT = 100  # the name comes first; a page footer can hang at the end
_INDIAN_BUSINESS = re.compile(
    r"\b(airlines?|airways|air ?india|hotels?|restaurant|bakery|sweets|hospitals?|clinic|pharma\w*|medicals?"
    r"|jewell?\w*|stores?|super ?market|hyper ?market|mart|bazaar|textiles?|silks|motors|travels|petroleum"
    r"|insurance|university|college|school|technologies|enterprises|traders|broking|limited|ltd|pvt|llp)\b",
    re.I,
)


def indian_business(row: pd.Series) -> str:
    """The name of the shop or company a rupee payment went to, or "" when it may be a person."""
    if row["Currency"] != "INR" or float(row["Amount (€)"]) >= 0:
        return ""
    parts = [" ".join(p.replace("_", " ").split()) for p in str(row["Payee"]).split("/")]
    if row["Transaction Type"] == "DEBIT CARD":
        name = " ".join(parts)
    else:  # "BIL/ONL/123/Example Airlines": only the part that names the business
        name = next((p for p in parts if _INDIAN_BUSINESS.search(p)), "")
    return " ".join(re.sub(r"\S*\d{4,}\S*", " ", name).split())


def is_organisation(payee: str) -> bool:
    first_words = " ".join(payee.split()[:4])
    return bool(_LEGAL_FORM.search(first_words) or _ORGANISATION.search(first_words))


def organisation_name(payee: str) -> str:
    """Only the name: the purpose behind it can name a person ("Holzbau Muster GmbH - Anna Example")."""
    first_words = " ".join(payee.split()[:4])
    if form := _LEGAL_FORM.search(first_words):
        return first_words[: form.end()].strip()
    return re.split(r"\s-\s|\s*\d", first_words)[0].strip()


def shop_text(text: str) -> str:
    """The start of the bank text, without dates and without customer, contract and account numbers."""
    text = re.split(r"gläubiger-id", text, flags=re.I)[0]
    text = re.sub(r"\b\d\d[-.]\d\d[-.](\d\d\b)?", " ", text)  # 02-12- or 02.12.25
    words = re.sub(r"\S*\d{4,}\S*", " ", text).split()
    kept: list[str] = []
    for word in words:
        if len(" ".join([*kept, word])) > _MAX_TEXT:
            break
        kept.append(word)
    return " ".join(kept)


def text_to_send(row: pd.Series, config: Config, owner: re.Pattern[str] | None) -> str:
    """Exactly what the model gets for this booking, or "" if nothing may be sent."""
    # why a company paid the owner cannot be known from its name alone, so that is never guessed
    unclear = is_company_transfer(row) and float(row["Amount (€)"]) > 0
    if not is_private_row(row) and not unclear:
        return text_for_model(row, owner)
    if not config.send_names or row["Transaction Type"] == UPI:
        return ""
    text = shop_text(str(row["text"] or "").replace("/", " "))
    text = " ".join(owner.sub(" ", text).split()) if owner else text
    if not re.search(r"[^\W\d_]{2}", text):
        return ""
    text += " (India)" if row["Currency"] == "INR" else ""
    return text + (" (money received)" if float(row["Amount (€)"]) > 0 else "")


def text_for_model(row: pd.Series, owner: re.Pattern[str] | None) -> str:
    """What the model may read of a booking that is not private."""
    indian = row["Currency"] == "INR"
    if indian:
        text = indian_business(row)
    else:
        text = organisation_name(str(row["Payee"])) if is_transfer(row) else shop_text(str(row["text"] or ""))
    text = " ".join(owner.sub(" ", text).split()) if owner else text
    return f"{text} (India)" if indian and text else text


def is_transfer(row: pd.Series) -> bool:
    kind = row["Transaction Type"]
    text = f"{row['Payee']} {row['Purpose']}"
    says_transfer = kind in _TRANSFER_TYPES or bool(_TRANSFER_WORDS.search(text))
    # an account number of the other side means a transfer, whatever words the purpose contains
    # ("Geburtstagskarte" looks like a card payment); a direct debit also has one
    names_account = bool(row["IBAN"]) or bool(re.search(r"\biban\b", text, re.I))  # foreign ones too
    has_account = names_account and kind != "SEPA Direct Debit"
    money_in = kind == "Other" and float(row["Amount (€)"]) > 0  # a refund, or a friend paying back
    return says_transfer or has_account or money_in


def is_private_row(row: pd.Series) -> bool:
    if row["Currency"] == "INR":
        return not indian_business(row)
    if row["Transaction Type"] in PRIVATE_TYPES:
        return True
    return is_transfer(row) and not is_organisation(str(row["Payee"]))


def is_company_transfer(row: pd.Series) -> bool:
    return row["Currency"] == "EUR" and is_transfer(row) and not is_private_row(row)


def purpose_words(row: pd.Series) -> str:
    """What a company transfer says besides the company's name ("Holzbau Muster GmbH Regal": "Regal")."""
    text = f"{row['Payee']} {row['Purpose']}"
    return " ".join(text.replace(organisation_name(str(row["Payee"])), " ").split())


def is_private(df: pd.DataFrame) -> pd.Series:
    if df.empty:
        return pd.Series(False, index=df.index, dtype=bool)
    return df.apply(is_private_row, axis=1).astype(bool)
