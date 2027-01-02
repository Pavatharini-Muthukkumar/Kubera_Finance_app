"""The browser page on the owner's own computer: choose categories, see each month. ``kubera page``."""

from __future__ import annotations

import datetime as dt
import hashlib
import re
import sys
from dataclasses import replace
from pathlib import Path

import pandas as pd
import streamlit as st

from kubera.answers import Answers, month_totals, name_key, parse_choice, questions, title
from kubera.ask import (
    ASKED,
    EXAMPLES,
    Noted,
    NotUnderstood,
    UnknownPerson,
    categories_to_send,
    conversation,
    hide_names,
    private_words,
    prompt_for,
)
from kubera.book import SYMBOLS, is_spending, load_book
from kubera.budgets import Budgets, Status, usual
from kubera.categorize import GeminiUnavailable, categorize, gemini_generator, waiting_for_model
from kubera.config import Config, load_config
from kubera.months import find_gaps, load_statements
from kubera.query import find_answer, with_symbols
from kubera.regular import ENDED, RUNNING, UNKNOWN, regular_payments
from kubera.returned import DECIDED_BY as RETURNED
from kubera.splits import (
    BACK,
    CASH,
    DECIDED_BY,
    OPEN,
    TREAT,
    Plan,
    Splits,
    equal_shares,
    maybe_back,
    maybe_bill,
    maybe_refund,
    names_in,
    pays_all,
    problems,
    who_owes,
    with_splits,
)
from kubera.transfers import month_transfers, own_transfers
from kubera.trips import Trip, Trips, cost, find_parts, known_stays, paid_back

SHOWN = 10  # questions at a time
REMEMBERED = 6  # messages of a conversation
ALWAYS, ONCE = "Always for this name", "Only these payments"


def money(amount: float, currency: str) -> str:
    amount = round(amount, 2) + 0.0  # never "-0.00"
    return f"{amount:,.2f} {SYMBOLS.get(currency, currency)}"


def fingerprint(out: Path, config: Config) -> str:
    """Changes when a statement table, an answer, a remembered category or a setting changes.

    Not for budgets, trips and shared bills: they change none of the cached tables.
    """
    digest = hashlib.sha256(repr(config).encode())
    decided = [p for n in ("my_answers", "category_cache") if (p := config.state_dir / f"{n}.json").exists()]
    for path in sorted([*out.glob("*.csv"), *out.glob("*/*.csv"), *decided]):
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
                    money(a, c) + hint
                    for a, c, hint in zip(
                        df["Amount (€)"].astype(float), df["Currency"], money_in(df), strict=True
                    )
                ],
                "Account": df["Reference Account Name"],
                "Bank text": df["Purpose"],
            }
        ),
        hide_index=True,
    )


def money_in(df: pd.DataFrame) -> list[str]:
    """Says so when money came in: easy to miss, and a share paid back lowers the spending."""
    received = df["Amount (€)"].astype(float) > 0
    back = received & is_spending(df)
    still_open = received & (df["Main Category"] == "")
    return [
        " (returned)" if r else " (paid back)" if b else " (money in)" if o else ""
        for r, b, o in zip(df["Categorised By"] == RETURNED, back, still_open, strict=True)
    ]


def gemini_part(book: pd.DataFrame, config: Config) -> None:
    """Shops and companies still open: Gemini sorts them with one click, and the owner sees what is sent."""
    texts = waiting_for_model(book, config)
    if texts:
        names = "Names of people can be among them." if config.send_names else "No names of people."
        st.text(f"Gemini can sort {len(texts)} payees. {names}")
        with st.expander("What Gemini would see"):
            st.dataframe(pd.DataFrame({"Text": texts}), hide_index=True)
        if st.button("Let Gemini sort them", type="primary"):
            try:
                with st.spinner("Asking Gemini"):
                    done = categorize(book, config, gemini_generator(config.gemini_model))
            except KeyError:
                st.error(
                    "This needs a Gemini key: add GEMINI_API_KEY to the .env file, then restart the page."
                )
                return
            if done.attrs["gemini_errors"]:
                st.session_state["gemini problem"] = True
            st.rerun()
    if st.session_state.pop("gemini problem", False):
        st.warning("Gemini did not answer for all of them. Please try again in a minute.")


def sort_tab(book: pd.DataFrame, answers: Answers, config: Config) -> None:
    gemini_part(book, config)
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


def payment_label(r: pd.Series) -> str:
    return f"{r['Booking Date']}  {money(float(r['Amount (€)']), r['Currency'])}  {r['Payee']}"


