"""Command line: ``kubera run`` and ``kubera upload``."""

from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

import pandas as pd
from dotenv import load_dotenv

from kubera.config import load_config


def _in_rupees(df: pd.DataFrame) -> pd.DataFrame:
    return df.rename(columns={"Amount (€)": "Amount (₹)", "Balance (€)": "Balance (₹)"})


def _run(args: argparse.Namespace) -> int:
    from kubera.categorize import gemini_generator
    from kubera.passwords import PasswordPrompt
    from kubera.pipeline import run

    config = load_config(args.config)
    generate = None if args.no_llm else gemini_generator(config.gemini_model)
    ask = PasswordPrompt() if sys.stdin.isatty() else None  # nobody to ask in a scheduled run
    result = run(Path(args.input), config, generate, ask_password=ask)

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    tx = result.transactions
    tx.to_csv(out / "transactions.csv", index=False)
    result.accounts.to_csv(out / "accounts.csv", index=False)
    result.statements.to_csv(out / "statements.csv", index=False)
    review = tx[tx["needs_manual_input"]]
    review.to_csv(out / "needs_review.csv", index=False)

    print(f"\n{len(tx)} transactions -> {out / 'transactions.csv'}")
    print(f"  duplicates dropped:   {result.duplicates_dropped}")
    print(f"  self transfers:       {int((tx['Subcategory'] == 'Self Transfer').sum())}")
    decided = tx["Categorised By"].replace("", "needs review").value_counts()
    print("  categorised by:       " + ", ".join(f"{k} {v}" for k, v in decided.items()))
    print(f"  recurring contracts:  {tx.loc[tx['Contract'], 'Contract ID'].nunique()}")
    print(f"  need manual category: {len(review)} -> {out / 'needs_review.csv'}")
    print(f"  accounts with balance: {len(result.accounts)} -> {out / 'accounts.csv'}")
    inr = result.transactions_inr
    if len(inr) or len(result.accounts_inr):
        _in_rupees(inr).to_csv(out / "transactions_inr.csv", index=False)
        result.accounts_inr.to_csv(out / "accounts_inr.csv", index=False)
        waiting = int(inr["needs_manual_input"].sum())
        print(f"{len(inr)} rupee transactions, kept apart from euros -> {out / 'transactions_inr.csv'}")
        print(f"  need manual category: {waiting} (never sent to Gemini)")
    for msg in result.skipped + result.warnings:
        print(f"  ! {msg}")

    if args.upload:
        from kubera.upload import upload

        upload(tx, result.accounts)
        print("uploaded to Supabase (euros only)")
    return 1 if result.skipped and not len(tx) and not len(inr) else 0


def _tables(out: Path) -> list[tuple[Path, str]]:
    both = [(out / "transactions_inr.csv", "₹"), (out / "transactions.csv", "€")]
    return [(p, symbol) for p, symbol in both if p.exists()]


def _review(args: argparse.Namespace) -> int:
    from kubera.answers import Answers, ask_owner
    from kubera.book import read_table
    from kubera.categorize import categorize

    config, answers, out = load_config(args.config), None, Path(args.out)
    for path, symbol in _tables(out):
        answers = Answers(config)
        df = read_table(path)
        done = ask_owner(df, answers, symbol, input, print)
        df = categorize(df, config)  # apply the answers here: no PDF or password is needed again
        (_in_rupees(df) if symbol == "₹" else df).to_csv(path, index=False)
        if symbol == "€":
            df[df["needs_manual_input"]].to_csv(out / "needs_review.csv", index=False)
        print(f"{path.name}: {done} answered, {int(df['needs_manual_input'].sum())} payments still open")
    if answers is None:
        print("nothing to review: run `kubera run` first")
    return 0


def _month(args: argparse.Namespace) -> int:
    from kubera.answers import month_totals
    from kubera.book import SYMBOLS, load_book
    from kubera.splits import Splits, with_splits
    from kubera.transfers import month_transfers, own_transfers

    config = load_config(args.config)
    book = with_splits(load_book(Path(args.out), config), Splits(config))
    for currency, rows in book.groupby("Currency"):
        symbol = SYMBOLS.get(str(currency), str(currency))
        totals, still_open = month_totals(rows, args.month)
        if totals.empty and not still_open:
            continue
        print(f"\n{args.month} in {symbol}, all accounts")
        for name, amount in totals.items():
            print(f"  {name:<36}{amount:>14,.2f} {symbol}")
        if still_open:
            print(
                f"  {'No category yet':<36}{still_open:>14,.2f} {symbol}  (so a total above may be too low)"
            )
    for r in month_transfers(own_transfers(book, config), args.month).to_dict("records"):
        symbol = SYMBOLS.get(r["Currency"], r["Currency"])
        who = f"{r['From']} to {r['To']}"
        print(f"\nMoved, not spent: {who}  {r['Amount']:,.2f} {symbol} ({r['Transfers']} transfers)")
    return 0


