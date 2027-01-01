"""Ask the real Gemini model a fixed set of made-up questions and compare its queries with the right ones.

Usage: .venv\\Scripts\\python.exe scripts\\check_questions.py   (needs GEMINI_API_KEY; sends no private data)
"""

from __future__ import annotations

import datetime as dt
import sys
from dataclasses import replace

from dotenv import load_dotenv

from kubera.ask import NotUnderstood, Query, prompt_for, to_query
from kubera.categorize import Generate, gemini_generator
from kubera.config import load_config

TODAY = dt.date(2026, 12, 15)
A, B = "Anna", "Ben"
AUGUST, NOVEMBER = "2026-08", "2026-11"
CASES: list[tuple[str, Query | None]] = [
    ("How much did Person1 send to Person2 in August?", Query(A, B, False, AUGUST, AUGUST)),
    ("how much monez did Person1 sent Person2 last month", Query(A, B, False, NOVEMBER, NOVEMBER)),
    ("What did Person1 get from Person2 in November 2026?", Query(B, A, False, NOVEMBER, NOVEMBER)),
    ("Person1 Person2 how much send", Query(A, B, False, None, None)),
    ("transfers between Person1 and Person2 this year", Query(A, B, True, "2026-01", "2026-12")),
    ("How much did Person1 send this month?", Query(A, None, False, "2026-12", "2026-12")),
    ("How much did Person1 receive in total?", Query(None, A, False, None, None)),
    ("How much did Person1 move between Person1 own accounts in August", Query(A, A, False, AUGUST, AUGUST)),
    ("From June to August, how much went from Person1 to Person2?", Query(A, B, False, "2026-06", AUGUST)),
    ("How much did Person1 send Person2 in December 2025?", Query(A, B, False, "2025-12", "2025-12")),
    ("How much did Person1 spend on restaurants?", None),
    ("What is the budget of Person1 for food?", None),
]


def check(generate: Generate) -> list[str]:
    """One line per question whose query is not the right one."""
    wrong = []
    for text, expected in CASES:
        names = {"Person1": A} | ({"Person2": B} if "Person2" in text else {})
        try:
            got: Query | None = to_query(generate(prompt_for(text, TODAY)), names)
        except NotUnderstood:
            got = None
        if got and got.first == "2026-01" and got.last in (None, "2026-12"):
            got = replace(
                got, last="2026-12"
            )  # "this year": until today or until December
        if got != expected:
            wrong.append(f"{text}\n    expected {expected}\n    got      {got}")
    return wrong


if __name__ == "__main__":
    load_dotenv()
    failed = check(gemini_generator(load_config().gemini_model))
    print(f"{len(CASES) - len(failed)} of {len(CASES)} questions understood correctly")
    print("\n".join(failed))
    sys.exit(1 if failed else 0)
