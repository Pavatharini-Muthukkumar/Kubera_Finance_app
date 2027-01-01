"""Run a database query that the model wrote, on a copy of the owner's data in memory.

The model knows the table and column names, never their content. The query may only read, people are
passed as parameters, and euros and rupees must stay apart. The same idea works later in the cloud, with
a database user that can only read.
"""

from __future__ import annotations

import re
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import pandas as pd

from kubera.ask import (
    FreeQuery,
    NotUnderstood,
    OtherTopic,
    Query,
    Spending,
    UnknownPerson,
    run_query,
    run_spending,
    to_query,
)
from kubera.book import SYMBOLS
from kubera.budgets import Budgets
from kubera.config import Config
from kubera.regular import regular_payments
from kubera.transfers import own_transfers

MAX_ROWS = 200
_MAX_STEPS = 2_000  # of 1,000 database instructions each: stops a query that never ends
_PARAMETER = re.compile(r"(?<![:\w]):(\w+)")
_TEXT = re.compile(r"'(?:[^']|'')*'")
# the card statements end a shop's name with the country it is registered in: "TRATTORIA ROMA IT"
_COUNTRY = re.compile(
    r"\s(AE|AT|AU|BE|BG|CA|CH|CN|CY|CZ|DE|DK|EE|ES|FI|FR|GB|GR|HK|HR|HU|IE|IN|IS|IT|JP|KR|LI|LK|LT|LU|LV|MC|MT"
    r"|MY|NL|NO|NZ|PL|PT|RO|RS|SE|SG|SI|SK|TH|TR|US|VN|ZA)$"
)

# how the banks print interest: "Int.Pd:", "SB: 12:INT.PD:", "INT ON SB AC", "Interest paid till", "Zinsen"
_INTEREST = re.compile(r"\bint\.?\s?pd\b|\bint on\b|\binterest\b|\w*zinsen\b", re.I)


def database(book: pd.DataFrame, config: Config, out: Path) -> sqlite3.Connection:
    """The tables that ``ask.PROMPT`` describes. Own transfers are in none of the spending."""
    amount = book["Amount (€)"].astype(float)
    card = book["Reference Account"].str.startswith("easybank")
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
            "country": book["Payee"].where(card).str.extract(_COUNTRY, expand=False),
        }
    )
    rows["interest"] = book["Payee"].str.contains(_INTEREST).astype(int)
    counts = ~book["Excluded from Disposable Income"].astype(bool)
    is_income = rows["category"] == "Income"
    unsorted = rows["category"].isna()
    spending = rows[counts & ~is_income & ~(unsorted & (amount > 0))]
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
            }
        ),
        "limits": pd.DataFrame(limits, columns=["category", "currency", "amount_per_month"]),
        "balances": _balances(out),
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


def run_free(query: FreeQuery, behind: dict[str, str], db: sqlite3.Connection) -> pd.DataFrame:
    """The result of the query. ``NotUnderstood`` says what is wrong, without any of the owner's data."""
    code = _TEXT.sub("''", query.sql)
    used = set(_PARAMETER.findall(code))
    if missing := used - set(behind):
        raise NotUnderstood(f"unknown parameter {sorted(missing)}")
    if unused := set(behind) - used:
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


def find_answer(
    prompt: str,
    ask_model: Callable[[str], str],
    hidden: str,
    behind: dict[str, str],
    categories: list[str],
    data: tuple[pd.DataFrame, Config, Path],
) -> Result:
    """Ask the model for a query and run it. A query that does not work goes back once, with the reason."""
    try:
        return _run(to_query(ask_model(prompt), behind, categories, hidden), behind, *data)
    except (OtherTopic, UnknownPerson):
        raise
    except NotUnderstood as e:
        again = f"{prompt}\nYour last answer did not work: {e}. Give a corrected JSON object.\n"
        return _run(to_query(ask_model(again), behind, categories, hidden), behind, *data)


def _run(
    query: Query | Spending | FreeQuery, behind: dict[str, str], book: pd.DataFrame, config: Config, out: Path
) -> Result:
    if isinstance(query, FreeQuery):
        db = database(book, config, out)
        try:
            table = run_free(query, behind, db)
            title = re.sub(r":?\b(Person|Unknown)\d+\b", lambda m: _name(m.group(), behind), query.title)
            lines = [title if len(table) else f"{title}: nothing found."]
            return Result(lines + remarks(query, db, table.empty), _with_symbols(table), query.sql)
        finally:
            db.close()
    if isinstance(query, Spending):
        answer = run_spending(query, book, config)
        return Result(answer.lines, _with_symbols(answer.table))
    answer = run_query(query, own_transfers(book, config), sorted(book["Month"].unique()))
    return Result(answer.lines, _with_symbols(answer.table.drop(columns="Month")))


def _name(placeholder: str, behind: dict[str, str]) -> str:
    return behind.get(placeholder.lstrip(":"), placeholder).removeprefix("?")


def _with_symbols(table: pd.DataFrame) -> pd.DataFrame:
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
