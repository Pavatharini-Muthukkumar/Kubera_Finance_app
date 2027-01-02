"""Hybrid categorisation: merchant rules, then Gemini (batched, cached, validated)."""

from __future__ import annotations

import json
import logging
import os
import time
from collections.abc import Callable
from pathlib import Path

import pandas as pd

from kubera import rules
from kubera.answers import Answers
from kubera.config import Config
from kubera.privacy import is_company_transfer, is_private, purpose_words, text_to_send
from kubera.returned import is_return, take_category
from kubera.schema import CATEGORIES, RENAMED, is_valid_category
from kubera.transform import mark_excluded

log = logging.getLogger(__name__)

# (prompt) -> raw JSON text. Injected so tests and --no-llm runs need no API key.
Generate = Callable[[str], str]

PROMPT = """You categorise German and Indian bank transactions for a personal finance app.

Allowed categories (Main Category -> Subcategories). Use ONLY these exact pairs:
{categories}

Rules:
- Judge the merchant, the purpose text and any recognisable pattern together.
- Drugstores (dm, Rossmann, Müller) are Groceries -> Drugstore unless the text clearly says otherwise.
- Paying off a credit card is Banking -> Credit Card Statement. A loan instalment is Banking -> Loan.
- "(India)" marks a payment in India. Banks there cut names off ("MALABAR GOL" is Malabar Gold, a jeweller),
  and a hotel is often a restaurant.
- "(money received)" marks money that came in: an Income pair, or a refund.
- A line can name a private person. If the words do not say what it was for, answer "" for both fields.
- Never answer Self Transfer: another part of the app decides that.
- If nothing fits clearly, answer "" for both fields. Never invent a category.

Transactions (id: text):
{items}

Answer with a JSON array, one object per id:
[{{"id": <id>, "main_category": "...", "subcategory": "..."}}]
"""


def _category_table() -> str:
    return "\n".join(f"- {main} -> {', '.join(subs)}" for main, subs in CATEGORIES.items())


class GeminiUnavailable(RuntimeError):
    """Every model in the chain failed; retrying the same batch would only wait longer."""


def gemini_generator(model: str, timeout_s: int = 25, deadline_s: int = 60) -> Generate:
    """``model`` may list fallbacks, comma-separated: an overloaded (503), rate-limited (429)
    or retired (404) model hands over to the next one at once. Each call is capped at
    ``timeout_s`` and one prompt at ``deadline_s`` over all models, so a page never hangs."""
    from google import genai
    from google.genai import errors, types

    models = [m.strip() for m in model.split(",") if m.strip()]
    client = genai.Client(
        api_key=os.environ["GEMINI_API_KEY"], http_options=types.HttpOptions(timeout=timeout_s * 1000)
    )

    def config(thinking: types.ThinkingConfig | None) -> types.GenerateContentConfig:
        return types.GenerateContentConfig(
            response_mime_type="application/json", temperature=0, thinking_config=thinking
        )

    # picking a label needs no reasoning: thinking off; models that refuse "off" get the
    # lowest level they accept, and a model that rejects all of them gets its default
    configs = [
        config(types.ThinkingConfig(thinking_budget=0)),
        config(types.ThinkingConfig(thinking_level=types.ThinkingLevel.MINIMAL)),
        config(types.ThinkingConfig(thinking_level=types.ThinkingLevel.LOW)),
        config(None),
    ]
    first_config: dict[str, int] = {}  # model -> first setting it accepted

    def call(name: str, prompt: str) -> str:
        for k in range(first_config.get(name, 0), len(configs)):
            try:
                text = client.models.generate_content(model=name, contents=prompt, config=configs[k]).text
                if text is None:  # blocked or empty answer: this model failed, try the next one
                    raise ValueError(f"Gemini model {name} returned no text")
                first_config[name] = k
                return text
            except errors.ClientError as e:
                # a refused setting is a 400 that need not mention thinking ("Request contains an
                # invalid argument"), so only a bad key, which is also a 400, stops here
                if e.code != 400 or "api key" in str(e).lower() or k == len(configs) - 1:
                    raise
        raise AssertionError("unreachable")

    def generate(prompt: str) -> str:
        start, last = time.monotonic(), None
        for i, name in enumerate(list(models)):
            if time.monotonic() - start > deadline_s:
                break
            try:
                text = call(name, prompt)
                if i:  # the one that answered goes first next time
                    models.insert(0, models.pop(i))
                return text
            except Exception as e:  # overloaded, rate-limited, retired, timed out
                if isinstance(e, errors.ClientError) and e.code not in (404, 429):
                    raise GeminiUnavailable(str(e)) from e  # bad key or request: no model will do better
                log.warning("Gemini model %s failed (%s), trying the next one", name, str(e)[:120])
                last = e
        raise GeminiUnavailable(f"no Gemini model answered: {last}") from last

    return generate


