"""A payment the bank sent back cancels itself: same category, same month, no question."""

from __future__ import annotations

from typing import Any

import pandas as pd
import pytest
from test_answers import table, upi

from kubera.answers import Answers, month_totals, questions
from kubera.categorize import categorize, waiting_for_model
from kubera.config import Config
from kubera.page import money_in
from kubera.returned import returned
from kubera.splits import Splits, maybe_back, with_splits
from kubera.transform import mark_excluded

BACK = "UPIRET-27112026-612345678901 Value Dt 27/11/2026"


def sent_back(day: int, amount: float, text: str = BACK, month: int = 11) -> dict[str, Any]:
    return {**upi(day, amount, text, text, month), "Transaction Type": "Other"}


def decided(df: pd.DataFrame, purpose: str = "UPIRET") -> list[str]:
    row = df[df["Purpose"].str.startswith(purpose)].iloc[0]
    return [str(v) for v in row[["Main Category", "Subcategory", "Categorised By"]]]


def test_a_returned_payment_costs_nothing(config: Config) -> None:
    df = table(
        config, upi(26, -417, "REPAIR SHOP", "dinner"), sent_back(27, 417), upi(28, -80, "X", "dinner")
    )
    assert decided(df) == ["Dining Out", "Restaurant", "returned"]
    totals, still_open = month_totals(df, "2026-11")
    assert totals.to_dict() == {"Dining Out > Restaurant": 80} and still_open == 0
    assert " (returned)" in money_in(df)


def test_only_a_payment_that_fits_is_cancelled(config: Config) -> None:
    other = {**upi(26, -417, "CARD SHOP", "dinner"), "Transaction Type": "Card Payment"}
    for payment in (
        upi(26, -418, "SHOP", "dinner"),  # another amount
        upi(28, -417, "SHOP", "dinner"),  # after the return
        upi(10, -417, "SHOP", "dinner"),  # too long ago
        other,  # not a UPI payment
    ):
        assert decided(table(config, payment, sent_back(27, 417))) == ["", "", ""]


def test_two_payments_that_fit_are_asked_unless_the_category_is_the_same(config: Config) -> None:
    dinner, cab = upi(25, -417, "A", "dinner"), upi(26, -417, "B", "cab")
    asked = table(config, dinner, cab, sent_back(27, 417))
    assert decided(asked) == ["", "", ""] and len(list(questions(asked))) == 1
    same = table(config, dinner, upi(26, -417, "B", "dinner"), sent_back(27, 417))
    assert decided(same) == ["Dining Out", "Restaurant", "returned"]
    (sent,) = returned(same).values()
    assert same.at[sent, "Payee"] == "B"  # the nearest day


def test_one_payment_cancels_one_return(config: Config) -> None:
    second = sent_back(28, 417, BACK.replace("901", "902"))
    df = table(config, upi(26, -417, "A", "dinner"), sent_back(27, 417), second)
    assert sorted(df[df["Purpose"].str.startswith("UPIRET")]["Categorised By"]) == ["", "returned"]


def test_an_open_payment_is_asked_once_and_the_return_follows(config: Config) -> None:
    df = table(config, upi(26, -417, "PRIYA"), sent_back(27, 417))
    assert [key for _, key, _ in questions(df)] == ["priya"]
    Answers(config).learn("names", "PRIYA", ("Housing", "Renovation"))
    df = categorize(df, config)
    assert decided(df) == ["Housing", "Renovation", "returned"] and not list(questions(df))


def test_the_owner_has_the_last_word(config: Config) -> None:
    df = table(config, upi(26, -417, "A", "dinner"), sent_back(27, 417))
    back = df[df["Purpose"].str.startswith("UPIRET")].iloc[0]
    Answers(config).learn("payments", back["tx_id"], ("Income", "Other Income"))
    assert decided(categorize(df, config)) == ["Income", "Other Income", "you"]


def test_a_return_is_never_sent_to_gemini(config: Config) -> None:
    asked: list[str] = []

    def generate(prompt: str) -> str:
        asked.append(prompt)
        return "{}"

    df = table(config, sent_back(27, 417))
    assert waiting_for_model(df, config) == []
    categorize(df, config, generate)
    assert asked == []


@pytest.mark.parametrize(("number", "how"), [("5550001234567", "returned"), ("5550009999999", "")])
def test_a_failed_transfer_is_found_by_its_number(config: Config, number: str, how: str) -> None:
    sent = {**upi(2, -900, "RENT OFFICE", "BIL/NEFT/IN5550001234567/Flat/JANE"), "Transaction Type": "Other"}
    df = table(config, sent, sent_back(2, 900, f"NEFT FAILED-IN{number}-RJ05 WRONG BRANCH"))
    paid = df["Amount (€)"] < 0
    df.loc[paid, ["Main Category", "Subcategory", "Categorised By"]] = ["Housing", "Rent", "you"]
    assert decided(categorize(mark_excluded(df), config), "NEFT")[2] == how


def test_a_return_in_the_next_month_counts_in_the_month_of_the_payment(config: Config) -> None:
    df = table(
        config, upi(30, -417, "A", "dinner"), sent_back(1, 417, month=12), upi(2, -50, "B", "dinner", 12)
    )
    book = with_splits(df, Splits(config))
    assert month_totals(book, "2026-11")[0].sum() == 0
    assert month_totals(book, "2026-12")[0].sum() == 50
    assert sorted(book["Booking Date"]) == sorted(df["Booking Date"])


def test_a_return_is_not_a_friend_who_pays_back(config: Config) -> None:
    df = table(config, upi(25, -834, "GRILL", "dinner"), upi(26, -417, "A", "dinner"), sent_back(27, 417))
    bill = df[df["Payee"] == "GRILL"].iloc[0]
    splits = Splits(config)
    splits.split(bill, {"Anna": 417.0})
    assert maybe_back(splits, df, str(bill["tx_id"]), "Anna").empty


def test_a_bill_without_any_money_after_it_has_no_suggestion(config: Config) -> None:
    df = table(config, upi(25, -834, "GRILL", "dinner"))
    splits = Splits(config)
    splits.split(df.iloc[0], {"Anna": 417.0})
    assert maybe_back(splits, df, str(df.iloc[0]["tx_id"]), "Anna").empty
