"""The hosted demo installs requirements.txt only, so it must hold every package the code needs."""

from __future__ import annotations

import re
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def names(lines: list[str]) -> set[str]:
    """Package names including extras: pypdf[crypto]."""
    found = (re.match(r"[A-Za-z0-9._-]+(\[[a-z,]+\])?", line.strip()) for line in lines)
    return {m.group().lower() for m in found if m}


def test_the_demo_server_installs_every_package_the_code_needs() -> None:
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    demo = names((ROOT / "requirements.txt").read_text(encoding="utf-8").splitlines())
    assert names(project["dependencies"]) - demo == set()