class CategoryCache:
    """text -> [main, sub], persisted so a re-run never pays for the same text twice."""

    def __init__(self, path: Path):
        self.path = path
        self.data: dict[str, list[str]] = {}
        if path.exists():
            try:
                self.data = json.loads(path.read_text(encoding="utf-8"))
            except json.JSONDecodeError:
                log.warning("cache %s is unreadable, starting empty", path)

    @staticmethod
    def key(text: str) -> str:
        return " ".join(text.lower().split())

    def get(self, text: str) -> list[str] | None:
        found = self.data.get(self.key(text))
        return list(RENAMED.get((found[0], found[1]), found)) if found else None

    def put(self, text: str, main: str, sub: str) -> None:
        self.data[self.key(text)] = [main, sub]

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.data, ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(self.path)  # atomic: a crash never leaves a half-written cache


def _ask(
    generate: Generate, texts: list[str], retries: int = 3, rejected: list[str] | None = None
) -> dict[int, tuple[str, str]]:
    """One batch. Raises the last error when every retry failed; off-table answers count as rejected."""
    prompt = PROMPT.format(
        categories=_category_table(),
        items="\n".join(f"{i}: {t[:300]}" for i, t in enumerate(texts)),
    )
    for attempt in range(retries):
        try:
            answer = json.loads(generate(prompt))
            if isinstance(answer, dict):  # some replies wrap the list: {"transactions": [...]}
                answer = next((v for v in answer.values() if isinstance(v, list)), [])
            out = {}
            for item in answer:
                i = int(item.get("id", -1))
                main, sub = str(item.get("main_category", "")), str(item.get("subcategory", ""))
                if not 0 <= i < len(texts):
                    continue
                if main and not is_valid_category(main, sub):
                    log.warning(
                        "Gemini answered %r -> %r for %r: not in the category table", main, sub, texts[i]
                    )
                    if rejected is not None:
                        rejected.append(f"{texts[i]}: {main} -> {sub}")
                    main, sub = "", ""
                # a real payment would vanish from the spending: only the own accounts decide it
                out[i] = ("", "") if sub == "Self Transfer" else (main, sub)
            return out
        except GeminiUnavailable:
            raise  # the model chain already tried everything
        except Exception as e:  # malformed JSON, flaky network
            if attempt == retries - 1:
                raise
            wait = 2**attempt * 2
            log.warning("Gemini batch failed (%s); retry %d/%d in %ds", e, attempt + 1, retries, wait)
            time.sleep(wait)
    return {}


def _ask_all(
    generate: Generate,
    texts: list[str],
    batch_size: int,
    errors: list[str] | None = None,
    rejected: list[str] | None = None,
) -> tuple[dict[str, tuple[str, str]], int]:
    answers, calls = {}, 0
    for start in range(0, len(texts), batch_size):
        batch = texts[start : start + batch_size]
        calls += 1
        try:
            pairs = _ask(generate, batch, rejected=rejected)
        except Exception as e:
            log.error("Gemini batch of %d texts failed: %s", len(batch), e)
            if errors is not None:
                errors.append(f"Gemini call failed: {type(e).__name__}: {str(e)[:200]}")
            continue
        for i, pair in pairs.items():
            answers[batch[i]] = pair
    return answers, calls


