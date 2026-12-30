import json
from pathlib import Path

import pandas as pd
import pytest

from kubera.categorize import CategoryCache, categorize
from kubera.contracts import detect_contracts
from kubera.extractors.common import to_frame
from kubera.pipeline import run
from kubera.transform import harmonize
from kubera.upload import typed, upload

OWN = "DE89370400440532013000"


def frame(rows, source="a.pdf", iban=OWN):
    return to_frame(rows, iban=iban, account_name="Main account", source=source)


def tx(date, amount, payee, iban="", purpose=""):
    return {"Booking Date": date, "Amount (€)": amount, "Payee": payee, "IBAN": iban, "Purpose": purpose}


# ---- de-duplication -------------------------------------------------------


def test_overlapping_statements_are_not_double_counted(config):
    a = frame([tx("2025-05-01", -9.99, "Spotify"), tx("2025-05-03", -40.00, "REWE")], "april.pdf")
    b = frame([tx("2025-05-03", -40.00, "REWE"), tx("2025-05-20", -12.00, "dm")], "may.pdf")
    df = harmonize([a, b], config)
    assert sorted(df["Payee"]) == ["REWE", "Spotify", "dm"]
    assert df.attrs["duplicates_dropped"] == 1


def test_identical_purchases_in_one_statement_are_both_kept(config):
    coffee = tx("2025-05-03", -3.50, "Cafe Mocca")
    df = harmonize([frame([coffee, coffee])], config)
    assert len(df) == 2  # the old drop_duplicates() merged these into one


def test_derived_fields(config):
    df = harmonize([frame([tx("2025-01-02", -10.0, "REWE"), tx("2025-12-29", 2500.0, "ACME GmbH")])], config)
    first, last = df.iloc[0], df.iloc[1]
    assert (first["Month"], first["Quarter"], first["Week"], first["Year"]) == (
        "2025-01",
        "2025-Q1",
        "2025-01",
        2025,
    )
    assert last["Week"] == "2026-01"  # ISO week of 29 Dec 2025 belongs to 2026
    assert (first["Analyzed Amount"], last["Analyzed Amount"]) == ("Expenses", "Income")
    assert last["payer"] == "ACME GmbH"


# ---- self transfers -------------------------------------------------------


def test_self_transfers_by_iban_and_by_name_are_excluded(config):
    df = harmonize(
        [
            frame(
                [
                    tx("2025-05-01", -500.0, "Savings", iban="DE02120300000000202051"),
                    tx("2025-05-02", 200.0, "DOE, JANE"),
                    tx("2025-05-03", -40.0, "REWE"),
                ]
            )
        ],
        config,
    )
    by_payee = df.set_index("Payee")
    for payee in ("Savings", "DOE, JANE"):
        assert by_payee.loc[payee, "Subcategory"] == "Self Transfer"
        assert by_payee.loc[payee, "Excluded from Disposable Income"]
    assert not by_payee.loc["REWE", "Excluded from Disposable Income"]
    assert by_payee.loc["REWE", "needs_manual_input"]


# ---- categorisation -------------------------------------------------------


def _fake_gemini(answers, prompts):
    """A stand-in for Gemini that answers from a dict and records each prompt."""

    def generate(prompt):
        prompts.append(prompt)
        body = prompt.split("Transactions (id: text):\n")[1].split("\n\n")[0]
        items = [line.split(": ", 1) for line in body.splitlines()]
        return json.dumps(
            [{"id": int(i), "main_category": answers[t][0], "subcategory": answers[t][1]} for i, t in items]
        )

    return generate


