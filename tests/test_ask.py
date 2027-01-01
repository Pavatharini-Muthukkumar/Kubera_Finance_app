"""Questions about transfers: names stay here, the model's query is checked, Kubera counts."""

from __future__ import annotations

import datetime as dt
import importlib.util
import json
from collections.abc import Callable
from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest
from test_transfers import frame

from kubera.ask import NotUnderstood, Query, find_people, hide_names, prompt_for, run_query, to_query
from kubera.config import Config, Person
from kubera.transfers import own_transfers
from kubera.transform import harmonize

# Max has Jane's relative "Doe" among the receivers, as in a family with a shared last name
PEOPLE = [Person("Jane Doe", accounts=["N26"]), Person("Max Muster", accounts=["DKB"]), Person("Doe")]


@pytest.fixture
def family(tmp_path: Path) -> Config:
    return Config(people=PEOPLE, state_dir=tmp_path / ".state")


def people(config: Config, text: str) -> list[list[str]]:
    return [who for _, _, who in find_people(text, config).mentions]


def raw(**query: object) -> str:
    empty = {"from": None, "to": None, "both_ways": False, "first_month": None, "last_month": None}
    return json.dumps({"about": "transfers", **empty, **query})


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("max to jane", [["Max Muster"], ["Jane Doe"]]),
        ("Max Muster to Jane Doe", [["Max Muster"], ["Jane Doe"]]),
        ("Doe, Jane", [["Jane Doe"]]),
        ("max to doe", [["Max Muster"], ["Jane Doe", "Doe"]]),  # two people fit: ask
        ("max doe", [["Max Muster"], ["Jane Doe", "Doe"]]),  # no "to" between two people
        ("how much did mustre send", [["Max Muster"]]),  # a typo
        ("how much did I send", [["Jane Doe", "Max Muster"]]),  # a relative without an account is not "I"
        ("how much on food", []),
    ],
)
def test_people_in_a_question(family: Config, text: str, expected: list[list[str]]) -> None:
    assert people(family, text) == expected


def test_i_and_my_are_asked_once(family: Config) -> None:
    question = find_people("How much did I move between my accounts?", family)
    assert list(question.unclear) == ["I"]
    hidden, behind = hide_names(question, {"I": "Jane Doe"}, [])
    assert hidden == "How much did Person1 move between Person1 accounts?" and behind == {
        "Person1": "Jane Doe"
    }


def test_no_known_name_or_account_number_reaches_the_model(family: Config) -> None:
    question = find_people("Did Max send doe or Selvi money from 123456789 in August?", family)
    hidden, behind = hide_names(question, {"doe": "Doe"}, ["selvi", "august", "money"])
    assert hidden == "Did Person1 send Person2 or Unknown1 money from # in August?"
    assert behind == {"Person1": "Max Muster", "Person2": "Doe", "Unknown1": "?selvi"}
    sent = prompt_for(hidden, dt.date(2026, 12, 1)).lower()
    assert not any(name in sent for name in ("max", "muster", "jane", "doe ", "selvi", "123456789"))


BEHIND = {"Person1": "Max Muster", "Person2": "Doe", "Unknown1": "?selvi"}


def test_a_good_query_is_accepted() -> None:
    answer = raw(**{"from": "Person1", "to": "Person2", "first_month": "2026-08", "last_month": "2026-08"})
    assert to_query(answer, BEHIND) == Query("Max Muster", "Doe", False, "2026-08", "2026-08")


@pytest.mark.parametrize(
    "answer",
    [
        "no json",
        "[]",
        raw(about="other"),
        raw(),  # nobody named
        raw(**{"from": "Person1"}),  # the model forgot Person2
        raw(**{"from": "Person1", "to": "Person9"}),
        raw(**{"from": "Person1", "to": ["Person2"]}),
        raw(**{"from": "Person1", "to": "Person2", "first_month": "August"}),
        raw(**{"from": "Person1", "to": "Person2", "first_month": "2026-13"}),
        raw(**{"from": "Person1", "to": "Person2", "first_month": "2026-09", "last_month": "2026-08"}),
    ],
)
def test_anything_else_is_refused(answer: str) -> None:
    with pytest.raises(NotUnderstood):
        to_query(answer, BEHIND)


def test_an_unknown_person_is_named_to_the_owner() -> None:
    with pytest.raises(NotUnderstood, match='do not know "selvi"'):
        to_query(raw(**{"from": "Person1", "to": "Unknown1"}), BEHIND)


def answer(config: Config, query: Query) -> list[str]:
    max_ = frame(
        "DKB",
        "2",
        "EUR",
        ("2026-11-03", -200.0, "Jane Doe"),
        ("2026-11-09", -100.0, "Doe"),
        ("2026-10-09", -7.0, "Doe"),
        ("2026-11-20", -500.0, "Max Muster"),
    )
    jane = frame("N26", "1", "EUR", ("2026-11-04", 200.0, "Max Muster"), ("2026-11-06", -30.0, "Max Muster"))
    rupees = frame("DKB", "3", "INR", ("2026-11-09", -900.0, "Doe"))
    book = harmonize([max_, jane, rupees], config)
    return run_query(query, own_transfers(book, config), sorted(book["Month"].unique())).lines