def refund_form(
    row: pd.Series, book: pd.DataFrame, splits: Splits, place: str, plan: Plan | None = None
) -> bool:
    """Who pays back a part of this payment: friends, an insurance or a shop. True once it is saved.

    Money that is already here is chosen from a list. Otherwise the owner says who will pay how much, in
    equal parts unless changed.
    """
    tx_id, paid, currency = str(row["tx_id"]), -float(row["Amount (€)"]), str(row["Currency"])
    now = splits.bills[tx_id]["shares"] if tx_id in splits.bills else {}
    found = maybe_refund(splits, book, row)
    if len(found):
        labels = {str(r["tx_id"]): payment_label(r) for _, r in found.iterrows()}
        money_id = st.selectbox(
            "The money is already here",
            list(labels),
            index=None,
            format_func=labels.__getitem__,
            placeholder="Choose it, the likeliest is first",
            key=f"{place} refund|{tx_id}",
        )
        if money_id:
            got = found[found["tx_id"] == money_id].iloc[0]
            most = min(splits.left(got), paid)
            part = st.number_input(
                "How much of it is for this payment",
                min_value=0.01,
                max_value=most,
                value=most,
                key=f"{place} part|{tx_id}|{money_id}",
                help="One refund can cover several payments. Mark the rest on the other payment.",
            )
            if st.button("Save refund", type="primary", key=f"{place} refunded|{tx_id}"):
                try:
                    splits.refund(row, got, float(part))
                except ValueError as e:
                    st.error(str(e))
                    return False
                return True
            return False
    typed = st.text_input(
        "Or: who will pay you back?",
        value=", ".join(now or (plan["friends"] if plan else [])),
        placeholder="Anna, Ben, or the insurance",
        key=f"{place} friends|{tx_id}",
    )
    names = names_in(typed)
    if not names:
        return False
    everything = pays_all(names) or bool(plan and plan.get("everything"))
    usual_shares, shares = equal_shares(paid, names, everything), {}
    for name in names:
        shares[name] = st.number_input(
            f"{plain(name)} owes",
            min_value=0.0,
            value=now.get(name, 0.0) if set(now) == set(names) else usual_shares[name],
            step=1.0,
            key=f"{place} share|{tx_id}|{len(names)}|{name}",
        )
    st.text(f"Your own share: {money(paid - sum(shares.values()), currency)} of {money(paid, currency)}")
    if st.button("Save", type="primary", key=f"{place} split|{tx_id}"):
        try:
            splits.split(row, shares)
        except ValueError as e:
            st.error(str(e))
            return False
        return True
    return False


def correct_payment(
    rows: pd.DataFrame, whole: pd.DataFrame, answers: Answers, place: str, splits: Splits
) -> None:
    """Move one of these payments to another category, or mark a refund. ``place`` keeps the same form apart
    on two tabs."""
    if (shared := rows["Categorised By"] == DECIDED_BY).any():
        st.caption("Money that was paid back has the category of its payment. Change it in the tab Refunds.")
        rows = rows[~shared]
        if rows.empty:
            return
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
    row = rows[rows["tx_id"] == tx_id].iloc[0]
    if float(row["Amount (€)"]) < 0 and is_spending(rows[rows["tx_id"] == tx_id]).all():
        with st.expander("Refund: someone pays a part back", expanded=tx_id in splits.bills):
            if refund_form(row, whole, splits, place):
                st.rerun()


def correct_tab(book: pd.DataFrame, whole: pd.DataFrame, answers: Answers, splits: Splits) -> None:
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
    correct_payment(rows, whole, answers, "correct", splits)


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


def month_tab(
    book: pd.DataFrame,
    whole: pd.DataFrame,
    moved: pd.DataFrame,
    answers: Answers,
    budgets: Budgets,
    splits: Splits,
) -> None:
    owed = who_owes(splits)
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
        friends = float(owed[(owed["Month"] == month) & (owed["Currency"] == currency)]["Open"].sum())
        if friends:
            st.caption(f"{money(friends, currency)} of this month are still to come back. See Refunds.")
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
            correct_payment(listed, whole, answers, f"month {currency}", splits)
    transfers_part(moved, str(month))