def test_hybrid_rules_first_then_gemini_and_every_row_says_who_decided(config):
    df = harmonize(
        [
            frame(
                [
                    tx("2025-05-01", -40.0, "REWE Markt"),  # rule
                    tx("2025-05-02", -9.99, "Spotify AB"),  # rule
                    tx("2025-05-03", -35.0, "Fahrradladen Meier"),  # Gemini
                    tx("2025-05-04", -35.0, "Fahrradladen Meier"),  # same text: asked once
                    tx("2025-05-05", -15.0, "Mystery Shop"),  # Gemini answers outside the table
                    tx("2025-05-06", -500.0, "Savings", iban="DE02120300000000202051"),  # own account
                ]
            )
        ],
        config,
    )
    prompts = []
    fake = _fake_gemini(
        {
            "Fahrradladen Meier": ("Mobility", "Bicycle"),
            "Mystery Shop": ("Shopping", "Spaceships"),
        },
        prompts,
    )

    out = categorize(df, config, fake)
    by = out.drop_duplicates("Payee").set_index("Payee")
    assert by["Categorised By"].to_dict() == {
        "REWE Markt": "rule",
        "Spotify AB": "rule",
        "Fahrradladen Meier": "gemini",
        "Mystery Shop": "",
        "Savings": "own-account rule",
    }
    assert by.loc["REWE Markt", "Subcategory"] == "Supermarket"
    assert by.loc["Fahrradladen Meier", "Subcategory"] == "Bicycle"
    assert by.loc["Mystery Shop", "needs_manual_input"]  # invented pair rejected
    assert len(prompts) == 1  # one batch
    assert out.attrs["gemini_rejected"] == ["Mystery Shop: Shopping -> Spaceships"]  # reported, not silent
    assert "REWE" not in prompts[0] and "Spotify" not in prompts[0]  # rules never reach Gemini

    # second run: Gemini's answers come from the cache, no call at all
    again = categorize(df, config, lambda p: 1 / 0)
    assert (again.set_index("Payee").loc["Fahrradladen Meier", "Categorised By"] == "gemini").all()


def test_demo_cap_limits_new_gemini_texts(config):
    df = harmonize([frame([tx(f"2025-05-0{i}", -1.0, f"Unknown {i}") for i in range(1, 6)])], config)
    prompts = []
    fake = _fake_gemini({f"Unknown {i}": ("Shopping", "Other Shopping") for i in range(1, 6)}, prompts)
    out = categorize(df, config, fake, max_new_texts=2)
    assert (out["Categorised By"] == "gemini").sum() == 2
    assert out["needs_manual_input"].sum() == 3


def test_failed_batches_are_not_cached(config, monkeypatch):
    monkeypatch.setattr("kubera.categorize.time.sleep", lambda s: None)
    df = harmonize([frame([tx("2025-05-01", -40.0, "Fahrradladen Meier")])], config)
    out = categorize(df, config, lambda p: "not json")
    assert out.loc[0, "needs_manual_input"]
    assert CategoryCache(config.state_dir / "category_cache.json").get("Fahrradladen Meier") is None
    assert out.attrs["gemini_errors"][0].startswith("Gemini call failed: JSONDecodeError")


def test_gemini_failure_reaches_the_run_warnings(config, tmp_path, monkeypatch):
    """A bad key or quota error must show up in the demo, not hide behind 'needs review'."""
    monkeypatch.setattr("kubera.categorize.time.sleep", lambda s: None)

    def broken(prompt):
        raise PermissionError("API key not valid")

    inbox = tmp_path / "in"
    inbox.mkdir()
    (inbox / "barclays_demo.xlsx").write_bytes(
        (Path(__file__).parents[1] / "examples/barclays_demo.xlsx").read_bytes()
    )
    result = run(inbox, config, broken)
    assert any("API key not valid" in w for w in result.warnings)


def test_wrapped_json_answer_is_accepted(config):
    df = harmonize([frame([tx("2025-05-01", -40.0, "Fahrradladen Meier")])], config)
    reply = json.dumps({"transactions": [{"id": 0, "main_category": "Mobility", "subcategory": "Bicycle"}]})
    out = categorize(df, config, lambda p: reply)
    assert out.loc[0, "Categorised By"] == "gemini"


