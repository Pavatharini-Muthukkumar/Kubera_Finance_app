"""Bills paid for friends: who owes, what came back, and notes that wait for a statement. Made-up names."""

from __future__ import annotations

import datetime as dt
import json
from collections.abc import Callable
from pathlib import Path

import pandas as pd
import pytest
from streamlit.testing.v1 import AppTest
from test_answers import table, upi
from test_page import SCRIPT

from kubera import cli
from kubera.answers import month_totals
from kubera.ask import FreeQuery, Noted, NotUnderstood, to_query
from kubera.config import Config
from kubera.query import database, run_free
from kubera.splits import (
    CASH,
    Splits,
    equal_shares,
    maybe_back,
    maybe_bill,
    names_in,
    who_owes,
    with_splits,
)
from kubera.trips import Trip, find_parts, paid_back

FOOD = "Dining Out > Restaurant"


@pytest.fixture
def config(tmp_path: Path) -> Config:
    return Config(state_dir=tmp_path / ".state")


@pytest.fixture
def book(config: Config) -> pd.DataFrame:
    """A dinner for four in October, a lunch in November, and what came in later."""
    return table(
        config,
        upi(12, -2800, "GRILL HOUSE", "dinner", month=10),
        upi(3, -900, "CANTEEN", "lunch"),
        upi(14, 700, "Mr ANNA E", month=10),
        upi(2, 1000, "BEN EXAMPLE"),
        upi(5, 700, "SOMEBODY"),
        upi(6, 55, "SHOP"),
        upi(1, 700, "ANNA E", month=9),  # before the dinner
    )


def row(book: pd.DataFrame, payee: str, amount: float) -> pd.Series:
    return book[(book["Payee"] == payee) & (book["Amount (€)"] == amount)].iloc[0]


@pytest.fixture
def splits(config: Config, book: pd.DataFrame) -> Splits:
    found = Splits(config)
    found.split(row(book, "GRILL HOUSE", -2800), {"Anna": 700, "Ben": 700, "Max": 700})
    return found


def dinner(book: pd.DataFrame) -> str:
    return str(row(book, "GRILL HOUSE", -2800)["tx_id"])


def status(splits: Splits) -> dict[str, tuple[float, str]]:
    owed = who_owes(splits)
    return {
        f"{f} {d[:7]}": (o, s) for f, d, o, s in owed[["Friend", "Date", "Open", "Status"]].values.tolist()
    }


def test_names_and_equal_shares() -> None:
    assert names_in("Anna, Ben and anna & Max ; ") == ["anna", "Ben", "Max"]
    assert equal_shares(100.0, ["Anna", "Ben"]) == {"Anna": 33.33, "Ben": 33.33}  # the cent is the owner's


def test_likely_payments_are_suggested_by_name_or_amount(splits: Splits, book: pd.DataFrame) -> None:
    def suggested(friend: str) -> list[str]:
        return maybe_back(splits, book, dinner(book), friend)["Payee"].tolist()

    assert suggested("Anna") == [
        "Mr ANNA E",
        "SOMEBODY",
    ]  # by name first, none from before
    assert suggested("Ben") == ["BEN EXAMPLE", "Mr ANNA E", "SOMEBODY"]
    splits.match(row(book, "Mr ANNA E", 700), dinner(book), "Anna")
    assert suggested("Ben") == ["BEN EXAMPLE", "SOMEBODY"]  # used up


def test_money_back_counts_in_the_month_and_category_of_the_bill(
    splits: Splits, book: pd.DataFrame, config: Config
) -> None:
    assert month_totals(with_splits(book, splits), "2026-10")[0][FOOD] == 2800
    splits.match(row(book, "Mr ANNA E", 700), dinner(book), "Anna")
    lunch = row(book, "CANTEEN", -900)
    splits.split(lunch, {"Ben": 450})
    ben = row(book, "BEN EXAMPLE", 1000)
    assert (
        splits.match(ben, dinner(book), "Ben") == 700
        and splits.match(ben, str(lunch["tx_id"]), "ben".title()) == 300
    )
    after = with_splits(book, Splits(config))  # read again from the file
    assert month_totals(after, "2026-10")[0][FOOD] == 1400  # Ben paid in November, for October
    assert month_totals(after, "2026-11")[0][FOOD] == 600
    assert after["Amount (€)"].sum() == book["Amount (€)"].sum() and after["tx_id"].is_unique
    assert status(splits) == {
        "Anna 2026-10": (0, "paid back"),
        "Ben 2026-10": (0, "paid back"),
        "Max 2026-10": (700, "open"),
        "Ben 2026-11": (150, "open"),  # a part payment
    }