def regular_table(rows: pd.DataFrame, currency: str) -> None:
    if rows.empty:
        st.text("None of your newest statements shows one.")
        return
    shown = rows.drop(columns=["Currency", "Status"])
    shown["Last amount"] = [money(v, currency) for v in rows["Last amount"]]
    shown["Per month"] = [money(v, currency) for v in rows["Per month"]]
    if (rows["Status"] != RUNNING).all():
        shown = shown.drop(columns=["Per month", "Next"])
    st.dataframe(shown, hide_index=True)


def regular_tab(found: pd.DataFrame) -> None:
    """Subscriptions, insurance, rent: everything that comes back at a steady interval."""
    if found.empty:
        st.info("No regular payment found yet. Kubera needs at least 3 payments to the same name.")
        return
    for currency, rows in found.groupby("Currency"):
        st.metric("Regular payments per month", money(float(rows["Per month"].sum()), str(currency)))
        regular_table(rows[rows["Status"] == RUNNING], str(currency))
        for status, heading in (
            (UNKNOWN, "Not sure: newer statements of the account are missing"),
            (ENDED, "Ended, or not paid any more"),
        ):
            part = rows[rows["Status"] == status]
            if len(part):
                with st.expander(f"{heading} ({len(part)}, {SYMBOLS.get(str(currency), str(currency))})"):
                    regular_table(part, str(currency))
    st.caption(
        "Found when a payment to the same name comes at least 3 times at a steady interval with a similar "
        "amount. Shops you visit often are left out. A yearly payment is divided by 12. Only payments "
        "that still run are in the sum."
    )


def plan_text(plan: Plan) -> str:
    paid, currency, names = plan["amount"], plan["currency"] or "", plan["friends"]
    text = f"{plan['what']} on {plan['day']}" + (f", {money(paid, currency)}" if paid else "")
    if not names:
        return text
    each = ""
    if paid:
        share = equal_shares(paid, names, plan.get("everything", False))[names[0]]
        each = f" ({money(share, currency)}{' each' if len(names) > 1 else ''})"
    return f"{text}, to come back from {', '.join(names)}{each}"


def noted_part(book: pd.DataFrame, splits: Splits) -> None:
    """Bills noted on the day itself: once a statement covers the day, the owner chooses the payment."""
    for plan in list(splits.plans):
        found = maybe_bill(splits, book, plan)
        with st.container(border=True):
            st.text(f"You noted: {plan_text(plan)}")
            if found.empty:
                st.caption("Waiting for the statement with this payment.")
            else:
                labels = {str(r["tx_id"]): payment_label(r) for _, r in found.iterrows()}
                tx_id = st.selectbox(
                    f"Which payment was it? ({len(found)} on these days)",
                    list(labels),
                    index=None,
                    format_func=labels.__getitem__,
                    key=f"plan|{plan['id']}",
                )
                if tx_id:
                    row = found[found["tx_id"] == tx_id].iloc[0]
                    if refund_form(row, book, splits, f"plan {plan['id']}", plan):
                        splits.forget(plan["id"])
                        st.rerun()
                elif st.button("None of these, wait for another statement", key=f"none|{plan['id']}"):
                    splits.none_of(plan["id"], list(labels))
                    st.rerun()
            if st.button("Delete this note", key=f"forget|{plan['id']}"):
                splits.forget(plan["id"])
                st.rerun()


PART, EVERYTHING = "Equal parts, one is mine", "Everything, in equal parts"


def note_form(book: pd.DataFrame, splits: Splits) -> None:
    with st.form("note", border=True, clear_on_submit=True):
        st.text(
            "Paid something that comes back, like lunch for friends or medicine? Note it now, and Kubera "
            "reminds you when the statement is here."
        )
        left, right = st.columns(2)
        what = left.text_input("What", placeholder="Lunch, or Apotheke", key="note what")
        day = right.date_input("Day", value=dt.date.today(), max_value=dt.date.today(), key="note day")
        friends = st.text_input(
            "Who pays you back? One or more names", placeholder="Anna, Ben, or TK", key="note friends"
        )
        part = st.radio(
            "How much comes back",
            [PART, EVERYTHING],
            horizontal=True,
            key="note part",
            help="An insurance always counts as everything. You can change the amounts later.",
        )
        left, right = st.columns(2)
        amount = left.number_input(
            "What you paid, if you know it", min_value=0.0, step=10.0, key="note amount"
        )
        currency = right.selectbox("Currency", sorted(book["Currency"].unique()), key="note currency")
        if st.form_submit_button("Note it", type="primary"):
            if not what.strip():
                st.error("Write what it was, for example Lunch.")
                return
            names, all_of_it = names_in(friends), part == EVERYTHING
            splits.note(day.isoformat(), what, names, float(amount), str(currency), all_of_it)
            st.rerun()


