"""What the owner taught Kubera: note words, names and single payments, each with a category.

Stored in the private state folder on this computer only. The owner may use categories that are
not in the fixed table ("Household > Maid"); the table limits only the rules and the model.
"""

from __future__ import annotations

import datetime as dt
import json
import logging
import re
import shutil
from collections.abc import Callable, Iterator

import pandas as pd

from kubera import rules
from kubera.config import Config
from kubera.privacy import is_company_transfer, is_private_row, organisation_name
from kubera.schema import CATEGORIES, IMPS, UPI

log = logging.getLogger(__name__)
Pair = tuple[str, str]
# what apps and the bank print when the payer typed nothing
_NO_NOTE = re.compile(
    r"(upi|upi ?intent|upi payment|pay|payment|paid|pay via .*|payment from phone|na|\W*|\d+)"
)


def _key(text: object) -> str:
    return " ".join(str(text or "").lower().split())


def name_key(row: pd.Series) -> str:
    """What identifies the other side next time. For a German transfer that is the account number:
    DKB prints the purpose right after the name, so the name itself changes from month to month."""
    if row["Currency"] == "EUR" and row["IBAN"] and is_private_row(row):
        return _key(row["IBAN"])
    if is_company_transfer(row):  # what a company pays the owner is not what the owner buys there
        received = " (money in)" if float(row["Amount (€)"]) > 0 else ""
        return _key(organisation_name(str(row["Payee"])) + received)
    return _key(row["Payee"])


def own_note(row: pd.Series) -> str:
    """The note the owner typed on a UPI or IMPS payment, or "" if there is none."""
    if row["Transaction Type"] not in (UPI, IMPS) or float(row["Amount (€)"]) >= 0:
        return ""
    note = _key(row["Purpose"])
    return "" if _NO_NOTE.fullmatch(note) else note


class Answers:
    def __init__(self, config: Config):
        self.path = config.state_dir / "my_answers.json"
        self.backup_dir = config.backup_dir
        self.data: dict[str, dict[str, list[str]]] = {"notes": {}, "names": {}, "payments": {}}
        if self.path.exists():  # a damaged file stops the run: silently losing answers would be worse
            self.data |= json.loads(self.path.read_text(encoding="utf-8"))

    def learn(self, kind: str, key: str, pair: Pair) -> None:
        self.data[kind][key if kind == "payments" else _key(key)] = list(pair)
        self._save()

    def forget(self, kind: str, key: str) -> None:
        self.data[kind].pop(key, None)
        self._save()

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.data, ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(self.path)
        self.backup()

    def backup(self) -> bool:
        """Copy the answers to the backup folder, one file per day. True when today's copy is up to date.

        A missing drive must never stop the owner from saving, so a failure is only reported.
        """
        if self.backup_dir is None or not self.path.exists():
            return True
        copy = self.backup_dir / f"my_answers_{dt.date.today().isoformat()}.json"
        try:
            content = self.path.read_bytes()
            newest = max(self.backup_dir.glob("my_answers_*.json"), default=None)
            if newest is not None and newest.read_bytes() == content:
                return True  # nothing changed since the last copy
            self.backup_dir.mkdir(parents=True, exist_ok=True)
            tmp = copy.with_suffix(".tmp")
            shutil.copyfile(self.path, tmp)
            tmp.replace(copy)
        except OSError as e:
            log.warning("answers not copied to %s: %s", self.backup_dir, e)
            return False
        return True

    def match(self, row: pd.Series) -> tuple[Pair, str] | None:
        """(category, who decided). The single payment first, then its note, then the name."""
        if hit := self.data["payments"].get(row["tx_id"]):
            return (hit[0], hit[1]), "you"
        if note := own_note(row):
            # the longest learned note wins: "maid gift" before "maid"
            for known in sorted(self.data["notes"], key=len, reverse=True):
                if re.search(rf"(?<!\w){re.escape(known)}(?!\w)", note):
                    main, sub = self.data["notes"][known]
                    return (main, sub), "note"
            if built_in := rules.from_note(note):
                return built_in, "note"
            return None  # an unknown word: ask, rather than let the name decide
        if hit := self.data["names"].get(name_key(row)):
            return (hit[0], hit[1]), "you"
        german_transfer = row["Currency"] == "EUR" and float(row["Amount (€)"]) < 0 and is_private_row(row)
        if german_transfer and (known_word := rules.from_note(str(row["Purpose"]), german=True)):
            return known_word, "note"
        return None

    def correction(self, row: pd.Series) -> Pair | None:
        """What the owner chose for this payment or this name. It outranks even the own-account rule."""
        hit = self.data["payments"].get(row["tx_id"]) or self.data["names"].get(name_key(row))
        return (hit[0], hit[1]) if hit else None

    def categories(self) -> list[Pair]:
        """The fixed table plus every category the owner created."""
        table = [(m, s) for m, subs in CATEGORIES.items() for s in subs]
        own = {(v[0], v[1]) for kind in self.data.values() for v in kind.values()}
        return table + sorted(own - set(table))


