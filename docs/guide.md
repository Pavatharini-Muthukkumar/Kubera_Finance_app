# Kubera guide: how it is built, how to run it, how to fix problems

## Architecture

```mermaid
flowchart TB
    subgraph computer["Your computer"]
        S["Statements<br/>PDF or Excel"] --> X["Read and prove<br/>extractors/, parsers/"]
        X -->|"balances do not add up"| R["Refused, with the reason"]
        X --> T["Clean, count once<br/>transform.py"]
        T --> C["Categorise<br/>answers.py, rules.py, categorize.py"]
        C --> O[("out/<br/>transactions, balances")]
        O --> B["All banks together<br/>book.py"]
        A[(".kubera/<br/>answers, limits, cache")] --> C
        A --> B
        B --> P["Page on 127.0.0.1<br/>page.py"]
        P -->|"you choose or correct"| A
        A -->|"one copy a day"| K[("backup_dir")]
    end
    C <-->|"shop text, no names of people"| G["Gemini"]
    P <-->|"your question, names replaced"| G
    O -->|"euros, only with --upload"| D[("Supabase")]
```

Three rules explain most of the code:

1. **Code reads and counts the numbers.** A PDF statement is taken only if old balance + bookings = new balance.
2. **The model only picks a label or writes a query.** Its answer is checked against a fixed list. Anything
   else is refused.
3. **You have the last word.** A category you choose wins over every rule and over Gemini.

### Who decides a category

The first one that has an answer wins:

| Order | Who | Example |
|---|---|---|
| 1 | Your choice for this one payment | "Only this payment" |
| 2 | Own transfer, unless you chose something else for the name | a transfer to a name or IBAN in `kubera.toml` |
| 3 | The payment note | `cab` |
| 4 | Your choice for the name | "Always Furniture for this shop" |
| 5 | Merchant rule | REWE is Supermarket |
| 6 | Gemini, if the text cannot name a person | an unknown local shop |
| 7 | You are asked once | a private name |

### Where your data is

All of it is git-ignored.

| Place | Content |
|---|---|
| `kubera.toml` | names, who holds which account, backup folder |
| `.env` | keys for Gemini and Supabase |
| `.kubera/my_answers.json` | your answers, notes and corrections |
| `.kubera/budgets.json` | your limits per month |
| `.kubera/category_cache.json` | what Gemini answered, so no text is asked twice |
| `out/` | results of each run; one folder per bank is fine, the page adds them up |

## Run it

```bash
kubera run --input samples/hdfc --out out/hdfc   # asks for the password of a locked PDF
kubera page                                      # opens http://127.0.0.1:8501
```

| Tab on the page | What it does |
|---|---|
| Choose categories | asks about payments nobody could decide; press Save once per question |
| Month | spending per category, limits at 80% or more, money moved between your accounts |
| Regular payments | subscriptions, insurance, rent: cost per month, price changes, ones that stopped |
| Budgets | a limit per month for a category |
| Ask | who sent how much to whom, or how much was spent on a category or at a shop (needs a Gemini key) |
| Correct a payment | another category for any payment, once or always |
| My answers | everything you chose, with a Remove button |

### How "Ask" works

1. Kubera finds the people in the question. If a last name fits two people, it asks which one.
2. Gemini gets the question with `Person1` and `Person2` instead of the names, and answers with a small query:
   from, to, first month, last month. For spending: category, shop, person, first month, last month.
3. Kubera checks the query, runs it on your bookings and does the counting. Gemini never sees a payment.

The list of categories is sent too, without own categories that may hold a name.

A name that Kubera knows from neither `kubera.toml` nor your private payments is not replaced. "What Gemini
sees" under the question shows the exact text. To test the real model with made-up questions:

```bash
python scripts/check_questions.py
```

## Fix problems

| What you see | Why | What to do |
|---|---|---|
| `figures do not add up, nothing was taken from it` | a booking was lost or misread | run `python scripts/check_samples.py` on the folder of a bank it supports; the text of the failing PDF is saved in `samples/dump/` |
| `no old and new balance found` | not a monthly statement, for example a list of transactions | download the monthly statement (Kontoauszug) |
| `locked, and no working password was given` | wrong password, or nobody there to type it | run it again in your own terminal |
| `no readable text in it` | a scan or a photo | download the original PDF from the bank |
| `bank not recognised` | no reader for this statement | see `kubera/extractors/__init__.py` |
| `a statement seems to be missing between ...` | the next statement opens at another balance | add the missing statement and run again |
| A month is missing but there is no warning | the run is from before this check | run that folder again, so `statements.csv` is written |
| The page shows an old version or an `ImportError` | the page was started before the code changed | press Ctrl+C in its terminal, then `kubera page` |
| `Your answers are saved, but not copied` | the backup drive is missing | connect it and reload the page |
| Answers were lost | `.kubera/` was deleted or damaged | copy the newest `my_answers_<date>.json` from the backup folder to `.kubera/my_answers.json` |
| `This needs a Gemini key` | no `GEMINI_API_KEY` | add it to `.env` and start the page again |

## Change it

```bash
pip install -e ".[page,dev]"
ruff check . && ruff format --check . && mypy && pytest --cov
```

GitHub runs the same checks on Python 3.11 and 3.12, plus a dependency audit and a secret scan. Every fix
comes with a test that fails without it. Tests use made-up names and statements only.

Reasons for the big decisions: [decision records](adr).
