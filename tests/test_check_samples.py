"""The sample checker: passwords per file, skipped files, month-to-month continuity, the report.

PDFs here are blank pages locked with made-up passwords; parsing is replaced by made-up statements,
because the real statements are private and never in the repo.
"""

from __future__ import annotations

import calendar
import importlib.util
import sys
from collections.abc import Iterator
from datetime import date
from decimal import Decimal as D
from io import BytesIO
from pathlib import Path
from types import ModuleType

import pytest
from pypdf import PdfWriter

from kubera.parsers.common import AccountStatement, Line, StatementError

SCRIPT = Path(__file__).parent.parent / "scripts" / "check_samples.py"


@pytest.fixture
def checker(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    spec = importlib.util.spec_from_file_location("check_samples", SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setattr(module, "REPORT", tmp_path / "report.md")
    monkeypatch.setattr(module, "DUMP", tmp_path / "dump")
    return module


def pdf(password: str | None = None) -> bytes:
    writer = PdfWriter()
    writer.add_blank_page(width=200, height=200)
    if password:
        writer.encrypt(password, algorithm="AES-256")
    buf = BytesIO()
    writer.write(buf)
    return buf.getvalue()


def statement(month: int, opening: str, closing: str, errors: list[str] | None = None) -> AccountStatement:
    start = date(2026, month, 1)
    end = date(2026, month, calendar.monthrange(2026, month)[1])
    return AccountStatement(
        bank="HDFC", account="1234", currency="INR", period_start=start, period_end=end,
        opening=D(opening), closing=D(closing), bookings=[], account_type="savings", errors=errors or [],
    )  # fmt: skip


def typed(monkeypatch: pytest.MonkeyPatch, module: ModuleType, answers: list[str]) -> list[str]:
    """Replace the hidden prompt with these answers; returns the prompts shown."""
    prompts: list[str] = []
    it: Iterator[str] = iter(answers)

    def fake(prompt: str = "") -> str:
        prompts.append(prompt)
        return next(it)

    monkeypatch.setattr(module.getpass, "getpass", fake)
    return prompts


def test_each_password_is_asked_once_and_reused(
    checker: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = tmp_path / "hdfc"
    folder.mkdir()
    for name, pw in (("a.pdf", "AAAA1111"), ("b.pdf", "BBBB2222"), ("c.pdf", "AAAA1111")):
        (folder / name).write_bytes(pdf(pw))
    prompts = typed(monkeypatch, checker, ["AAAA1111", "WRONG000", "BBBB2222"])
    months = iter([statement(4, "0", "10"), statement(5, "10", "25"), statement(6, "25", "30")])
    monkeypatch.setattr(checker, "read_statement", lambda bank, data, pw: ([], [next(months)]))

    seen: list[AccountStatement] = []
    rows = checker.check_folder(folder, seen)

    assert [p.split()[2] for p in prompts] == ["a.pdf", "b.pdf", "b.pdf"]  # c.pdf reuses a's password
    assert all(r.endswith("| OK |") for r in rows) and len(seen) == 3
    assert checker.continuity(seen) == ["| HDFC | ...1234 | 3 periods in a row | OK |"]


def test_a_file_without_a_working_password_is_skipped_not_fatal(
    checker: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    folder = tmp_path / "axis"
    folder.mkdir()
    (folder / "locked.pdf").write_bytes(pdf("MADE1234"))
    (folder / "open.pdf").write_bytes(pdf())
    typed(monkeypatch, checker, [""])  # Enter alone: skip
    monkeypatch.setattr(checker, "read_statement", lambda bank, data, pw: ([], [statement(4, "0", "0")]))
    rows = checker.check_folder(folder, [])
    assert rows[0].endswith("FAIL: not opened, no working password |") and rows[1].endswith("| OK |")
    assert "locked.pdf: SKIPPED" in capsys.readouterr().out


def test_three_wrong_passwords_skip_the_file(
    checker: ModuleType, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    typed(monkeypatch, checker, ["made1234", "made1234", "made1234"])
    assert checker.unlock("x.pdf", pdf("MADE1234"), []) is None
    assert capsys.readouterr().out.count("BUT it opens with capitals") == 3


def test_explain_names_the_slip_without_the_password(checker: ModuleType) -> None:
    data = pdf("MAZE0412")
    for typed_in, slip in (
        ("MAYE0412", "Y and Z swapped"),
        ("maze0412", "capitals"),
        ("MAZE1204", "MMDD instead of DDMM"),
    ):
        hint = checker.explain(typed_in, data)
        assert slip in hint and typed_in not in hint and "MAZE0412" not in hint
    caps_lock = checker.explain("mAzE0412", pdf("MaZe0412"))
    assert "letter case inverted (Caps Lock)" in caps_lock and "MaZe0412" not in caps_lock
    hint = checker.explain(" MAZ\x16", data)
    assert "starts or ends with a space" in hint and "control character" in hint
    assert "BUT" not in checker.explain("NOPE9999", data)


def test_failing_statement_is_dumped_and_unreadable_file_reported(
    checker: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = tmp_path / "icici"
    folder.mkdir()
    (folder / "bad.pdf").write_bytes(pdf())
    (folder / "broken.pdf").write_bytes(pdf())
    line = Line(page=1, top=10.0, words=[])

    def read(bank: str, data: bytes, pw: str | None) -> tuple[list[Line], list[AccountStatement]]:
        if read.calls == 0:  # type: ignore[attr-defined]
            read.calls = 1  # type: ignore[attr-defined]
            return [line], [statement(4, "0", "5", errors=["closing differs"])]
        raise StatementError("no transactions table")

    read.calls = 0  # type: ignore[attr-defined]
    monkeypatch.setattr(checker, "read_statement", read)
    rows = checker.check_folder(folder, [])
    assert "FAIL: closing differs" in rows[0] and "FAIL: no transactions table" in rows[1]
    assert (tmp_path / "dump" / "icici_bad.txt").read_text(encoding="utf-8").startswith("p1")


def test_continuity_finds_gaps_and_balance_breaks(checker: ModuleType) -> None:
    rows = checker.continuity([statement(4, "0", "10"), statement(5, "11", "20"), statement(7, "20", "20")])
    assert "opening differs from previous closing" in rows[0] and "gap or overlap" in rows[0]


def test_main_writes_the_report(
    checker: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    folder = tmp_path / "hdfc"
    folder.mkdir()
    (folder / "only.pdf").write_bytes(pdf())
    empty = tmp_path / "axis"
    empty.mkdir()
    monkeypatch.setattr(checker, "read_statement", lambda bank, data, pw: ([], [statement(4, "0", "0")]))
    monkeypatch.setattr(sys, "argv", ["check_samples.py", str(folder), str(empty), "--dump"])
    checker.main()
    report = (tmp_path / "report.md").read_text(encoding="utf-8")
    assert report.startswith("1 of 2 account statements passed; 1 of 1 accounts continuous")
    assert "(no PDF files)" in report and "Report:" in capsys.readouterr().out


def test_wrong_folder_name_and_no_arguments_stop(
    checker: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with pytest.raises(SystemExit, match="Folder name must be one of"):
        checker.check_folder(tmp_path / "barclays", [])
    monkeypatch.setattr(sys, "argv", ["check_samples.py"])
    with pytest.raises(SystemExit):
        checker.main()


def test_real_parser_refuses_a_pdf_that_is_not_a_statement(checker: ModuleType) -> None:
    with pytest.raises(StatementError, match="not an HDFC savings statement"):
        checker.parse_file("hdfc", pdf(), None)
    assert checker.is_locked(pdf("X")) and not checker.is_locked(pdf()) and not checker.is_locked(b"text")


def test_a_pdf_locked_only_against_editing_opens_without_asking(
    checker: ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    writer = PdfWriter()
    writer.add_blank_page(width=200, height=200)
    writer.encrypt(user_password="", owner_password="owner-only", algorithm="RC4-128")
    buf = BytesIO()
    writer.write(buf)
    prompts = typed(monkeypatch, checker, [])
    assert checker.unlock("edit-locked.pdf", buf.getvalue(), []) == ""
    assert prompts == []  # nothing to type: anyone may read it
