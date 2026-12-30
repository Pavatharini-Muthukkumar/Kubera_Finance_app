"""Split a UPI narration into its fields.

HDFC layout: UPI-<payee>-<UPI address>-<IFSC of the payee's bank>-<12-digit UPI ref>-<remark>
followed by "Value Dt dd/mm/yyyy Ref <bank ref>". The UPI address is partly masked by the bank
("*epto@payuaxis", sometimes even the "@"), but the mask is the same every month, so it is a stable
key for a payee: one rule per address instead of one per wording of the name.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime

_HDFC = re.compile(
    r"^UPI-(?P<payee>.+?)-(?P<vpa>[^\s-]+)-(?P<ifsc>[A-Z]{4}0[A-Z0-9]{6})-(?P<ref>\d{12})"
    r"(?:-(?P<remark>.*?))?"
    r"\s*(?:Value\s*Dt\s*(?P<vdate>\d{2}/\d{2}/\d{4})\s*Ref\s*\d*)?\s*$"
)


@dataclass(frozen=True)
class UpiFields:
    payee: str  # name as the payee registered it; a person or a shop
    vpa: str  # UPI address, as masked by the bank
    ifsc: str  # bank branch code of the payee
    ref: str  # UPI transaction reference (same on both sides of the payment)
    remark: str  # app or note, e.g. "UPI", "UPIIntent", "Pay via Razorpay"
    value_date: date | None


def split_hdfc_upi(text: str) -> UpiFields | None:
    """Fields of an HDFC UPI narration, or None if the text is not one."""
    m = _HDFC.match(text.strip())
    if not m:
        return None
    return UpiFields(
        payee=m.group("payee").strip(),
        vpa=m.group("vpa"),
        ifsc=m.group("ifsc"),
        ref=m.group("ref"),
        remark=(m.group("remark") or "").strip(),
        value_date=_date_or_none(m.group("vdate")),
    )


def _date_or_none(text: str | None) -> date | None:
    """The value date, or None if absent or impossible (e.g. 31/02): it is extra information only;
    the booking date comes from the statement's date column and is proven by the balance check."""
    if not text:
        return None
    try:
        return datetime.strptime(text, "%d/%m/%Y").date()
    except ValueError:
        return None
