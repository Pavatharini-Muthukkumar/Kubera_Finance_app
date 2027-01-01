"""Ask the real Gemini model a fixed set of made-up questions and compare its queries with the right ones.

Usage: .venv\\Scripts\\python.exe scripts\\check_questions.py   (needs GEMINI_API_KEY; sends no private data)
"""

from __future__ import annotations

import datetime as dt
import re
import statistics
import sys
import tempfile
import time
from dataclasses import replace
from pathlib import Path

import pandas as pd
from dotenv import load_dotenv

from kubera.ask import FreeQuery, NotUnderstood, Query, Spending, prompt_for, to_query
from kubera.budgets import Budgets
from kubera.categorize import GeminiUnavailable, Generate, gemini_generator
from kubera.config import Config, Person, load_config
from kubera.extractors.common import to_frame
from kubera.query import find_answer
from kubera.schema import CATEGORIES
from kubera.transform import harmonize, mark_excluded

TODAY = dt.date(2026, 12, 15)
A, B = "Anna", "Ben"
CATEGORY_NAMES = [
    n for m, subs in CATEGORIES.items() if m != "Income" for n in (m, *(f"{m} > {s}" for s in subs))
]
AUGUST, NOVEMBER = "2026-08", "2026-11"
CASES: list[tuple[str, Query | Spending | None]] = [
    ("How much did Person1 send to Person2 in August?", Query(A, B, False, AUGUST, AUGUST)),
    ("how much monez did Person1 sent Person2 last month", Query(A, B, False, NOVEMBER, NOVEMBER)),
    ("What did Person1 get from Person2 in November 2026?", Query(B, A, False, NOVEMBER, NOVEMBER)),
    ("Person1 Person2 how much send", Query(A, B, False, None, None)),
    ("transfers between Person1 and Person2 this year", Query(A, B, True, "2026-01", "2026-12")),
    ("How much did Person1 send this month?", Query(A, None, False, "2026-12", "2026-12")),
    ("How much did other people send to Person1 in total?", Query(None, A, False, None, None)),
    ("How much did Person1 move between Person1 own accounts in August", Query(A, A, False, AUGUST, AUGUST)),
    ("From June to August, how much went from Person1 to Person2?", Query(A, B, False, "2026-06", AUGUST)),
    ("How much did Person1 send Person2 in December 2025?", Query(A, B, False, "2025-12", "2025-12")),
    ("how much spent in groceries on average each month", Spending("Groceries", None, None, None, None)),
    ("How much did Person1 spend on restaurants?", Spending("Dining Out > Restaurant", None, A, None, None)),
    ("what did we spend in november", Spending(None, None, None, NOVEMBER, NOVEMBER)),
    ("How much at Lidl this year?", Spending(None, "lidl", None, "2026-01", "2026-12")),
    ("How much did we pay Unknown1 in August?", Spending(None, "selvi", None, AUGUST, AUGUST)),
    ("average electricity cost per month", Spending("Housing > Electricity", None, None, None, None)),
    ("taxi costs since September", Spending("Mobility > Taxi", None, None, "2026-09", "2026-12")),
    ("Should I buy shares?", None),
]


def check(generate: Generate) -> list[str]:
    """One line per question whose query is not the right one."""
    wrong = []
    for text, expected in CASES:
        names = {"Person1": A} | ({"Person2": B} if "Person2" in text else {})
        names = {k: v for k, v in names.items() if k in text} | {"Unknown1": "?selvi"}
        try:
            raw = generate(prompt_for(text, CATEGORY_NAMES, TODAY))
            got: Query | Spending | FreeQuery | None = to_query(raw, names, CATEGORY_NAMES, text)
        except NotUnderstood:
            got = None
        if isinstance(got, (Query, Spending)) and got.first and got.last is None:
            got = replace(got, last="2026-12")  # "this year", "since": open or until today
        if isinstance(got, FreeQuery) and expected is not None and same_as(got, expected):
            continue
        if got != expected:
            wrong.append(f"{text}\n    expected {expected}\n    got      {got}")
    return wrong


def same_as(got: FreeQuery, expected: Query | Spending) -> bool:
    """The model may write its own query instead: then it must read the right table, people and months."""
    table = "transfers" if isinstance(expected, Query) else "spending"
    people = [expected.sender, expected.receiver] if isinstance(expected, Query) else [expected.person]
    parameters = [f":Person{1 if p == A else 2}" for p in people if p]
    if isinstance(expected, Spending) and expected.shop == "selvi":
        parameters.append(":Unknown1")
    months = [m for m in (expected.first, expected.last) if m]
    return all(part in got.sql for part in [table, *parameters, *months])


