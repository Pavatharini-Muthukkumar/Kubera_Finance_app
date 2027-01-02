"""Run a database query that the model wrote, on a copy of the owner's data in memory.

The model knows the table and column names, never their content. The query may only read, people are
passed as parameters, and euros and rupees must stay apart. The same idea works later in the cloud, with
a database user that can only read.
"""

from __future__ import annotations

import re
import sqlite3
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

import pandas as pd

from kubera.ask import (
    AskBack,
    FreeQuery,
    Noted,
    NotUnderstood,
    OtherTopic,
    Query,
    Spending,
    UnknownPerson,
    run_query,
    run_spending,
    understand,
    with_names,
)
from kubera.book import SYMBOLS, is_spending
from kubera.budgets import Budgets
from kubera.config import Config
from kubera.regular import regular_payments
from kubera.splits import Splits, who_owes
from kubera.transfers import own_transfers
from kubera.trips import Trip, countries

MAX_ROWS = 200
_MAX_STEPS = 2_000  # of 1,000 database instructions each: stops a query that never ends
_PARAMETER = re.compile(r"(?<![:\w]):(\w+)")
_TEXT = re.compile(r"'(?:[^']|'')*'")
# how the banks print interest: "Int.Pd:", "SB: 12:INT.PD:", "INT ON SB AC", "Interest paid till", "Zinsen"
_INTEREST = re.compile(r"\bint\.?\s?pd\b|\bint on\b|\binterest\b|\w*zinsen\b", re.I)


def database(book: pd.DataFrame, config: Config, out: Path) -> sqlite3.Connection:
    """The tables that ``ask.PROMPT`` describes. Own transfers are in none of the spending."""
    amount = book["Amount (€)"].astype(float)
    rows = pd.DataFrame(
        {
            "date": book["Booking Date"],
            "month": book["Month"],
            "name": book["Payee"],
            "amount": amount,
            "currency": book["Currency"],
            "category": book["Main Category"].replace("", None),
            "subcategory": book["Subcategory"].replace("", None),
            "note": book["Purpose"],
            "account": book["Reference Account Name"],
            "person": [
                config.holder(a, n) or None
                for a, n in zip(book["Reference Account"], book["Reference Account Name"], strict=True)
            ],
            "country": countries(book),
        }
    )
    rows["interest"] = book["Payee"].str.contains(_INTEREST).astype(int)
    counts = ~book["Excluded from Disposable Income"].astype(bool)
    is_income = rows["category"] == "Income"
    spending = rows[is_spending(book)]
    shared = who_owes(splits := Splits(config))
    accounts = book.set_index("tx_id")[["Reference Account", "Reference Account Name"]]
    paid_by = [
        config.holder(*accounts.loc[i]) or None if i in accounts.index else None for i in shared["tx_id"]
    ]
    transfers = own_transfers(book, config).rename(
        columns={
            "Date": "date",
            "Month": "month",
            "From": "sender",
            "To": "receiver",
            "From account": "sender_account",
            "To account": "receiver_account",
            "Amount": "amount",
            "Currency": "currency",
        }
    )
    regular = regular_payments(book)
    main = regular["Category"].str.split(" > ")
    limits = [(k, c, v) for c, found in Budgets(config).data.items() for k, v in found.items()]
    tables = {
        "spending": spending.assign(amount=-spending["amount"]),
        "income": rows[is_income & counts].drop(columns="country"),
        "transfers": transfers.drop(columns="Bank text"),
        "months": rows[["month", "currency"]].drop_duplicates(),
        "regular_payments": pd.DataFrame(
            {
                "name": regular["Name"],
                "category": main.str[0],
                "subcategory": main.str[1],
                "every": regular["Every"],
                "last_amount": regular["Last amount"],
                "amount_per_month": regular["Per month"],
                "currency": regular["Currency"],
                "last_paid": regular["Last paid"],
                "next_payment": regular["Next"],
                "status": regular["Status"],
            }
        ),
        "limits": pd.DataFrame(limits, columns=["category", "currency", "amount_per_month"]),
        "balances": _balances(out),
        "shared_bills": pd.DataFrame(
            {
                "date": shared["Date"],
                "month": shared["Month"],
                "shop": shared["Bill"],
                "bill_amount": [splits.bills[i]["amount"] for i in shared["tx_id"]],
                "friend": shared["Friend"],
                "friend_amount": shared["Share"],
                "paid_back_amount": shared["Paid back"],
                "open_amount": shared["Open"],
                "currency": shared["Currency"],
                "status": shared["Status"],
                "paid_by": paid_by,
            }
        ),
    }
    db = sqlite3.connect(":memory:")
    for name, table in tables.items():
        table.to_sql(name, db, index=False)
    db.commit()
    return db


