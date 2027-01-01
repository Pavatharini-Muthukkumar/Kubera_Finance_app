"""Free queries: read only, people as parameters, currencies apart, and one retry."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator
from pathlib import Path

import pandas as pd
import pytest
from test_ask import PEOPLE, household, raw
from test_transfers import frame

from kubera.ask import FreeQuery, NotUnderstood, OtherTopic, UnknownPerson
from kubera.budgets import Budgets
from kubera.config import Config
from kubera.query import MAX_ROWS, database, find_answer, remarks, run_free
from kubera.transform import harmonize


@pytest.fixture
def family(tmp_path: Path) -> Config:
    return Config(people=PEOPLE, state_dir=tmp_path / ".state")


@pytest.fixture
def db(family: Config, tmp_path: Path) -> Iterator[sqlite3.Connection]:
    Budgets(family).set("EUR", "Groceries", 100)
    for name, balance, date in [("accounts", 5.0, "2026-10-31"), ("accounts_inr", 70.0, "2026-11-30")]:
        pd.DataFrame(
            [{"iban": name, "name": f"{name} 1", "bank": "B", "balance": balance, "balance_date": date}]
        ).to_csv(tmp_path / f"{name}.csv", index=False)
    connection = database(household(family), family, tmp_path)
    yield connection
    connection.close()


def rows(db: sqlite3.Connection, sql: str, **behind: str) -> list[list[object]]:
    return run_free(FreeQuery("t", sql), behind, db).values.tolist()


def test_the_tables_hold_what_the_prompt_says(db: sqlite3.Connection) -> None:
    by = "SELECT currency, SUM(amount) AS total FROM spending GROUP BY currency ORDER BY currency"
    assert rows(db, by) == [["EUR", 158.0], ["INR", 900.0]]  # the 500 to Jane is a transfer, not spending
    assert rows(db, "SELECT receiver, amount, currency FROM transfers") == [["Jane Doe", 500.0, "EUR"]]
    assert rows(db, "SELECT category, amount_per_month, currency FROM limits") == [
        ["Groceries", 100.0, "EUR"]
    ]
    assert sorted(rows(db, "SELECT balance, currency FROM balances")) == [[5.0, "EUR"], [70.0, "INR"]]


def test_people_and_hidden_names_are_parameters(db: sqlite3.Connection) -> None:
    mine = "SELECT currency, SUM(amount) AS total FROM spending WHERE person = :Person1 GROUP BY currency"
    assert rows(db, mine, Person1="Jane Doe") == [["EUR", 30.0]]
    shop = "SELECT COUNT(*) AS n FROM spending WHERE name LIKE '%' || :Unknown1 || '%'"
    assert rows(db, shop, Unknown1="?kiosk") == [[1]]
    assert rows(db, shop, Unknown1="?' OR 1=1 --") == [[0]]


@pytest.mark.parametrize(
    "sql",
    [
        "DELETE FROM spending",
        "DROP TABLE spending",
        "INSERT INTO limits VALUES ('a', 'b', 1)",
        "CREATE TABLE x (y)",
        "ATTACH DATABASE 'stolen.db' AS other",
        "PRAGMA table_info(spending)",
        "SELECT load_extension('x')",
        "SELECT name FROM sqlite_master",
        "SELECT month FROM months; DELETE FROM months",
        "SELECT SUM(amount) AS total FROM spending",  # euros and rupees added
        "SELECT month FROM nowhere",
        "SELECT name FROM spending WHERE category = 'Car > Fuel'",  # two columns
        "SELECT month, month FROM months",
        "WITH RECURSIVE t(n) AS (SELECT 1 UNION ALL SELECT n + 1 FROM t) SELECT COUNT(*) AS n FROM t",
        "SELECT month FROM months WHERE month = :Person7",
        "",
    ],
)
def test_everything_but_a_safe_select_is_refused(db: sqlite3.Connection, sql: str) -> None:
    with pytest.raises(NotUnderstood):
        rows(db, sql)
    assert rows(db, "SELECT COUNT(*) AS n FROM spending") == [[6]]  # nothing changed, still usable


def test_a_name_in_the_question_must_be_used(db: sqlite3.Connection) -> None:
    with pytest.raises(NotUnderstood, match="Person1"):
        rows(db, "SELECT month FROM months", Person1="Jane Doe")
    with pytest.raises(NotUnderstood):  # in quotes it is only a text
        rows(db, "SELECT month FROM months WHERE month = ':Person1'", Person1="Jane Doe")


def test_long_results_are_cut(family: Config, tmp_path: Path) -> None:
    many = [("2026-11-03", -1.0, f"Shop {i}") for i in range(MAX_ROWS + 5)]
    connection = database(harmonize([frame("DKB", "1", "EUR", *many)], family), family, tmp_path)
    assert len(rows(connection, "SELECT name FROM spending")) == MAX_ROWS


def test_country_comes_from_the_card_statement_only(family: Config, tmp_path: Path) -> None:
    card = [
        ("2026-07-03", -60.0, "ENI ROMA IT"),
        ("2026-07-04", -5.0, "SHOP XY"),
        ("2026-07-05", -1.0, "KIT"),
    ]
    bank = frame("DKB", "1", "EUR", ("2026-07-03", -9.0, "Support IT"))
    book = harmonize([frame("easybank", "2", "EUR", *card), bank], family)
    connection = database(book, family, tmp_path)
    assert rows(connection, "SELECT name FROM spending WHERE country = 'IT'") == [["ENI ROMA IT"]]
    hints = remarks(FreeQuery("t", "SELECT name FROM spending WHERE country = 'IT'"), connection)
    assert any("1 of 4 payments say a country" in h for h in hints)


def free(sql: str, title: str = "Spent by Person1") -> str:
    return json.dumps({"about": "query", "title": title, "sql": sql})


GOOD = "SELECT month, currency, SUM(amount) AS total FROM spending WHERE person = :Person1 GROUP BY 1, 2"


def test_a_query_that_fails_goes_back_once_without_any_name(family: Config, tmp_path: Path) -> None:
    answers, prompts = [free("SELECT wrong FROM spending WHERE person = :Person1"), free(GOOD)], []

    def model(prompt: str) -> str:
        prompts.append(prompt)
        return answers[len(prompts) - 1]

    data = (household(family), family, tmp_path)
    found = find_answer("PROMPT", model, "q", {"Person1": "Jane Doe"}, [], data)
    assert found.lines[0] == "Spent by Jane Doe" and found.table["total"].tolist() == ["30.00 €"]
    assert "currency" not in found.table and found.sql == GOOD
    assert len(prompts) == 2 and "no such column" in prompts[1] and "Jane" not in prompts[1]


def test_an_unknown_person_and_another_topic_do_not_go_back(family: Config, tmp_path: Path) -> None:
    calls: list[str] = []
    data = (household(family), family, tmp_path)
    for answer, error in [
        (raw(**{"from": "Person1", "to": "Unknown1"}), UnknownPerson),
        (raw(about="other"), OtherTopic),
    ]:
        with pytest.raises(error):
            find_answer(
                "P",
                lambda p, a=answer: calls.append(p) or a,  # type: ignore[misc,func-returns-value]
                "q",
                {"Person1": "Jane Doe", "Unknown1": "?selvi"},
                [],
                data,
            )
    assert calls == ["P", "P"]


def test_nothing_found_by_a_word_says_that_the_word_may_differ(db: sqlite3.Connection) -> None:
    query = FreeQuery("t", "SELECT month FROM income WHERE name LIKE '%x%'")
    assert any("another way" in line for line in remarks(query, db, nothing=True))
    assert not any("another way" in line for line in remarks(query, db))


def test_interest_is_found_however_the_bank_prints_it(family: Config, tmp_path: Path) -> None:
    names = [
        "Int.Pd:01-07 to 30-09",
        "SB: 12:INT.PD: 6 TO 9",
        "INT ON SB AC [9]",
        "Interest paid till X",
        "Zinsen",
    ]
    other = ["PRINT ONLINE", "INTEL GmbH", "Point on"]
    book = harmonize([frame("HDFC", "1", "INR", *(("2026-11-03", 1.0, n) for n in [*names, *other]))], family)
    book[["Main Category", "Subcategory"]] = ["Income", "Other Income"]
    connection = database(book, family, tmp_path)
    found = rows(connection, "SELECT name FROM income WHERE interest = 1")
    assert sorted(str(r[0]) for r in found) == sorted(names)
