"""What a trip cost: the payments on its days, and what was booked before.

Costs at home are left out. Payments that only may belong to the trip are suggested, never counted by
themselves. What the owner ticked is remembered on this computer, with the days of the trip.
"""

from __future__ import annotations

import datetime as dt
import json
import re
from dataclasses import dataclass

import pandas as pd

from kubera.backup import copy_of_the_day
from kubera.book import SYMBOLS, is_spending
from kubera.config import Config

BOOKED_BEFORE = 180  # days: how early a flight or a hotel is suggested
SETTLED_AFTER = 5  # days: a card payment of the last day can be booked later
NEW_TRIP_AFTER = 7  # days without a payment in the country: the next one is another trip
# card statements end a shop's name with the country it is registered in: "TRATTORIA ROMA IT"
COUNTRY = re.compile(
    r"\s(AE|AT|AU|BE|BG|CA|CH|CN|CY|CZ|DE|DK|EE|ES|FI|FR|GB|GR|HK|HR|HU|IE|IN|IS|IT|JP|KR|LI|LK|LT|LU|LV"
    r"|MC|MT|MY|NL|NO|NZ|PL|PT|RO|RS|SE|SG|SI|SK|TH|TR|US|VN|ZA)$"
)
_BOOKING = re.compile(
    r"airbnb|booking\.?com|\bhotel|\bhostel|expedia|agoda|trivago|ryanair|easyjet|lufthansa|eurowings"
    r"|wizz ?air|vueling|condor|airline|airways|\bair india|\bindigo\b|makemytrip|\bflug|\bflight"
    r"|ferienwohnung|ferienhaus|flixbus|trenitalia|interrail|opodo|\btui\b|mietwagen|\bsixt\b|europcar"
    r"|\bhertz\b|rental ?cars",
    re.I,
)
_HOME = {"Housing", "Savings", "Insurance", "Government"}
_HOME_PAIRS = {
    ("Baby", "Kita"),
    ("Car", "Car Insurance"),
    ("Health", "Health Insurance"),
    ("Health", "Private Insurance"),
    ("Leisure", "Subscription"),
    ("Lifestyle", "Education"),
    ("Lifestyle", "Gym Membership"),
    ("Lifestyle", "Mobile"),
}
_NOT_A_CARD = {"Bank Transfer", "Standing Order", "SEPA Direct Debit"}


@dataclass(frozen=True)
class Trip:
    """What the question says. A day it does not give is None, and the page asks for it."""

    place: str
    country: str | None = None
    person: str | None = None
    first: str | None = None
    last: str | None = None

    @property
    def key(self) -> str:
        return "|".join([self.place.lower(), self.person or "", self.first or "", self.last or ""])


@dataclass
class Parts:
    """``counted``: on the days. ``suggested``: may belong to it. ``home``: on the days, but left out."""

    counted: pd.DataFrame
    suggested: pd.DataFrame
    home: pd.DataFrame
    accounts: list[str]


def countries(book: pd.DataFrame) -> pd.Series:
    card = book["Reference Account"].str.startswith("easybank")
    return book["Payee"].where(card).str.extract(COUNTRY, expand=False)


def spending_of(book: pd.DataFrame, person: str | None, config: Config) -> pd.DataFrame:
    rows = book[is_spending(book)]
    if person is None:
        return rows
    pairs = zip(rows["Reference Account"], rows["Reference Account Name"], strict=True)
    return rows[[config.holder(a, n) == person for a, n in pairs]]