def test_rule_agreement_reports_where_rules_and_gemini_differ(config):
    from kubera.categorize import rule_agreement

    df = categorize(
        harmonize(
            [
                frame(
                    [
                        tx("2025-05-01", -40.0, "REWE Markt"),
                        tx("2025-05-02", -9.99, "Spotify AB"),
                    ]
                )
            ],
            config,
        ),
        config,
    )
    fake = _fake_gemini(
        {
            "REWE Markt": ("Groceries", "Supermarket"),
            "Spotify AB": ("Leisure", "Games"),  # disagrees with the rule
        },
        [],
    )
    report = rule_agreement(df, config, fake).set_index("text")
    assert report["agree"].to_dict() == {"REWE Markt": True, "Spotify AB": False}
    assert report.loc["Spotify AB", "gemini"] == "Leisure → Games"


def test_every_rule_points_at_an_allowed_category():
    from kubera import rules
    from kubera.schema import is_valid_category

    assert all(is_valid_category(m, s) for _, m, s in rules.RULES)
    assert rules.match("REWE Markt Erlangen") == ("Groceries", "Supermarket")
    assert rules.match("Lastschrift Stadtwerke Erlangen") == ("Housing", "Electricity")
    assert rules.match("Fahrradladen Meier") is None


# ---- contracts ------------------------------------------------------------


def test_monthly_contract_with_one_late_payment():
    dates = ["2025-01-01", "2025-02-01", "2025-03-09", "2025-04-01", "2025-05-01"]
    df = pd.DataFrame(
        {
            "Booking Date": dates + ["2025-01-05", "2025-03-17", "2025-03-18"],
            "Reference Account": OWN,
            "IBAN": ["DE12500105170000000001"] * 5 + [""] * 3,
            "Payee": ["Spotify"] * 5 + ["REWE"] * 3,
            "Amount (€)": [-9.99] * 5 + [-40.0, -12.0, -77.0],
        }
    )
    out = detect_contracts(df)
    assert out["Contract"].tolist() == [True] * 5 + [False] * 3
    assert set(out.loc[out["Contract"], "Contract Frequency"]) == {"Monthly"}
    assert out.loc[0, "Contract ID"] and out.loc[0, "Contract ID"] == out.loc[4, "Contract ID"]


# ---- upload ---------------------------------------------------------------


class FakeTable:
    def __init__(self, log, name):
        self.log, self.name = log, name

    def upsert(self, rows, on_conflict):
        json.dumps(rows)  # must be JSON-serialisable, like the real client
        self.log.append((self.name, len(rows), on_conflict))
        return self

    def execute(self):
        return None


class FakeSupabase:
    def __init__(self):
        self.log = []

    def table(self, name):
        return FakeTable(self.log, name)


def test_upload_upserts_json_safe_rows_after_csv_round_trip(config, tmp_path):
    df = harmonize([frame([tx("2025-05-01", -40.0, "REWE"), tx("", -1.0, "no date")])], config)
    path = tmp_path / "t.csv"
    df.to_csv(path, index=False)
    back = typed(pd.read_csv(path, keep_default_na=False))
    assert back["needs_manual_input"].dtype == bool
    sb = FakeSupabase()
    accounts = pd.DataFrame(
        [{"iban": OWN, "name": "Main", "bank": "DKB", "balance": 10.5, "balance_date": "2025-05-31"}]
    )
    upload(back, accounts, sb)
    assert sb.log == [("transactions", 2, "tx_id"), ("accounts", 1, "iban")]


# ---- end to end -----------------------------------------------------------


def test_run_on_a_barclays_export(config, tmp_path):
    inbox = tmp_path / "transactions"
    inbox.mkdir()
    pd.DataFrame(
        [
            ["IBAN", "DE75512108001245126199"],
            ["Kontoname", "Barclays Visa"],
            ["Saldo", "-120,50"],
            ["Referenznummer", "Buchungsdatum", "Beschreibung", "Betrag"],
            ["R1", "10.06.2025", "AMAZON EU", "-49,99 €"],
            ["R2", "12.06.2025", "NETFLIX.COM", "-13,99 €"],
        ]
    ).to_excel(inbox / "barclays_june.xlsx", header=False, index=False)
    (inbox / "notes.txt").write_text("ignored")

    result = run(inbox, config, generate=None)
    assert len(result.transactions) == 2
    assert result.accounts.to_dict("records")[0]["balance"] == -120.5
    # no model: the two well-known merchants are still decided, by rule
    assert result.transactions["Categorised By"].tolist() == ["rule", "rule"]
    assert result.transactions["Subcategory"].tolist() == ["Online Shopping", "Subscription"]


