<div align="center">

<img src="https://i.postimg.cc/rwFKCB0K/kubera-round-icon-transparent.png" alt="Kubera logo" width="120">

# Kubera Finance

**Bank statements in, categorised transactions out. Exact code for the numbers, AI only for the labels.**

[![ci](https://github.com/Pavatharini-Muthukkumar/Kubera_Finance_app/actions/workflows/ci.yml/badge.svg)](https://github.com/Pavatharini-Muthukkumar/Kubera_Finance_app/actions/workflows/ci.yml)
![Python 3.11 and 3.12](https://img.shields.io/badge/python-3.11%20%7C%203.12-blue)
![Types: mypy strict](https://img.shields.io/badge/types-mypy%20strict-blue)
![Lint: ruff](https://img.shields.io/badge/lint-ruff-blue)

[**Live demo**](https://kuberafinanceapp.streamlit.app/) · [How it works](#how-it-works) · [Quick start](#quick-start) · [Guide](docs/guide.md) · [Design decisions](docs/adr)

</div>

Money in two countries means many banks, and every bank prints its statements differently. Kubera
reads statements from German and Indian banks, turns them into one clean list of bookings, sorts
them into categories and finds recurring payments.

A wrong amount in a finance app is worse than a missing one, because nobody notices it. So Kubera
follows one rule: **exact code reads the numbers, and a language model only ever picks a category.**

![Kubera demo](docs/demo.png)
*The [live demo](https://kuberafinanceapp.streamlit.app/) on its synthetic sample, here without an
API key: rules decide 10 of 15 bookings and 5 wait for review. The free server sleeps when
nobody visits; if it does, press the wake-up button and give it about a minute.*

## Engineering highlights

| What | How |
|---|---|
| **Proven, not trusted** | For every PDF statement, opening balance + bookings must equal the closing balance, to the cent. A mismatch is refused with the reason, never corrected silently. |
| **Private by rule** | UPI payments, rupee accounts, Trade Republic transfers and German transfers that may name a person are never sent to the model. A rule, your own note or your answer decides them. |
| **The model has limits** | Clear merchants are decided by rules. Gemini gets the rest in batches, and any answer outside a fixed table (14 categories, 62 subcategories) is rejected and queued for review. |
| **Tests that are tested** | Mutation testing planted 1,635 small bugs in the statement readers; the tests caught 96.9% of them. The first run caught 73%, which showed where the tests were weak. |
| **Generated inputs** | Property-based tests (Hypothesis) found two real crashes that hand-written examples had missed. |
| **Checked on every push** | Lint, strict types, 90% branch-coverage floor, dependency audit and secret scan, on Python 3.11 and 3.12. |
| **Decisions written down** | Short [decision records](docs/adr) say what was chosen, what was rejected and why. |

## How it works

```mermaid
flowchart LR
    A["DKB, N26,<br/>Deutsche Bank"] --> K{"Balances add up?"}
    I["HDFC, ICICI, Axis,<br/>Trade Republic, easybank"] --> K
    B["Barclays Excel"] -->|"prints no old balance"| C["Clean and de-duplicate"]
    K -->|"no"| X["Refused, with the reason"]
    K -->|"yes"| C
    C --> R["Your answers and notes,<br/>then merchant rules"]
    R -->|"unknown shop"| E["Gemini<br/>answer validated"]
    R -->|"UPI, rupees, transfers<br/>that may name a person"| Q["You are asked once"]
    R --> F["Recurring payments"]
    E --> F
    Q --> F
    F -->|"euros and rupees apart"| P["Page on your computer"]
    F -->|"euros"| G[("Supabase<br/>and dashboard")]
```

| Stage | What it does |
|---|---|
| **Extract** | Detects the bank from the statement itself and reads its bookings and closing balance. Locked PDFs ask for the password, which is never saved. |
| **De-duplicate** | Every booking gets a stable id: overlapping statements never count twice, while two identical purchases on one day are both kept. |
| **Own transfers** | Money moved between your own accounts is not income or spending. Decided by rule, before any model call. |
| **Categorise** | Your answers and payment notes first, then merchant rules, then Gemini. Every booking records who decided it. |
| **Two currencies** | Rupees and euros are never added together: separate files, separate totals. |
| **Recurring payments** | Finds weekly, monthly, quarterly and yearly payments with a steady amount. One late payment does not hide a contract. |
| **Dashboard data** | SQL views compute every number the [Appsmith dashboard](https://github.com/Pavatharini-Muthukkumar/kubera_finance_app_ui) shows. |

### Why rules *and* a language model

| | Merchant rules | Gemini |
|---|---|---|
| Good at | well-known merchants such as REWE, dm, Netflix | the long tail: local shops, unusual purpose texts |
| Cost and speed | free, instant | about 40 texts per call, results cached |
| Trust | same input, same answer | checked against a fixed category table |

The rules are not trusted blindly either: `kubera audit-rules` asks Gemini about every text a rule
decided and reports where the two differ.

## Your note decides the category

A cab driver paid by UPI appears on the statement under a private name that is new every time, so
neither a rule nor a model can know it was a cab. The payment note can: write `cab`, `lunch` or
`maid`, and Kubera reads it where the bank prints it. A word it does not know is asked **once**. You can create
your own category for it, such as *Household > Maid*, and it is remembered on your computer.

When a friend pays a share back with the note `lunch`, it is not income: it lowers what lunch cost.

```bash
kubera page                # opens in your browser
```

| On the page | |
|---|---|
| **Month and budgets** | spending per category, and a warning when 80% of your limit is used |
| **Refunds** | one place for all money that comes back, from friends, an insurance or a shop: see who still owes you, and confirm what arrived. Note a shared bill on the day itself, and the page reminds you when its statement is there |
| **Regular payments** | subscriptions, insurance and rent: cost per month, price changes; ended ones and ones with old statements stand apart |
| **Ask** | "How much did Anna send to Ben in August?" "How much do we spend on groceries on average each month?" or "How much did we spend in Italy?" For a trip it asks for the days and suggests the flight and hotel booked before. Gemini writes the query from a question with the names replaced, and never sees a payment; Kubera checks it and counts |
| **Correct a payment** | your choice always wins, also over Gemini |

![Monthly totals on the local page](docs/page.png)
*The local page with made-up data. It listens on 127.0.0.1 only, so no other device can open it.
Spending without a category is always shown, so you can tell when a total may be too low.*

## Exact statement readers

| Bank | Statement | What proves it was read correctly |
|---|---|---|
| HDFC | savings account | running balance on every row, summary totals and counts |
| ICICI | NRE and NRO accounts in one PDF | running balance per account, page-1 summary |
| Axis | NRE and NRO accounts and fixed deposits in one PDF | running balance per account, savings summary |
| Trade Republic | cash account | running balance on every row, overview totals |
| easybank | Visa credit card | old balance + bookings = new balance |

Where a statement prints a running balance, each booking's sign comes from the change in that
balance, and the printed amount must match it exactly. A lost line or a misread digit therefore
shows up at once. HDFC UPI bookings are also split into payee, UPI address, IFSC, reference and remark.

```python
from kubera.parsers import hdfc
from kubera.parsers.common import read_file

for statement in hdfc.parse(read_file("statement.pdf", password="...")):
    print(statement.account, statement.closing, len(statement.bookings), statement.errors)
```

### Check a folder of your own statements

Put the PDFs in a folder named after the bank (`hdfc`, `icici`, `axis`, `trade_republic` or
`easybank`) inside `samples/`, which is git-ignored, and run:

```bash
python scripts/check_samples.py samples/hdfc
```

The checker reads every statement, checks its balances, and checks that each month opens at the
previous month's closing balance. The result is written to `samples/report.md`. For a locked PDF
it asks for the password with hidden input; the password is never saved.

## Quick start

```bash
git clone https://github.com/Pavatharini-Muthukkumar/Kubera_Finance_app.git
cd Kubera_Finance_app
python -m venv .venv && source .venv/bin/activate
pip install -e ".[supabase,dev]"

# try it on the bundled synthetic card export, without an API key
kubera run --input examples --out out --no-llm
```

```
15 transactions -> out/transactions.csv
  duplicates dropped:   0
  self transfers:       0
  categorised by:       rule 10, needs review 5
  recurring contracts:  1
  need manual category: 5 -> out/needs_review.csv
  accounts with balance: 1 -> out/accounts.csv
```

## Status

| Part | State |
|---|---|
| German banks, categories, recurring payments, Supabase upload, demo | working |
| Exact readers for five more banks, in `kubera run` and in the checker | working |
| Notes, own categories and the local page | working |
| Balance check for DKB, N26 and Deutsche Bank PDFs | working |
| A card's PDF and Excel export together: every booking counts once | working |
| Money between the owners' accounts: who sent how much to whom | working |
| Missing statements noticed from month to month | working |
| Regular payments, monthly budgets and free questions in plain English, on the local page | working |
| Daily run in the cloud ([AWS Lambda, design](docs/adr/0002-aws-lambda-and-parameter-store.md)) and a phone app | planned |

## Privacy

Statements, `samples/`, outputs, `.env`, `kubera.toml`, your answers, your limits and the category cache are git-ignored. The
repository contains only code and synthetic examples. The readers run entirely on your own machine.

Gemini, unless you switch it off, receives the payee and purpose text of bookings no rule could decide. It
does not receive transfers whose payee may be a person. For a transfer to a company, and for an Indian card
payment, it gets only the payee's name. Amounts, European IBANs, numbers of 4 or more digits and your own names
from `kubera.toml` are removed first. You can allow names of people with `send_names = true` in `kubera.toml`:
fewer questions for you, but then only UPI payments to people stay private. `kubera run --no-llm` keeps
everything local.

A question on the **Ask** tab also goes to Gemini. Names from `kubera.toml` and names of your private payees
are replaced first, and no payment is sent. A name Kubera has never seen stays in the question.

## Setup and reference

<details>
<summary><b>Your own statements, dashboard, demo hosting, project layout and tests</b></summary>

### Your own statements

1. `cp .env.example .env` and add your `GEMINI_API_KEY` (and Supabase keys to upload).
2. `cp kubera.example.toml kubera.toml` and add your names, IBANs and who holds which account. This file is
   git-ignored: **nothing personal lives in the code.**
3. Put statements in `transactions/` (git-ignored) and run:

```bash
kubera run                 # extract, clean, categorise, detect contracts -> out/
kubera page                # choose categories and see each month, in the browser
kubera review              # the same questions in the terminal
kubera month 2026-11       # spending per category, all banks together
kubera run --upload        # ... and upsert into Supabase (euros only)
kubera upload              # upload an earlier run's out/ folder
kubera audit-rules         # measure how often the merchant rules agree with Gemini
```

Re-running is always safe: bookings are matched by id, so nothing is duplicated
locally or in Supabase.

### Supabase setup

Run [`sql/schema.sql`](sql/schema.sql) once in the Supabase SQL editor. It creates
the `transactions` and `accounts` tables and the views the dashboard reads:

| View | Used for |
|---|---|
| `v_months` | month dropdown |
| `v_monthly_summary` | income, expenses, net per month (own transfers excluded) |
| `v_category_expenses`, `v_subcategory_expenses` | spending chart and drill-down; uncategorised bookings appear as *Uncategorised* so the chart adds up to the totals |
| `v_total_balance`, `v_account_balances` | balance card |
| `v_contracts` | recurring payments and next due date |
| `v_needs_review` | bookings that still need a category |

### Hosting the demo (free)

1. Sign in at [share.streamlit.io](https://share.streamlit.io) with GitHub and choose **Create app**.
2. Repository `Pavatharini-Muthukkumar/Kubera_Finance_app`, branch `main`, main file `demo/app.py`.
3. Under **Advanced settings → Secrets** add `GEMINI_API_KEY = "..."`.
   Optional: `KUBERA_GEMINI_MODEL = "..."` switches the model without a code change
   (Google retires model names). The default is a fallback chain,
   `gemini-3.8-flash,gemini-3.5-flash-lite,gemini-3.1-flash-lite`: if one model is
   overloaded or retired, the next answers straight away.
4. Deploy, then put the app's URL into the "Open the Kubera demo" link at the top
   (this repo's demo runs at https://kuberafinanceapp.streamlit.app/).

The demo caps Gemini at 60 new texts per upload and 1,500 per day, processes uploads in a
temporary folder that is deleted immediately, and never shares results between visitors.

### Project layout

```
kubera/
  extractors/      German banks: one module per bank + detection
    proven.py      brings the exact readers below into `kubera run`
  parsers/         exact statement readers: HDFC, ICICI, Axis, Trade Republic, easybank
    common.py      PDF lines, amounts and the balance checks
    upi.py         splits HDFC UPI text into its fields
  transform.py     schema, derived fields, de-duplication, self transfers
  rules.py         merchant rules (the deterministic half of the hybrid)
  categorize.py    hybrid categorisation, Gemini batching, validation, cache, rule audit
  privacy.py       which bookings may name a person and stay on this computer
  transfers.py     money between the owners' accounts, each transfer once
  answers.py       your notes, answers and own categories
  book.py          all banks together, for the totals
  months.py        notices a missing statement
  regular.py       subscriptions: cost per month, changes, ones that stopped
  budgets.py       monthly limits
  returned.py      payments the bank sent back cancel themselves
  splits.py        bills shared with friends: who owes, what came back
  ask.py           hides the names in a question and checks the query it becomes
  query.py         runs a free query, read only, on a copy in memory
  backup.py        one copy a day of your answers and limits
  page.py          the local browser page
  passwords.py     asks for the password of a locked PDF
  contracts.py     recurring payment detection
  pipeline.py      the stages as one call
  upload.py        Supabase upsert
  cli.py           `kubera` command
scripts/           check_samples.py: your own statements; check_questions.py: the real model
docs/guide.md      architecture, how to run, how to fix problems
docs/adr/          decision records: why it is built this way
sql/schema.sql     tables and dashboard views
tests/             synthetic statements, no real data
demo/app.py        Streamlit demo
examples/          synthetic demo export
```

### Tests

```bash
pytest
```

The tests use synthetic statements: no real bank data, no API key and no network needed. A few
extra tests compare the readers with private sample PDFs and are skipped when those are absent.
Mutation testing runs by hand with `mutmut run`.

</details>

## Author

**Pavatharini Muthukkumar**, senior AI engineer (computer vision, document AI, LLM agents, AWS) ·
[LinkedIn](https://www.linkedin.com/in/pavatharini-muthukkumar)
