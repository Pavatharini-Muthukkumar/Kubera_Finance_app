"""The Streamlit demo, driven headlessly. Skipped when Streamlit is not installed."""

import json
from pathlib import Path

import pytest

pytest.importorskip("streamlit")
from streamlit.testing.v1 import AppTest  # noqa: E402

APP = str(Path(__file__).resolve().parents[1] / "demo" / "app.py")


def _metrics(at):
    return {m.label: m.value for m in at.metric}


def _sample(at):
    at.run()
    next(b for b in at.button if b.label == "Try the sample statement").click().run()
    assert not at.exception, at.exception
    return at


def test_demo_without_a_key_runs_rules_only(monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    at = _sample(AppTest.from_file(APP, default_timeout=60))
    m = _metrics(at)
    assert m["Bookings"] == "15"
    assert m["🔧 By rule"] == "10" and m["✨ By Gemini"] == "0" and m["❔ Needs review"] == "5"
    assert any("Gemini is off" in i.value for i in at.info)


def test_demo_with_gemini_labels_the_rows_it_decided(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    calls = []

    def fake_generator(model):
        def generate(prompt):
            calls.append(prompt)
            items = prompt.split("Transactions (id: text):\n")[1].split("\n\n")[0].splitlines()
            return json.dumps(
                [
                    {"id": int(line.split(": ", 1)[0]), "main_category": "Health", "subcategory": "Pharmacy"}
                    for line in items
                ]
            )

        return generate

    monkeypatch.setattr("kubera.categorize.gemini_generator", fake_generator)
    at = _sample(AppTest.from_file(APP, default_timeout=60))
    m = _metrics(at)
    assert m["✨ By Gemini"] == "5" and m["❔ Needs review"] == "0"
    assert len(calls) == 1  # five texts, one batch
    assert "REWE" not in calls[0]  # rule-decided merchants never reach Gemini

    at.run()  # a redraw must not call Gemini again
    assert len(calls) == 1


def _pdf(lines):
    """A minimal one-page PDF with one text line per entry."""
    text = "BT /F1 10 Tf 40 800 Td 14 TL\n" + "".join(f"({line}) Tj T*\n" for line in lines) + "ET"
    body = text.encode("cp1252")
    objects = [
        b"<</Type/Catalog/Pages 2 0 R>>",
        b"<</Type/Pages/Kids[3 0 R]/Count 1>>",
        b"<</Type/Page/Parent 2 0 R/MediaBox[0 0 595 842]/Contents 4 0 R/Resources<</Font<</F1 5 0 R>>>>>>",
        b"<</Length %d>>stream\n" % len(body) + body + b"\nendstream",
        b"<</Type/Font/Subtype/Type1/BaseFont/Helvetica/Encoding/WinAnsiEncoding>>",
    ]
    out, offsets = b"%PDF-1.4\n", []
    for i, obj in enumerate(objects, 1):
        offsets.append(len(out))
        out += b"%d 0 obj\n" % i + obj + b"\nendobj\n"
    table = b"".join(b"%010d 00000 n \n" % o for o in offsets)
    end = b"trailer<</Size 6/Root 1 0 R>>\nstartxref\n%d\n%%%%EOF" % len(out)
    return out + b"xref\n0 6\n0000000000 65535 f \n" + table + end


DKB = [
    "Deutsche Kreditbank AG Kontoauszug",
    "IBAN DE89 3704 0044 0532 0130 00",
    "Kontostand am 02.05.2025, Auszug Nr. 4 1.000,00",
    "03.05.2025 Überweisung -50,00 Anna Example Ausflug",
    "05.05.2025 Dauerauftrag -400,00 Carla Example Miete",
    "Kontostand am 05.06.2025 um 08:15 Uhr 550,00",
]


def _upload(monkeypatch, lines):
    class Upload:
        name = "dkb.pdf"

        def getvalue(self):
            return _pdf(lines)

    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.setattr("streamlit.file_uploader", lambda *a, **k: Upload())
    at = AppTest.from_file(APP, default_timeout=60).run()
    assert not at.exception, at.exception
    return at


def test_every_row_says_who_decided_it(monkeypatch):
    at = _upload(monkeypatch, DKB)
    assert at.dataframe[0].value["Decided by"].tolist() == ["❔ needs review", "📝 purpose text"]
    m = _metrics(at)
    decided = ("🔧 By rule", "✨ By Gemini", "📝 By purpose text", "❔ Needs review")
    assert sum(int(m[k]) for k in decided) == int(m["Bookings"]) == 2


def test_incomplete_statement_is_refused_with_the_reason(monkeypatch):
    at = _upload(monkeypatch, [*DKB[:3], *DKB[4:]])
    assert any("-50.00 EUR missing" in w.value for w in at.warning)
    assert any("Trade Republic" in e.value and "easybank" in e.value for e in at.error)