def bill_part(tx_id: str, rows: pd.DataFrame, book: pd.DataFrame, splits: Splits) -> None:
    """One bill: what each friend owes, which received payment can be it, and how to close a share."""
    bill = splits.bills[tx_id]
    with st.container(border=True):
        st.text(f"{bill['day']}  {bill['name']}  {money(bill['amount'], bill['currency'])}")
        days = dict(zip(book["tx_id"], book["Booking Date"], strict=True))
        for r in rows.to_dict("records"):
            friend, currency = str(r["Friend"]), str(r["Currency"])
            state = f"{money(r['Open'], currency)} open" if r["Status"] == OPEN else str(r["Status"])
            st.text(f"{friend}: {money(r['Share'], currency)}, {state}")
            key = f"{tx_id}|{friend}"
            for b in [b for b in splits.back if (b["bill"], b["friend"]) == (tx_id, friend)]:
                when = f" on {days[b['money']]}" if b["money"] in days else ""
                text, button = st.columns([5, 1], vertical_alignment="center")
                text.caption(f"{money(b['amount'], currency)} came back{when}")
                if button.button("Undo", key=f"undo|{key}|{b['money']}"):
                    splits.undo(b["money"], tx_id, friend)
                    st.rerun()
            if r["Status"] == OPEN:
                for _, got in maybe_back(splits, book, tx_id, friend).head(3).iterrows():
                    text, button = st.columns([5, 1], vertical_alignment="center")
                    text.text(f"Is this it? {payment_label(got)}  {got['Purpose']}"[:120])
                    if button.button("Yes", key=f"yes|{key}|{got['tx_id']}"):
                        splits.match(got, tx_id, friend)
                        st.rerun()
                left, right = st.columns(2)
                if left.button("Got it another way", key=f"cash|{key}"):
                    splits.close(tx_id, friend, CASH)
                    st.rerun()
                if right.button("Not expected back", key=f"treat|{key}"):
                    splits.close(tx_id, friend, TREAT)
                    st.rerun()
            elif r["Status"] != BACK and st.button("Open it again", key=f"reopen|{key}"):
                splits.close(tx_id, friend, None)
                st.rerun()
        if st.button("Remove", key=f"unsplit|{tx_id}"):
            splits.remove(tx_id)
            st.rerun()


def shared_tab(book: pd.DataFrame, splits: Splits) -> None:
    """Who owes us. ``book`` is the one before ``with_splits``: payments as the bank printed them."""
    for text in problems(splits, book):
        st.warning(plain(text))
    noted_part(book, splits)
    owed = who_owes(splits)
    still = owed[owed["Status"] == OPEN]
    st.subheader("Who owes us")
    if still.empty:
        st.caption("Nobody, as far as Kubera knows.")
    else:
        per_friend = still.groupby(["Friend", "Currency"], sort=False)
        table = (
            per_friend.agg(**{"Still open": ("Open", "sum"), "Since": ("Date", "min")})
            .reset_index()
            .rename(columns={"Friend": "Who"})
        )
        table["Still open"] = [
            money(v, c) for v, c in zip(table["Still open"], table["Currency"], strict=True)
        ]
        st.dataframe(table.drop(columns="Currency"), hide_index=True)
        st.caption("Open means: not in the statements Kubera has, or not confirmed by you.")
        for tx_id, rows in owed[owed["tx_id"].isin(still["tx_id"])].groupby("tx_id", sort=False):
            bill_part(str(tx_id), rows, book, splits)
    settled = owed[~owed["tx_id"].isin(still["tx_id"])]
    if len(settled):
        with st.expander(f"Settled bills ({settled['tx_id'].nunique()})"):
            for tx_id, rows in settled.groupby("tx_id", sort=False):
                bill_part(str(tx_id), rows, book, splits)
    st.subheader("Mark a refund")
    month = st.selectbox("Month", sorted(book["Month"].unique(), reverse=True), key="split month")
    rows = book[(book["Month"] == month) & is_spending(book) & (book["Amount (€)"].astype(float) < 0)]
    labels = {str(r["tx_id"]): payment_label(r) for _, r in rows[::-1].iterrows()}
    chosen = st.selectbox(
        "Payment", list(labels), index=None, format_func=labels.__getitem__, key=f"split payment|{month}"
    )
    if chosen and refund_form(rows[rows["tx_id"] == chosen].iloc[0], book, splits, "split"):
        st.rerun()
    st.subheader("Note it for later")
    note_form(book, splits)
    st.caption(
        "Money that came back lowers the cost of its payment, in the month of the payment. What you got in "
        "cash is in no statement, so the totals do not change."
    )


