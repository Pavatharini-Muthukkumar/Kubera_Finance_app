"""The command line: run, upload and audit-rules, end to end on a made-up Barclays export."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pandas as pd
import pytest

from kubera import categorize, cli, rules
from kubera import upload as upload_module


@pytest.fixture
def workspace(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """An empty working folder, so no real .env, kubera.toml or state is read."""
    monkeypatch.chdir(tmp_path)
    for var in ("KUBERA_CONFIG", "KUBERA_STATE_DIR", "KUBERA_GEMINI_MODEL"):
        monkeypatch.delenv(var, raising=False)
    (tmp_path / "kubera.toml").write_text(
        'state_dir = ".state"\n[owner]\nnames = ["Jane Doe"]\n[gemini]\nbatch_size = 10\n',
        encoding="utf-8",
    )
    inbox = tmp_path / "in"
    inbox.mkdir()
    pd.DataFrame(
        [
            ["IBAN", "DE75512108001245126199", None, None],
            ["Kontoname", "Barclays Visa", None, None],
            ["Saldo", "-120,50", None, None],
            ["Referenznummer", "Buchungsdatum", "Beschreibung", "Betrag"],
            ["R1", "10.06.2025", "AMAZON EU", "-49,99 €"],
            ["R2", "12.06.2025", "NETFLIX.COM", "-13,99 €"],
            ["R3", "14.06.2025", "FAHRRADLADEN MEIER", "-80,00 €"],
        ]
    ).to_excel(inbox / "barclays.xlsx", header=False, index=False)
    return tmp_path


def fake_gemini(prompt: str) -> str:
    """Answers every text with the first rule's category, so rule texts with other rules disagree."""
    first = rules.match("AMAZON EU")
    assert first is not None
    ids = [int(m) for m in re.findall(r"^(\d+): ", prompt, flags=re.M)]
    return json.dumps([{"id": i, "main_category": first[0], "subcategory": first[1]} for i in ids])


def test_run_without_llm_writes_the_three_files(workspace: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["run", "--input", "in", "--out", "out", "--no-llm"]) == 0
    tx = pd.read_csv(workspace / "out" / "transactions.csv", keep_default_na=False)
    review = pd.read_csv(workspace / "out" / "needs_review.csv", keep_default_na=False)
    accounts = pd.read_csv(workspace / "out" / "accounts.csv")
    assert len(tx) == 3 and accounts["balance"].tolist() == [-120.5]
    assert review["Payee"].tolist() == ["FAHRRADLADEN MEIER"]  # no rule, no model: waits for review
    printed = capsys.readouterr().out
    assert "3 transactions" in printed and "need manual category: 1" in printed


def test_run_with_nothing_readable_fails(workspace: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (workspace / "in" / "barclays.xlsx").unlink()
    (workspace / "in" / "broken.pdf").write_bytes(b"not a pdf")
    assert cli.main(["run", "--input", "in", "--out", "out", "--no-llm"]) == 1
    assert "! " in capsys.readouterr().out  # the skipped file is reported


def test_run_uses_gemini_when_allowed(workspace: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(categorize, "gemini_generator", lambda models: fake_gemini)
    assert cli.main(["-v", "run", "--input", "in", "--out", "out"]) == 0
    tx = pd.read_csv(workspace / "out" / "transactions.csv", keep_default_na=False)
    assert tx.set_index("Payee").loc["FAHRRADLADEN MEIER", "Categorised By"] == "gemini"


def test_run_and_upload_hand_the_same_rows_to_supabase(
    workspace: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    sent: list[tuple[int, int]] = []
    monkeypatch.setattr(upload_module, "upload", lambda tx, accounts: sent.append((len(tx), len(accounts))))
    assert cli.main(["run", "--input", "in", "--out", "out", "--no-llm", "--upload"]) == 0
    assert cli.main(["upload", "--out", "out"]) == 0
    assert sent == [(3, 1), (3, 1)]
    assert "uploaded 3 transactions" in capsys.readouterr().out


def test_audit_reports_where_rules_and_gemini_differ(
    workspace: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(["run", "--input", "in", "--out", "out", "--no-llm"]) == 0
    monkeypatch.setattr(categorize, "gemini_generator", lambda models: fake_gemini)
    assert cli.main(["audit-rules", "--out", "out"]) == 0
    printed = capsys.readouterr().out
    assert "agree on 50% of 2" in printed  # AMAZON agrees, NETFLIX differs
    assert "differ: 'NETFLIX.COM'" in printed
    audit = pd.read_csv(workspace / "out" / "rule_audit.csv")
    assert audit["agree"].tolist().count(True) == 1


def test_audit_with_no_rule_decisions(
    workspace: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(["run", "--input", "in", "--out", "out", "--no-llm"]) == 0
    path = workspace / "out" / "transactions.csv"
    tx = pd.read_csv(path, keep_default_na=False)
    tx["Categorised By"] = ""
    tx.to_csv(path, index=False)
    monkeypatch.setattr(categorize, "gemini_generator", lambda models: fake_gemini)
    assert cli.main(["audit-rules", "--out", "out"]) == 0
    assert "no rule-decided transactions" in capsys.readouterr().out