def test_a_rest_keeps_its_id_and_undo_restores_everything(splits: Splits, book: pd.DataFrame) -> None:
    ben = row(book, "BEN EXAMPLE", 1000)
    splits.match(ben, dinner(book), "Ben")
    after = with_splits(book, splits)
    assert after.set_index("tx_id").loc[ben["tx_id"], "Amount (€)"] == 300
    splits.undo(str(ben["tx_id"]), dinner(book), "Ben")
    pd.testing.assert_frame_equal(with_splits(book, splits).drop(columns="Belongs To"), book)


def test_nothing_changes_while_the_bill_is_not_loaded(splits: Splits, book: pd.DataFrame) -> None:
    splits.match(row(book, "Mr ANNA E", 700), dinner(book), "Anna")
    without = book[book["tx_id"] != dinner(book)].reset_index(drop=True)
    pd.testing.assert_frame_equal(with_splits(without, splits).drop(columns="Belongs To"), without)


def test_cash_and_mistakes(splits: Splits, book: pd.DataFrame) -> None:
    splits.close(dinner(book), "Max", CASH)
    assert status(splits)["Max 2026-10"] == (0, CASH)
    splits.close(dinner(book), "Max", None)
    assert status(splits)["Max 2026-10"] == (700, "open")
    bill = row(book, "GRILL HOUSE", -2800)
    splits.match(row(book, "Mr ANNA E", 700), dinner(book), "Anna")
    for shares in ({"Anna": 2801.0}, {"Anna": 0.0}, {}, {"Ben": 100.0}, {"Anna": 600.0}):
        with pytest.raises(ValueError):
            splits.split(bill, shares)
    with pytest.raises(ValueError):
        splits.match(row(book, "SOMEBODY", 700), dinner(book), "Anna")  # nothing is open
    splits.remove(dinner(book))
    assert not splits.bills and not splits.back


def test_a_note_waits_for_its_statement(config: Config, book: pd.DataFrame) -> None:
    splits = Splits(config)
    splits.note("2026-11-03", "Lunch", ["Anna"], None, "INR")
    splits.note("2026-12-24", "Dinner", [], None, None)
    lunch, later = splits.plans
    assert maybe_bill(splits, book, lunch)["Payee"].tolist() == ["CANTEEN"]
    assert maybe_bill(splits, book, later).empty
    splits.none_of(lunch["id"], maybe_bill(splits, book, lunch)["tx_id"].tolist())
    assert maybe_bill(splits, book, lunch).empty  # asked again only when a new payment is there
    splits.forget(lunch["id"])
    assert [p["what"] for p in Splits(config).plans] == ["Dinner"]


def test_the_likeliest_payment_of_the_day_comes_first(config: Config) -> None:
    book = table(
        config, upi(3, -5000, "JEWELLER"), upi(3, -450, "CANTEEN", "lunch"), upi(4, -1210, "GRILL", "dinner")
    )
    splits = Splits(config)
    splits.note("2026-11-03", "lunch", [], None, None)
    splits.note("2026-11-03", "food", [], 1200, None)
    assert [maybe_bill(splits, book, p)["Payee"].iloc[0] for p in splits.plans] == ["CANTEEN", "GRILL"]


def test_a_trip_counts_what_came_back_later(splits: Splits, book: pd.DataFrame, config: Config) -> None:
    splits.match(row(book, "BEN EXAMPLE", 1000), dinner(book), "Ben")
    after = with_splits(book, splits)
    october = find_parts(Trip("Goa", "IN", None, "2026-10-10", "2026-10-20"), after, config).counted
    assert october["Payee"].tolist() == ["GRILL HOUSE"]
    assert paid_back(after, october)["Amount (€)"].tolist() == [700]
    november = find_parts(Trip("Goa", "IN", None, "2026-11-01", "2026-11-04"), after, config).counted
    assert november["Payee"].tolist() == ["CANTEEN"]  # Ben's money belongs to October


def test_the_chat_can_ask_who_owes(
    splits: Splits, book: pd.DataFrame, config: Config, tmp_path: Path
) -> None:
    db = database(book, config, tmp_path)
    sql = "SELECT friend, open_amount, currency FROM shared_bills WHERE friend LIKE :Unknown1"
    assert run_free(FreeQuery("t", sql), {"Unknown1": "?ben"}, db).values.tolist() == [["Ben", 700.0, "INR"]]
    db.close()


TOLD = {
    "about": "shared_bill",
    "what": "lunch",
    "friends": ["Unknown1", "Max"],
    "amount": 40,
    "currency": "EUR",
}