# a made-up household: (date, amount, name, main category, subcategory)
CARD = [
    ("2026-07-10", -60.0, "ENI STAZIONE ROMA IT", "Car", "Fuel"),
    ("2026-07-11", -45.0, "TRATTORIA SOLE ROMA IT", "Dining Out", "Restaurant"),
    ("2026-07-12", -35.0, "PIZZERIA LUNA ROMA IT", "Dining Out", "Restaurant"),
    ("2026-07-20", -70.0, "ARAL BERLIN DE", "Car", "Fuel"),
    ("2026-11-02", -12.99, "NETFLIX AMSTERDAM NL", "Leisure", "Subscription"),
]
BANK = [
    *((f"2026-{m:02d}-01", 3000.0, "Arbeit GmbH", "Income", "Salary") for m in range(7, 12)),
    *((f"2026-{m:02d}-03", -900.0, "Hausverwaltung", "Housing", "Rent") for m in range(7, 12)),
    ("2026-08-05", -80.0, "REWE", "Groceries", "Supermarket"),
    ("2026-09-05", -100.0, "REWE", "Groceries", "Supermarket"),
    ("2026-11-05", -120.0, "REWE", "Groceries", "Supermarket"),
]
INDIA = [
    ("2026-10-09", -500.0, "BIG BAZAAR", "Groceries", "Supermarket"),
    ("2026-09-30", 42.0, "Int.Pd:01-07 to 30-09", "Income", "Other Income"),
]
# the numbers that must be in the answer
FREE: list[tuple[str, set[float]]] = [
    ("How much did we spend in Italy, by category?", {60.0, 80.0}),
    ("I was in italz in july, petrol bunk and restaurant spending there", {60.0, 80.0}),
    ("What is the total of our trip to Italy in July?", {140.0}),
    ("What is our salary per month?", {3000.0}),
    ("What were our three largest payments in November?", {900.0, 120.0, 12.99}),
    ("Did we spend more on groceries in August or September?", {80.0, 100.0}),
    ("What is the budget for groceries and how much of it is used in November?", {150.0, 120.0}),
    ("which subscriptions or regular payments do we have", {900.0}),
    ("how much is left each month, income minus spending, in august", {2020.0}),
    ("On which day did we pay REWE the most?", {120.0}),
    ("how much interest did we get", {42.0}),
]


def household(state: Path) -> tuple[pd.DataFrame, Config, Path]:
    config = Config(people=[Person(A, accounts=["DKB"]), Person(B, accounts=["easybank"])], state_dir=state)
    accounts = [("easybank-1", "EUR", CARD), ("DKB-2", "EUR", BANK), ("HDFC-3", "INR", INDIA)]
    frames, chosen = [], {}
    for account, currency, rows in accounts:
        frames.append(
            to_frame(
                [
                    {"Booking Date": d, "Amount (€)": a, "Payee": p, "Currency": currency}
                    | {"IBAN": "", "Purpose": "", "Transaction Type": "Card Payment"}
                    for d, a, p, _, _ in rows
                ],
                iban=account,
                account_name=account,
                source=f"{account}.pdf",
            )
        )
        chosen |= {p: (main, sub) for _, _, p, main, sub in rows}
    book = harmonize(frames, config)
    book["Main Category"] = [chosen[p][0] for p in book["Payee"]]
    book["Subcategory"] = [chosen[p][1] for p in book["Payee"]]
    book["needs_manual_input"] = False
    Budgets(config).set("EUR", "Groceries", 150)
    return mark_excluded(book), config, state


def check_free(generate: Generate, state: Path) -> list[str]:
    """One line per free question whose answer does not contain the right numbers."""
    data, wrong = household(state), []
    for text, expected in FREE:
        prompt = prompt_for(text, CATEGORY_NAMES, TODAY)
        try:
            found = find_answer(prompt, generate, text, {}, CATEGORY_NAMES, data)
            answer = "\n".join([*found.lines, found.table.to_string(), found.sql])
        except (NotUnderstood, GeminiUnavailable) as e:
            answer = f"{type(e).__name__}: {str(e)[:150]}"
        numbers = {
            float(n.replace(",", "")) for n in re.findall(r"\d[\d,]*(?:\.\d+)?", answer.split("SELECT")[0])
        }
        if not expected <= numbers:
            wrong.append(f"{text}\n    expected {sorted(expected)}\n    got      {answer}")
    return wrong


def patient(generate: Generate) -> Generate:
    """Gemini can be overloaded for a moment: wait once, then try again. Says how long each answer took."""

    def ask(prompt: str) -> str:
        start = time.monotonic()
        try:
            return generate(prompt)
        except GeminiUnavailable:
            time.sleep(20)
            return generate(prompt)
        finally:
            seconds.append(time.monotonic() - start)

    return ask


seconds: list[float] = []

if __name__ == "__main__":
    load_dotenv()
    model = patient(gemini_generator(load_config().gemini_model))
    failed = check(model)
    print(f"{len(CASES) - len(failed)} of {len(CASES)} questions understood correctly")
    with tempfile.TemporaryDirectory() as folder:
        failed_free = check_free(model, Path(folder))
    print(f"{len(FREE) - len(failed_free)} of {len(FREE)} free questions answered with the right numbers")
    print(f"seconds per question: median {statistics.median(seconds):.0f}, longest {max(seconds):.0f}")
    print("\n".join(failed + failed_free))
    sys.exit(1 if failed or failed_free else 0)
