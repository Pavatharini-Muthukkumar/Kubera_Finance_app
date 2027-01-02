"""Bills the owner paid for friends: who shared one, whose money came back, who still owes.

Kubera only suggests which payment belongs to a bill; the owner confirms it. Money that came back gets the
category and the month of its bill, so the bill costs what the household really paid. Everything is kept
in the private state folder on this computer.
"""

from __future__ import annotations

import datetime as dt
import json
import re
from typing import NotRequired, TypedDict

import pandas as pd

from kubera import rules
from kubera.backup import copy_of_the_day
from kubera.book import is_spending
from kubera.config import Config
from kubera.privacy import is_organisation, is_private_row
from kubera.returned import DECIDED_BY as RETURNED
from kubera.returned import returned

_INSURANCE = re.compile(r"\b(tk|aok|dak|barmer|\w*insurance|\w*versicherung|\w*krankenkasse)\b", re.I)
CASH, TREAT = "got it another way", "not expected back"
OPEN, BACK = "open", "paid back"
DECIDED_BY = "split"
BACK_WITHIN = 365  # days after the bill in which money can belong to it
BOOKED_AFTER = 5  # days: a card payment is booked later than the meal
COLUMNS = ["Date", "Month", "Bill", "Friend", "Share", "Paid back", "Open", "Currency", "Status", "tx_id"]
_TAKEN_OVER = ["Main Category", "Subcategory", "Month", "Quarter", "Year", "Excluded from Disposable Income"]
# money that is never a friend paying back
_NOT_FRIENDS = {"Salary", "Child Benefit", "Social Benefits"}


class Bill(TypedDict):
    day: str
    month: str
    name: str
    amount: float
    currency: str
    shares: dict[str, float]
    closed: dict[str, str]
    arrived: NotRequired[list[str]]  # shares that exist only because money was there, nobody promised them
    firms: NotRequired[list[str]]  # who paid back and is no person: an insurance, a shop


class Back(TypedDict):
    money: str
    bill: str
    friend: str
    amount: float


class Plan(TypedDict):
    id: int
    day: str
    what: str
    friends: list[str]
    amount: float | None
    currency: str | None
    not_these: list[str]
    everything: NotRequired[bool]  # the owner pays no part of it


