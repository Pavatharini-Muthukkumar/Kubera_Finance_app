"""Bills paid for friends: who owes, what came back, and notes that wait for a statement. Made-up names."""

from __future__ import annotations

import datetime as dt
import json
from collections.abc import Callable
from pathlib import Path

import pandas as pd
import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st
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
    maybe_refund,
    names_in,
    pays_all,
    problems,
    who_owes,
    with_splits,
)
from kubera.transform import mark_excluded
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
    message = "I paid lunch for my friends today"
    unnamed = json.dumps({**TOLD, "friends": ["my friends"], "day": "2026-11-03"})
    assert to_query(unnamed, {}, (), message) == Noted("lunch", (), 40.0, "EUR", "2026-11-03")
    told = to_query(
        json.dumps({**TOLD, "friends": ["Max"], "day": "2026-11-03"}), {}, (), "Max pays everything back"
    )
    assert isinstance(told, Noted) and told.everything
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
    shown = [t.value for t in [*at.text, *at.caption, *at.info, *at.success]]
    return "\n".join(shown).replace("\\", "")  # Markdown characters are escaped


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
    assert "700.00 ₹ of this month are still to come back" in texts(at)
    assert [d.value["Spent"].tolist() for d in at.dataframe if "Spent" in d.value] == [["2,100.00 ₹"]]


def test_page_reminds_of_a_noted_bill(
    page: Callable[[], AppTest], book: pd.DataFrame, config: Config
) -> None:
    Splits(config).note("2026-11-03", "Lunch", ["Anna"], None, "INR")
    at = page()
    assert "Your statement is here: Lunch on 2026-11-03, to come back from Anna" in texts(at)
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
    assert "Shall I note this? lunch on 2026-12-01, 40.00 €, to come back from Max (20.00 €)" in texts(at)
    assert Splits(config).plans == []
    at = click(at, "chat note")
    assert "Noted: lunch on 2026-12-01, 40.00 €" in texts(at) and len(Splits(config).plans) == 1


def euro(day: str, amount: float, payee: str, main: str, sub: str) -> dict[str, object]:
    return {
        "Booking Date": day,
        "Amount (€)": amount,
        "Payee": payee,
        "Purpose": payee,
        "Currency": "EUR",
        "Transaction Type": "Card Payment" if amount < 0 else "Bank Transfer",
        "Main Category": main,
        "Subcategory": sub,
        "Categorised By": "export",
    }


def sorted_book(config: Config, *rows: dict[str, object]) -> pd.DataFrame:
    """Categories as given, not as Kubera's rules would choose them."""
    found = table(config, *rows)
    for r in rows:
        same = (found["Payee"] == r["Payee"]) & (found["Amount (€)"] == r["Amount (€)"])
        found.loc[same, ["Main Category", "Subcategory"]] = [r["Main Category"], r["Subcategory"]]
    return mark_excluded(found)


@pytest.fixture
def health(config: Config) -> pd.DataFrame:
    return sorted_book(
        config,
        euro("2026-02-19", -60.0, "Example Apotheke", "Health", "Pharmacy"),
        euro("2026-02-20", 819.0, "Muster Krankenkasse", "Health", "Health Insurance"),  # more than was paid
        euro("2026-03-01", 59.0, "Online Shop GmbH", "Income", "Refunds"),
        euro("2026-06-14", 55.0, "Muster Krankenkasse", "Health", "Health Insurance"),
        euro("2026-01-14", 55.0, "Muster Krankenkasse", "Health", "Health Insurance"),  # before the payment
    )


def test_an_insurance_pays_back_a_part(config: Config, health: pd.DataFrame) -> None:
    splits, paid = Splits(config), row(health, "Example Apotheke", -60)
    found = maybe_refund(splits, health, paid)
    assert found["Amount (€)"].tolist() == [55.0, 819.0, 59.0]  # the same kind of spending first
    back = found[found["Payee"] == "Muster Krankenkasse"].iloc[0]
    assert splits.refund(paid, back) == 55
    assert who_owes(splits)[["Open", "Status"]].values.tolist() == [[0.0, "paid back"]]
    after = with_splits(health, splits)
    assert month_totals(after, "2026-02")[0]["Health > Pharmacy"] == 5
    assert maybe_refund(splits, health, paid)["Amount (€)"].tolist() == [819.0, 59.0]  # used once
    with pytest.raises(ValueError, match="Nothing"):
        splits.refund(paid, back)


