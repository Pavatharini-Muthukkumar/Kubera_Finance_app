"""The browser page on the owner's own computer: choose categories, see each month. ``kubera page``."""

from __future__ import annotations

import datetime as dt
import hashlib
import sys
from pathlib import Path

import pandas as pd
import streamlit as st

from kubera.answers import Answers, month_totals, name_key, parse_choice, questions, title
from kubera.ask import (
    EXAMPLES,
    NotUnderstood,
    UnknownPerson,
    categories_to_send,
    find_people,
    hide_names,
    private_words,
    prompt_for,
)
from kubera.book import SYMBOLS, load_book
from kubera.budgets import Budgets, Status, usual
from kubera.categorize import GeminiUnavailable, gemini_generator
from kubera.config import Config, load_config
from kubera.months import find_gaps, load_statements
from kubera.query import find_answer
from kubera.regular import regular_payments
from kubera.transfers import month_transfers, own_transfers

SHOWN = 10  # questions at a time
ALWAYS, ONCE = "Always for this name", "Only these payments"


def money(amount: float, currency: str) -> str:
    amount = round(amount, 2) + 0.0  # never "-0.00"
    return f"{amount:,.2f} {SYMBOLS.get(currency, currency)}"


def fingerprint(out: Path, config: Config) -> str:
    """Changes when a statement table, an answer, a remembered category or a setting changes."""
    digest = hashlib.sha256(repr(config).encode())
    for path in sorted([*out.glob("*.csv"), *out.glob("*/*.csv"), *config.state_dir.glob("*.json")]):
        digest.update(f"{path.resolve()}|".encode() + path.read_bytes())
    return digest.hexdigest()


@st.cache_data(max_entries=2, show_spinner="Reading your bookings")
def cached_tables(state: str, _out: Path, _config: Config) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    """All bookings, own transfers and regular payments: worked out again only when ``state`` changes."""
    book = load_book(_out, _config)
    if book.empty:
        return book, book, book
    return book, own_transfers(book, _config), regular_payments(book)


def payments(df: pd.DataFrame) -> None:
    """A plain table; bank texts are shown as data, never as markup."""
    st.dataframe(
        pd.DataFrame(
            {
                "Date": df["Booking Date"],
                "Name": df["Payee"],
                "Amount": [
                    money(a, c) for a, c in zip(df["Amount (€)"].astype(float), df["Currency"], strict=True)
                ],
                "Account": df["Reference Account Name"],
                "Bank text": df["Purpose"],
            }
        ),
        hide_index=True,
    )


def sort_tab(book: pd.DataFrame, answers: Answers) -> None:
    accounts = ["All accounts", *sorted(book["Reference Account Name"].unique())]
    account = st.selectbox("Account", accounts, key="account")
    todo = book if account == accounts[0] else book[book["Reference Account Name"] == account]
    asked = sorted(questions(todo), key=lambda q: -len(q[2]))  # one answer that settles most comes first
    if not asked:
        st.success("Nothing to sort. Every payment here has a category.")
        return
    st.caption(f"{len(asked)} questions for {sum(len(g) for _, _, g in asked)} payments.")
    categories = answers.categories()
    for kind, key, group in asked[:SHOWN]:
        with st.form(f"{kind}|{key}", border=True):
            count = "1 payment" if len(group) == 1 else f"{len(group)} payments"
            st.text(f"{'Note' if kind == 'notes' else 'Name'}: {title(kind, key, group)}  ({count})")
            payments(group)
            choice = st.selectbox(
                "Category",
                [f"{main} > {sub}" for main, sub in categories],
                index=None,
                placeholder="Choose one, or type a new one like Household > Maid",
                accept_new_options=True,
                key=f"category|{kind}|{key}",
            )
            scope = ALWAYS
            if kind == "names":
                scope = st.radio(
                    "Use it",
                    [ALWAYS, ONCE],
                    index=0 if len(group) > 1 else 1,
                    horizontal=True,
                    key=f"use|{key}",
                )
            if st.form_submit_button("Save", type="primary"):
                pair = parse_choice(str(choice or ""), categories)
                if pair is None:
                    st.error("Choose a category, or type a new one like this: Household > Maid")
                    continue
                if kind == "notes" or scope == ALWAYS:
                    answers.learn(kind, key, pair)
                else:
                    for tx_id in group["tx_id"]:
                        answers.learn("payments", str(tx_id), pair)
                st.rerun()
    if len(asked) > SHOWN:
        st.caption(f"{len(asked) - SHOWN} more appear as you save these.")