def parse_choice(text: str, categories: list[Pair]) -> Pair | None:
    """A category by number, by its name, or a new one written as "Household > Maid"."""
    text = text.strip()
    if text.isdigit():
        return categories[int(text) - 1] if 1 <= int(text) <= len(categories) else None
    if ">" in text:
        main, sub = (" ".join(p.split()) for p in text.split(">", 1))
        if not main or not sub:
            return None
        same = [c for c in categories if (c[0].lower(), c[1].lower()) == (main.lower(), sub.lower())]
        return same[0] if same else (main, sub)
    named = [c for c in categories if c[1].lower() == text.lower()]
    return named[0] if len(named) == 1 else None


def questions(df: pd.DataFrame) -> Iterator[tuple[str, str, pd.DataFrame]]:
    """Open payments, one question per unknown note or name: (kind, note or name, its payments)."""
    todo = df[df["needs_manual_input"]].copy()
    if todo.empty:
        return
    todo["_note"] = todo.apply(own_note, axis=1)
    todo["_name"] = todo.apply(name_key, axis=1)
    for note, group in todo[todo["_note"] != ""].groupby("_note"):
        yield "notes", str(note), group
    for name, group in todo[todo["_note"] == ""].groupby("_name"):
        yield "names", str(name), group


def title(kind: str, key: str, group: pd.DataFrame) -> str:
    """What to show for a question: the name as printed, never a bare account number."""
    return key if kind == "notes" else str(group["Payee"].iloc[0])


def ask_owner(
    df: pd.DataFrame, answers: Answers, symbol: str, ask: Callable[[str], str], say: Callable[[str], None]
) -> int:
    """Ask about every open note and name. Returns how many were answered; "q" stops early."""
    done = 0
    for kind, key, group in questions(df):
        say(f"\n{'Note' if kind == 'notes' else 'Name'}: {title(kind, key, group)}")
        for r in group.head(5).to_dict("records"):
            say(f"  {r['Booking Date']}  {float(r['Amount (€)']):>10,.2f} {symbol}  {r['Payee']}")
        if len(group) > 5:
            say(f"  ... and {len(group) - 5} more")
        while True:
            text = ask(
                "Category (number, name, or new: Household > Maid; Enter = later, ? = list, q = stop): "
            )
            if text.strip().lower() == "q":
                return done
            if not text.strip():
                break
            categories = answers.categories()
            if text.strip() == "?":
                for i, (main, sub) in enumerate(categories, 1):
                    say(f"  {i:>3} {main} > {sub}")
                continue
            pair = parse_choice(text, categories)
            if pair is None:
                say("  Not known. Type ? for the list, or create it like this: Household > Maid")
                continue
            if kind == "notes" or ask("Always this category for this name? (y/n): ").strip().lower() == "y":
                answers.learn(kind, key, pair)
            else:
                for tx_id in group["tx_id"]:
                    answers.learn("payments", str(tx_id), pair)
            done += 1
            break
    return done


def month_totals(df: pd.DataFrame, month: str) -> tuple[pd.Series, float]:
    """Spending per category in one month (refunds reduce it), and what is spent without a category yet."""
    rows = df[(df["Month"] == month) & ~df["Excluded from Disposable Income"]]
    still_open = rows[rows["needs_manual_input"] & (rows["Amount (€)"] < 0)]["Amount (€)"].sum()
    known = rows[~rows["needs_manual_input"] & (rows["Main Category"] != "Income")]
    totals = -known.groupby(known["Main Category"] + " > " + known["Subcategory"])["Amount (€)"].sum()
    return totals.sort_values(ascending=False), -float(still_open)
