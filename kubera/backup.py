"""A second copy of the owner's own files, one per day on which something changed."""

from __future__ import annotations

import datetime as dt
import logging
import shutil
from pathlib import Path

log = logging.getLogger(__name__)


def copy_of_the_day(path: Path, folder: Path | None) -> bool:
    """Copy ``path`` to ``folder``. True when the newest copy is up to date, or no folder is set.

    A missing drive must never stop the owner from saving, so a failure is only reported.
    """
    if folder is None or not path.exists():
        return True
    copy = folder / f"{path.stem}_{dt.date.today().isoformat()}{path.suffix}"
    try:
        newest = max(folder.glob(f"{path.stem}_*{path.suffix}"), default=None)
        if newest is not None and newest.read_bytes() == path.read_bytes():
            return True  # nothing changed since the last copy
        folder.mkdir(parents=True, exist_ok=True)
        tmp = copy.with_suffix(".tmp")
        shutil.copyfile(path, tmp)
        tmp.replace(copy)
    except OSError as e:
        log.warning("%s not copied to %s: %s", path.name, folder, e)
        return False
    return True
