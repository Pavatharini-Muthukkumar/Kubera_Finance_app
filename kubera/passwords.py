"""Open locked statement PDFs with a password the owner types. Kept in memory only, never written."""

from __future__ import annotations

import getpass
from collections.abc import Callable
from io import BytesIO

from pypdf import PdfReader

# (file name, its bytes) -> a password that opens it, or None to skip the file
AskPassword = Callable[[str, bytes], str | None]


def _reader(data: bytes) -> PdfReader:
    return PdfReader(BytesIO(data[data.find(b"%PDF-") :]))  # stray bytes before the header are skipped


def is_locked(data: bytes) -> bool:
    return b"%PDF-" in data and _reader(data).is_encrypted


def opens(data: bytes, password: str) -> bool:
    return bool(_reader(data).decrypt(password))


class PasswordPrompt:
    """Asks with hidden input. A password that worked is tried on the next files before asking again."""

    def __init__(self) -> None:
        self._known: list[str] = []

    def __call__(self, name: str, data: bytes) -> str | None:
        for password in self._known:
            if opens(data, password):
                return password
        for _ in range(3):
            password = getpass.getpass(f"Password for {name} (hidden, Enter alone to skip this file): ")
            if not password:
                return None
            if opens(data, password):
                self._known.append(password)
                return password
            print("  That password does not open this file.")
        return None
