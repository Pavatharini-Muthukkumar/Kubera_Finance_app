"""UPI narration split into fields. Values are made up but follow the real HDFC layout."""

from datetime import date

from kubera.parsers.upi import UpiFields, split_hdfc_upi


def test_merchant_with_remark_and_value_date() -> None:
    text = (
        "UPI-SHOPNAME-*hop@payuaxis-UTIB001PAYU-123456789012-UPIIntent Value Dt 25/11/2026 Ref 123456789012"
    )
    assert split_hdfc_upi(text) == UpiFields(
        payee="SHOPNAME",
        vpa="*hop@payuaxis",
        ifsc="UTIB001PAYU",
        ref="123456789012",
        remark="UPIIntent",
        value_date=date(2026, 11, 25),
    )


def test_payee_with_spaces_and_masked_vpa() -> None:
    text = "UPI-Mrs A B C K-************ab12oksbi-IDIB000M135-123456789012-UPI Value Dt 21/11/2026 Ref 1"
    f = split_hdfc_upi(text)
    assert f is not None
    assert f.payee == "Mrs A B C K"
    assert f.vpa == "************ab12oksbi"
    assert f.ifsc == "IDIB000M135"
    assert f.remark == "UPI"


def test_remark_with_spaces() -> None:
    text = "UPI-Shop-*******.rzp@hdfcbank-HDFC0MERUPI-123456789012-Pay via Razorpay Value Dt 27/11/2026 Ref 9"
    f = split_hdfc_upi(text)
    assert f is not None
    assert (f.payee, f.vpa, f.remark) == ("Shop", "*******.rzp@hdfcbank", "Pay via Razorpay")


def test_line_break_right_before_value_dt() -> None:
    # the statement wrapped exactly between "UPI" and "Value": joined without a space
    text = "UPI-Shop-x@okaxis-BARB0VJABHI-123456789012-UPIValue Dt 25/11/2026 Ref 1"
    f = split_hdfc_upi(text)
    assert f is not None
    assert f.remark == "UPI"


def test_not_upi() -> None:
    assert split_hdfc_upi("NEFT DR-HDFC0000001-SOMEONE-NETBANK") is None
    assert split_hdfc_upi("UPI-but-no-address-123") is None


def test_impossible_value_date_keeps_the_other_fields() -> None:
    fields = split_hdfc_upi("UPI-SHOP-shop@ybl-HDFC0001234-123456789012-UPI Value Dt 31/02/2026 Ref 1")
    assert fields is not None and fields.vpa == "shop@ybl" and fields.value_date is None
