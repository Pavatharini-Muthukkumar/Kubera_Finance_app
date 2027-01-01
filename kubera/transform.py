"""Cleaning, derived fields, self-transfer rules and de-duplication."""

from __future__ import annotations

import hashlib
import re

import pandas as pd

from kubera.config import Config
from kubera.privacy import is_organisation
from kubera.schema import BOOL_COLUMNS, COLUMNS, EXCLUDED_PAIRS

# Generic noise that says nothing about what was bought.
BASE_NOISE = [
    r"(?i)\bissuer\b",
    r"(?i)visa\s+debitkartenumsatz",
    r"(?i)kartenabrechnung\S*",
    r"(?i)kundennummer\s*:?\s*\S+",
    r"(?i)rechnung(?:snummer|s-?nr\.?)?\s*:?\s*\S*\d\S*",
    r"(?i)www\.\S+",
    r"[+-]?\d{1,3}(?:[.,]\d{3})*[.,]\d{2}\s*(?:EUR|€)?",  # amounts
    r"(?i)\bDE\d{2}(?:\s?\d){18}\b",  # German IBANs, with or without spaces, even with a typo
]

# Length of an IBAN per country (ISO 13616), for the countries this household app is likely to meet.
_IBAN_LENGTH = {
    **{"AT": 20, "BE": 16, "BG": 22, "CH": 21, "CY": 28, "CZ": 24, "DE": 22, "DK": 18, "EE": 20, "ES": 24},
    **{"FI": 18, "FR": 27, "GB": 22, "GR": 27, "HR": 21, "HU": 28, "IE": 22, "IT": 27, "LI": 21, "LT": 20},
    **{"LU": 20, "LV": 21, "MT": 31, "NL": 18, "NO": 15, "PL": 28, "PT": 25, "RO": 24, "SE": 24, "SI": 19},
    **{"SK": 24, "AE": 23},
}
_IBANS = [
    re.compile(rf"(?i)\b{country}\d{{2}}(?:\s?[A-Z0-9]){{{length - 4}}}\b")
    for country, length in _IBAN_LENGTH.items()
]


def _is_iban(candidate: str) -> bool:
    """The ISO 13616 check: moved to the end and read as a number, an IBAN leaves 1 when divided by 97."""
    compact = re.sub(r"\s", "", candidate).upper()
    return int("".join(str(int(c, 36)) for c in compact[4:] + compact[:4])) % 97 == 1


def strip_ibans(text: str) -> str:
    """Remove IBANs of any listed country. The check digits must fit, so ordinary words are kept."""
    for pattern in _IBANS:
        text = pattern.sub(lambda m: " " if _is_iban(m.group()) else m.group(), text)
    return text


def clean_text(text: object, patterns: list[str]) -> str:
    if not isinstance(text, str):
        return ""
    text = strip_ibans(text)
    for p in patterns:
        text = re.sub(p, " ", text)
    return re.sub(r"\s+", " ", text).strip()


def _norm(text: object) -> str:
    return re.sub(r"[^a-z0-9]+", "", str(text or "").lower())


def add_fingerprints(df: pd.DataFrame) -> pd.DataFrame:
    """Give every booking a stable id: same booking in two statements -> same id.

    The id hashes account, date, amount, counterparty and text. Two genuinely
    identical bookings in ONE statement (two 3,50 € coffees on the same day)
    get occurrence numbers 0 and 1, so both survive; the same pair seen again
    in an overlapping statement maps onto the same two ids and is dropped.
    """
    base = df.apply(
        lambda r: hashlib.sha1(
            "|".join(
                [
                    _norm(r["Reference Account"]),
                    str(r["Booking Date"])[:10],
                    f"{float(r['Amount (€)']):.2f}",
                    _norm(r["IBAN"]),
                    _norm(r["Payee"]),
                    _norm(r["Purpose"])[:80],
                ]
            ).encode()
        ).hexdigest()[:16],
        axis=1,
    )
    occurrence = base.groupby([base, df["Source File"]]).cumcount()
    out = df.copy()
    out["tx_id"] = base + "-" + occurrence.astype(str)
    return out


def drop_export_copies(df: pd.DataFrame) -> pd.DataFrame:
    """A card booking that is in the bank's PDF and in its Excel export counts once: the PDF one stays.

    Matched one to one by account, day and amount, because the two files word the shop differently.
    Bookings only the Excel has (not settled yet) are kept, also inside the PDF's period.
    """
    excel = df["Source File"].astype(str).str.lower().str.endswith((".xlsx", ".xls"))
    if not excel.any() or excel.all():
        return df
    key = [df["Reference Account"], df["Booking Date"], df["Amount (€)"].astype(float).round(2)]
    in_pdf = (~excel).groupby(key).transform("sum")
    nth_excel = excel.groupby(key).cumsum()
    return df[~(excel & (nth_excel <= in_pdf))]