def test_a_told_bill_is_checked() -> None:
    def read(**changes: object) -> object:
        data = {**TOLD, "friends": ["Unknown1", "Max"], "day": "2026-11-03", **changes}
        return to_query(json.dumps(data), {"Unknown1": "?ben"}, (), "I paid lunch for Unknown1 and Max")

    assert read() == Noted("lunch", ("Ben", "Max"), 40.0, "EUR", "2026-11-03")
    for wrong in (
        {"friends": ["Eve"]},
        {"friends": "Max"},
        {"what": ""},
        {"amount": -1},
        {"amount": True},
        {"currency": "USD"},
        {"day": "today"},
    ):
        with pytest.raises(NotUnderstood):
            read(**wrong)


@pytest.fixture
def page(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, config: Config, book: pd.DataFrame
) -> Callable[[], AppTest]:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("KUBERA_STATE_DIR", ".state")
    for name in ("KUBERA_CONFIG", "GEMINI_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    (tmp_path / "out").mkdir()
    cli._in_rupees(book).to_csv("out/transactions_inr.csv", index=False)

    def start() -> AppTest:
        return ok(AppTest.from_string(SCRIPT, default_timeout=60).run())

    return start


def ok(at: AppTest) -> AppTest:
    assert not at.exception, at.exception
    return at


def click(at: AppTest, start: str) -> AppTest:
    return ok(next(b for b in at.button if str(b.key).startswith(start) or b.label == start).click().run())


def texts(at: AppTest) -> str:
    return "\n".join([t.value for t in at.text] + [c.value for c in at.caption] + [i.value for i in at.info])


def test_page_splits_a_payment_and_follows_the_money(page: Callable[[], AppTest], book: pd.DataFrame) -> None:
    at = page()
    at.selectbox(key="split month").set_value("2026-10").run()
    at.selectbox(key="split payment|2026-10").set_value(dinner(book)).run()
    at.text_input(key=f"split friends|{dinner(book)}").set_value("Anna, Ben, Max").run()
    at = click(ok(at), "split split|")
    assert "Anna: 700.00 ₹, 700.00 ₹ open" in texts(at)
    at = click(at, f"yes|{dinner(book)}|Anna|")
    assert "700.00 ₹ came back on 2026-10-14" in texts(at) and "Anna: 700.00 ₹, paid back" in texts(at)
    at = click(at, f"cash|{dinner(book)}|Max")
    at = click(at, f"treat|{dinner(book)}|Ben")
    assert "Nobody, as far as Kubera knows." in texts(at)
    at = click(at, f"reopen|{dinner(book)}|Ben")
    at.selectbox(key="month").set_value("2026-10").run()
    assert "Friends still owe you 700.00 ₹ of this month" in texts(at)
    assert [d.value["Spent"].tolist() for d in at.dataframe if "Spent" in d.value] == [["2,100.00 ₹"]]


def test_page_reminds_of_a_noted_bill(
    page: Callable[[], AppTest], book: pd.DataFrame, config: Config
) -> None:
    Splits(config).note("2026-11-03", "Lunch", ["Anna"], None, "INR")
    at = page()
    assert "Your statement is here: Lunch with Anna" in texts(at)
    canteen = str(row(book, "CANTEEN", -900)["tx_id"])
    at.selectbox(key="plan|1").set_value(canteen).run()
    at = click(ok(at), "plan 1 split|")
    assert "Your statement is here" not in texts(at) and "Anna: 450.00 ₹, 450.00 ₹ open" in texts(at)
    assert Splits(config).plans == []


def test_page_notes_a_bill_for_today(page: Callable[[], AppTest], config: Config) -> None:
    at = page()
    at.text_input(key="note what").set_value("Lunch")
    at.text_input(key="note friends").set_value("Anna and Ben")
    at = click(at, "Note it")
    assert "Waiting for the statement with this payment." in texts(at)
    (plan,) = Splits(config).plans
    assert (plan["day"], plan["friends"], plan["amount"]) == (
        dt.date.today().isoformat(),
        ["Anna", "Ben"],
        None,
    )


def test_chat_notes_a_bill_after_one_click(
    page: Callable[[], AppTest], config: Config, monkeypatch: pytest.MonkeyPatch
) -> None:
    told = json.dumps({**TOLD, "friends": ["Max"], "day": "2026-12-01"})
    monkeypatch.setattr("kubera.page.gemini_generator", lambda _model: lambda _prompt: told)
    at = page()
    ok(at.chat_input(key="question").set_value("Paid lunch for Max today, 40 euros").run())
    assert "Shall I note this shared bill? lunch with Max on 2026-12-01, 40.00 €" in texts(at)
    assert Splits(config).plans == []
    at = click(at, "chat note")
    assert at.success[-1].value.startswith("Noted: lunch with Max") and len(Splits(config).plans) == 1
