"""Subscriptions and regular payments: cost per month, price changes, and ones that stopped."""

from __future__ import annotations

from pathlib import Path

import pandas as pd
import pytest
from streamlit.testing.v1 import AppTest
from test_transfers import frame

from kubera.config import Config
from kubera.regular import regular_payments
from kubera.transform import harmonize

Rows = list[tuple[str, float, str]]


def monthly(name: str, *amounts: float, day: int = 5, first: int = 1) -> Rows:
    return [(f"2026-{first + i:02d}-{day:02d}", a, name) for i, a in enumerate(amounts)]


def lines(config: Config, *rows: Rows, currency: str = "EUR") -> dict[str, dict[str, object]]:
    book = harmonize([frame("DKB", "1", currency, *(r for part in rows for r in part))], config)
    return {str(r["Name"]): dict(r) for r in regular_payments(book).to_dict("records")}


def test_cost_per_month_and_next_date(config: Config) -> None:
    yearly = [(f"{y}-03-01", -120.0, "Insurance") for y in (2024, 2025, 2026)]
    found = lines(config, monthly("Music", -10, -10, -10), yearly)
    assert found["Music"]["Per month"] == 10.0 and found["Music"]["Every"] == "month"
    assert found["Music"]["Next"] == "2026-04-04" and found["Music"]["Note"] == ""
    assert found["Insurance"]["Per month"] == pytest.approx(10.0, abs=0.02)


def test_higher_price_is_named(config: Config) -> None:
    assert "more than last time (10.00)" in str(lines(config, monthly("Music", -10, -10, -10, -12))["Music"])


def test_one_that_stopped_is_marked_and_costs_nothing(config: Config) -> None:
    found = lines(config, monthly("Music", -10, -10, -10), [("2026-06-01", -3.0, "Bakery")])
    assert found["Music"]["Per month"] == 0.0 and "maybe ended" in str(found["Music"]["Note"])


def test_income_own_transfers_and_irregular_shops_are_left_out(config: Config) -> None:
    shop = [("2026-01-02", -5.0, "Shop"), ("2026-01-09", -80.0, "Shop"), ("2026-03-30", -7.0, "Shop")]
    found = lines(config, monthly("Employer", 900, 900, 900), monthly("Jane Doe", -50, -50, -50), shop)
    assert found == {}


def test_payments_spread_over_two_runs_are_seen_together(
    config: Config, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("KUBERA_STATE_DIR", ".state")
    monkeypatch.delenv("KUBERA_CONFIG", raising=False)
    for run, rows in {"a": monthly("Music", -10, -10), "b": monthly("Music", -10, -10, first=3)}.items():
        Path("out", run).mkdir(parents=True)
        book: pd.DataFrame = harmonize([frame("DKB", "1", "EUR", *rows)], config)
        book.to_csv(f"out/{run}/transactions.csv", index=False)
    script = "from pathlib import Path\nfrom kubera.page import main\nmain(Path('out'))\n"
    at = AppTest.from_string(script, default_timeout=60).run()
    assert not at.exception, at.exception
    assert ("Regular payments per month", "10.00 €") in [(m.label, m.value) for m in at.metric]


def test_twice_a_month_is_not_weekly(config: Config) -> None:
    """Gaps of 7 and 24 days: weekly by the typical gap, but half of the weeks have no payment."""
    shop = monthly("Market", *[-50] * 4, first=8) + monthly("Market", *[-50] * 4, day=12, first=8)
    weekly = [(f"2026-10-{d:02d}", -20.0, "Course") for d in (2, 9, 16, 23, 30)]
    found = lines(config, shop, weekly)
    assert list(found) == ["Course"] and found["Course"]["Every"] == "week"


def sorted_book(config: Config, category: tuple[str, str], *frames: pd.DataFrame) -> pd.DataFrame:
    book = harmonize(list(frames), config)
    book[["Main Category", "Subcategory"]] = list(category)
    return book


def test_a_shop_visited_at_steady_times_is_not_a_regular_payment(config: Config) -> None:
    visits = frame("DKB", "1", "EUR", *monthly("Star", -50, -50, -50))
    assert regular_payments(sorted_book(config, ("Car", "Fuel"), visits)).empty
    assert len(regular_payments(sorted_book(config, ("Insurance", "Liability"), visits))) == 1


def test_old_statements_do_not_say_whether_it_still_runs(config: Config) -> None:
    old = frame("DKB", "1", "EUR", *monthly("Music", -10, -10, -10))
    new = frame("N26", "2", "EUR", ("2026-09-01", -3.0, "Bakery"))
    line = regular_payments(harmonize([old, new], config)).iloc[0]
    assert line["Status"] == "unknown" and line["Per month"] == 0.0
    assert line["Note"] == "the statements of this account end on 2026-03-05"


def test_a_longer_name_on_the_same_account_is_the_same_loan(config: Config) -> None:
    rows = [*monthly("Example Bank", -800, -800, -800), ("2026-06-05", -800.0, "Example Bank AG Rate 12")]
    book = harmonize([frame("DKB", "1", "EUR", *rows, ("2026-06-20", -3.0, "Example Bakery"))], config)
    found = regular_payments(book)
    assert found["Last paid"].tolist() == ["2026-06-05"] and found["Status"].tolist() == ["running"]
    assert found["Name"].tolist() == ["Example Bank"]


def test_a_loan_now_paid_from_another_account_has_not_ended(config: Config) -> None:
    old = monthly("Example Bank", -845.71, -845.71, -845.71)
    first = frame("DKB", "1", "EUR", *old, ("2026-06-20", -3.0, "Bakery"))
    second = frame("N26", "2", "EUR", ("2026-06-05", -845.71, "Example Bank AG Darlehensrate"))
    line = regular_payments(harmonize([first, second], config)).iloc[0]
    assert (line["Last paid"], line["Status"], line["Per month"]) == ("2026-06-05", "running", 845.71)


def test_rent_with_a_deposit_and_a_rise_is_found(config: Config) -> None:
    rent = monthly("Landlord", *[-655] * 6, *[-825] * 4, day=1)
    found = lines(config, [("2026-01-01", -1000.0, "Landlord"), *rent])["Landlord"]  # the first one: deposit
    assert (found["Every"], found["Last amount"], found["Per month"]) == ("month", 825.0, 825.0)


def test_amounts_that_jump_are_not_regular(config: Config) -> None:
    assert lines(config, monthly("Shop", -10, -80, -25, -140, -12, -60, -200, -31)) == {}