def harmonize(frames: list[pd.DataFrame], config: Config) -> pd.DataFrame:
    """Extracted frames -> one de-duplicated table with every schema column."""
    frames = [f for f in frames if f is not None and len(f)]
    if not frames:
        return pd.DataFrame(columns=COLUMNS)
    df = pd.concat(frames, ignore_index=True)
    df = df[df["Amount (€)"].notna()].copy()
    df["Booking Date"] = pd.to_datetime(df["Booking Date"], errors="coerce").dt.strftime("%Y-%m-%d")
    for col in ("Payee", "IBAN", "Purpose", "Reference Account", "Reference Account Name"):
        df[col] = df[col].fillna("").astype(str).str.strip()

    df = add_fingerprints(df)
    before = len(df)
    df = drop_export_copies(df.drop_duplicates("tx_id", keep="first")).copy()
    df.attrs["duplicates_dropped"] = before - len(df)

    dates = pd.to_datetime(df["Booking Date"], errors="coerce")
    iso = dates.dt.isocalendar()
    df["Week"] = iso["year"].astype("string") + "-" + iso["week"].astype("string").str.zfill(2)
    df["Month"] = dates.dt.strftime("%Y-%m")
    df["Quarter"] = dates.dt.year.astype("string") + "-Q" + dates.dt.quarter.astype("string")
    df["Year"] = dates.dt.year.astype("Int64")
    df["Analyzed Amount"] = df["Amount (€)"].map(lambda a: "Income" if a > 0 else "Expenses")

    for col in ("Main Category", "Subcategory", "Categorised By"):  # only an export brings its own
        if col in df.columns:
            df[col] = df[col].fillna("")

    patterns = BASE_NOISE + config.noise_patterns
    payee = df["Payee"].map(lambda t: clean_text(t, patterns))
    purpose = df["Purpose"].map(lambda t: clean_text(t, patterns))
    df["text"] = (payee + " " + purpose.where(purpose != payee, "")).str.strip()
    df["payer"] = df["Payee"].where(df["Amount (€)"] > 0, "")

    for col in COLUMNS:
        if col not in df.columns:
            df[col] = False if col in BOOL_COLUMNS else ""
    return apply_self_transfers(
        df[COLUMNS].sort_values(["Booking Date", "tx_id"]).reset_index(drop=True), config
    )


def apply_self_transfers(df: pd.DataFrame, config: Config) -> pd.DataFrame:
    """Money moved between the owner's own accounts is not income or spending.

    Decided by rule, before any model call: the counterparty IBAN is one of the
    owner's accounts, or the payee is the owner's own name (and not a bill that mentions it).
    """
    own = config.owner_ibans | set(df["Reference Account"].unique()) - {""}
    owner = config.owner_regex()
    is_self = df["IBAN"].isin(own)
    # ICICI prints transfers between the holder's own accounts as "INF/INFT/<reference>/Self"
    is_self |= (df["Currency"] == "INR") & df["Payee"].str.contains(r"^\w{3}/INFT/.*/\s*Self\s*$", case=False)
    if owner is not None:
        # a bill can carry the owner's name as its reference: paid to an organisation or collected by
        # direct debit, it is real spending
        bill = df["Payee"].map(is_organisation) | (df["Transaction Type"] == "SEPA Direct Debit")
        bill |= df["Payee"].str.startswith("SID-TD")  # Axis: into a fixed deposit, that is saving
        is_self |= df["Payee"].str.contains(owner, na=False) & ~bill
    df.loc[is_self, ["Main Category", "Subcategory", "Categorised By"]] = [
        "Banking",
        "Self Transfer",
        "own-account rule",
    ]
    df.loc[is_self, "Internal Transfer"] = True
    return mark_excluded(df)


def mark_excluded(df: pd.DataFrame) -> pd.DataFrame:
    pairs = list(zip(df["Main Category"], df["Subcategory"], strict=True))
    df["Excluded from Disposable Income"] = [p in EXCLUDED_PAIRS for p in pairs]
    df["needs_manual_input"] = (df["Main Category"].fillna("") == "") | (df["Subcategory"].fillna("") == "")
    return df