def _balances(out: Path) -> pd.DataFrame:
    """The closing balance of each account's newest statement, over all runs."""
    found = []
    for file in sorted([*out.glob("accounts*.csv"), *out.glob("*/accounts*.csv")]):
        table = pd.read_csv(file)
        found.append(table.assign(currency="INR" if file.stem.endswith("_inr") else "EUR"))
    columns = ["account", "balance", "currency", "date"]
    if not found:
        return pd.DataFrame(columns=columns)
    rows = pd.concat(found).sort_values("balance_date", na_position="first")
    rows = rows.drop_duplicates("iban", keep="last")
    return rows.rename(columns={"name": "account", "balance_date": "date"})[columns]


def _only_read(action: int, first: str | None, second: str | None, *_: str | None) -> int:
    if action in (sqlite3.SQLITE_SELECT, sqlite3.SQLITE_RECURSIVE):
        return sqlite3.SQLITE_OK
    if action == sqlite3.SQLITE_READ and not str(first).startswith("sqlite_"):
        return sqlite3.SQLITE_OK
    if action == sqlite3.SQLITE_FUNCTION and second != "load_extension":
        return sqlite3.SQLITE_OK
    return sqlite3.SQLITE_DENY


def run_free(
    query: FreeQuery, behind: dict[str, str], db: sqlite3.Connection, must_use: set[str] | None = None
) -> pd.DataFrame:
    """The result of the query. ``NotUnderstood`` says what is wrong, without any of the owner's data."""
    code = _TEXT.sub("''", query.sql)
    used = set(_PARAMETER.findall(code))
    if missing := used - set(behind):
        raise NotUnderstood(f"unknown parameter {sorted(missing)}")
    if unused := (set(behind) if must_use is None else must_use) - used:
        raise NotUnderstood(f"use the parameters {sorted(':' + u for u in unused)}, every name matters")
    if any(" > " in text for text in _TEXT.findall(query.sql)):  # it would silently find nothing
        raise NotUnderstood("category and subcategory are two columns: 'Car > Fuel' matches neither")
    steps = 0

    def too_long() -> int:
        nonlocal steps
        steps += 1
        return int(steps > _MAX_STEPS)

    db.set_authorizer(_only_read)
    db.set_progress_handler(too_long, 1_000)
    try:
        found = db.execute(query.sql, {k: behind[k].removeprefix("?") for k in used})
        if found.description is None:
            raise NotUnderstood("only a SELECT is allowed")
        columns = [c[0] for c in found.description]
        rows = found.fetchmany(MAX_ROWS)
    except (sqlite3.Error, sqlite3.Warning) as e:
        raise NotUnderstood(f"the database says: {e}") from e
    finally:
        db.set_authorizer(None)
        db.set_progress_handler(None, 0)
    if len(set(columns)) < len(columns):
        raise NotUnderstood("give every column its own name")
    if re.search(r"amount|balance", code, re.I) and "currency" not in columns:
        raise NotUnderstood("select the column currency and group by it: euros and rupees are never added")
    return pd.DataFrame(rows, columns=columns)