class Splits:
    def __init__(self, config: Config) -> None:
        self.path = config.state_dir / "splits.json"
        self.backup_dir = config.backup_dir
        self.bills: dict[str, Bill] = {}
        self.back: list[Back] = []
        self.plans: list[Plan] = []
        if self.path.exists():  # a damaged file stops the page: silently losing debts would be worse
            data = json.loads(self.path.read_text(encoding="utf-8"))
            self.bills, self.back, self.plans = data["bills"], data["back"], data["plans"]

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        data = {"bills": self.bills, "back": self.back, "plans": self.plans}
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(self.path)
        self.backup()

    def backup(self) -> bool:
        return copy_of_the_day(self.path, self.backup_dir)

    def friends(self) -> list[str]:
        """Every friend of a bill or a note, as first written."""
        names = [f for b in self.bills.values() for f in b["shares"]] + [
            f for p in self.plans for f in p["friends"]
        ]
        return list({n.lower(): n for n in reversed(names)}.values())[::-1]

    def people(self) -> list[str]:
        """Names to hide from Gemini. A shop that refunded something is no person."""
        firms = {f for b in self.bills.values() for f in b.get("firms", [])}
        return [f for f in self.friends() if f not in firms and not is_organisation(f)]

    def split(self, row: pd.Series, shares: dict[str, float]) -> None:
        """Save or change who shared a payment. What already came back from a friend stays."""
        tx_id, paid = str(row["tx_id"]), round(-float(row["Amount (€)"]), 2)
        known = {f.lower(): f for f in self.friends()}
        shares = {known.get(f.lower(), f): round(v, 2) for f, v in shares.items()}
        if not shares or min(shares.values()) <= 0:
            raise ValueError("Every friend needs a share of more than 0.")
        if round(sum(shares.values()), 2) > paid:
            raise ValueError("The shares are more than the payment.")
        for friend in {b["friend"] for b in self.back if b["bill"] == tx_id}:
            if shares.get(friend, 0.0) < self.got(tx_id, friend):
                raise ValueError(f"{friend} already paid back more than this share. Undo that first.")
        closed = self.bills[tx_id]["closed"] if tx_id in self.bills else {}
        firms = self.bills[tx_id].get("firms", []) if tx_id in self.bills else []
        arrived = self.bills[tx_id].get("arrived", []) if tx_id in self.bills else []
        self.bills[tx_id] = {
            "day": str(row["Booking Date"]),
            "month": str(row["Booking Date"])[:7],
            "name": str(row["Payee"]),
            "amount": paid,
            "currency": str(row["Currency"]),
            "shares": shares,
            "closed": {f: how for f, how in closed.items() if f in shares},
            "firms": [f for f in firms if f in shares],
            "arrived": [f for f in arrived if f in shares],
        }
        self._save()

    def refund(self, row: pd.Series, money: pd.Series, part: float | None = None) -> float:
        """This money came back for this payment, whoever sent it. The rest is the owner's cost.

        ``part``: how much of the money belongs here, when one refund covers several payments.
        """
        tx_id, sender = str(row["tx_id"]), " ".join(str(money["Payee"]).split())[:40]
        shares = dict(self.bills[tx_id]["shares"]) if tx_id in self.bills else {}
        for friend in shares:  # a share that was expected from them
            if self.owed(tx_id, friend) > 0 and _named(friend, sender):
                return self.match(money, tx_id, friend, part)
        rest = round(-float(row["Amount (€)"]) - sum(shares.values()), 2)
        amount = round(min(self.left(money), rest, self.left(money) if part is None else part), 2)
        if amount <= 0 or money["Currency"] != row["Currency"]:
            raise ValueError("Nothing of this money can belong to this payment.")
        self.split(row, shares | {sender: round(shares.get(sender, 0.0) + amount, 2)})
        name = next(f for f in self.bills[tx_id]["shares"] if f.lower() == sender.lower())
        if name not in shares:
            self.bills[tx_id].setdefault("arrived", []).append(name)
        if not is_private_row(money):
            self.bills[tx_id].setdefault("firms", []).append(name)
        return self.match(money, tx_id, name, amount)

    def remove(self, tx_id: str) -> None:
        self.bills.pop(tx_id, None)
        self.back = [b for b in self.back if b["bill"] != tx_id]
        self._save()

    def close(self, tx_id: str, friend: str, how: str | None) -> None:
        """Cash, or a treat: nothing more is expected. ``None`` opens the share again."""
        closed = self.bills[tx_id]["closed"]
        closed.pop(friend, None)
        if how:
            closed[friend] = how
        self._save()

    def got(self, tx_id: str, friend: str) -> float:
        return round(sum(b["amount"] for b in self.back if (b["bill"], b["friend"]) == (tx_id, friend)), 2)

    def owed(self, tx_id: str, friend: str) -> float:
        return round(self.bills[tx_id]["shares"][friend] - self.got(tx_id, friend), 2)

    def left(self, money: pd.Series) -> float:
        """What of a received payment does not belong to a bill yet. One payment can settle several."""
        used = sum(b["amount"] for b in self.back if b["money"] == money["tx_id"])
        return round(float(money["Amount (€)"]) - used, 2)

    def match(self, money: pd.Series, tx_id: str, friend: str, part: float | None = None) -> float:
        """The owner confirmed it: as much as is open, or as much as the payment still has."""
        amount = min(self.owed(tx_id, friend), self.left(money))
        amount = amount if part is None else round(min(amount, part), 2)
        if amount <= 0 or money["Currency"] != self.bills[tx_id]["currency"]:
            raise ValueError("Nothing of this payment can belong to this share.")
        self.back.append({"money": str(money["tx_id"]), "bill": tx_id, "friend": friend, "amount": amount})
        self._save()
        return amount

    def undo(self, money: str, tx_id: str, friend: str) -> None:
        """Take it back. A share that came only from this money goes too: nobody owes it."""
        bill = self.bills[tx_id]
        if friend in bill.get("arrived", []):
            taken = sum(
                b["amount"]
                for b in self.back
                if (b["money"], b["bill"], b["friend"]) == (money, tx_id, friend)
            )
            bill["shares"][friend] = round(bill["shares"][friend] - taken, 2)
            if bill["shares"][friend] <= 0:
                del bill["shares"][friend]
                bill["arrived"].remove(friend)
            if not bill["shares"]:
                del self.bills[tx_id]
        self.back = [b for b in self.back if (b["money"], b["bill"], b["friend"]) != (money, tx_id, friend)]
        self._save()

    def note(
        self,
        day: str,
        what: str,
        friends: list[str],
        amount: float | None,
        currency: str | None,
        everything: bool = False,
    ) -> None:
        """A payment that comes back, noted on the day itself, before any statement shows it."""
        new = max((p["id"] for p in self.plans), default=0) + 1
        self.plans.append(
            {
                "id": new,
                "day": day,
                "what": " ".join(what.split()),
                "friends": friends,
                "amount": amount or None,
                "currency": currency,
                "not_these": [],
                "everything": everything or pays_all(friends),
            }
        )
        self._save()

    def forget(self, plan_id: int) -> None:
        self.plans = [p for p in self.plans if p["id"] != plan_id]
        self._save()

    def none_of(self, plan_id: int, tx_ids: list[str]) -> None:
        """Wait for another statement: these payments are not asked about again."""
        for plan in self.plans:
            if plan["id"] == plan_id:
                plan["not_these"] += [i for i in tx_ids if i not in plan["not_these"]]
        self._save()


