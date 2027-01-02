"""What a trip cost, and a chat that asks back. Made-up payments only."""

from __future__ import annotations

import datetime as dt
import json
from collections.abc import Callable
from pathlib import Path

import pandas as pd
import pytest
from streamlit.testing.v1 import AppTest
from test_ask import SCRIPT, TOML
from test_transfers import frame

from kubera.ask import ASKED, AskBack, NotUnderstood, OtherTopic, Query, to_query, understand
from kubera.config import Config, Person
from kubera.page import plain
from kubera.transform import harmonize, mark_excluded
from kubera.trips import Trip, Trips, cost, find_parts, known_stays

PEOPLE = [Person("Jane Doe", accounts=["N26"]), Person("Max Muster", accounts=["DKB", "easybank"])]
ITALY = Trip("Italy", "IT", None, "2026-03-10", "2026-03-17")
KINDS = {
    "TRATTORIA ROMA IT": ("Dining Out", "Restaurant"),
    "ENI ROMA IT": ("Car", "Fuel"),
    "Ryanair": ("Leisure", "Travel"),
    "Hotel Sole": ("", ""),
    "Landlord": ("Housing", "Rent"),
    "Supermarket": ("Groceries", "Supermarket"),
    "MUSEO ROMA IT": ("Leisure", "Sports"),
    "ACME": ("Income", "Salary"),
    "Kiosk": ("", ""),
}


@pytest.fixture
def config(tmp_path: Path) -> Config:
    return Config(people=PEOPLE, state_dir=tmp_path / ".state")


def trip_book(config: Config) -> pd.DataFrame:
    card = [
        ("2026-03-11", -200.0, "TRATTORIA ROMA IT"),
        ("2026-03-12", -190.0, "ENI ROMA IT"),
        ("2026-03-13", 10.0, "ENI ROMA IT"),  # money back
        ("2026-03-19", -15.0, "MUSEO ROMA IT"),  # booked after the last day
        ("2026-03-30", -99.0, "MUSEO ROMA IT"),  # much too late
        ("2025-06-01", -50.0, "TRATTORIA ROMA IT"),  # an older trip
    ]
    bank = [
        ("2026-02-02", -310.0, "Ryanair"),
        ("2026-02-20", -480.0, "Hotel Sole"),
        ("2026-02-21", -40.0, "Supermarket"),
        ("2026-03-15", -900.0, "Landlord"),
        ("2026-03-15", 3000.0, "ACME"),
    ]
    jane = frame("N26", "3", "EUR", ("2026-03-14", -60.0, "Kiosk"))
    book = harmonize([frame("easybank", "1", "EUR", *card), frame("DKB", "2", "EUR", *bank), jane], config)
    book["Main Category"] = [KINDS[p][0] for p in book["Payee"]]
    book["Subcategory"] = [KINDS[p][1] for p in book["Payee"]]
    return mark_excluded(book)


def names(rows: pd.DataFrame) -> list[tuple[str, float]]:
    return list(zip(rows["Payee"], rows["Amount (€)"], strict=True))


def test_days_are_counted_bookings_suggested_and_rent_left_out(config: Config) -> None:
    parts = find_parts(ITALY, trip_book(config), config)
    assert sorted(names(parts.counted)) == [
        ("ENI ROMA IT", -190.0),
        ("ENI ROMA IT", 10.0),
        ("Kiosk", -60.0),
        ("TRATTORIA ROMA IT", -200.0),
    ]
    # the country first, then the nearest booking; not the supermarket, not a payment weeks later
    assert names(parts.suggested) == [("MUSEO ROMA IT", -15.0), ("Hotel Sole", -480.0), ("Ryanair", -310.0)]
    assert names(parts.home) == [("Landlord", -900.0)]


def test_cost_of_one_person_counts_only_their_accounts(config: Config) -> None:
    trip = Trip("Italy", "IT", "Jane Doe", ITALY.first, ITALY.last)
    parts = find_parts(trip, trip_book(config), config)
    assert names(parts.counted) == [("Kiosk", -60.0)] and len(parts.accounts) == 1
    assert cost(trip, parts.counted)[0] == [
        "Jane Doe's trip to Italy from 2026-03-10 to 2026-03-17 cost 60.00 €, in 1 payment."
    ]


def test_euros_and_rupees_are_not_added(config: Config) -> None:
    rows = [
        frame("DKB", "2", "EUR", ("2026-03-11", -5.0, "A")),
        frame("HDFC", "4", "INR", ("2026-03-11", -700.0, "B")),
    ]
    parts = find_parts(ITALY, harmonize(rows, config), config)
    lines, table = cost(ITALY, parts.counted)
    assert len(lines) == 2 and "5.00 €" in lines[0] and "700.00 ₹" in lines[1]
    assert table["Category"].tolist() == ["No category yet"] * 2


