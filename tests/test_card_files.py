"""The Barclays/easybank Excel export and the PDF of the same card: every booking counts once."""

from __future__ import annotations

from pathlib import Path

import pandas as pd
from test_parsers_synthetic import easybank_lines

from kubera.book import load_book
from kubera.config import Config
from kubera.extractors import barclays
from kubera.extractors.proven import to_result
from kubera.parsers import easybank
from kubera.transform import harmonize


def pdf(config: Config) -> pd.DataFrame:
    (statement,) = easybank.parse(easybank_lines())  # 27.11.2026 -25,00 and 05.12.2026 +100,00
    return to_result(statement, "card.pdf", config).transactions


def excel(config: Config, *rows: tuple[str, str, str], number: str = "1234567890") -> pd.DataFrame:
    raw = pd.DataFrame(
        [
            ["Kontonummer", number, None],
            ["IBAN", "DE75512108001245126199", None],
            ["Referenznummer", "Buchungsdatum", "Betrag", "Beschreibung"][:1] + ["Buchungsdatum", "Betrag"],
        ]
    )
    raw[3] = [None, None, "Beschreibung"]
    body = pd.DataFrame([[f"R{i}", *r] for i, r in enumerate(rows)])
    return barclays.parse_sheet(pd.concat([raw, body], ignore_index=True), "card.xlsx", config).transactions


ROWS = (
    ("27.11.2026", "-25,00 €", "Shop Online City DE"),  # also in the PDF, worded differently
    ("27.11.2026", "-25,00 €", "Shop Online City DE"),  # a second, real purchase: only here
    ("03.12.2026", "-7,00 €", "Not settled yet"),  # inside the PDF's period, but not in the PDF
    ("10.12.2026", "-9,00 €", "After the PDF"),
)


def test_booking_in_both_files_counts_once_and_nothing_else_is_lost(config: Config) -> None:
    for frames in ([excel(config, *ROWS), pdf(config)], [pdf(config), excel(config, *ROWS)]):
        df = harmonize(frames, config)
        assert df["Reference Account"].nunique() == 1
        assert sorted(df["Amount (€)"]) == [-25.0, -25.0, -9.0, -7.0, 100.0]
        assert df.attrs["duplicates_dropped"] == 1
        assert (df["Source File"] == "card.pdf").sum() == 2  # the checked PDF wins


def test_another_card_with_the_same_amounts_is_left_alone(config: Config) -> None:
    df = harmonize([excel(config, *ROWS, number="1234560000"), pdf(config)], config)
    assert len(df) == 6 and df["Reference Account"].nunique() == 2


def test_files_from_two_separate_runs_count_once_too(config: Config, tmp_path: Path) -> None:
    for name, frame in (("a", excel(config, *ROWS)), ("b", pdf(config))):
        (tmp_path / name).mkdir()
        harmonize([frame], config).to_csv(tmp_path / name / "transactions.csv", index=False)
    assert len(load_book(tmp_path, config)) == 5