def names_in(text: str) -> list[str]:
    """ "Anna, Ben and Max" as a list, each friend once."""
    names = [" ".join(n.split()) for n in re.split(r",|;|&|\band\b|\bund\b", text)]
    return list({n.lower(): n for n in names if n}.values())


def pays_all(names: list[str]) -> bool:
    """An insurance or a company pays the cost back. With friends, the owner has a part too."""
    return bool(names) and all(_INSURANCE.search(n) or is_organisation(n) for n in names)


def equal_shares(amount: float, friends: list[str], everything: bool = False) -> dict[str, float]:
    """The owner ate too, unless everything comes back; cents that do not divide are the owner's."""
    share = int(round(amount * 100) / (len(friends) + (not everything))) / 100
    return dict.fromkeys(friends, share)


def who_owes(splits: Splits) -> pd.DataFrame:
    """One row per friend and bill, the oldest first."""
    rows = []
    for tx_id, bill in splits.bills.items():
        for friend, share in bill["shares"].items():
            owed, how = splits.owed(tx_id, friend), bill["closed"].get(friend)
            status = BACK if owed <= 0 else how or OPEN
            still = owed if status == OPEN else 0.0
            got = splits.got(tx_id, friend)
            rows.append(
                [
                    bill["day"],
                    bill["month"],
                    bill["name"],
                    friend,
                    share,
                    got,
                    still,
                    bill["currency"],
                    status,
                    tx_id,
                ]
            )
    table = pd.DataFrame(rows, columns=COLUMNS)
    return table.astype({"Share": float, "Paid back": float, "Open": float}).sort_values(
        ["Date", "tx_id"], kind="stable", ignore_index=True
    )


def _named(friend: str, text: str) -> bool:
    """A bank prints "Mr ANNA E": every word of the friend's name must start a word there."""
    printed = re.findall(r"\w+", text.lower())
    words = re.findall(r"\w+", friend.lower())
    if friend.lower() in ("insurance", "versicherung", "krankenkasse"):  # which one was not said
        return bool(_INSURANCE.search(text))
    return bool(words) and all(any(p.startswith(w) for p in printed) for w in words)


