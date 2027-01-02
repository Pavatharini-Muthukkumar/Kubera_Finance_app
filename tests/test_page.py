"""The browser page, driven headlessly, and the table of all banks behind it."""

from __future__ import annotations

from pathlib import Path

import pandas as pd
import pytest
from streamlit.testing.v1 import AppTest
from test_answers import table, upi

from kubera import cli
from kubera.answers import Answers
from kubera.book import load_book
from kubera.config import Config, load_config
from kubera.page import money

SCRIPT = "from pathlib import Path\nfrom kubera.page import main\nmain(Path('out'))\n"


@pytest.fixture
def folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Two banks with one cab each, a maid note and an unknown name, as `kubera run` writes them."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("KUBERA_STATE_DIR", ".state")
    for var in ("KUBERA_CONFIG", "GEMINI_API_KEY"):
        monkeypatch.delenv(var, raising=False)
    config = Config(state_dir=tmp_path / ".state")
    rows = {
        "hdfc": [upi(1, -180, "DRIVER A", "cab"), upi(2, -2500, "SELVI", "maid"), upi(3, -75, "C *x* <b>")],
        "icici": [upi(4, -220, "DRIVER B", "cab")],
    }
    for bank, bookings in rows.items():
        (tmp_path / "out" / bank).mkdir(parents=True)
        cli._in_rupees(table(config, *bookings)).to_csv(f"out/{bank}/transactions_inr.csv", index=False)
    return tmp_path


def page() -> AppTest:
    at = AppTest.from_string(SCRIPT, default_timeout=60).run()
    assert not at.exception, at.exception
    return at


def save(at: AppTest, kind: str, key: str, category: str) -> AppTest:
    menu = at.selectbox(key=f"category|{kind}|{key}")
    if category not in menu.options:
        menu.options.append(category)  # typed by hand; the test tool only knows listed options
    menu.set_value(category)
    form = f"{kind}|{key}"
    next(b for b in at.button if b.form_id == form).click()
    at.run()
    assert not at.exception, at.exception
    return at


def test_all_banks_are_added_up_and_a_booking_in_two_files_counts_once(folder: Path) -> None:
    config = Config(state_dir=folder / ".state")
    pd.read_csv("out/hdfc/transactions_inr.csv").to_csv("out/transactions_inr.csv", index=False)
    book = load_book(folder / "out", config)
    assert len(book) == 4
    assert book.loc[book["Subcategory"] == "Taxi", "Amount (€)"].sum() == -400.0


def test_month_command_adds_all_banks(folder: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["month", "2026-11"]) == 0
    printed = capsys.readouterr().out
    assert "400.00 ₹" in printed and "2,575.00 ₹" in printed  # cabs of both banks; still open


def test_new_category_for_a_note_is_saved_and_shown_in_the_month(folder: Path) -> None:
    at = save(page(), "notes", "maid", "Household > Maid")
    assert Answers(Config(state_dir=folder / ".state")).data["notes"] == {"maid": ["Household", "Maid"]}
    assert "1 without a category" in at.caption[0].value
    assert {m.label: m.value for m in at.metric} == {
        "With a category": "2,900.00 ₹",
        "No category yet": "75.00 ₹",
    }


def test_single_payment_is_not_remembered_for_the_name(folder: Path) -> None:
    save(page(), "names", "c *x* <b>", "Mobility > Taxi")
    saved = Answers(Config(state_dir=folder / ".state")).data
    assert saved["names"] == {} and list(saved["payments"].values()) == [["Mobility", "Taxi"]]


def test_unclear_category_is_refused(folder: Path) -> None:
    at = save(page(), "notes", "maid", "maid")
    assert "Household > Maid" in at.error[0].value
    assert not (folder / ".state" / "my_answers.json").exists()


