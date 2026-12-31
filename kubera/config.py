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
class Config:
    owner_names: list[str] = field(default_factory=list)
    owner_ibans: set[str] = field(default_factory=set)
    account_names: dict[str, str] = field(default_factory=dict)
    noise_patterns: list[str] = field(default_factory=list)
    gemini_model: str = DEFAULT_GEMINI_MODELS
    gemini_batch_size: int = 40
    state_dir: Path = Path(".kubera")

    def account_name(self, iban: str, bank: str) -> str:
        if iban in self.account_names:
            return self.account_names[iban]
        return f"{bank} …{iban[-4:]}" if iban else bank

    def owner_regex(self) -> re.Pattern[str] | None:
        """Matches any of the owner's names, in either word order, with or without a space."""
        variants = []
        for name in self.owner_names:
            parts = [p for p in re.split(r"[\s,]+", name) if p]
            if not parts:
                continue
            variants.append(r"[\s,]*".join(map(re.escape, parts)))
            if len(parts) == 2:
                variants.append(r"[\s,]*".join(map(re.escape, parts[::-1])))
        return re.compile("|".join(variants), re.I) if variants else None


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
        account_names={re.sub(r"\s+", "", k).upper(): v for k, v in data.get("accounts", {}).items()},
        noise_patterns=list(data.get("cleaning", {}).get("noise_patterns", [])),
        gemini_model=os.getenv("KUBERA_GEMINI_MODEL", gemini.get("model", DEFAULT_GEMINI_MODELS)),
        gemini_batch_size=int(gemini.get("batch_size", 40)),
        state_dir=Path(os.getenv("KUBERA_STATE_DIR", data.get("state_dir", ".kubera"))),
    )
