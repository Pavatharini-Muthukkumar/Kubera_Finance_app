"""Settings: secrets from the environment, personal details from a private TOML file.

Nothing personal lives in the code. Your names, IBANs and the street names to
strip from merchant text go in ``kubera.toml`` (git-ignored); see
``kubera.example.toml``.
"""

from __future__ import annotations

import os
import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

# tried in order: an overloaded or retired model hands over to the next
DEFAULT_GEMINI_MODELS = "gemini-3.8-flash,gemini-3.5-flash-lite,gemini-3.1-flash-lite"


@dataclass
class Person:
    """One of the owners: the name, shortened spellings a bank prints, and whose accounts are whose."""

    name: str
    also: list[str] = field(default_factory=list)
    accounts: list[str] = field(default_factory=list)  # an account id, an IBAN, or just the bank

    def pattern(self) -> str:
        """A short spelling must stand alone: "JANE D" is not found in "JANE DORN"."""
        short = [rf"(?<!\w){re.escape(a)}(?!\w)" for a in self.also if a.strip()]
        return "|".join(p for p in [_name_pattern(self.name), *short] if p)


@dataclass
class Config:
    owner_names: list[str] = field(default_factory=list)
    owner_ibans: set[str] = field(default_factory=set)
    people: list[Person] = field(default_factory=list)
    account_names: dict[str, str] = field(default_factory=dict)
    noise_patterns: list[str] = field(default_factory=list)
    gemini_model: str = DEFAULT_GEMINI_MODELS
    gemini_batch_size: int = 40
    send_names: bool = False  # the owner allows names of people in all payments but UPI
    state_dir: Path = Path(".kubera")
    backup_dir: Path | None = None  # a second place for the owner's answers, best on another drive

    def account_name(self, iban: str, bank: str) -> str:
        if iban in self.account_names:
            return self.account_names[iban]
        return f"{bank} …{iban[-4:]}" if iban else bank

    def owner_regex(self) -> re.Pattern[str] | None:
        """Matches any of the owner's names, in either word order, with or without a space."""
        variants = [p for name in self.owner_names if (p := _name_pattern(name))]
        variants += [p for person in self.people if (p := person.pattern())]
        return re.compile("|".join(variants), re.I) if variants else None

    def person_in(self, text: str) -> str:
        """Which person a booking names, or "". The longest name wins: "Jane Doe" before "Doe"."""
        found = [
            (len(m.group()), person.name)
            for person in self.people
            if (pattern := person.pattern()) and (m := re.search(pattern, text, re.I))
        ]
        return max(found)[1] if found else ""

    def holder(self, account: str, account_name: str) -> str:
        """Whose account this is, or "" when kubera.toml does not say."""
        for person in self.people:
            for known in person.accounts:
                if any(t.lower().startswith(known.lower()) for t in (account, account_name)):
                    return person.name
        return ""


def _name_pattern(name: str) -> str:
    parts = [p for p in re.split(r"[\s,]+", name) if p]
    if not parts:
        return ""
    orders = [parts, parts[::-1]] if len(parts) == 2 else [parts]
    return "|".join(r"[\s,]*".join(map(re.escape, order)) for order in orders)


def load_config(path: str | os.PathLike[str] | None = None) -> Config:
    path = Path(path or os.getenv("KUBERA_CONFIG", "kubera.toml"))
    data: dict[str, Any] = {}
    if path.exists():
        with open(path, "rb") as f:
            data = tomllib.load(f)
    owner = data.get("owner", {})
    gemini = data.get("gemini", {})
    return Config(
        owner_names=list(owner.get("names", [])),
        owner_ibans={re.sub(r"\s+", "", i).upper() for i in owner.get("ibans", [])},
        people=[
            Person(p["name"], list(p.get("also", [])), list(p.get("accounts", [])))
            for p in data.get("person", [])
        ],
        account_names={re.sub(r"\s+", "", k).upper(): v for k, v in data.get("accounts", {}).items()},
        noise_patterns=list(data.get("cleaning", {}).get("noise_patterns", [])),
        gemini_model=os.getenv("KUBERA_GEMINI_MODEL", gemini.get("model", DEFAULT_GEMINI_MODELS)),
        gemini_batch_size=int(gemini.get("batch_size", 40)),
        send_names=gemini.get("send_names", False) is True,
        backup_dir=Path(data["backup_dir"]) if data.get("backup_dir") else None,
        state_dir=Path(os.getenv("KUBERA_STATE_DIR", data.get("state_dir", ".kubera"))),
    )