def test_a_removed_answer_is_asked_again(folder: Path) -> None:
    at = save(page(), "notes", "maid", "Household > Maid")
    at.button(key="remove|notes|maid").click().run()
    assert not at.exception
    assert at.selectbox(key="category|notes|maid").value is None


def test_payments_of_a_category_can_be_listed(folder: Path) -> None:
    at = page()
    at.selectbox(key="show|INR").set_value("Mobility > Taxi").run()
    names = [set(d.value["Name"]) for d in at.dataframe if "Name" in d.value]
    assert {"DRIVER A", "DRIVER B"} in names


def test_page_without_bookings_says_what_to_do(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    assert "kubera run" in page().info[0].value


def test_page_command_listens_on_this_computer_only(monkeypatch: pytest.MonkeyPatch) -> None:
    from streamlit.web import cli as streamlit_cli

    calls: list[list[str]] = []
    monkeypatch.setattr(streamlit_cli, "main", lambda args, standalone_mode: calls.append(args))
    assert cli.main(["page", "--out", "somewhere"]) == 0
    assert "--server.address=127.0.0.1" in calls[0] and "--browser.gatherUsageStats=false" in calls[0]
    assert "--client.toolbarMode=viewer" in calls[0]  # no "Deploy" button
    assert calls[0][-2:] == ["--", "somewhere"]


def test_month_shows_who_sent_what_to_whom(folder: Path) -> None:
    Path("kubera.toml").write_text(
        '[[person]]\nname = "Driver A"\n[[person]]\nname = "Jane Doe"\naccounts = ["HDFC", "ICICI", "DE"]\n',
        encoding="utf-8",
    )
    tables = [d.value for d in page().dataframe if "From" in d.value]
    assert tables[0]["To"].tolist() == ["Driver A"] and tables[0]["Amount"].tolist() == ["180.00 ₹"]


@pytest.mark.parametrize("decided_by", ["gemini", "rule", "note", "own-account rule", "you", ""])
def test_any_category_can_be_moved_to_another_whoever_decided_it(folder: Path, decided_by: str) -> None:
    saved = pd.read_csv("out/hdfc/transactions_inr.csv", keep_default_na=False)
    row = saved["Payee"] == "C *x* <b>"
    pair = ["Shopping", "Household"] if decided_by else ["", ""]
    saved.loc[row, ["Main Category", "Subcategory", "Categorised By"]] = [*pair, decided_by]
    saved.to_csv("out/hdfc/transactions_inr.csv", index=False)
    correct(page(), "*x*", "Housing > Furniture", "Only this payment")
    book = load_book(folder / "out", load_config()).set_index("Payee")
    assert book.at["C *x* <b>", "Subcategory"] == "Furniture"
    assert book.at["C *x* <b>", "Categorised By"] == "you"


def correct(at: AppTest, payee: str, category: str, scope: str) -> AppTest:
    at.text_input(key="correct name").set_value(payee).run()
    menu = at.selectbox(key="correct payment")
    menu.select_index(0).run()
    at.selectbox(key="correct category").set_value(category)
    at.radio(key="correct scope").set_value(scope)
    next(b for b in at.button if b.form_id == "correct").click()
    at.run()
    assert not at.exception, at.exception
    return at


@pytest.mark.parametrize(("scope", "changed"), [("Only this payment", 1), ("Always for this name", 2)])
def test_stranger_with_the_owners_surname_can_be_corrected(folder: Path, scope: str, changed: int) -> None:
    Path("kubera.toml").write_text('[[person]]\nname = "Muster"\naccounts = ["HDFC"]\n', encoding="utf-8")
    config = load_config()
    bookings = [upi(5, -10, "A MUSTER", ""), upi(6, -20, "A MUSTER", "")]
    cli._in_rupees(table(config, *bookings)).to_csv("out/transactions_inr.csv", index=False)

    def own() -> int:
        return int(load_book(folder / "out", config)["Internal Transfer"].sum())

    assert own() == 2
    at = correct(page(), "muster", "Dining Out > Restaurant", scope)
    assert own() == 2 - changed
    book = load_book(folder / "out", config)
    fixed = book[book["Subcategory"] == "Restaurant"]
    assert len(fixed) == changed and set(fixed["Categorised By"]) == {"you"}
    assert not fixed["Excluded from Disposable Income"].any()  # it is spending again
    assert any("Dining Out > Restaurant" in t.value for t in at.text)  # listed under "My answers"


def test_category_a_rule_decided_can_be_corrected(folder: Path) -> None:
    correct(page(), "driver a", "Mobility > Public Transport", "Only this payment")
    book = load_book(folder / "out", load_config()).set_index("Payee")
    assert book.at["DRIVER A", "Subcategory"] == "Public Transport"
    assert book.at["DRIVER B", "Subcategory"] == "Taxi"


def test_payment_can_be_corrected_right_where_the_month_lists_it(folder: Path) -> None:
    at = page()
    at.selectbox(key="show|INR").set_value("Mobility > Taxi").run()
    at.selectbox(key="month INR payment").select_index(0).run()
    at.selectbox(key="month INR category").set_value("Leisure > Travel")
    next(b for b in at.button if b.form_id == "month INR").click()
    at.run()
    assert not at.exception, at.exception
    book = load_book(folder / "out", load_config())
    assert sorted(book.loc[book["Payee"].str.startswith("DRIVER"), "Subcategory"]) == ["Taxi", "Travel"]


def test_page_says_when_the_backup_folder_is_missing(folder: Path) -> None:
    Path("blocked").write_text("not a folder")
    Path("kubera.toml").write_text('backup_dir = "blocked/backup"\n', encoding="utf-8")
    at = save(page(), "notes", "maid", "Household > Maid")
    assert "not copied" in at.warning[0].value and "1 without a category" in at.caption[0].value


def test_gemini_sorts_the_shops_with_one_click(folder: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    config = Config(state_dir=folder / ".state")
    shop = {**upi(5, -900, "LAMP CORNER", ""), "Transaction Type": "DEBIT CARD"}
    (folder / "out" / "axis").mkdir()
    cli._in_rupees(table(config, shop)).to_csv("out/axis/transactions_inr.csv", index=False)

    def generate(prompt: str) -> str:
        return '[{"id": 0, "main_category": "Housing", "subcategory": "Furniture"}]'

    at = page()
    button = next(b for b in at.button if b.label == "Let Gemini sort them")
    button.click().run()
    assert any("GEMINI_API_KEY" in e.value for e in at.error)
    monkeypatch.setattr("kubera.page.gemini_generator", lambda model: generate)
    next(b for b in at.button if b.label == "Let Gemini sort them").click().run()
    assert not at.exception
    assert "Let Gemini sort them" not in [b.label for b in at.button]  # nothing is waiting any more
    book = load_book(folder / "out", config).set_index("Payee")
    assert book.at["LAMP CORNER", "Subcategory"] == "Furniture"


def test_nothing_open_is_shown_without_a_minus() -> None:
    assert money(-0.0, "EUR") == "0.00 €" and money(-0.001, "EUR") == "0.00 €"


def test_a_click_without_a_change_does_not_work_everything_out_again(
    folder: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    loads = []
    monkeypatch.setattr("kubera.page.load_book", lambda *a: loads.append(1) or load_book(*a))
    at = page()
    at.run()
    assert len(loads) == 1
    save(at, "notes", "maid", "Household > Maid")  # an answer must show at once
    assert len(loads) == 2
    extra = pd.read_csv("out/icici/transactions_inr.csv").assign(tx_id="new-0")
    (folder / "out" / "axis").mkdir()
    extra.to_csv("out/axis/transactions_inr.csv", index=False)  # so must a new statement
    assert at.run().caption[0].value.startswith("5 bookings")
    assert len(loads) == 3