def find_parts(trip: Trip, book: pd.DataFrame, config: Config) -> Parts:
    rows = spending_of(book, trip.person, config)
    if "Belongs To" in rows:  # a friend's share follows its bill: see ``paid_back``
        rows = rows[rows["Belongs To"] == ""]
    first, last = dt.date.fromisoformat(str(trip.first)), dt.date.fromisoformat(str(trip.last))
    days = rows["Booking Date"]
    during = days.between(first.isoformat(), last.isoformat())
    before = days.between(_plus(first, -BOOKED_BEFORE), _plus(first, -1))
    after = days.between(_plus(last, 1), _plus(last, SETTLED_AFTER))

    main, pair = rows["Main Category"], list(zip(rows["Main Category"], rows["Subcategory"], strict=True))
    bank_cost = (main == "Banking") & (rows["Subcategory"] != "Cash")
    unknown_transfer = (main == "") & rows["Transaction Type"].isin(_NOT_A_CARD)
    home = main.isin(_HOME) | pd.Series([p in _HOME_PAIRS for p in pair], index=rows.index, dtype=bool)
    home |= bank_cost | unknown_transfer

    text = rows["Payee"] + " " + rows["Purpose"]
    words = [re.escape(w) for w in re.findall(r"\w+", trip.place) if len(w) > 3]
    there = text.str.contains(rf"\b(?:{'|'.join(words)})", case=False) if words else text.eq("\0")
    if trip.country:
        there |= countries(rows) == trip.country
    booking = (rows["Subcategory"] == "Travel") | text.str.contains(_BOOKING)
    maybe = ((before & (booking | there)) | (after & there)) & ~home
    far = (pd.to_datetime(days[maybe]) - pd.Timestamp(first)).abs()
    order = pd.DataFrame({"there": there[maybe], "far": far})
    order = order.sort_values(["there", "far"], ascending=[False, True])
    return Parts(
        rows[during & ~home],
        rows.loc[order.index],
        rows[during & home],
        sorted(rows.loc[during, "Reference Account Name"].unique()),
    )


def paid_back(book: pd.DataFrame, chosen: pd.DataFrame) -> pd.DataFrame:
    """What friends paid back for these payments, whenever it arrived."""
    return book[book["Belongs To"].isin(chosen["tx_id"])] if "Belongs To" in book else book.iloc[:0]


def _plus(day: dt.date, days: int) -> str:
    return (day + dt.timedelta(days=days)).isoformat()


def known_stays(trip: Trip, book: pd.DataFrame, config: Config) -> list[tuple[str, str]]:
    """Days with card payments in the trip's country, the newest stay first: a help to remember the dates."""
    rows = spending_of(book, trip.person, config)
    found: list[tuple[str, str]] = []
    if trip.country is None:
        return found
    for day in sorted(rows.loc[countries(rows) == trip.country, "Booking Date"].unique()):
        if found and day <= _plus(dt.date.fromisoformat(found[-1][1]), NEW_TRIP_AFTER):
            found[-1] = (found[-1][0], day)
        else:
            found.append((day, day))
    return found[::-1]


def cost(trip: Trip, rows: pd.DataFrame) -> tuple[list[str], pd.DataFrame]:
    """The sentence and the table per category. Euros and rupees stay apart."""
    whose = f"{trip.person}'s" if trip.person else "your"
    when = f"from {trip.first} to {trip.last}"
    if rows.empty:
        return [f"I found no spending for {whose} trip to {trip.place} {when}."], pd.DataFrame()
    spent = pd.DataFrame(
        {
            "Category": (rows["Main Category"] + " > " + rows["Subcategory"]).where(
                rows["Main Category"] != "", "No category yet"
            ),
            "Amount": -rows["Amount (€)"].astype(float),
            "Currency": rows["Currency"],
        }
    )
    lines = []
    for currency, part in spent.groupby("Currency"):
        sign = SYMBOLS.get(str(currency), str(currency))
        count = "1 payment" if len(part) == 1 else f"{len(part)} payments"
        total = f"{part['Amount'].sum():,.2f} {sign}"
        lines.append(f"{whose[0].upper()}{whose[1:]} trip to {trip.place} {when} cost {total}, in {count}.")
    table = spent.groupby(["Currency", "Category"])["Amount"].sum().reset_index()
    table = table.sort_values(["Currency", "Amount"], ascending=[True, False], ignore_index=True)
    return lines, table[["Category", "Amount", "Currency"]]


class Trips:
    """What the owner added to a trip or took out of it, by booking id: nothing has to be ticked twice."""

    def __init__(self, config: Config) -> None:
        self.path = config.state_dir / "trips.json"
        self.backup_dir = config.backup_dir
        self.data: dict[str, dict[str, list[str]]] = {}
        if self.path.exists():
            self.data = json.loads(self.path.read_text(encoding="utf-8"))

    def choices(self, trip: Trip) -> dict[str, list[str]]:
        return {"added": [], "left out": []} | self.data.get(trip.key, {})

    def remember(self, trip: Trip, added: list[str], left_out: list[str]) -> None:
        now = {"added": sorted(added), "left out": sorted(left_out)}
        if now == self.choices(trip):
            return
        self.data[trip.key] = now
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.data, ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(self.path)
        copy_of_the_day(self.path, self.backup_dir)
