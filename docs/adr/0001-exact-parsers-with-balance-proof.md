# 1. Exact parsers per bank, every statement proven by its balances

Date: 2026-12-29
Status: accepted

## Context

Indian banks (HDFC, ICICI, Axis) and two German providers (Trade Republic, easybank) deliver statements as
PDFs. All five are text PDFs: no OCR is needed. A wrong amount in a finance app is worse than a missing one,
because nobody notices it. Language models can read any layout, but they can also invent or drop a row
without any sign that they did.

## Decision

- Each known bank gets a deterministic parser that reads words by their position on the page.
- For banks that print a running balance (HDFC, ICICI, Axis, Trade Republic), the sign of every booking comes
  from the change in balance, and the printed amount must equal that change exactly.
- Every statement must satisfy opening balance + bookings = closing balance, and must match the bank's own
  totals where the bank prints them (HDFC summary, ICICI and Axis account summaries, Trade Republic overview).
- Any mismatch is written to the statement's `errors` list. A statement with errors goes to the review list and
  is not saved. Nothing is guessed or corrected silently.
- A statement from an unknown bank may be read by a language model later, but it must pass the same balance
  check before it is saved.

## Consequences

- A misread row (lost line, wrong digit) is caught: tests remove or alter one booking per bank and require an
  error.
- A new bank or a changed layout needs code. The parser fails loudly when the layout changes, which is the
  intended behaviour.
- Column positions are measured from real statements; they are kept as named constants with the sample they
  came from.
- Tests run on synthetic statements with made-up values (in CI) and on the private real samples (locally).