def correct_payment(rows: pd.DataFrame, answers: Answers, place: str) -> None:
    """Move one of these payments to another category. ``place`` keeps the same form apart on two tabs."""
    by_id = rows.set_index("tx_id")
    records = by_id.to_dict("index")

    def label(tx_id: str) -> str:
        r = records[tx_id]
        now = f"{r['Main Category']} > {r['Subcategory']}" if r["Main Category"] else "no category"
        return f"{r['Booking Date']}  {money(float(r['Amount (€)']), r['Currency'])}  {r['Payee']}  ({now})"

    tx_id = st.selectbox(
        f"Payment to correct ({len(rows)} found)",
        by_id.index,
        index=None,
        format_func=label,
        key=f"{place} payment",
    )
    if tx_id is None:
        return
    categories = answers.categories()
    with st.form(place, border=True):
        choice = st.selectbox(
            "Right category",
            [f"{main} > {sub}" for main, sub in categories],
            index=None,
            placeholder="Choose one, or type a new one like Household > Maid",
            accept_new_options=True,
            key=f"{place} category",
        )
        scope = st.radio("Use it", ["Only this payment", ALWAYS], horizontal=True, key=f"{place} scope")
        if st.form_submit_button("Save", type="primary"):
            pair = parse_choice(str(choice or ""), categories)
            if pair is None:
                st.error("Choose a category, or type a new one like this: Household > Maid")
                return
            if scope == ALWAYS:
                answers.learn("names", name_key(by_id.loc[tx_id]), pair)
            answers.learn("payments", str(tx_id), pair)
            st.rerun()


def correct_tab(book: pd.DataFrame, answers: Answers) -> None:
    """Any payment can get another category here, whoever decided it."""
    st.caption("Wrong category? Find the payment and choose the right one. Your choice always wins.")
    month = st.selectbox("Month", sorted(book["Month"].unique(), reverse=True), key="correct month")
    words = st.text_input("Name contains", key="correct name").strip().lower()
    rows = book[book["Month"] == month]
    if words:
        rows = rows[rows["Payee"].str.lower().str.contains(words, regex=False)]
    if rows.empty:
        st.info("No payment found in this month.")
        return
    correct_payment(rows, answers, "correct")


def transfers_part(moved: pd.DataFrame, month: str) -> None:
    summary = month_transfers(moved, month)
    if summary.empty:
        return
    st.subheader("Moved between your own accounts")
    st.caption("Not spending. A transfer that is in two statements counts once.")
    summary["Amount"] = [money(a, c) for a, c in zip(summary["Amount"], summary["Currency"], strict=True)]
    st.dataframe(summary[["From", "To", "Amount", "Transfers"]], hide_index=True)
    if "?" in {*summary["From"], *summary["To"]}:
        st.caption(
            '"?": Kubera does not know this person or whose account it is. "Show each transfer" has the name '
            "the bank printed; add it to kubera.toml under [[person]]."
        )
    with st.expander("Show each transfer"):
        rows = moved[moved["Month"] == month].copy()
        rows["Amount"] = [money(a, c) for a, c in zip(rows["Amount"], rows["Currency"], strict=True)]
        st.dataframe(rows.drop(columns=["Month", "Currency"]), hide_index=True)


def budget_line(status: Status) -> str:
    spent, limit = money(status.spent, status.currency), money(status.limit, status.currency)
    left = money(abs(status.left), status.currency)
    end = f"over by {left}" if status.level == "over" else f"{left} left"
    return f"{status.category}: {status.share:.0%} used ({spent} of {limit}), {end}"


def show_budgets(found: list[Status]) -> None:
    for status in found:
        {"over": st.error, "warning": st.warning, "fine": st.success}[status.level](budget_line(status))


