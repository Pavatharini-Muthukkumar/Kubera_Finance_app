"""Run the parsers on every statement in sample folders and write a pass/fail report.

Usage (in your own terminal, from the project folder):
    .venv\\Scripts\\python.exe scripts\\check_samples.py samples\\icici
    The text of every failing statement is saved to samples\\dump\\ (git-ignored) for debugging.

The folder name says the bank: icici, hdfc, axis, trade_republic, easybank.
For locked PDFs a password is asked (hidden input) only when none typed before opens the file.
Passwords are kept in memory only,
unlocked PDFs are never written to disk, and the report contains no password.
"""

from __future__ import annotations

import getpass
import importlib
import itertools
import sys
from datetime import date, timedelta
from io import BytesIO
from pathlib import Path

from pypdf import PdfReader

from kubera.parsers.common import AccountStatement, Line, StatementError, open_pdf, read_lines

BANKS = {"icici", "hdfc", "axis", "trade_republic", "easybank"}
REPORT = Path("samples") / "report.md"


def is_locked(data: bytes) -> bool:
    start = data.find(b"%PDF-")
    return start >= 0 and PdfReader(BytesIO(data[start:])).is_encrypted


DUMP = Path("samples") / "dump"  # text of failing statements, for debugging (git-ignored)


def read_statement(bank: str, data: bytes, password: str | None) -> tuple[list[Line], list[AccountStatement]]:
    with open_pdf(data, password) as pdf:
        lines = read_lines(pdf)
    result: list[AccountStatement] = importlib.import_module(f"kubera.parsers.{bank}").parse(lines)
    return lines, result


def parse_file(bank: str, data: bytes, password: str | None) -> list[AccountStatement]:
    return read_statement(bank, data, password)[1]


def save_dump(bank: str, name: str, lines: list[Line]) -> Path:
    DUMP.mkdir(parents=True, exist_ok=True)
    path = DUMP / f"{bank}_{Path(name).stem}.txt"
    path.write_text("\n".join(f"p{ln.page} {ln.top:6.1f} | {ln.text}" for ln in lines) + "\n", "utf-8")
    return path


def continuity(statements: list[AccountStatement]) -> list[str]:
    """Per account, each period must start the day after the previous one ended, at its closing balance."""
    rows = []
    by_account: dict[tuple[str, str], list[AccountStatement]] = {}
    for st in statements:
        by_account.setdefault((st.bank, st.account), []).append(st)
    for (bank, account), sts in sorted(by_account.items()):
        sts.sort(key=lambda s: s.period_start or date.min)
        breaks = []
        for prev, cur in itertools.pairwise(sts):
            if (
                prev.period_end
                and cur.period_start
                and cur.period_start != prev.period_end + timedelta(days=1)
            ):
                breaks.append(f"gap or overlap between {prev.period_end} and {cur.period_start}")
            if cur.opening != prev.closing:
                breaks.append(f"{cur.period_start}: opening differs from previous closing")
        status = "OK" if not breaks else "FAIL: " + "; ".join(breaks)
        rows.append(f"| {bank} | ...{account} | {len(sts)} periods in a row | {status} |")
    return rows


def explain(password: str, data: bytes) -> str:
    """Why a password may have failed, without showing it."""
    letters = sum(c.isalpha() for c in password)
    digits = sum(c.isdigit() for c in password)
    others = len(password) - letters - digits
    hints = [f"{len(password)} characters arrived ({letters} letters, {digits} digits, {others} other)"]
    if any(ord(c) < 32 for c in password):
        hints.append("it contains an invisible control character (Ctrl+V does not paste here: type it)")
    if password != password.strip():
        hints.append("it starts or ends with a space")
    if any(c.isalpha() for c in password):
        hints.append("letters: " + ("all capitals" if password.upper() == password else "some small letters"))
    reader = PdfReader(BytesIO(data[data.find(b"%PDF-") :]))
    hints.append("second PDF library: " + ("accepts it" if reader.decrypt(password) else "also rejects it"))
    for name, variant in variants(password):
        if PdfReader(BytesIO(data[data.find(b"%PDF-") :])).decrypt(variant):
            hints.append(f"BUT it opens with {name}: retype it that way")
            break
    return "Check: " + "; ".join(hints) + "."