NOV = ("2026-11", "2026-11")


def test_a_relative_with_the_same_last_name_is_never_mixed_in(family: Config) -> None:
    assert answer(family, Query("Max Muster", "Jane Doe", False, *NOV)) == [
        "Max Muster sent Jane Doe 200.00 € in 2026-11, in 1 transfer."  # in both statements, counted once
    ]
    assert answer(family, Query("Max Muster", "Doe", False, *NOV)) == [
        "Max Muster sent Doe 100.00 € in 2026-11, in 1 transfer.",
        "Max Muster sent Doe 900.00 ₹ in 2026-11, in 1 transfer.",
    ]


def test_both_ways_own_accounts_and_anybody(family: Config) -> None:
    both = answer(family, Query("Max Muster", "Jane Doe", True, *NOV))
    assert both[1] == "Jane Doe sent Max Muster 30.00 € in 2026-11, in 1 transfer."
    own = answer(family, Query("Max Muster", "Max Muster", False, *NOV))
    assert own == ["Max Muster moved 500.00 € between their own accounts in 2026-11, in 1 transfer."]
    (euros, _) = answer(family, Query("Max Muster", None, False, *NOV))
    assert euros == "Max Muster sent other people 300.00 € in 2026-11, in 2 transfers."  # without the 500


def test_no_time_means_everything_and_says_so(family: Config) -> None:
    assert (
        "107.00 € from 2026-10 to 2026-11" in answer(family, Query("Max Muster", "Doe", False, None, None))[0]
    )


def test_a_month_without_statements_is_not_reported_as_nothing(family: Config) -> None:
    none, hint = answer(family, Query("Max Muster", "Doe", False, "2026-12", "2026-12"))
    assert "no transfer" in none and "cover 2026-10 to 2026-11" in hint


SCRIPT = "from pathlib import Path\nfrom kubera.page import main\nmain(Path('out'))\n"
TOML = """
[[person]]
name = "Jane Doe"
accounts = ["N26"]
[[person]]
name = "Max Muster"
accounts = ["DKB"]
[[person]]
name = "Doe"
"""


@pytest.fixture
def page(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, family: Config) -> Callable[[str], AppTest]:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("KUBERA_STATE_DIR", ".state")
    for var in ("KUBERA_CONFIG", "GEMINI_API_KEY"):
        monkeypatch.delenv(var, raising=False)
    Path("kubera.toml").write_text(TOML, encoding="utf-8")
    Path("out").mkdir()
    rows = [("2026-11-03", -200.0, "Jane Doe"), ("2026-11-09", -100.0, "Doe")]
    harmonize([frame("DKB", "2", "EUR", *rows)], family).to_csv("out/transactions.csv", index=False)

    def go(question: str) -> AppTest:
        at = AppTest.from_string(SCRIPT, default_timeout=60).run()
        at.chat_input(key="question").set_value(question).run()
        assert not at.exception, at.exception
        return at

    return go


def said(at: AppTest) -> str:
    return "\n".join(t.value for t in at.chat_message[1].text)


def test_page_asks_who_is_meant_before_it_gives_a_number(
    page: Callable[[str], AppTest], monkeypatch: pytest.MonkeyPatch
) -> None:
    prompts: list[str] = []

    def generate(prompt: str) -> str:
        prompts.append(prompt)
        return raw(**{"from": "Person1", "to": "Person2"})

    monkeypatch.setattr("kubera.page.gemini_generator", lambda model: generate)
    at = page("How much did Max send to Doe?")
    assert prompts == [] and "sent" not in said(at)
    at.chat_message[1].radio[0].set_value("Doe").run()
    assert "Max Muster sent Doe 100.00 €" in said(at)
    at.selectbox(key="month").select_index(0).run()  # another click must not ask the model again
    assert len(prompts) == 1 and "Max" not in prompts[0]


def test_page_without_a_key_says_what_to_do(page: Callable[[str], AppTest]) -> None:
    assert "GEMINI_API_KEY" in said(page("How much did Max send to Jane?"))


def test_page_explains_what_it_cannot_answer(
    page: Callable[[str], AppTest], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("kubera.page.gemini_generator", lambda model: lambda prompt: raw(about="other"))
    assert "only answer who sent how much" in said(page("How much did Max spend on food?"))
    assert "no person I know" in said(page("How much on food?"))


def test_question_set_for_the_real_model_notices_wrong_queries() -> None:
    path = Path(__file__).parent.parent / "scripts" / "check_questions.py"
    spec = importlib.util.spec_from_file_location("check_questions", path)
    assert spec and spec.loader
    script = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(script)
    refused = [text for text, expected in script.CASES if expected is None]
    assert len(script.check(lambda prompt: raw(about="other"))) == len(script.CASES) - len(refused)