def budgets_tab(book: pd.DataFrame, answers: Answers, budgets: Budgets) -> None:
    """Monthly limits: set one, see how much of it is used, remove it."""
    month = str(st.selectbox("Month", sorted(book["Month"].unique(), reverse=True), key="budget month"))
    found = budgets.status(book, month)
    show_budgets(found)
    if not found:
        st.caption("No limit yet. Set one below, and Kubera warns from 80%.")
    elif month_has_open(book, month):
        st.caption("Some payments of this month have no category yet, so more may be used than shown.")
    st.subheader("Set a limit per month")
    pairs = answers.categories()
    names = sorted({main for main, _ in pairs} | {f"{main} > {sub}" for main, sub in pairs})
    left, right = st.columns([3, 1])
    category = left.selectbox("Category", names, index=None, key="budget category")
    currency = str(right.selectbox("Currency", sorted(book["Currency"].unique()), key="budget currency"))
    if category:
        before = usual(book, currency, category, month)
        if before is not None:
            st.caption(f"Average of the last months before {month}: {money(before, currency)}")
        limit = st.number_input("Limit", min_value=0.0, step=10.0, key="budget limit")
        if st.button("Save limit", type="primary", key="budget save"):
            if limit <= 0:
                st.error("Enter a limit of more than 0.")
            else:
                budgets.set(currency, category, float(limit))
                st.rerun()
    for status in found:
        text, button = st.columns([5, 1], vertical_alignment="center")
        text.text(f"{status.category}: {money(status.limit, status.currency)} per month")
        if button.button("Remove", key=f"budget remove|{status.currency}|{status.category}"):
            budgets.remove(status.currency, status.category)
            st.rerun()


def month_has_open(book: pd.DataFrame, month: str) -> bool:
    return bool(book.loc[book["Month"] == month, "needs_manual_input"].any())


def month_tab(book: pd.DataFrame, moved: pd.DataFrame, answers: Answers, budgets: Budgets) -> None:
    month = st.selectbox("Month", sorted(book["Month"].unique(), reverse=True), key="month")
    show_budgets([s for s in budgets.status(book, str(month)) if s.level != "fine"])
    for currency in sorted(book.loc[book["Month"] == month, "Currency"].unique()):
        rows = book[book["Currency"] == currency]
        totals, still_open = month_totals(rows, str(month))
        st.subheader(f"Spending in {SYMBOLS.get(currency, currency)}")
        left, right = st.columns(2)
        left.metric("With a category", money(float(totals.sum()), currency))
        right.metric("No category yet", money(still_open, currency))
        if still_open:
            st.caption("Payments without a category are missing below, so a total may be too low.")
        if totals.empty:
            continue
        st.dataframe(
            pd.DataFrame({"Category": totals.index, "Spent": [money(v, currency) for v in totals]}),
            hide_index=True,
        )
        picked = st.selectbox(
            "Show the payments of", totals.index, index=None, placeholder="Category", key=f"show|{currency}"
        )
        if picked:
            name = rows["Main Category"] + " > " + rows["Subcategory"]
            listed = rows[(rows["Month"] == month) & (name == picked)]
            payments(listed)
            correct_payment(listed, answers, f"month {currency}")
    transfers_part(moved, str(month))


def regular_tab(found: pd.DataFrame) -> None:
    """Subscriptions, insurance, rent: everything that comes back at a steady interval."""
    if found.empty:
        st.info("No regular payment found yet. Kubera needs at least 3 payments to the same name.")
        return
    for currency, rows in found.groupby("Currency"):
        st.metric("Regular payments per month", money(float(rows["Per month"].sum()), str(currency)))
        shown = rows.drop(columns="Currency")
        for column in ("Last amount", "Per month"):
            shown[column] = [money(v, str(currency)) for v in rows[column]]
        st.dataframe(shown, hide_index=True)
    st.caption(
        "Found when a payment to the same name comes at least 3 times at a steady interval with a similar "
        "amount. A yearly payment is divided by 12. One that may have ended counts as 0 per month."
    )


