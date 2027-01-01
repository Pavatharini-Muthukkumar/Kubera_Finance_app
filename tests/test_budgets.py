"""Monthly limits: the warning at 80%, and what counts towards them."""

from __future__ import annotations

from pathlib import Path

import pandas as pd
import pytest
from streamlit.testing.v1 import AppTest
from test_transfers import frame

from kubera.budgets import Budgets, Status, usual
from kubera.config import Config
from kubera.transform import harmonize, mark_excluded

Spent = tuple[str, float, tuple[str, str]]
CAFE, FOOD = ("Dining Out", "Cafe"), ("Dining Out", "Restaurant")


def spending(
    config: Config, *rows: tuple[str, float, tuple[str, str]], currency: str = "EUR"
) -> pd.DataFrame:
    df = harmonize(
        [frame("DKB", "1", currency, *((d, a, f"Shop {i}") for i, (d, a, _) in enumerate(rows)))], config
    )
    chosen = {f"Shop {i}": pair for i, (_, _, pair) in enumerate(rows)}
    df["Main Category"] = [chosen[p][0] for p in df["Payee"]]
    df["Subcategory"] = [chosen[p][1] for p in df["Payee"]]
    df["needs_manual_input"] = False
    return mark_excluded(df)


@pytest.mark.parametrize(
    ("spent", "level", "left"),
    [(79.99, "fine", 20.01), (80.0, "warning", 20.0), (100.0, "warning", 0.0), (100.01, "over", -0.01)],
)
def test_levels(spent: float, level: str, left: float) -> None:
    status = Status("Dining Out", "EUR", 100.0, spent)
    assert (status.level, status.left) == (level, left)


def test_what_counts(config: Config) -> None:
    book = spending(
        config,
        ("2026-11-02", -50.0, FOOD),
        ("2026-11-03", -30.0, CAFE),
        ("2026-11-04", 10.0, FOOD),  # a refund gives some of it back
        ("2026-10-04", -99.0, FOOD),  # another month
        ("2026-11-05", -500.0, ("Banking", "Self Transfer")),  # not spending
    )
    rupees = spending(config, ("2026-11-02", -900.0, FOOD), currency="INR")
    budgets = Budgets(config)
    for currency, category, limit in [("EUR", "Dining Out", 100), ("EUR", "Dining Out > Cafe", 20)]:
        budgets.set(currency, category, limit)
    budgets.set("EUR", "Banking", 1000)
    found = {s.category: s.spent for s in Budgets(config).status(pd.concat([book, rupees]), "2026-11")}
    assert found == {"Dining Out > Cafe": 30.0, "Dining Out": 70.0, "Banking": 0.0}
    assert usual(book, "EUR", "Dining Out", "2026-11") == 99.0
    assert usual(book, "EUR", "Dining Out", "2026-10") is None


def test_limit_must_be_positive_and_can_be_removed(config: Config) -> None:
    budgets = Budgets(config)
    with pytest.raises(ValueError, match="more than 0"):
        budgets.set("EUR", "Dining Out", 0)
    budgets.set("EUR", "Dining Out", 5)
    budgets.remove("EUR", "Dining Out")
    assert Budgets(config).data == {"EUR": {}}


def test_limits_are_backed_up_next_to_the_answers(tmp_path: Path) -> None:
    config = Config(state_dir=tmp_path / "state", backup_dir=tmp_path / "copies")
    Budgets(config).set("EUR", "Dining Out", 5)
    assert [p.name[:8] for p in (tmp_path / "copies").iterdir()] == ["budgets_"]


def test_limit_set_on_the_page_warns_in_the_month(
    config: Config, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("KUBERA_STATE_DIR", ".state")
    monkeypatch.delenv("KUBERA_CONFIG", raising=False)
    Path("out").mkdir()
    spending(config, ("2026-11-02", -164.0, FOOD)).assign(**{"Categorised By": "gemini"}).to_csv(
        "out/transactions.csv", index=False
    )
    script = "from pathlib import Path\nfrom kubera.page import main\nmain(Path('out'))\n"
    at = AppTest.from_string(script, default_timeout=60).run()
    at.selectbox(key="budget category").set_value("Dining Out").run()
    at.number_input(key="budget limit").set_value(200.0)
    at.button(key="budget save").click().run()
    assert not at.exception, at.exception
    line = "Dining Out: 82% used (164.00 € of 200.00 €), 36.00 € left"
    assert [w.value for w in at.warning] == [line, line]  # in the Month tab and in the Budgets tab
    at.button(key="budget remove|EUR|Dining Out").click().run()
    assert not at.exception and not at.warning