def test_contract_frequencies_are_not_confused():
    from kubera.contracts import _frequency

    assert _frequency([0, 7, 14, 21, 28]) == "Weekly"
    assert _frequency([0, 91, 182, 273]) == "Quarterly"
    assert _frequency([0, 365, 730]) == "Yearly"
    assert _frequency([0, 31, 59, 90, 120, 151]) == "Monthly"  # real calendar months
    assert _frequency([0, 3, 40, 41, 100]) == ""  # irregular shopping


def test_grid_distance_wraps_around_the_cycle():
    from kubera.contracts import _off_grid

    assert not _off_grid(29.0, 1.0, 30.4, 5)  # 2.4 days apart across the month end
    assert _off_grid(16.0, 1.0, 30.4, 5)  # mid-cycle: 15 days off
    assert not _off_grid(1.0, 1.0, 30.4, 0)  # on the grid exactly


def test_source_file_is_a_name_not_a_local_path(config, tmp_path):
    inbox = tmp_path / "transactions"
    inbox.mkdir()
    pd.DataFrame(
        [
            ["IBAN", "DE75512108001245126199"],
            ["Referenznummer", "Buchungsdatum", "Beschreibung", "Betrag"],
            ["R1", "10.06.2025", "AMAZON EU", "-49,99"],
        ]
    ).to_excel(inbox / "b.xlsx", header=False, index=False)
    assert run(inbox, config).transactions["Source File"].tolist() == ["b.xlsx"]


def test_overloaded_model_falls_back_to_the_next_at_once(monkeypatch):
    from google import genai
    from google.genai import errors

    from kubera.categorize import gemini_generator

    asked = []

    class Models:
        def generate_content(self, model, contents, config):
            asked.append(model)
            if model == "busy":
                raise errors.ServerError(
                    503, {"error": {"code": 503, "message": "high demand", "status": "UNAVAILABLE"}}
                )
            if config.thinking_config is not None:
                raise errors.ClientError(
                    400, {"error": {"code": 400, "message": "thinking is not supported"}}
                )
            return type("R", (), {"text": "[]"})()

    monkeypatch.setattr(genai, "Client", lambda **kw: type("C", (), {"models": Models()})())
    monkeypatch.setenv("GEMINI_API_KEY", "test")
    generate = gemini_generator("busy, spare")
    # 'spare' refuses thinking-off, minimal and low, so it is asked a fourth time with its default
    assert generate("p") == "[]" and asked == ["busy", *["spare"] * 4]
    generate("p")
    assert asked[5:] == ["spare"]  # remembered: the working model and setting go straight first


def test_bad_key_is_not_retried(monkeypatch):
    from google import genai
    from google.genai import errors

    from kubera.categorize import GeminiUnavailable, _ask, gemini_generator

    asked = []

    class Models:
        def generate_content(self, model, contents, config):
            asked.append(model)
            raise errors.ClientError(400, {"error": {"code": 400, "message": "API key not valid"}})

    monkeypatch.setattr(genai, "Client", lambda **kw: type("C", (), {"models": Models()})())
    monkeypatch.setenv("GEMINI_API_KEY", "test")
    with pytest.raises(GeminiUnavailable):
        _ask(gemini_generator("a, b"), ["x"])
    assert asked == ["a"]  # no fallback, no retry: one call, instant error