def test_nothing_found_is_said(config: Config) -> None:
    lines, table = cost(ITALY, trip_book(config).head(0))
    assert lines[0].startswith("I found no spending") and table.empty


def test_stays_in_a_country_help_to_remember_the_days(config: Config) -> None:
    book = trip_book(config)
    assert known_stays(Trip("Italy", "IT"), book, config) == [
        ("2026-03-30", "2026-03-30"),
        ("2026-03-11", "2026-03-19"),
        ("2025-06-01", "2025-06-01"),
    ]
    assert known_stays(Trip("Rome"), book, config) == []


def test_what_was_ticked_is_remembered(config: Config) -> None:
    Trips(config).remember(ITALY, ["b", "a"], ["c"])
    assert Trips(config).choices(ITALY) == {"added": ["a", "b"], "left out": ["c"]}
    assert Trips(config).choices(Trip("Spain")) == {"added": [], "left out": []}


def trip(**changes: object) -> str:
    shape = {"about": "trip", "place": "Italy", "country": "IT", "person": None}
    return json.dumps(shape | {"first_day": None, "last_day": None, "continues": False} | changes)


@pytest.mark.parametrize(
    "changes",
    [
        {"place": ""},
        {"place": None},
        {"place": "x" * 61},
        {"country": "Italy"},
        {"first_day": "2026-03-17", "last_day": "2026-03-10"},
        {"first_day": "March", "last_day": "April"},
        {"person": "Person7"},
    ],
)
def test_a_wrong_trip_is_refused(changes: dict[str, object]) -> None:
    with pytest.raises(NotUnderstood):
        understand(trip(**changes), {})


def test_a_trip_needs_both_days_and_the_person_who_was_named() -> None:
    assert understand(trip(first_day="2026-03-10"), {})[0] == Trip("Italy", "IT")
    with pytest.raises(NotUnderstood):
        understand(trip(), {"Person1": "Jane Doe"})
    both = {"Person1": "Jane Doe", "Person2": "Max Muster"}
    assert understand(trip(), both)[0] == Trip("Italy", "IT")  # two people: all accounts


def test_one_country_is_a_trip_because_few_payments_say_a_country() -> None:
    def query(sql: str) -> str:
        return json.dumps({"about": "query", "title": "t", "sql": sql})

    with pytest.raises(NotUnderstood, match="trip"):
        understand(query("SELECT name FROM spending WHERE country = 'IT'"), {})
    understand(query("SELECT DISTINCT country FROM spending"), {})
    assert understand(trip(place="italy"), {})[0] == Trip("Italy", "IT")


def test_the_sum_of_all_months_is_no_answer_to_per_month() -> None:
    def query(sql: str) -> str:
        return json.dumps({"about": "query", "title": "Monthly salary", "sql": sql})

    with pytest.raises(NotUnderstood, match="group by month"):
        understand(query("SELECT SUM(amount) AS monthly_salary FROM income"), {}, [], "our salary per month?")
    understand(query("SELECT month, SUM(amount) AS s FROM income GROUP BY 1"), {}, [], "salary per month?")
    understand(query("SELECT SUM(amount_per_month) AS s FROM limits"), {}, [], "our monthly limits?")


def test_a_person_written_as_in_a_query_is_accepted() -> None:
    answer = trip(person=":Person1")
    assert understand(answer, {"Person1": "Jane Doe"})[0] == Trip("Italy", "IT", "Jane Doe")


def send(continues: bool, **people: object) -> str:
    empty = {"from": None, "to": None, "first_month": None, "last_month": None}
    return json.dumps({"about": "transfers", "continues": continues} | empty | people)


def test_names_of_before_count_only_when_the_question_continues() -> None:
    behind = {"Person1": "Jane Doe", "Person2": "Max Muster"}
    earlier = ["How much did Person1 send to Person2?"]
    both = {"from": "Person1", "to": "Person2"}
    query, must_use, continues = understand(send(True, **both), behind, [], "and in May?", earlier)
    assert query == Query("Jane Doe", "Max Muster", False, None, None)
    assert must_use == set(behind) and continues
    with pytest.raises(NotUnderstood):  # it continues, but forgot one of them
        understand(send(True, **{"from": "Person1"}), behind, [], "and in May?", earlier)
    with pytest.raises(NotUnderstood):  # it does not continue, so nobody was named
        understand(send(False, **both), behind, [], "and in May?", earlier)
    only = understand(send(True, **{"from": "Person2"}), behind, [], "and Person2?", earlier)
    assert only[1] == {"Person2"}


