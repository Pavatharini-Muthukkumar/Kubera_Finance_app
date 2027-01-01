"""The owner's answers are copied to a second folder, and a missing drive never stops a save."""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path

import pytest

from kubera import answers as module
from kubera.answers import Answers
from kubera.config import Config, load_config


def on(monkeypatch: pytest.MonkeyPatch, day: int) -> None:
    class Date(dt.date):
        @classmethod
        def today(cls) -> Date:
            return cls(2026, 11, day)

    monkeypatch.setattr(module.dt, "date", Date)


def test_one_copy_per_day_with_a_change(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    config = Config(state_dir=tmp_path / "state", backup_dir=tmp_path / "new" / "backup")
    on(monkeypatch, 1)
    Answers(config).learn("notes", "cab", ("Mobility", "Taxi"))
    Answers(config).learn("notes", "maid", ("Household", "Maid"))
    on(monkeypatch, 2)
    assert Answers(config).backup()  # nothing changed: no second file
    on(monkeypatch, 3)
    Answers(config).forget("notes", "cab")
    copies = {p.name: json.loads(p.read_text(encoding="utf-8")) for p in config.backup_dir.iterdir()}
    assert sorted(copies) == ["my_answers_2026-11-01.json", "my_answers_2026-11-03.json"]
    assert set(copies["my_answers_2026-11-01.json"]["notes"]) == {"cab", "maid"}  # can be restored


def test_missing_drive_does_not_stop_the_save(tmp_path: Path) -> None:
    (tmp_path / "file").write_text("not a folder")
    config = Config(state_dir=tmp_path / "state", backup_dir=tmp_path / "file" / "backup")
    mine = Answers(config)
    mine.learn("notes", "cab", ("Mobility", "Taxi"))
    assert Answers(config).data["notes"] == {"cab": ["Mobility", "Taxi"]}
    assert not mine.backup()


def test_folder_comes_from_the_settings_and_is_off_without_it(tmp_path: Path) -> None:
    toml = tmp_path / "kubera.toml"
    toml.write_text("backup_dir = 'X:/copies'\n", encoding="utf-8")
    assert load_config(toml).backup_dir == Path("X:/copies")
    assert load_config(tmp_path / "none.toml").backup_dir is None
    mine = Answers(Config(state_dir=tmp_path / "state"))
    mine.learn("notes", "cab", ("Mobility", "Taxi"))
    assert mine.backup()