def categorize(
    df: pd.DataFrame,
    config: Config,
    generate: Generate | None = None,
    max_new_texts: int | None = None,
) -> pd.DataFrame:
    """Fill Main Category / Subcategory for every row the own-account rule left empty.

    Hybrid, and every row records which path decided it (``Categorised By``):
      0. you / note -- what the owner answered before, and the owner's note on a UPI payment
      1. rule   -- a short list of unmistakable merchants (kubera/rules.py)
      2. note   -- a clear word in the purpose of a transfer to or from a company
      3. gemini -- everything else; each distinct text is asked once, in
                   batches, and remembered in the cache so a re-run is free
      4. returned -- a payment the bank sent back takes the category of that payment
    Bookings that can name a private person (kubera/privacy.py) are never
    sent to Gemini: without a rule they wait for review.
    With ``generate=None`` only rules and earlier Gemini answers are used.
    ``max_new_texts`` caps the Gemini calls of one run (the public demo).
    """
    df = df.copy()
    if "Categorised By" not in df:
        df["Categorised By"] = ""

    def open_rows() -> pd.Index:
        return df.index[df["Main Category"].fillna("") == ""]

    owner = Answers(config)
    # the owner has the last word: a correction replaces whatever decided before, also Gemini in an
    # earlier run, or the own-account rule for a stranger with the owner's surname
    for idx in df.index.difference(open_rows()):
        if corrected := owner.correction(df.loc[idx]):
            df.loc[idx, ["Main Category", "Subcategory", "Categorised By"]] = [*corrected, "you"]
            df.loc[idx, "Internal Transfer"] = corrected == ("Banking", "Self Transfer")

    for idx in open_rows():  # what the owner wrote on the payment outranks every rule
        taught = owner.match(df.loc[idx])
        if taught:
            df.loc[idx, ["Main Category", "Subcategory", "Categorised By"]] = [*taught[0], taught[1]]

    for idx in open_rows():
        hit = rules.match(str(df.at[idx, "text"]), str(df.at[idx, "Currency"]))
        if hit:
            df.loc[idx, ["Main Category", "Subcategory", "Categorised By"]] = [*hit, "rule"]

    # the model sees only a company's name: the words behind it are read here, and why a company
    # paid the owner cannot be known from its name, so that is never guessed
    received = set()
    for idx in open_rows():
        if is_company_transfer(df.loc[idx]):
            row = df.loc[idx]
            money_in = float(row["Amount (€)"]) > 0
            words = f"{row['Payee']} {row['Purpose']}" if money_in else purpose_words(row)
            if known := rules.from_purpose(words, money_in):
                df.loc[idx, ["Main Category", "Subcategory", "Categorised By"]] = [*known, "note"]
            elif money_in:
                received.add(idx)

    cache = CategoryCache(config.state_dir / "category_cache.json")
    owner_names = config.owner_regex()
    sent_back = {i for i in open_rows() if is_return(str(df.at[i, "Purpose"]))}  # names no shop: never asked
    ask_as = {i: text_to_send(df.loc[i], config, owner_names) for i in open_rows() if i not in sent_back}
    # an answer to the longer text of an earlier version still counts
    texts = sorted(
        {t for i, t in ask_as.items() if t and cache.get(t) is None and not cache.get(str(df.at[i, "text"]))}
    )
    if max_new_texts is not None:
        texts = texts[:max_new_texts]
    calls = 0
    errors: list[str] = []
    rejected: list[str] = []
    if generate is not None and texts:
        answers, calls = _ask_all(generate, texts, config.gemini_batch_size, errors, rejected)
        for text, pair in answers.items():  # unanswered texts stay uncached and are retried next run
            cache.put(text, *pair)
        cache.save()

    for idx in open_rows().difference(
        [*sent_back, *(i for i in received if not ask_as.get(i))]
    ):  # a local file: old answers serve private rows too
        cached = cache.get(ask_as.get(idx, "")) or cache.get(str(df.at[idx, "text"] or ""))
        if cached and cached[0] == "Income" and float(df.loc[idx]["Amount (€)"]) < 0:
            continue  # the model does not see the amount: money that went out is never income
        if cached:
            source = "gemini" if any(cached) else ""  # Gemini looked and found no fitting category
            df.loc[idx, ["Main Category", "Subcategory", "Categorised By"]] = [*cached, source]

    df = take_category(df)
    counts = df["Categorised By"].replace("", "needs review").value_counts().to_dict()
    log.info("categorised: %s (%d Gemini calls for %d new texts)", counts, calls, len(texts))
    df = mark_excluded(df)
    df.attrs["gemini_errors"] = errors
    df.attrs["gemini_rejected"] = rejected
    return df


def waiting_for_model(df: pd.DataFrame, config: Config) -> list[str]:
    """Exactly the texts that Gemini would get for the payments still open, and has not answered yet."""
    cache, owner = CategoryCache(config.state_dir / "category_cache.json"), config.owner_regex()
    found = set()
    for _, row in df[df["needs_manual_input"]].iterrows():
        if is_return(str(row["Purpose"])):
            continue
        if not cache.get(str(row["text"])):  # an answer that was refused is not asked for again
            found.add(text_to_send(row, config, owner))
    return sorted(t for t in found if t and cache.get(t) is None)


def rule_agreement(df: pd.DataFrame, config: Config, generate: Generate) -> pd.DataFrame:
    """Ask Gemini about every rule-decided text and compare: the rules' audit.

    Returns one row per distinct text with both answers and an ``agree`` flag,
    so the rules can be defended with a number ("rules and Gemini agree on 97%").
    """
    ruled = df[(df["Categorised By"] == "rule") & ~is_private(df) & (df["Currency"] == "EUR")]
    texts = sorted(set(ruled["text"]))
    answers, _ = _ask_all(generate, texts, config.gemini_batch_size)
    rows = []
    for text in texts:
        rule = rules.match(text)
        assert rule is not None  # every text here was decided by a rule
        model = answers.get(text)
        rows.append(
            {
                "text": text,
                "rule": " → ".join(rule),
                "gemini": " → ".join(model) if model and any(model) else "(no answer)",
                "agree": model == rule,
            }
        )
    return pd.DataFrame(rows, columns=["text", "rule", "gemini", "agree"])
