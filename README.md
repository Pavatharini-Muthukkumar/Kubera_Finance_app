<div align="center">

<img src="https://i.postimg.cc/rwFKCB0K/kubera-round-icon-transparent.png" alt="Kubera logo" width="120">

# Kubera Finance

**Bank statements in, categorised transactions out. Exact code for the numbers, AI only for the labels.**

[![ci](https://github.com/Pavatharini-Muthukkumar/Kubera_Finance_app/actions/workflows/ci.yml/badge.svg)](https://github.com/Pavatharini-Muthukkumar/Kubera_Finance_app/actions/workflows/ci.yml)
![Python 3.11 and 3.12](https://img.shields.io/badge/python-3.11%20%7C%203.12-blue)
![Types: mypy strict](https://img.shields.io/badge/types-mypy%20strict-blue)
![Lint: ruff](https://img.shields.io/badge/lint-ruff-blue)

[**Live demo**](https://kuberafinanceapp.streamlit.app/) · [How it works](#how-it-works) · [Quick start](#quick-start) · [Design decisions](docs/adr)

</div>

Money in two countries means many banks, and every bank prints its statements differently. Kubera
reads statements from German and Indian banks, turns them into one clean list of bookings, sorts
them into categories and finds recurring payments.

A wrong amount in a finance app is worse than a missing one, because nobody notices it. So Kubera
follows one rule: **exact code reads the numbers, and a language model only ever picks a category.**

![Kubera demo](docs/demo.png)
*The [live demo](https://kuberafinanceapp.streamlit.app/) on its synthetic sample, here without an
API key: merchant rules decide 9 of 15 bookings and 6 wait for review. The free server sleeps when
nobody visits; if it does, press the wake-up button and give it about a minute.*

## Engineering highlights

| What | How |
|---|---|
| **Proven, not trusted** | Five statement readers check opening balance + bookings = closing balance to the cent. A mismatch is reported, never corrected silently. |
| **The model has limits** | Clear merchants are decided by rules. Gemini gets the rest in batches, and any answer outside a fixed table (14 categories, 61 subcategories) is rejected and queued for review. |
| **Tests that are tested** | Mutation testing planted 1,635 small bugs in the statement readers; the tests caught 96.9% of them. The first run caught 73%, which showed where the tests were weak. |
| **Generated inputs** | Property-based tests (Hypothesis) found two real crashes that hand-written examples had missed. |
| **Checked on every push** | Lint, strict types, 90% branch-coverage floor, dependency audit and secret scan, on Python 3.11 and 3.12. |
| **Decisions written down** | Short [decision records](docs/adr) say what was chosen, what was rejected and why. |

## How it works

```mermaid
flowchart LR
    subgraph run["kubera run"]
        A["German statements<br/>DKB, N26, Deutsche Bank, Barclays"] --> C["Clean and de-duplicate"]
        C --> R["Rules<br/>own transfers, known merchants"]
        R -->|"everything else"| E["Gemini<br/>answer validated"]
        R --> F["Recurring payments"]
        E --> F
    end
    F --> G[("Supabase")]
    G --> H["Dashboard"]
    subgraph v2["Statement readers (v2)"]
        I["HDFC, ICICI, Axis,<br/>Trade Republic, easybank"] --> P["Exact reader"]
        P --> K{"Balances add up?"}
        K -->|"no"| X["Reported as an error"]
        K -->|"yes"| Y["Verified bookings"]
    end
    Y -.->|"planned"| C
```

| Stage | What it does |
|---|---|
| **Extract** | Detects the bank from the statement header, then reads bookings, counterparty IBANs and the closing balance. |
| **De-duplicate** | Every booking gets a stable id: overlapping statements never count twice, while two identical purchases on one day are both kept. |
| **Own transfers** | Money moved between your own accounts is not income or spending. Decided by rule, before any model call. |
| **Categorise** | About 30 merchant patterns by rule, the rest by Gemini. Every booking records who decided it. |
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
  categorised by:       rule 9, needs review 6
  recurring contracts:  1
  need manual category: 6 -> out/needs_review.csv
  accounts with balance: 1 -> out/accounts.csv
```

## Status

| Part | State |
|---|---|
| German banks, categories, recurring payments, Supabase upload, demo | working |
| Exact readers for five more banks, with checker | working on their own |
| Connecting those readers to `kubera run` | next |
| Daily run in the cloud ([AWS Lambda, design](docs/adr/0002-aws-lambda-and-parameter-store.md)) and a phone app | planned |

## Privacy

Statements, `samples/`, outputs, `.env`, `kubera.toml` and the category cache are git-ignored. The
repository contains only code and synthetic examples. The readers run entirely on your own machine.

Gemini, if you switch it on, receives the payee and purpose text of bookings no rule could decide.
Amounts and European IBANs are removed first, but the text can still contain a person's name or a reference
number. `kubera run --no-llm` keeps everything local.

## Setup and reference

<details>
<summary><b>Your own statements, dashboard, demo hosting, project layout and tests</b></summary>

### Your own statements

1. `cp .env.example .env` and add your `GEMINI_API_KEY` (and Supabase keys to upload).
2. `cp kubera.example.toml kubera.toml` and add your names and IBANs. This file is
   git-ignored: **nothing personal lives in the code.**
3. Put statements in `transactions/` (git-ignored) and run:

```bash
kubera run                 # extract, clean, categorise, detect contracts -> out/
kubera run --upload        # ... and upsert into Supabase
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
  extractors/      German banks for `kubera run`: one module per bank + detection
  parsers/         v2 statement readers: HDFC, ICICI, Axis, Trade Republic, easybank
    common.py      PDF lines, amounts and the balance checks
    upi.py         splits HDFC UPI text into its fields
  transform.py     schema, derived fields, de-duplication, self transfers
  rules.py         merchant rules (the deterministic half of the hybrid)
  categorize.py    hybrid categorisation, Gemini batching, validation, cache, rule audit
  contracts.py     recurring payment detection
  pipeline.py      the stages as one call
  upload.py        Supabase upsert
  cli.py           `kubera` command
scripts/           check_samples.py: check a folder of your own statements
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
