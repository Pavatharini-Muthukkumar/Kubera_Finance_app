"""Parsers on the real sample statements.

The PDFs and the expected values are private and kept out of git:
- PDFs: in KUBERA_SAMPLES_DIR (default: the repository root)
- expected values: tests/private/expected.json
Tests are skipped when either is missing, so the suite still runs on a machine without the samples.
"""

from __future__ import annotations

import importlib
import json
import os
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from kubera.parsers.common import AccountStatement, Line, amounts_in, read_file

ROOT = Path(__file__).resolve().parents[1]
SAMPLES = Path(os.environ.get("KUBERA_SAMPLES_DIR", str(ROOT)))
EXPECTED_FILE = ROOT / "tests" / "private" / "expected.json"


def _expected() -> dict[str, Any]:
    if not EXPECTED_FILE.exists():
        return {}
    data: dict[str, Any] = json.loads(EXPECTED_FILE.read_text(encoding="utf-8"))
    return data


EXPECTED = _expected()


def _run(bank: str, lines: list[Line]) -> list[AccountStatement]:
    module = importlib.import_module(f"kubera.parsers.{bank}")
    result: list[AccountStatement] = module.parse(lines)
    return result


def _lines(bank: str) -> list[Line]:
    path = SAMPLES / EXPECTED[bank]["file"]
    if not path.exists():
        pytest.skip(f"sample file missing: {path.name}")
    return read_file(str(path))


@pytest.mark.parametrize("bank", sorted(EXPECTED) or ["(no private expected.json)"])
def test_sample_statement(bank: str) -> None:
    if bank not in EXPECTED:
        pytest.skip("tests/private/expected.json not present")
    statements = _run(bank, _lines(bank))
    got = {s.account: s for s in statements}
    want = {a["account"]: a for a in EXPECTED[bank]["accounts"]}
    assert set(got) == set(want)
    for acc, w in want.items():
        s = got[acc]
        assert s.errors == [], s.errors
        assert s.opening == Decimal(w["opening"])
        assert s.closing == Decimal(w["closing"])
        assert len(s.bookings) == w["bookings"]
        if "upi" in w:
            assert sum(1 for b in s.bookings if "upi_payee" in b.extra) == w["upi"]


@pytest.mark.parametrize("bank", sorted(b for b in EXPECTED if EXPECTED[b]["accounts"][0]["bookings"] > 1))
def test_dropping_a_booking_line_is_caught(bank: str) -> None:
    """Simulate a misread: remove the line of one real booking. The checks must report it."""
    lines = _lines(bank)
    statements = _run(bank, lines)
    target = next(s for s in statements if len(s.bookings) > 1).bookings[0]
    mark = "," if bank in ("trade_republic", "easybank") else "."
    # compare parsed values, not text: banks print the same amount as 1,23,456.78 or 123,456.78
    victim = next(
        i
        for i, ln in enumerate(lines)
        if any(abs(a) == abs(target.amount) for _, a in amounts_in(ln.words, mark))  # type: ignore[arg-type]
    )
    damaged = _run(bank, lines[:victim] + lines[victim + 1 :])
    assert any(s.errors for s in damaged), "a lost booking went unnoticed"


def test_locked_icici_original_opens_with_password() -> None:
    """The pipeline unlocks the original e-statement in memory. Password comes from the environment,
    set by the owner; it is never written in code."""
    password = os.environ.get("KUBERA_TEST_ICICI_PASSWORD")
    locked = SAMPLES / "icici dec statemet.pdf"
    if not password or not locked.exists() or "icici" not in EXPECTED:
        pytest.skip("set KUBERA_TEST_ICICI_PASSWORD to run")
    statements = _run("icici", read_file(str(locked), password))
    unlocked = _run("icici", _lines("icici"))
    assert [(s.account, s.opening, s.closing, len(s.bookings)) for s in statements] == [
        (s.account, s.opening, s.closing, len(s.bookings)) for s in unlocked
    ]
    assert all(not s.errors for s in statements)