def test_empty_gemini_answer_tries_the_next_model_and_says_why(monkeypatch):
    from google import genai

    from kubera import categorize
    from kubera.categorize import GeminiUnavailable, _ask, gemini_generator

    asked = []

    class Models:
        def generate_content(self, model, contents, config):
            asked.append(model)
            return type("R", (), {"text": None})()  # what the library gives for a blocked answer

    monkeypatch.setattr(genai, "Client", lambda **kw: type("C", (), {"models": Models()})())
    monkeypatch.setattr(categorize.time, "sleep", lambda s: None)
    monkeypatch.setenv("GEMINI_API_KEY", "test")
    with pytest.raises(GeminiUnavailable, match="no text"):
        _ask(gemini_generator("a, b"), ["x"])
    assert asked == ["a", "b"]  # each model once, no blind retries


def test_generic_invalid_argument_tries_the_next_thinking_setting(monkeypatch):
    # seen on the live demo: the 400 for a refused thinking setting does not mention thinking at all
    from google import genai
    from google.genai import errors, types

    from kubera.categorize import gemini_generator

    levels = []

    class Models:
        def generate_content(self, model, contents, config):
            level = config.thinking_config.thinking_level if config.thinking_config else "default"
            levels.append(level)
            if level != types.ThinkingLevel.LOW:  # a model without "off" and without "minimal"
                raise errors.ClientError(
                    400,
                    {
                        "error": {
                            "code": 400,
                            "message": "Request contains an invalid argument.",
                            "status": "INVALID_ARGUMENT",
                        }
                    },
                )
            return type("R", (), {"text": "[]"})()

    monkeypatch.setattr(genai, "Client", lambda **kw: type("C", (), {"models": Models()})())
    monkeypatch.setenv("GEMINI_API_KEY", "test")
    generate = gemini_generator("only-low")
    assert generate("p") == "[]"
    assert levels == [None, types.ThinkingLevel.MINIMAL, types.ThinkingLevel.LOW]
    generate("p")
    assert levels[3:] == [types.ThinkingLevel.LOW]  # remembered


@pytest.mark.parametrize(
    "iban",
    [
        "DE89370400440532013000",
        "DE89 3704 0044 0532 0130 00",
        "de89 3704 0044 0532 0130 00",
        "GB82 WEST 1234 5698 7654 32",
        "GB82WEST12345698765432",
        "AT61 1904 3002 3457 3201",
        "FR14 2004 1010 0505 0001 3M02 606",
    ],
)
def test_ibans_never_stay_in_the_text_sent_to_gemini(iban):
    from kubera.transform import BASE_NOISE, clean_text

    assert clean_text(f"Miete {iban} REWE Markt", BASE_NOISE) == "Miete REWE Markt"


def test_ordinary_words_that_look_a_little_like_an_iban_are_kept():
    from kubera.transform import BASE_NOISE, clean_text

    for text in ("NO12 STRASSE MUENCHEN NORD", "Ref AT61 1904 3002", "GB82 WEST 1234 5698 7654 33 Shop"):
        assert clean_text(text, BASE_NOISE) == text  # too short, or the IBAN check digits do not fit


def test_paying_the_card_bill_is_not_income_but_a_shop_refund_is_left_alone(config):
    # one's own money moving onto the card; Gemini had called it "Income, Refunds" (+250 EUR income)
    rows = [
        {"Booking Date": "2025-05-15", "Amount (€)": 250.0, "Payee": text, "IBAN": "", "Purpose": text}
        for text in ("Gutschrift Zahlung", "Per Lastschrift dankend erhalten", "Gutschrift Zalando")
    ]
    rows.append({**rows[0], "Payee": "Max Muster"})  # a transfer from a person that uses the same words
    df = harmonize([to_frame(rows, iban="DE1", account_name="Card", source="c.xlsx")], config)
    out = categorize(df, config, None).set_index("text")
    for text in ("Gutschrift Zahlung", "Per Lastschrift dankend erhalten"):
        assert out.loc[text, "Subcategory"] == "Credit Card Statement"
        assert out.loc[text, "Excluded from Disposable Income"]
    assert out.loc["Gutschrift Zalando", "Subcategory"] != "Credit Card Statement"
    assert out.loc["Max Muster Gutschrift Zahlung", "Main Category"] == ""