def _received(splits: Splits, book: pd.DataFrame, day: str, currency: str) -> pd.DataFrame:
    """Money that came in after this day and can still belong to a payment."""
    last = (dt.date.fromisoformat(day) + dt.timedelta(days=BACK_WITHIN)).isoformat()
    rows = book[
        (book["Amount (€)"].astype(float) > 0)
        & (book["Currency"] == currency)
        & book["Booking Date"].between(day, last)
        & ~book["Excluded from Disposable Income"].astype(bool)
        & ~book["Subcategory"].isin(_NOT_FRIENDS)
        & (book["Categorised By"] != RETURNED)
    ]
    unused = [splits.left(r) > 0 for _, r in rows.iterrows()]
    return rows[pd.Series(unused, index=rows.index, dtype=bool)]  # a bare empty list would drop the columns


def _first_word(payee: object) -> str:
    words = re.findall(r"\w+", str(payee).lower())
    return words[0] if words and len(words[0]) > 3 else ""


def maybe_refund(splits: Splits, book: pd.DataFrame, row: pd.Series) -> pd.DataFrame:
    """Received money that can be a refund of this payment, or of several. First the same shop,
    then the same kind of spending (an insurance for a pharmacy), then the amount that is nearest."""
    paid = -float(row["Amount (€)"])
    rows = _received(splits, book, str(row["Booking Date"]), str(row["Currency"]))
    # the first word only: "Muster Apotheke" and "Shop-Apotheke" are not the same shop
    shop = _first_word(row["Payee"])
    other = [not shop or _first_word(p) != shop for p in rows["Payee"]]
    kind = (rows["Main Category"] != row["Main Category"]) | (rows["Main Category"] == "")
    found = rows.assign(_other=other, _kind=kind, _less=(paid - rows["Amount (€)"].astype(float)).abs())
    return found.sort_values(["_other", "_kind", "_less", "Booking Date"]).drop(
        columns=["_other", "_kind", "_less"]
    )


def maybe_back(splits: Splits, book: pd.DataFrame, tx_id: str, friend: str) -> pd.DataFrame:
    """Received payments that can be this friend's share, the likeliest first. Only ones with a reason:
    the friend's name, or exactly the open amount."""
    bill, owed = splits.bills[tx_id], splits.owed(tx_id, friend)
    rows = _received(splits, book, bill["day"], bill["currency"])
    named = [_named(friend, f"{p} {n}") for p, n in zip(rows["Payee"], rows["Purpose"], strict=True)]
    exact = [splits.left(r) == owed for _, r in rows.iterrows()]
    found = rows.assign(_named=named, _exact=exact)
    found = found[found["_named"] | found["_exact"]]
    found = found.sort_values(["_named", "_exact", "Booking Date"], ascending=[False, False, True])
    return found.drop(columns=["_named", "_exact"])


def maybe_bill(splits: Splits, book: pd.DataFrame, plan: Plan) -> pd.DataFrame:
    """Payments of the noted day that can be the shared bill, the likeliest first. Empty: still waiting."""
    last = (dt.date.fromisoformat(plan["day"]) + dt.timedelta(days=BOOKED_AFTER)).isoformat()
    rows = book[
        is_spending(book)
        & (book["Amount (€)"].astype(float) < 0)
        & book["Booking Date"].between(plan["day"], last)
        & ~book["tx_id"].isin([*splits.bills, *plan["not_these"]])
        & ~book.index.isin(list(returned(book).values()))
    ]
    if plan["currency"]:
        rows = rows[rows["Currency"] == plan["currency"]]
    paid = -rows["Amount (€)"].astype(float)
    meant = rules.from_note(plan["what"]) or rules.from_note(plan["what"], german=True)
    words = [re.escape(w) for w in re.findall(r"\w{4,}", plan["what"])]
    text = rows["Payee"] + " " + rows["Purpose"]
    said = text.str.contains("|".join(words), case=False) if words else pd.Series(False, index=rows.index)
    order = pd.DataFrame(
        {
            "amount": (paid - plan["amount"]).abs() if plan["amount"] else 0.0,
            "fits": -(
                said.astype(int) * 2 + (rows["Main Category"] == (meant[0] if meant else "-")).astype(int)
            ),
            "day": rows["Booking Date"],
            "paid": -paid,
        },
        index=rows.index,
    )
    return rows.loc[order.sort_values(["amount", "fits", "day", "paid"]).index]