def _page(args: argparse.Namespace) -> int:
    try:
        from streamlit.web import cli as streamlit_cli
    except ImportError:
        print('The page needs Streamlit: pip install -e ".[page]"')
        return 1
    # 127.0.0.1: only this computer can open the page, not others in the same network
    # toolbarMode=viewer: hides Streamlit's "Deploy" button, private bookings must not go online
    options = [
        "--server.address=127.0.0.1",
        "--browser.gatherUsageStats=false",
        "--client.toolbarMode=viewer",
    ]
    page = Path(__file__).with_name("page.py")
    streamlit_cli.main(["run", str(page), *options, "--", args.out], standalone_mode=False)
    return 0


def _upload(args: argparse.Namespace) -> int:
    from kubera.upload import upload

    out = Path(args.out)
    tx = pd.read_csv(out / "transactions.csv", keep_default_na=False)
    accounts = pd.read_csv(out / "accounts.csv")
    upload(tx, accounts)
    print(f"uploaded {len(tx)} transactions")
    return 0


def _audit(args: argparse.Namespace) -> int:
    from kubera.categorize import gemini_generator, rule_agreement

    config = load_config(args.config)
    tx = pd.read_csv(Path(args.out) / "transactions.csv", keep_default_na=False)
    report = rule_agreement(tx, config, gemini_generator(config.gemini_model))
    report.to_csv(Path(args.out) / "rule_audit.csv", index=False)
    if report.empty:
        print("no rule-decided transactions to audit")
        return 0
    share = report["agree"].mean()
    print(f"rules and Gemini agree on {share:.0%} of {len(report)} distinct merchant texts")
    for row in report[~report["agree"]].itertuples():
        print(f"  differ: {str(row.text)[:50]!r}: rule {row.rule} | gemini {row.gemini}")
    return 0


def main(argv: list[str] | None = None) -> int:
    load_dotenv()
    parser = argparse.ArgumentParser(prog="kubera", description="Bank statements -> categorised transactions")
    parser.add_argument("-v", "--verbose", action="store_true")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("run", help="extract, clean, categorise and detect contracts")
    p.add_argument("--input", default="transactions", help="folder with PDF/XLSX statements")
    p.add_argument("--out", default="out")
    p.add_argument("--config", default=None, help="path to kubera.toml")
    p.add_argument("--no-llm", action="store_true", help="skip Gemini; use rules and the cache only")
    p.add_argument("--upload", action="store_true", help="upsert the result into Supabase")
    p.set_defaults(func=_run)

    r = sub.add_parser("review", help="choose categories for open payments; Kubera remembers them")
    r.add_argument("--out", default="out")
    r.add_argument("--config", default=None)
    r.set_defaults(func=_review)

    m = sub.add_parser("month", help="spending per category in one month")
    m.add_argument("month", help="for example 2026-11")
    m.add_argument("--out", default="out")
    m.add_argument("--config", default=None)
    m.set_defaults(func=_month)

    g = sub.add_parser("page", help="open the categories and monthly totals in the browser, on this computer")
    g.add_argument("--out", default="out")
    g.set_defaults(func=_page)

    u = sub.add_parser("upload", help="upsert an earlier run's output into Supabase")
    u.add_argument("--out", default="out")
    u.set_defaults(func=_upload)

    a = sub.add_parser("audit-rules", help="ask Gemini about rule-decided texts and report agreement")
    a.add_argument("--out", default="out")
    a.add_argument("--config", default=None)
    a.set_defaults(func=_audit)

    args = parser.parse_args(argv)
    logging.basicConfig(
        level=logging.INFO if args.verbose else logging.WARNING, format="%(levelname)s %(message)s"
    )
    return int(args.func(args))


if __name__ == "__main__":
    sys.exit(main())