def ask_tab(book: pd.DataFrame, config: Config, answers: Answers, out: Path) -> None:
    """A question in plain English. The model writes the query, Kubera checks it and counts."""
    st.caption(
        "Ask anything about your payments, transfers, income and budgets. Your question goes to Google "
        "Gemini with the names Kubera knows replaced; no payment is sent. Kubera does the counting."
    )
    if typed := st.chat_input("Your question", key="question"):
        st.session_state["asked"] = typed
    asked = st.session_state.get("asked")
    if not asked:
        st.caption("For example: " + " Or: ".join(EXAMPLES))
        return
    with st.chat_message("user"):
        st.text(asked)
    with st.chat_message("assistant"):
        question = find_people(asked, config)
        choices = {}
        for word, who in question.unclear.items():
            choice = st.radio(f'Who is "{word}"?', who, index=None, key=f"who|{asked}|{word}")
            if choice:
                choices[word] = choice
        if len(choices) < len(question.unclear):
            return
        private = private_words(book)
        hidden, behind = hide_names(question, choices, private)
        categories = categories_to_send(answers.categories(), config, private)
        with st.expander("What Gemini sees"):
            st.text(hidden)
            st.caption("Also sent: today's date, the list of categories and the names of the tables.")
        prompt = prompt_for(hidden, categories, dt.date.today())
        try:
            found = find_answer(
                prompt, lambda p: model_answer(p, config), hidden, behind, categories, (book, config, out)
            )
        except KeyError:
            st.text("This needs a Gemini key: add GEMINI_API_KEY to the .env file, then restart the page.")
            return
        except GeminiUnavailable:
            st.text("Gemini does not answer at the moment. Please try again in a minute.")
            return
        except UnknownPerson as e:
            st.text(str(e))
            return
        except NotUnderstood:
            st.text("I could not turn this into a question about your money. Please say it in another way.")
            st.text("For example: " + " Or: ".join(EXAMPLES))
            return
        for line in found.lines:
            st.text(line)
        if len(found.table):
            st.dataframe(found.table, hide_index=True)
        if found.sql:
            with st.expander("The query Gemini wrote"):
                st.code(found.sql, language="sql")


def model_answer(prompt: str, config: Config) -> str:
    """Asked once per question: the page runs again on every click."""
    known: dict[str, str] = st.session_state.setdefault("model answers", {})
    if prompt not in known:
        known[prompt] = gemini_generator(config.gemini_model)(prompt)
    return known[prompt]


def answers_tab(book: pd.DataFrame, answers: Answers) -> None:
    labels = {"notes": "Note", "names": "Name", "payments": "One payment"}
    by_id = book.set_index("tx_id")
    printed = dict(zip(book.apply(name_key, axis=1), book["Payee"], strict=True))
    empty = True
    for kind, label in labels.items():
        for key, (main, sub) in list(answers.data[kind].items()):
            empty = False
            what = printed.get(key, key) if kind == "names" else key
            if kind == "payments" and key in by_id.index:
                what = " ".join(map(str, by_id.loc[key, ["Booking Date", "Payee"]]))
            text, button = st.columns([5, 1], vertical_alignment="center")
            text.text(f"{label}: {what} = {main} > {sub}")
            if button.button("Remove", key=f"remove|{kind}|{key}"):
                answers.forget(kind, key)
                st.rerun()
    st.caption("No answers yet." if empty else "Remove an answer to be asked again.")


def main(out: Path) -> None:
    st.set_page_config(page_title="Kubera", layout="centered")
    st.title("Kubera")
    config = load_config()
    answers, budgets = Answers(config), Budgets(config)
    if not (answers.backup() and budgets.backup()):
        st.warning(f"Your answers are saved, but not copied to {config.backup_dir}. Is the drive connected?")
    book, moved, steady = cached_tables(fingerprint(out, config), out, config)
    if book.empty:
        st.info("No bookings yet. Run `kubera run` first, then reload this page.")
        return
    open_count = int(book["needs_manual_input"].sum())
    st.caption(f"{len(book)} bookings, {open_count} without a category. Your bookings stay on this computer.")
    for gap in find_gaps(load_statements(out)):
        st.warning(gap)
    sort, month, regular, limits, chat, correct, mine = st.tabs(
        [
            "Choose categories",
            "Month",
            "Regular payments",
            "Budgets",
            "Ask",
            "Correct a payment",
            "My answers",
        ]
    )
    with sort:
        sort_tab(book, answers)
    with month:
        month_tab(book, moved, answers, budgets)
    with regular:
        regular_tab(steady)
    with limits:
        budgets_tab(book, answers, budgets)
    with chat:
        ask_tab(book, config, answers, out)
    with correct:
        correct_tab(book, answers)
    with mine:
        answers_tab(book, answers)


if __name__ == "__main__":
    main(Path(sys.argv[1] if len(sys.argv) > 1 else "out"))