def noted_in_chat(noted: Noted, splits: Splits) -> None:
    """The chat never saves by itself: one click confirms what Gemini understood."""
    friends = list(noted.friends)
    plan: Plan = {
        "id": 0,
        "day": noted.day,
        "what": noted.what,
        "friends": friends,
        "amount": noted.amount,
        "currency": noted.currency,
        "not_these": [],
        "everything": noted.everything or pays_all(friends),
    }
    st.text(f"Shall I note this? {plan_text(plan)}")
    if st.button("Note it", type="primary", key="chat note"):
        splits.note(noted.day, noted.what, friends, noted.amount, noted.currency, noted.everything)
        # the question is done: asking Gemini again would only differ in the names that are known now
        st.session_state["asked"], st.session_state["conversation"] = None, []
        st.session_state["told"] = plan_text(plan)
        st.rerun()


def ask_tab(book: pd.DataFrame, config: Config, answers: Answers, out: Path, splits: Splits) -> None:
    """A question in plain English. The model writes the query, Kubera checks it and counts."""
    st.caption(
        "Ask anything about your payments, transfers, income and budgets. Your question goes to Google "
        "Gemini with the names Kubera knows replaced; no payment is sent. Kubera does the counting."
    )
    if typed := " ".join((st.chat_input("Your question, or your answer", key="question") or "").split()):
        st.session_state["asked"], st.session_state["told"] = typed, None
        st.session_state["before"] = st.session_state.get("conversation", [])[-REMEMBERED:]
    if told := st.session_state.get("told"):
        st.success(f"Noted: {plain(told)}. Kubera asks you for the payment when the statement is here.")
    asked = st.session_state.get("asked")
    if not asked:
        st.caption("For example: " + " Or: ".join(EXAMPLES))
        return
    before: list[str] = st.session_state["before"]
    with st.chat_message("user"):
        st.text(asked)
    with st.chat_message("assistant"):
        messages = [*before, asked]
        question = conversation(messages, config)
        choices = {}
        for word, who in question.unclear.items():
            choice = st.radio(f'Who is "{word}"?', who, index=None, key=f"who|{messages[0]}|{word}")
            if choice:
                choices[word] = choice
        if len(choices) < len(question.unclear):
            return
        private = private_words(book) | {w.lower() for f in splits.people() for w in f.split()}
        text, behind = hide_names(question, choices, private)
        *earlier, hidden = text.split("\n")
        categories = categories_to_send(answers.categories(), config, private)
        with st.expander("What Gemini sees"):
            st.text(text)
            st.caption("Also sent: today's date, the list of categories and the names of the tables.")
        prompt = prompt_for(hidden, categories, dt.date.today(), earlier)
        data = (book, config, out)
        try:
            found = find_answer(
                prompt, lambda p: model_answer(p, config), hidden, behind, categories, data, earlier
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
        said = [*before, asked] if found.continues else [asked]
        if found.continues:
            st.caption("Together with what you said before.")
        if found.asks:
            st.text(found.asks)
            said.append(ASKED + found.asks)
        if found.noted:
            noted_in_chat(found.noted, splits)
        if found.trip:
            said += trip_part(found.trip, book, config)
        st.session_state["conversation"] = said
        for line in found.lines:
            st.text(line)
        if len(found.table):
            st.dataframe(found.table, hide_index=True)
        if found.sql:
            with st.expander("The query Gemini wrote"):
                st.code(found.sql, language="sql")


def plain(text: str) -> str:
    """Bank texts are data: a checkbox would read "*" or "[" as markup."""
    return re.sub(r"([\\`*_{}\[\]()<>#+\-.!|~:$])", r"\\\1", text)


def trip_part(trip: Trip, book: pd.DataFrame, config: Config) -> list[str]:
    """The cost of a trip. Asks for its days if the question has none. Returns what was said, for the chat."""
    said = []
    if trip.first is None or trip.last is None:
        when = f"When were you in {trip.place}?"
        key = f"days|{trip.key}"
        st.text(f"{when} Choose the first and the last day, or type them.")
        for first, last in known_stays(trip, book, config)[:3]:
            days = (dt.date.fromisoformat(first), dt.date.fromisoformat(last))
            st.button(
                f"{first} to {last}: card payments there",
                key=f"stay|{trip.key}|{first}",
                on_click=st.session_state.update,
                args=({key: days},),
            )
        chosen = st.date_input("First and last day", value=[], max_value=dt.date.today(), key=key)
        said.append(ASKED + when)
        if not isinstance(chosen, tuple) or len(chosen) != 2:
            return said
        trip = replace(trip, first=chosen[0].isoformat(), last=chosen[1].isoformat())
        said.append(f"From {trip.first} to {trip.last}")
    parts, trips = find_parts(trip, book, config), Trips(config)
    saved = trips.choices(trip)
    every = pd.concat([parts.counted, parts.suggested, parts.home]).set_index("tx_id")
    labels = {
        str(i): f"{d}  {money(-float(a), c)}  {p}"
        for i, d, a, c, p in zip(
            every.index,
            every["Booking Date"],
            every["Amount (€)"],
            every["Currency"],
            every["Payee"],
            strict=True,
        )
    }
    result = st.container()
    added = []
    asked = parts.suggested["tx_id"].tolist()[:SHOWN]
    if asked:
        st.text("Did any of these belong to the trip?")
        for i in asked:
            if st.checkbox(plain(labels[i]), value=i in saved["added"], key=f"trip|{trip.key}|{i}"):
                added.append(i)
    others = [*parts.home["tx_id"], *parts.suggested["tx_id"].tolist()[SHOWN:]]
    if others:
        added += st.multiselect(
            f"Left out, mostly costs at home ({len(others)}). Add one that belongs to the trip",
            others,
            default=[i for i in others if i in saved["added"]],
            format_func=labels.__getitem__,
            key=f"trip add|{trip.key}",
        )
    on_days = parts.counted["tx_id"].tolist()
    left_out = st.multiselect(
        f"Counted from the days of the trip ({len(on_days)}). Take out one that does not belong to it",
        on_days,
        default=[i for i in on_days if i in saved["left out"]],
        format_func=labels.__getitem__,
        key=f"trip out|{trip.key}",
    )
    trips.remember(trip, added, left_out)
    chosen_rows = every.loc[[i for i in on_days if i not in left_out] + added].reset_index()
    chosen_rows = pd.concat([chosen_rows, paid_back(book, chosen_rows)])
    lines, table = cost(trip, chosen_rows)
    with result:
        for line in lines:
            st.text(line)
        if len(table):
            st.dataframe(with_symbols(table), hide_index=True)
            with st.expander("Show each payment"):
                payments(chosen_rows.sort_values("Booking Date"))
        st.text("Accounts with payments on these days: " + (", ".join(parts.accounts) or "none") + ".")
    return said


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
    answers, budgets, splits = Answers(config), Budgets(config), Splits(config)
    if not all([answers.backup(), budgets.backup(), splits.backup()]):
        st.warning(f"Your answers are saved, but not copied to {config.backup_dir}. Is the drive connected?")
    book, moved, steady = cached_tables(fingerprint(out, config), out, config)
    if book.empty:
        st.info("No bookings yet. Run `kubera run` first, then reload this page.")
        return
    whole, book = book, with_splits(book, splits)
    open_count = int(book["needs_manual_input"].sum())
    st.caption(
        f"{len(whole)} bookings, {open_count} without a category. Your bookings stay on this computer."
    )
    if count := len(problems(splits, whole)):
        st.warning(f"{count} of your refunds need a look. See Refunds.")
    for plan in splits.plans:
        if len(maybe_bill(splits, whole, plan)):
            st.info(f"Your statement is here: {plain(plan_text(plan))}. Choose the payment in Refunds.")
    for gap in find_gaps(load_statements(out)):
        st.warning(gap)
    sort, month, shared, regular, limits, chat, correct, mine = st.tabs(
        [
            "Choose categories",
            "Month",
            "Refunds",
            "Regular payments",
            "Budgets",
            "Ask",
            "Correct a payment",
            "My answers",
        ]
    )
    with sort:
        sort_tab(book, answers, config)
    with month:
        month_tab(book, whole, moved, answers, budgets, splits)
    with shared:
        shared_tab(whole, splits)
    with regular:
        regular_tab(steady)
    with limits:
        budgets_tab(book, answers, budgets)
    with chat:
        ask_tab(book, config, answers, out, splits)
    with correct:
        correct_tab(book, whole, answers, splits)
    with mine:
        answers_tab(book, answers)


if __name__ == "__main__":
    main(Path(sys.argv[1] if len(sys.argv) > 1 else "out"))
