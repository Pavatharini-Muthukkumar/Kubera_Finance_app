"""A missing statement is noticed, because the next one opens at another balance."""

from __future__ import annotations

from pathlib import Path

import pandas as pd
import pytest
from streamlit.testing.v1 import AppTest
from test_parsers_synthetic import hdfc_lines
from test_proven import pdf, showing

from kubera import cli
from kubera.config import Config
from kubera.extractors import proven
from kubera.months import COLUMNS, find_gaps, load_statements
from kubera.pipeline import run


def table(*rows: tuple[str, str, float, float], account: str = "HDFC-1") -> pd.DataFrame:
    return pd.DataFrame(
        [(account, "HDFC", "INR", start, end, opening, closing) for start, end, opening, closing in rows],
        columns=COLUMNS,
    )


SEP = ("2026-09-01", "2026-09-30", 0.0, 500.0)
OCT = ("2026-10-01", "2026-10-31", 500.0, 420.0)
NOV = ("2026-11-01", "2026-11-30", 420.0, 90.1)


def test_statements_in_a_row_are_fine_in_any_file_order() -> None:
    assert find_gaps(table(NOV, SEP, OCT)) == []


def test_missing_month_is_named_with_both_balances() -> None:
    (gap,) = find_gaps(table(SEP, NOV))
    assert "HDFC: a statement seems to be missing between 2026-09-30 and 2026-11-01" in gap
    assert "500.00" in gap and "420.00 INR" in gap


def test_missing_month_without_any_change_is_named_too() -> None:
    (gap,) = find_gaps(table(SEP, ("2026-11-01", "2026-11-30", 500.0, 1.0)))
    assert "the balance did not change" in gap


def test_without_a_printed_start_the_balances_decide() -> None:
    # DKB, N26 and Deutsche Bank
    first, fits, other = (
        ("", "2026-09-30", 0.0, 5.0),
        ("", "2026-11-28", 5.0, 7.0),
        ("", "2026-12-28", 9.0, 1.0),
    )
    assert find_gaps(table(first, fits)) == []
    assert len(find_gaps(table(first, fits, other))) == 1


def test_no_false_alarm_for_overlaps_copies_and_other_accounts() -> None:
    overlap = ("2026-09-15", "2026-10-15", 77.0, 60.0)
    assert find_gaps(table(SEP, overlap)) == []
    assert find_gaps(table(SEP, SEP, OCT)) == []
    assert find_gaps(pd.concat([table(SEP), table(NOV, account="ICICI-2")])) == []


@pytest.fixture
def folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("KUBERA_STATE_DIR", ".state")
    monkeypatch.delenv("KUBERA_CONFIG", raising=False)
    showing(monkeypatch, hdfc_lines())
    Path("in").mkdir()
    Path("in/a.pdf").write_bytes(pdf())
    return tmp_path


def test_run_saves_the_balances_and_the_page_compares_all_runs(folder: Path) -> None:
    assert cli.main(["run", "--input", "in", "--out", "out/hdfc", "--no-llm"]) == 0
    saved = load_statements(Path("out"))
    assert len(saved) == 1
    later = saved.assign(start="2099-01-01", end="2099-01-31", opening=-1.0)
    Path("out/later").mkdir()
    later.to_csv("out/later/statements.csv", index=False)
    script = "from pathlib import Path\nfrom kubera.page import main\nmain(Path('out'))\n"
    at = AppTest.from_string(script, default_timeout=60).run()
    assert not at.exception, at.exception
    assert "statement seems to be missing" in at.warning[0].value


def test_run_warns_about_a_gap(folder: Path, monkeypatch: pytest.MonkeyPatch, config: Config) -> None:
    (first,) = proven.extract(Path("in/a.pdf"), config) or []
    later = proven.extract(Path("in/a.pdf"), config) or []
    later[0].opening, later[0].period_start, later[0].balance_date = -1.0, "2099-01-01", "2099-01-31"
    Path("in/b.pdf").write_bytes(pdf())
    answers = iter([[first], later])
    monkeypatch.setattr("kubera.pipeline.extract_file", lambda *a: next(answers))
    assert any("seems to be missing" in w for w in run(Path("in"), config).warnings)
