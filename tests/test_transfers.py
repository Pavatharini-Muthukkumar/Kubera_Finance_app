"""Money between the owners' own accounts: who sent it to whom, and every transfer counted once."""

from __future__ import annotations

from pathlib import Path

import pandas as pd
import pytest

from kubera import cli
from kubera.book import load_book
from kubera.config import Config, Person, load_config
from kubera.extractors.common import to_frame
from kubera.transfers import month_transfers, own_transfers
from kubera.transform import harmonize


@pytest.fixture
def two(tmp_path: Path) -> Config:
    return Config(
        people=[
            Person("Jane Doe", also=["JANE D", "JANEDO"], accounts=["N26", "HDFC"]),
            Person("Max Muster", accounts=["DKB", "ICICI"]),
        ],
        state_dir=tmp_path / ".state",
    )


def frame(bank: str, number: str, currency: str, *rows: tuple[str, float, str]) -> pd.DataFrame:
    return to_frame(
        [
            {"Booking Date": d, "Amount (€)": a, "Payee": p, "IBAN": "", "Purpose": "", "Currency": currency}
            for d, a, p in rows
        ],
        iban=f"{bank}-{number}",
        account_name=f"{bank} …{number}",
        source=f"{bank}{number}.pdf",
    )


def months(config: Config, *frames: pd.DataFrame) -> dict[tuple[str, str, str], tuple[float, int]]:
    summary = month_transfers(own_transfers(harmonize(list(frames), config), config), "2026-11")
    return {
        (r["From"], r["To"], r["Currency"]): (r["Amount"], r["Transfers"]) for r in summary.to_dict("records")
    }


def test_sent_to_each_other_is_apart_from_own_accounts_and_counts_once(two: Config) -> None:
    n26 = frame(
        "N26",
        "1",
        "EUR",
        ("2026-11-03", -300.0, "Max Muster"),
        ("2026-11-20", -200.0, "Muster, Max"),
        ("2026-11-21", -50.0, "Jane Doe"),
    )
    dkb = frame("DKB", "2", "EUR", ("2026-11-04", 300.0, "JANE D"), ("2026-11-20", 200.0, "Jane Doe"))
    assert months(two, n26, dkb) == {
        ("Jane Doe", "Max Muster", "EUR"): (500.0, 2),
        ("Jane Doe", "Jane Doe", "EUR"): (50.0, 1),
    }


def test_two_equal_transfers_stay_two_and_rupees_stay_apart(two: Config) -> None:
    icici = frame("ICICI", "1", "INR", ("2026-11-03", -100.0, "JANEDO"), ("2026-11-03", -100.0, "JANEDO"))
    hdfc = frame("HDFC", "2", "INR", ("2026-11-03", 100.0, "Max Muster"))
    dkb = frame("DKB", "3", "EUR", ("2026-11-03", -100.0, "Jane Doe"))
    assert months(two, icici, hdfc, dkb) == {
        ("Max Muster", "Jane Doe", "INR"): (200.0, 2),
        ("Max Muster", "Jane Doe", "EUR"): (100.0, 1),
    }


def test_icici_self_transfer_joins_both_accounts(two: Config) -> None:
    a = frame("ICICI", "1", "INR", ("2026-11-03", -900.0, "INF/INFT/042/Self"))
    b = frame("ICICI", "2", "INR", ("2026-11-03", 900.0, "INF/INFT/042/Self"))
    moved = own_transfers(harmonize([a, b], two), two)
    assert moved[["From", "From account", "To account"]].values.tolist() == [
        ["Max Muster", "ICICI …1", "ICICI …2"]
    ]


@pytest.mark.parametrize(
    "payee", ["DOE R", "JANE DORN", "INF/INFT/042/Family", "SID-TD/7/JANE D", "Myself Shop"]
)
def test_relatives_strangers_and_fixed_deposits_are_not_own_transfers(two: Config, payee: str) -> None:
    df = harmonize([frame("ICICI", "1", "INR", ("2026-11-03", -5.0, payee))], two)
    assert not df["Internal Transfer"].any()


def test_unknown_holder_is_shown_as_unknown_not_guessed(two: Config) -> None:
    axis = frame("Axis", "9", "INR", ("2026-11-03", -5.0, "Max Muster"))
    assert months(two, axis) == {("?", "Max Muster", "INR"): (5.0, 1)}


def test_names_added_later_count_for_earlier_runs_and_month_prints_it(
    two: Config, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "out").mkdir()
    before = harmonize([frame("DKB", "2", "EUR", ("2026-11-04", -300.0, "JANE D"))], Config())
    assert not before["Internal Transfer"].any()
    before.to_csv(tmp_path / "out" / "transactions.csv", index=False)
    toml = tmp_path / "kubera.toml"
    toml.write_text(
        '[[person]]\nname = "Jane Doe"\nalso = ["JANE D"]\n[[person]]\n'
        'name = "Max Muster"\naccounts = ["DKB"]\n',
        encoding="utf-8",
    )
    monkeypatch.setenv("KUBERA_STATE_DIR", str(tmp_path / ".state"))
    assert load_book(tmp_path / "out", load_config(toml))["Internal Transfer"].all()
    assert cli.main(["month", "2026-11", "--out", str(tmp_path / "out"), "--config", str(toml)]) == 0
    assert "Max Muster to Jane Doe  300.00 €" in capsys.readouterr().out


@pytest.mark.parametrize(("kind", "expected"), [("IMPS", {100.0}), ("Other", {105.9, 100.0})])
def test_imps_fee_does_not_split_one_transfer_into_two(two: Config, kind: str, expected: set[float]) -> None:
    icici = frame("ICICI", "1", "INR", ("2026-11-03", -105.9, "JANEDO"))
    icici["Transaction Type"] = kind
    hdfc = frame("HDFC", "2", "INR", ("2026-11-03", 100.0, "Max Muster"))
    moved = own_transfers(harmonize([icici, hdfc], two), two)
    assert set(moved["Amount"]) == expected and len(moved) == len(expected)


def test_surname_the_owner_called_self_transfer_is_not_given_a_receiver(two: Config) -> None:
    df = harmonize([frame("DKB", "1", "EUR", ("2026-11-03", -5.0, "Muster"))], two)
    df[["Main Category", "Subcategory", "Categorised By"]] = ["Banking", "Self Transfer", "you"]
    moved = own_transfers(df, two)
    assert moved[["From", "To", "Bank text"]].values.tolist() == [["Max Muster", "?", "Muster"]]


def test_relative_with_the_same_surname_is_a_receiver_of_their_own(two: Config) -> None:
    two.people.insert(0, Person("Doe", also=["DO"]))
    rows = [("2026-11-03", -70.0, "BIL/NEFT/7/Family/DOE /BANK"), ("2026-11-04", -30.0, "DO")]
    dkb = frame(
        "DKB", "2", "EUR", *rows, ("2026-11-05", -300.0, "Jane Doe"), ("2026-11-06", -1.0, "Doe, Jane")
    )
    assert months(two, dkb) == {
        ("Max Muster", "Doe", "EUR"): (100.0, 2),
        ("Max Muster", "Jane Doe", "EUR"): (301.0, 2),
    }


def test_transfer_that_came_back_did_not_move(two: Config) -> None:
    rows = [("2026-11-03", -70.0, "Jane Doe"), ("2026-11-04", 70.0, "NEFT FAILED-7-JANE D")]
    assert months(two, frame("ICICI", "1", "INR", *rows)) == {}
