"""Teaching Kubera: unknown notes and names are asked once, own categories are allowed, totals add up."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import pandas as pd
import pytest

from kubera import cli
from kubera.answers import Answers, ask_owner, month_totals, parse_choice, questions
from kubera.categorize import categorize
from kubera.config import Config
from kubera.extractors.common import to_frame
from kubera.page import money_in
from kubera.transform import harmonize


def upi(day: int, amount: float, payee: str, note: str = "UPI", month: int = 11) -> dict[str, object]:
    return {
        "Booking Date": f"2026-{month:02}-{day:02}",
        "Amount (€)": amount,
        "Payee": payee,
        "Purpose": note,
        "Currency": "INR",
        "Transaction Type": "UPI",
    }


def table(config: Config, *rows: dict[str, object]) -> pd.DataFrame:
    return categorize(
        harmonize([to_frame(list(rows), iban="H", account_name="H", source="a")], config), config
    )


def typing(*answers: str) -> Callable[[str], str]:
    left = iter(answers)
    return lambda _question: next(left)


def test_unknown_note_is_asked_once_and_remembered_for_any_name(config: Config) -> None:
    df = table(
        config, upi(1, -3000, "LAKSHMI"), upi(2, -2500, "SELVI", "maid"), upi(3, -50, "MEENA", "Maid Nov")
    )
    assert [(k, key) for k, key, _ in questions(df)][:2] == [("notes", "maid"), ("notes", "maid nov")]
    ask_owner(df, Answers(config), "₹", typing("Household > Maid", "", "q"), lambda _t: None)
    # next month another person, same word: no question
    later = table(config, upi(1, -2600, "SOMEONE NEW", "maid", month=12))
    assert later.iloc[0][["Main Category", "Subcategory", "Categorised By"]].tolist() == [
        "Household",
        "Maid",
        "note",
    ]
    again = table(config, upi(3, -50, "MEENA", "Maid Nov"))  # contains the learned word
    assert not again.iloc[0]["needs_manual_input"]


def test_name_can_be_remembered_or_answered_for_one_payment_only(config: Config) -> None:
    df = table(config, upi(1, -500, "PRIYA"), upi(2, -900, "RAVI"))
    ask_owner(df, Answers(config), "₹", typing("Rent", "y", "Taxi", "n"), lambda _t: None)
    df = table(
        config, upi(1, -500, "PRIYA"), upi(2, -900, "RAVI"), upi(9, -500, "PRIYA"), upi(9, -900, "RAVI")
    )
    assert df.groupby("Payee")["needs_manual_input"].apply(list).to_dict() == {
        "PRIYA": [False, False],
        "RAVI": [False, True],
    }


def test_unknown_note_is_asked_even_if_the_name_is_known(config: Config) -> None:
    Answers(config).learn("names", "PRIYA", ("Housing", "Rent"))
    df = table(config, upi(1, -500, "PRIYA"), upi(2, -90, "PRIYA", "gift"))
    assert df["needs_manual_input"].tolist() == [False, True]


@pytest.mark.parametrize(
    ("typed", "pair"),
    [
        ("1", ("Groceries", "Supermarket")),
        ("taxi", ("Mobility", "Taxi")),
        ("household >  cook", ("household", "cook")),
        ("mobility > taxi", ("Mobility", "Taxi")),  # an existing one, whatever the capitals
        ("0", None),
        ("999", None),
        ("Social Benefits", None),  # exists twice: must be written in full
        ("maid", None),
        ("> maid", None),
    ],
)
def test_choice(typed: str, pair: tuple[str, str] | None, config: Config) -> None:
    assert parse_choice(typed, Answers(config).categories()) == pair


def test_own_category_is_offered_again(config: Config) -> None:
    Answers(config).learn("notes", "maid", ("Household", "Maid"))
    assert parse_choice("maid", Answers(config).categories()) == ("Household", "Maid")


def test_a_mistyped_answer_is_asked_again(config: Config) -> None:
    said: list[str] = []
    df = table(config, *[upi(d, -10, "MEENA", "maid") for d in range(1, 8)])
    assert ask_owner(df, Answers(config), "₹", typing("maid", "?", "Household > Maid"), said.append) == 1
    assert any("Not known" in s for s in said) and any("and 2 more" in s for s in said)


def test_month_totals_show_what_is_still_open(config: Config) -> None:
    df = table(
        config,
        upi(1, -180, "A", "cab"),
        upi(2, -220, "B", "cab home"),
        upi(3, -75, "C"),
        upi(4, 1000, "D"),
        upi(5, -99, "E", "cab", month=12),
    )
    totals, still_open = month_totals(df, "2026-11")
    assert totals.to_dict() == {"Mobility > Taxi": 400.0} and still_open == 75.0


def test_review_and_month_commands(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("KUBERA_STATE_DIR", ".state")
    assert cli.main(["review"]) == 0
    assert "kubera run" in capsys.readouterr().out
    df = table(
        Config(state_dir=tmp_path / ".state"), upi(1, -2500, "SELVI", "maid"), upi(2, -180, "A", "cab")
    )
    (tmp_path / "out").mkdir()
    cli._in_rupees(df).to_csv("out/transactions_inr.csv", index=False)
    df.iloc[:0].to_csv("out/transactions.csv", index=False)
    monkeypatch.setattr("builtins.input", typing("Household > Maid"))
    assert cli.main(["review"]) == 0
    assert "1 answered, 0 payments still open" in capsys.readouterr().out
    assert "Amount (₹)" in pd.read_csv("out/transactions_inr.csv")
    assert cli.main(["month", "2026-11"]) == 0
    printed = capsys.readouterr().out
    assert "Household > Maid" in printed and "2,500.00 ₹" in printed and "180.00 ₹" in printed
    assert "No category yet" not in printed


def test_the_note_counts_on_money_that_came_back(config: Config) -> None:
    """A friend pays a share back and writes what it was for: no question, and lunch costs less."""
    Answers(config).learn("notes", "maid", ("Household", "Maid"))
    df = table(
        config,
        upi(1, 355, "RAVI", "Lunch"),
        upi(2, 100, "MEENA", "maid"),
        upi(3, 9000, "PRIYA", "rent"),  # could be a tenant: asked
        upi(4, 20, "SELVI"),
    )
    assert df.set_index("Payee")["Subcategory"].to_dict() == {
        "RAVI": "Restaurant",
        "MEENA": "Maid",
        "PRIYA": "",
        "SELVI": "",
    }
    assert month_totals(df, "2026-11")[0]["Dining Out > Restaurant"] == -355
    assert dict(zip(df["Payee"], money_in(df), strict=True)) == {
        "RAVI": " (paid back)",
        "MEENA": " (paid back)",
        "PRIYA": " (money in)",
        "SELVI": " (money in)",
    }
