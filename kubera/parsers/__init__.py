"""Exact parsers for known bank statement PDFs.

Every parser returns AccountStatement objects whose `errors` list must be empty before anything is saved.
A non-empty list sends the statement to the review list; nothing is guessed.
"""

from kubera.parsers.common import AccountStatement, Booking, StatementError

__all__ = ["AccountStatement", "Booking", "StatementError"]