def test_the_same_shop_comes_first(config: Config) -> None:
    book = sorted_book(
        config,
        euro("2026-02-19", -60.0, "Webshop Example", "Shopping", "Clothing"),
        euro("2026-02-25", 60.0, "Someone Else GmbH", "Shopping", "Clothing"),
        euro("2026-03-01", 20.0, "Webshop Payments", "Income", "Refunds"),
    )
    found = maybe_refund(Splits(config), book, row(book, "Webshop Example", -60))
    assert found["Amount (€)"].tolist() == [20.0, 60.0]


def test_money_of_an_expected_friend_goes_to_their_share(splits: Splits, book: pd.DataFrame) -> None:
    bill = row(book, "GRILL HOUSE", -2800)
    assert splits.refund(bill, row(book, "Mr ANNA E", 700)) == 700
    assert list(splits.bills[dinner(book)]["shares"]) == ["Anna", "Ben", "Max"]
    assert status(splits)["Anna 2026-10"] == (0.0, "paid back")
    # nobody named it, so the sender gets a share of their own; the three friends still owe what they owed
    assert splits.refund(bill, row(book, "SOMEBODY", 700)) == 700
    assert splits.owed(dinner(book), "Ben") == 700


def test_a_shop_is_not_hidden_from_gemini_but_a_friend_is(
    config: Config, health: pd.DataFrame, book: pd.DataFrame
) -> None:
    splits = Splits(config)
    splits.refund(row(health, "Example Apotheke", -60), row(health, "Online Shop GmbH", 59))
    splits.refund(row(book, "GRILL HOUSE", -2800), row(book, "Mr ANNA E", 700))
    assert splits.people() == ["Mr ANNA E"] and len(splits.friends()) == 2
    assert Splits(config).people() == ["Mr ANNA E"]


def test_page_marks_a_refund_that_is_already_here(page: Callable[[], AppTest], book: pd.DataFrame) -> None:
    at, tx_id = page(), dinner(book)
    at.selectbox(key="split month").set_value("2026-10").run()
    at.selectbox(key="split payment|2026-10").set_value(tx_id).run()
    at.selectbox(key=f"split refund|{tx_id}").set_value(row(book, "Mr ANNA E", 700)["tx_id"]).run()
    at = click(ok(at), "split refunded|")
    assert "Nobody, as far as Kubera knows." in texts(at) and "Mr ANNA E: 700.00 ₹, paid back" in texts(at)


def test_who_pays_everything() -> None:
    assert pays_all(["TK"]) and pays_all(["Insurance"]) and pays_all(["Muster Krankenkasse"])
    assert not pays_all(["Anna"]) and not pays_all(["Anna", "TK"]) and not pays_all([])
    assert equal_shares(90, ["Anna", "Ben"]) == {"Anna": 30, "Ben": 30}
    assert equal_shares(90, ["Anna", "Ben"], everything=True) == {"Anna": 45, "Ben": 45}


def test_an_unnamed_insurance_is_found(config: Config, health: pd.DataFrame) -> None:
    splits, paid = Splits(config), row(health, "Example Apotheke", -60)
    splits.split(paid, {"Insurance": 60.0})
    found = maybe_back(splits, health, str(paid["tx_id"]), "Insurance")
    assert set(found["Payee"]) == {"Muster Krankenkasse"}


def test_page_notes_medicine_and_two_friends_who_pay_everything(
    page: Callable[[], AppTest], config: Config, book: pd.DataFrame
) -> None:
    at = page()
    at.text_input(key="note what").set_value("Apotheke")
    at.text_input(key="note friends").set_value("TK")
    at.number_input(key="note amount").set_value(60.0)
    at = click(at, "Note it")
    assert "to come back from TK (60.00 ₹)" in texts(at)  # an insurance: all of it
    at.text_input(key="note what").set_value("Tickets")
    at.text_input(key="note friends").set_value("Anna, Ben")
    at.date_input(key="note day").set_value(dt.date(2026, 11, 3))
    at.number_input(key="note amount").set_value(900.0)
    at.radio(key="note part").set_value("Everything, in equal parts")
    at = click(at, "Note it")
    assert "to come back from Anna, Ben (450.00 ₹ each)" in texts(at)
    canteen = str(row(book, "CANTEEN", -900)["tx_id"])
    at.selectbox(key="plan|2").set_value(canteen).run()
    click(ok(at), "plan 2 split|")
    assert Splits(config).bills[canteen]["shares"] == {"Anna": 450.0, "Ben": 450.0}