def problems(splits: Splits, book: pd.DataFrame) -> list[str]:
    """Refunds that change nothing at the moment, and why. Silence would leave a wrong total."""
    found, rows = [], book.drop_duplicates("tx_id").set_index("tx_id")
    for tx_id, bill in splits.bills.items():
        name = f"{bill['day']} {bill['name']} ({bill['amount']:.2f} {bill['currency']})"
        backs = [b for b in splits.back if b["bill"] == tx_id]
        if tx_id not in rows.index:
            found.append(
                f"{name}: this payment is no longer in your statements. Remove it and mark it again."
            )
        elif backs and not rows.at[tx_id, "Main Category"]:
            found.append(f"{name}: has no category yet, so the money back does not count. Choose one.")
        elif backs and rows.at[tx_id, "Excluded from Disposable Income"]:
            found.append(f"{name}: is an own transfer, not spending, so the money back lowers nothing.")
        for b in backs:
            if b["money"] not in rows.index:
                found.append(
                    f"{name}: the {b['amount']:.2f} from {b['friend']} are no longer in your statements. "
                    "Undo it and choose the money again."
                )
    return found


def with_splits(book: pd.DataFrame, splits: Splits) -> pd.DataFrame:
    """Money that was matched to a bill takes its category and month; the day stays the real one.

    The same for a payment the bank sent back, which needs no confirmation.

    A payment for several bills, or with a rest, becomes several rows with the same sum. Nothing changes
    while the bill is not in the book or has no category: then there is nothing to take over.
    """
    book = book.assign(**{"Belongs To": ""})
    for back, sent in returned(book).items():
        if book.at[back, "Categorised By"] == RETURNED:
            book.loc[back, _TAKEN_OVER] = book.loc[sent, _TAKEN_OVER]
            book.loc[back, "Belongs To"] = str(book.loc[sent, "tx_id"])
    if not splits.back or book.empty:
        return book
    bills = book[book["tx_id"].isin(splits.bills) & (book["Main Category"] != "")].set_index("tx_id")
    used = [b for b in splits.back if b["bill"] in bills.index]
    parts = []
    for money_id in dict.fromkeys(b["money"] for b in used):
        for _, row in book[book["tx_id"] == money_id].iterrows():
            rest = float(row["Amount (€)"])
            for n, b in enumerate([b for b in used if b["money"] == money_id], 1):
                bill, part = bills.loc[b["bill"]], row.copy()
                for column in _TAKEN_OVER:
                    part[column] = bill[column]
                part["tx_id"] = f"{money_id}|{n}"
                part["Amount (€)"], part["Belongs To"] = b["amount"], b["bill"]
                part["Categorised By"], part["needs_manual_input"] = DECIDED_BY, False
                rest = round(rest - b["amount"], 2)
                parts.append(part)
            if rest > 0:
                row = row.copy()
                row["Amount (€)"] = rest  # keeps its id, so an answer about it still counts
                parts.append(row)
    if not parts:
        return book
    # a table with whole amounts only is stored as integers, which would cut the cents of a part
    book["Amount (€)"] = book["Amount (€)"].astype(float)
    kept = book[~book["tx_id"].isin({b["money"] for b in used})]
    changed = pd.DataFrame(parts, columns=book.columns).astype(book.dtypes.to_dict())
    return pd.concat([kept, changed]).sort_values(["Booking Date", "tx_id"], ignore_index=True)