def test_kubera_asks_back_at_most_twice() -> None:
    answer = json.dumps({"about": "ask", "question": "When did  you move?", "continues": True})
    assert understand(answer, {}, [], "since we moved")[0] == AskBack("When did you move?")
    twice = ["q", ASKED + "When?", "soon", ASKED + "Which month?"]
    with pytest.raises(NotUnderstood, match="do not ask again"):
        understand(answer, {}, [], "no idea", twice)
    with pytest.raises(NotUnderstood):
        understand(json.dumps({"about": "ask", "question": ""}), {})
    with pytest.raises(OtherTopic):
        understand(json.dumps({"about": "other"}), {}, [], "q", ["before"])


@pytest.fixture
def chat(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, config: Config) -> Callable[..., AppTest]:
    """The real page with a model that gives the listed answers, one per question."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("KUBERA_STATE_DIR", ".state")
    monkeypatch.delenv("KUBERA_CONFIG", raising=False)
    Path("kubera.toml").write_text(TOML, encoding="utf-8")
    Path("out").mkdir()
    trip_book(config).to_csv("out/transactions.csv", index=False)

    def start(*answers: str) -> AppTest:
        left, prompts = list(answers), []

        def generate(prompt: str) -> str:
            prompts.append(prompt)
            return left.pop(0)

        monkeypatch.setattr("kubera.page.gemini_generator", lambda model: generate)
        at = AppTest.from_string(SCRIPT, default_timeout=60).run()
        at.session_state["prompts"] = prompts
        return at

    return start


def ask(at: AppTest, text: str) -> AppTest:
    at.chat_input(key="question").set_value(text).run()
    assert not at.exception, at.exception
    return at


def said(at: AppTest) -> str:
    return "\n".join(t.value for t in at.chat_message[1].text)


def test_page_asks_for_the_days_suggests_bookings_and_remembers_them(chat: Callable[..., AppTest]) -> None:
    at = ask(chat(trip()), "How much did we spend in Italy?")
    assert "When were you in Italy?" in said(at) and "cost" not in said(at)
    days = next(d for d in at.date_input if str(d.key).startswith("days|"))
    days.set_value((dt.date(2026, 3, 10), dt.date(2026, 3, 17))).run()
    assert "cost 440.00 €" in said(at)  # 200 + 190 - 10 + 60, without the rent
    for box in [c for c in at.checkbox if "Ryanair" in c.label or "Hotel" in c.label]:
        box.check()
    at.run()
    assert not at.exception and "cost 1,230.00 €" in said(at)
    at = ask(chat(trip(first_day="2026-03-10", last_day="2026-03-17")), "Italy from 10 to 17 March?")
    assert "cost 1,230.00 €" in said(at)  # another day: nothing to tick again


def test_a_known_stay_can_be_chosen_with_one_click(chat: Callable[..., AppTest]) -> None:
    at = ask(chat(trip()), "How much did we spend in Italy?")
    next(b for b in at.button if "2026-03-11 to 2026-03-19" in b.label).click().run()
    assert not at.exception and "from 2026-03-11 to 2026-03-19" in said(at)


def test_a_question_back_and_the_answer_go_together(chat: Callable[..., AppTest]) -> None:
    back = json.dumps({"about": "ask", "question": "When did you move?", "continues": False})
    spent = {"about": "spending", "category": None, "shop": None, "person": None, "continues": True}
    at = chat(back, json.dumps(spent | {"first_month": "2026-03", "last_month": "2026-03"}))
    assert "When did you move?" in said(ask(at, "How much since we moved?"))
    assert "You spent" in said(ask(at, "in March"))
    prompt = at.session_state["prompts"][1]
    assert "- How much since we moved?" in prompt and ASKED + "When did you move?" in prompt


def test_bank_text_in_a_tick_box_is_not_markup() -> None:
    assert plain("C *x* [a](b)") == r"C \*x\* \[a\]\(b\)"


def test_a_month_is_not_the_days_of_a_trip() -> None:
    july = {
        "about": "trip",
        "place": "Italy",
        "country": "IT",
        "first_day": "2026-07-01",
        "last_day": "2026-07-31",
    }
    assert to_query(json.dumps(july), {}, (), "I was in Italy in July, what did it cost") == Trip(
        "Italy", "IT"
    )
    exact = to_query(json.dumps(july), {}, (), "Italy from 1 to 31 July")
    assert exact == Trip("Italy", "IT", None, "2026-07-01", "2026-07-31")


def test_the_country_code_comes_from_kubera_not_from_the_model() -> None:
    for given in (None, "FR"):
        said = json.dumps({"about": "trip", "place": "italy", "country": given})
        assert to_query(said, {}, (), "how much in Italy") == Trip("Italy", "IT")
    rome = json.dumps({"about": "trip", "place": "Rome", "country": "IT"})
    assert to_query(rome, {}, (), "how much in Rome") == Trip("Rome", "IT")