def test_one_refund_covers_two_payments(config: Config) -> None:
    book = table(
        config, upi(1, -60, "CHEMIST A", "medicine"), upi(2, -40, "B", "medicine"), upi(9, 90, "INS")
    )
    splits, money = Splits(config), row(book, "INS", 90)
    assert str(money["tx_id"]) in set(maybe_refund(splits, book, row(book, "CHEMIST A", -60))["tx_id"])
    assert splits.refund(row(book, "CHEMIST A", -60), money, 55) == 55
    assert splits.refund(row(book, "B", -40), money) == 35  # the rest of it
    assert month_totals(with_splits(book, splits), "2026-11")[0].to_dict() == {"Health > Pharmacy": 10}


def test_undo_of_a_wrong_choice_leaves_no_debt(splits: Splits, book: pd.DataFrame, config: Config) -> None:
    lunch, money = row(book, "CANTEEN", -900), row(book, "SOMEBODY", 700)
    splits.refund(lunch, money)
    splits.undo(str(money["tx_id"]), str(lunch["tx_id"]), "SOMEBODY")
    assert str(lunch["tx_id"]) not in splits.bills and splits.left(money) == 700
    # a promised share stays open after an undo
    splits.refund(row(book, "GRILL HOUSE", -2800), row(book, "Mr ANNA E", 700))
    splits.undo(str(row(book, "Mr ANNA E", 700)["tx_id"]), dinner(book), "Anna")
    assert splits.owed(dinner(book), "Anna") == 700


def test_a_refund_that_counts_nowhere_is_reported(splits: Splits, book: pd.DataFrame) -> None:
    splits.refund(row(book, "GRILL HOUSE", -2800), row(book, "Mr ANNA E", 700))
    assert problems(splits, book) == []
    assert "no longer in your statements" in problems(splits, book[book["Payee"] != "GRILL HOUSE"])[0]
    assert "from Anna are no longer" in problems(splits, book[book["Payee"] != "Mr ANNA E"])[0]
    bill = book["Payee"] == "GRILL HOUSE"
    assert "no category" in problems(splits, book.assign(**{"Main Category": ""}))[0]
    own = book.copy()
    own.loc[bill, "Excluded from Disposable Income"] = True
    assert "own transfer" in problems(splits, own)[0]


def test_page_warns_when_a_marked_payment_is_gone(
    page: Callable[[], AppTest], splits: Splits, book: pd.DataFrame
) -> None:
    splits.refund(row(book, "GRILL HOUSE", -2800), row(book, "Mr ANNA E", 700))
    cli._in_rupees(book[book["Payee"] != "GRILL HOUSE"]).to_csv("out/transactions_inr.csv", index=False)
    shown = [w.value for w in page().warning]
    assert any("1 of your refunds need a look" in w for w in shown)


@settings(max_examples=60, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture])
@given(st.lists(st.tuples(st.integers(0, 5), st.integers(0, 9), st.integers(0, 9), st.integers(1, 90000))))
def test_no_cent_appears_or_disappears(
    tmp_path_factory: pytest.TempPathFactory, book: pd.DataFrame, steps: list[tuple[int, int, int, int]]
) -> None:
    """Any order of clicks: the total stays, no money is used twice, nobody pays more than the share."""
    splits = Splits(Config(state_dir=tmp_path_factory.mktemp("s")))
    paid, came = (book[book["Amount (€)"] < 0], book[book["Amount (€)"] > 0])
    for what, a, b, cents in steps:
        bill, money = paid.iloc[a % len(paid)], came.iloc[b % len(came)]
        tx_id = str(bill["tx_id"])
        try:
            if what == 0:
                splits.split(bill, equal_shares(-float(bill["Amount (€)"]), ["Anna", "Ben"][: 1 + b % 2]))
            elif what in (1, 2):
                splits.refund(bill, money, cents / 100 if what == 1 else None)
            elif what == 3 and splits.back:
                one = splits.back[a % len(splits.back)]
                splits.undo(one["money"], one["bill"], one["friend"])
            elif what == 4:
                splits.remove(tx_id)
            elif tx_id in splits.bills:
                splits.close(tx_id, next(iter(splits.bills[tx_id]["shares"])), CASH)
        except ValueError:
            pass  # refused with a reason
    after = with_splits(book, splits)
    assert round(float(after["Amount (€)"].sum()), 2) == round(float(book["Amount (€)"].sum()), 2)
    assert after["tx_id"].is_unique and all(splits.left(m) >= 0 for _, m in came.iterrows())
    for tx_id, one_bill in splits.bills.items():
        assert round(sum(one_bill["shares"].values()), 2) <= one_bill["amount"]
        assert all(splits.owed(tx_id, f) >= 0 for f in one_bill["shares"])