def remarks(query: FreeQuery, db: sqlite3.Connection, nothing: bool = False) -> list[str]:
    """What the owner must know to trust the number."""
    sql, lines = _TEXT.sub("''", query.sql).lower(), []
    if re.search(r"\bspending\b", sql):
        unsorted = db.execute(
            "SELECT currency, COUNT(*) FROM spending WHERE category IS NULL GROUP BY currency"
        ).fetchall()
        if unsorted:
            text = ", ".join(f"{n} in {currency}" for currency, n in unsorted)
            lines.append(f"Payments without a category in all statements: {text}.")
        if re.search(r"\bcountry\b", sql):
            known, every = db.execute("SELECT COUNT(country), COUNT(*) FROM spending").fetchone()
            lines.append(
                f"{known} of {every} payments say a country, only on easybank card statements. It is where "
                "the shop is registered, so an online shop can show another country."
            )
    if nothing and " like " in sql:
        lines.append("I searched for words in the bank's text. The bank may print it in another way.")
    first, last = db.execute("SELECT MIN(month), MAX(month) FROM months").fetchone()
    lines.append(f"Your statements here cover {first} to {last}.")
    return lines


@dataclass
class Result:
    lines: list[str]
    table: pd.DataFrame
    sql: str = ""
    trip: Trip | None = None  # the page asks for its days and what belongs to it
    noted: Noted | None = None  # the page asks before it saves this
    asks: str = ""  # Kubera needs to know something first
    continues: bool = False  # the question only makes sense with the ones before it


def find_answer(
    prompt: str,
    ask_model: Callable[[str], str],
    hidden: str,
    behind: dict[str, str],
    categories: list[str],
    data: tuple[pd.DataFrame, Config, Path],
    earlier: Sequence[str] = (),
) -> Result:
    """Ask the model for a query and run it. A query that does not work goes back once, with the reason.

    ``earlier``: what was said before in this conversation, with the names replaced too.
    """

    def attempt(text: str) -> Result:
        raw = ask_model(text)
        query, must_use, continues = understand(raw, behind, categories, hidden, earlier)
        result = _run(query, behind, must_use, *data)
        result.continues = continues
        return result

    try:
        return attempt(prompt)
    except (OtherTopic, UnknownPerson):
        raise
    except NotUnderstood as e:
        return attempt(f"{prompt}\nYour last answer did not work: {e}. Give a corrected JSON object.\n")


def _run(
    query: Query | Spending | FreeQuery | Trip | AskBack | Noted,
    behind: dict[str, str],
    must_use: set[str],
    book: pd.DataFrame,
    config: Config,
    out: Path,
) -> Result:
    if isinstance(query, AskBack):
        return Result([], pd.DataFrame(), asks=with_names(query.question, behind))
    if isinstance(query, Noted):
        return Result([], pd.DataFrame(), noted=query)
    if isinstance(query, Trip):
        return Result([], pd.DataFrame(), trip=query)
    if isinstance(query, FreeQuery):
        db = database(book, config, out)
        try:
            table = run_free(query, behind, db, must_use)
            title = with_names(query.title, behind)
            lines = [title if len(table) else f"{title}: nothing found."]
            return Result(lines + remarks(query, db, table.empty), with_symbols(table), query.sql)
        finally:
            db.close()
    if isinstance(query, Spending):
        answer = run_spending(query, book, config)
        return Result(answer.lines, with_symbols(answer.table))
    answer = run_query(query, own_transfers(book, config), sorted(book["Month"].unique()))
    return Result(answer.lines, with_symbols(answer.table.drop(columns="Month")))


def with_symbols(table: pd.DataFrame) -> pd.DataFrame:
    """Money as "12.50 €". Counts and shares stay plain numbers."""
    currency = next((c for c in table.columns if c.lower() == "currency"), None)
    if currency is None or table.empty:
        return table
    table = table.copy()
    signs = [SYMBOLS.get(str(c), str(c)) for c in table[currency]]
    for column in table.columns:
        plain = re.search(r"percent|share|count|number", column, re.I)
        if pd.api.types.is_float_dtype(table[column]) and not plain:
            pairs = zip(table[column], signs, strict=True)
            table[column] = ["" if pd.isna(v) else f"{round(v, 2) + 0.0:,.2f} {s}" for v, s in pairs]
    return table.drop(columns=currency)
