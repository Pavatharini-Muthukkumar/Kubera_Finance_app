"""Property-based tests: rules that must hold for every input, checked on generated inputs.

Hypothesis generates thousands of amounts and UPI narrations per run (and keeps any failure it finds
for the next run). Each test states one rule; a counter-example is printed when a rule breaks.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from hypothesis import example, given, settings
from hypothesis import strategies as st

from kubera import amounts
from kubera.parsers.common import is_amount, parse_amount
from kubera.parsers.upi import split_hdfc_upi

MANY = settings(max_examples=1000, deadline=None)

paise = st.integers(min_value=0, max_value=10**14 - 1)  # up to 999,999,999,999.99


def money(cents: int) -> Decimal:
    return Decimal(cents).scaleb(-2)


def _group(digits: str, first: int, rest: int, sep: str) -> str:
    """Group digits from the right: first group size `first`, then `rest` (Indian: 3 then 2)."""
    if len(digits) <= first:
        return digits
    head, tail = digits[:-first], digits[-first:]
    groups = []
    while len(head) > rest:
        groups.insert(0, head[-rest:])
        head = head[:-rest]
    return sep.join([head, *groups, tail])


def indian(cents: int) -> str:  # 12,34,567.89 (ICICI, HDFC)
    whole, frac = divmod(cents, 100)
    return f"{_group(str(whole), 3, 2, ',')}.{frac:02d}"


def western(cents: int) -> str:  # 123,456.78 (Axis)
    whole, frac = divmod(cents, 100)
    return f"{whole:,}.{frac:02d}"


def german(cents: int) -> str:  # 1.234,56 (Trade Republic, easybank)
    whole, frac = divmod(cents, 100)
    return f"{whole:,}".replace(",", ".") + f",{frac:02d}"


# ---------- exact amounts (kubera.parsers) ----------


@MANY
@given(paise)
@example(0)
@example(100_000_00)  # 1,00,000.00: Indian lakh grouping
def test_dot_amounts_read_back_exactly(cents: int) -> None:
    for text in (indian(cents), western(cents), f"{cents // 100}.{cents % 100:02d}"):
        assert is_amount(text, ".")
        assert parse_amount(text, ".") == money(cents)


@MANY
@given(paise, st.sampled_from(["", "+", "-"]))
def test_comma_amounts_read_back_exactly_with_trailing_sign(cents: int, sign: str) -> None:
    text = german(cents) + sign
    value = parse_amount(text, ",")
    assert value == (-money(cents) if sign == "-" else money(cents))
    assert value.as_tuple().exponent == -2  # always to the cent, never 1.2 or 1.200


@MANY
@given(st.text(alphabet="0123456789.,+- €", max_size=20), st.sampled_from([".", ","]))
def test_parse_amount_reads_exactly_what_is_amount_accepts(text: str, mark: str) -> None:
    """No half-way: either a valid amount with an exact value, or a ValueError, never a wrong number."""
    if is_amount(text, mark):  # type: ignore[arg-type]
        assert parse_amount(text, mark).as_tuple().exponent == -2  # type: ignore[arg-type]
    else:
        try:
            parse_amount(text, mark)  # type: ignore[arg-type]
        except ValueError:
            pass
        else:
            raise AssertionError(f"accepted {text!r} although is_amount refuses it")


# ---------- float amounts (kubera.amounts, German bank extractors) ----------


@MANY
@given(
    paise,
    st.sampled_from(["", "-", "+"]),
    st.sampled_from([german, western]),
    st.sampled_from(["{}", "{} €", "{}€", "EUR {}", "{} EUR"]),
)
def test_float_amounts_round_trip(cents: int, sign: str, style: object, wrap: str) -> None:
    text = wrap.format(sign + style(cents))  # type: ignore[operator]
    expected = round((-1 if sign == "-" else 1) * cents / 100, 2)
    assert amounts.parse_amount(text) == expected


@MANY
@given(st.text(max_size=40))
def test_float_amounts_never_crash(text: str) -> None:
    value = amounts.parse_amount(text)
    assert value is None or isinstance(value, float)


# ---------- UPI split ----------

name_part = st.text(
    alphabet="ABCDEFGHIJKLMNOPQRSTUVWXYZ abcdefghijklmnopqrstuvwxyz.&", min_size=1, max_size=30
)
vpa = st.from_regex(r"\A[*a-z0-9.]{1,12}@?[a-z0-9]{0,10}\Z")
ifsc = st.from_regex(r"\A[A-Z]{4}0[A-Z0-9]{6}\Z")
ref = st.from_regex(r"\A\d{12}\Z")
remark = st.text(alphabet="ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789 ", max_size=25)


@MANY
@given(
    name_part.filter(lambda s: s.strip()),
    vpa,
    ifsc,
    ref,
    remark,
    st.one_of(st.none(), st.dates(min_value=date(2000, 1, 1), max_value=date(2099, 12, 31))),
)
def test_upi_narration_splits_back_into_its_parts(
    payee: str, address: str, code: str, number: str, note: str, value_date: date | None
) -> None:
    text = f"UPI-{payee}-{address}-{code}-{number}"
    if note.strip():
        text += f"-{note}"
    if value_date:
        text += f" Value Dt {value_date:%d/%m/%Y} Ref 123"
    fields = split_hdfc_upi(text)
    assert fields is not None, text
    assert (fields.payee, fields.vpa, fields.ifsc, fields.ref) == (payee.strip(), address, code, number)
    assert fields.remark == note.strip()
    assert fields.value_date == value_date


@MANY
@given(st.text(max_size=80))
@example("UPI-SHOP-shop@ybl-HDFC0001234-123456789012-UPI Value Dt 31/02/2026 Ref 1")  # no 31 Feb
def test_upi_split_never_crashes(text: str) -> None:
    fields = split_hdfc_upi(text)
    assert fields is None or len(fields.ref) == 12