def variants(password: str) -> list[tuple[str, str]]:
    """Common slips: keyboard layout, Caps Lock, day and month swapped."""
    swap_yz = password.translate(str.maketrans("yzYZ", "zyZY"))
    found = [
        ("Y and Z swapped (keyboard layout)", swap_yz),
        ("small letters", password.lower()),
        ("capitals", password.upper()),
        ("letter case inverted (Caps Lock)", password.swapcase()),
    ]
    digits = "".join(c for c in password if c.isdigit())
    if len(digits) == 4 and password.endswith(digits):
        found.append(("the 4 digits as MMDD instead of DDMM", password[:-4] + digits[2:] + digits[:2]))
    return [(n, v) for n, v in found if v != password]


def opens(data: bytes, password: str) -> bool:
    return bool(PdfReader(BytesIO(data[data.find(b"%PDF-") :])).decrypt(password))


def unlock(name: str, data: bytes, known: list[str]) -> str | None:
    """A password that opens this file: one that worked before, or a new one typed by the owner."""
    for password in ["", *known]:  # "": locked only against editing (owner password), anyone may read
        if opens(data, password):
            return password
    for _ in range(3):
        password = getpass.getpass(f"Password for {name} (hidden, Enter alone to skip this file): ")
        if not password:
            return None
        if opens(data, password):
            known.append(password)
            return password
        print("  That password does not open this file. " + explain(password, data))
    return None


def check_folder(folder: Path, seen: list[AccountStatement]) -> list[str]:
    bank = folder.name.lower()
    if bank not in BANKS:
        sys.exit(f"Folder name must be one of {sorted(BANKS)}, got {folder.name!r}")
    files = sorted(folder.glob("*.pdf"))
    if not files:
        return [f"| {bank} | (no PDF files) | | | |"]
    known: list[str] = []
    rows = []
    for f in files:
        data = f.read_bytes()
        password = unlock(f.name, data, known) if is_locked(data) else None
        if is_locked(data) and password is None:
            rows.append(f"| {bank} | {f.name} | - | - | FAIL: not opened, no working password |")
            print(f"  {f.name}: SKIPPED, not opened")
            continue
        try:
            lines, statements = read_statement(bank, data, password)
        except StatementError as exc:
            rows.append(f"| {bank} | {f.name} | - | - | FAIL: {exc} |")
            continue
        seen.extend(statements)
        for st in statements:
            status = "OK" if not st.errors else "FAIL: " + "; ".join(st.errors)
            period = f"{st.period_start} to {st.period_end}"
            rows.append(f"| {bank} | {f.name} | ...{st.account} {period} | {len(st.bookings)} | {status} |")
        if all(not s.errors for s in statements):
            print(f"  {f.name}: OK")
        else:
            print(f"  {f.name}: FAIL (text saved to {save_dump(bank, f.name, lines)})")
    return rows


def main() -> None:
    folders = [Path(a) for a in sys.argv[1:] if a != "--dump"] or sys.exit(__doc__)
    rows: list[str] = []
    seen: list[AccountStatement] = []
    for folder in folders:
        print(f"{folder}:")
        rows += check_folder(folder, seen)
    chain = continuity(seen)
    ok = sum(1 for r in rows if r.endswith("| OK |"))
    chain_ok = sum(1 for r in chain if r.endswith("| OK |"))
    summary = (
        f"{ok} of {len(rows)} account statements passed; "
        f"{chain_ok} of {len(chain)} accounts continuous from month to month"
    )
    report = [
        summary,
        "",
        "| Bank | File | Account and period | Bookings | Result |",
        "|---|---|---|---|---|",
        *rows,
        "",
        "| Bank | Account | Periods | Month to month |",
        "|---|---|---|---|",
        *chain,
    ]
    REPORT.write_text("\n".join(report) + "\n", "utf-8")
    print(f"\n{summary}. Report: {REPORT}")


if __name__ == "__main__":
    main()
