"""Keyword rules for well-known German merchants.

Applied before the model: a booking at REWE is groceries without asking
anyone, which saves calls and makes the demo work without an API key.
Rules only ever produce pairs from the category table.
"""

from __future__ import annotations

import re

from kubera.schema import is_valid_category

# (regex on the cleaned booking text, main category, subcategory). First match wins.
RULES: list[tuple[str, str, str]] = [
    # paying the card bill, as Barclays and easybank print it: the whole text, so a shop refund
    # ("Gutschrift Zalando") or a transfer from a person is not caught
    (r"^(gutschrift zahlung|per lastschrift dankend erhalten)$", "Banking", "Credit Card Statement"),
    (r"\b(geldautomat|bargeldauszahlung)\b", "Banking", "Cash"),
    (r"\bdarlehensrate\b", "Banking", "Loan"),
    (r"\b(rewe|edeka|aldi|lidl|netto|penny|kaufland|norma|tegut|globus)\b", "Groceries", "Supermarket"),
    (r"\b(dm-drogerie|dm drogerie|rossmann|müller drogerie)\b|^dm\b", "Groceries", "Drugstore"),
    (r"\b(asia markt|indian store|türkischer markt)\b", "Groceries", "International Grocery"),
    (r"\b(lieferando|wolt|uber eats|deliveroo)\b", "Dining Out", "Delivery"),
    (r"\b(mcdonald|burger king|kfc|subway|domino)\b", "Dining Out", "Fast Food"),
    (r"\b(starbucks|cafe|café|coffee|bäckerei|backerei)\b", "Dining Out", "Cafe"),
    (r"\b(restaurant|ristorante|pizzeria|trattoria)\b", "Dining Out", "Restaurant"),
    (r"\b(aral|shell|esso|jet tankstelle|total ?energies|tankstelle)\b", "Car", "Fuel"),
    (r"\b(parkhaus|parking|parken|parkplatz|parkgarage|tiefgarage)\b", "Car", "Parking"),
    (
        r"\b(contipark|apcoa|easypark|paybyphone)\b",
        "Car",
        "Parking",
    ),
    (r"\b(apotheke|pharmacy)\b", "Health", "Pharmacy"),
    (r"\b(techniker krankenkasse|tk |aok|barmer|dak)\b", "Health", "Health Insurance"),
    (r"\b(miete|rent(?!-a)|hausverwaltung)\b", "Housing", "Rent"),
    (r"\b(stadtwerke|n-ergie|e\.on|eon |vattenfall|enbw|strom)\b", "Housing", "Electricity"),
    (r"\b(telekom|vodafone|o2|1&1|congstar)\b", "Housing", "Internet & Phone"),
    (r"\b(rundfunk|ard zdf|beitragsservice)\b", "Housing", "Broadcast Fee (GEZ)"),
    (r"\b(ikea|poco|xxxlutz|höffner)\b", "Housing", "Furniture"),
    (r"\b(trade republic|scalable|comdirect depot|etf|sparplan)\b", "Savings", "Investments"),
    (r"\b(zalando|h&m|c&a|primark|zara|about you)\b", "Shopping", "Clothing"),
    (r"\b(mediamarkt|media markt|saturn|apple\.com|cyberport)\b", "Shopping", "Electronics"),
    (r"\bamazon (media|instant video|prime|digital)\b|\bprime video\b", "Leisure", "Subscription"),
    (r"\b(amazon|amzn|ebay|otto|temu|aliexpress)\b", "Shopping", "Online Shopping"),
    (r"\b(netflix|spotify|disney|prime video|youtube premium|dazn|audible)\b", "Leisure", "Subscription"),
    (r"\b(kino|cinema|cinemaxx|uci)\b", "Leisure", "Cinema"),
    (r"\b(lufthansa|ryanair|eurowings|booking\.com|airbnb|hotel)\b", "Leisure", "Travel"),
    (r"\b(steam|playstation|nintendo|xbox)\b", "Leisure", "Games"),
    (r"\b(mcfit|fitx|urban sports|gym)\b", "Lifestyle", "Gym Membership"),
    (r"\b(friseur|hairdresser|barber)\b", "Lifestyle", "Hairdresser"),
    (
        r"\b(deutsche bahn(?! connect)|db vertrieb|bahn\.de|mvg|bvg|vgn|hvv|deutschlandticket)\b",
        "Mobility",
        "Public Transport",
    ),
    (r"\b(flixbus|uber|bolt|freenow|free now|taxi)\b", "Mobility", "Taxi"),
    (r"\b(tier|lime|voi|share now|miles)\b", "Mobility", "Shared Mobility"),
    (r"\b(gehalt|lohn|salary)\b", "Income", "Salary"),
    (r"\b(kindergeld|familienkasse)\b", "Income", "Child Benefit"),
    (r"\b(finanzamt)\b", "Government", "Taxes"),
    (r"\b(kontoführung|kontofuehrung|entgelt|gebühr)\b", "Banking", "Bank Fees"),
]

# Rupee accounts have their own list: German shop names such as Norma, Penny or Otto are also
# people's names, and in India a "hotel" is often a restaurant.
RULES_INR: list[tuple[str, str, str]] = [
    (r"\bwtax\.pd\b", "Government", "Taxes"),  # tax the bank withholds from NRO interest
    (r"\bint\.pd\b|\bint on sb ac\b|\binterest paid till\b", "Income", "Other Income"),  # bank interest
    (r"\bnfs cash wdl\b|\batm wdl\b", "Banking", "Cash"),
    (r"\b(dr card charges|amc pins charges)\b", "Banking", "Bank Fees"),
    # ICICI cuts shop names at 11 characters: only names that are still clear are listed
    (r"\b(clinic|hospital|eye cen\w*)\b", "Health", "Doctor"),
    (r"\badyar anand", "Dining Out", "Restaurant"),
    (r"\bmetro brand", "Shopping", "Clothing"),
    (r"\b(zepto|blinkit|bigbasket|instamart|jiomart|dmart)\b", "Groceries", "Supermarket"),
    (r"\b(swiggy|zomato)\b", "Dining Out", "Delivery"),
    (r"\b(uber|olacabs|ola cabs|ani technologies|rapido)\b", "Mobility", "Taxi"),
    (r"\b(irctc|redbus|indian railways)\b", "Mobility", "Public Transport"),
    (r"\b(makemytrip|goibibo|cleartrip|indigo airlines?)\b|\bair ?india", "Leisure", "Travel"),
    (r"\b(netflix|spotify|hotstar)\b", "Leisure", "Subscription"),
    (r"\b(bookmyshow|pvr)\b", "Leisure", "Cinema"),
    (r"\b(amazon|flipkart|meesho)\b", "Shopping", "Online Shopping"),
    (r"\b(myntra|ajio)\b", "Shopping", "Clothing"),
    (r"\b(zerodha|groww)\b", "Savings", "Investments"),
    (r"^sid-td\b", "Savings", "Savings Account"),  # Axis: into a fixed deposit
    (r"\bmalabar gol|\bjewell?er", "Shopping", "Other Shopping"),
    (r"\b(apollo pharmacy|pharmeasy|netmeds)\b", "Health", "Pharmacy"),
]


# Words the owner types as the note of a UPI payment ("cab", "dinner with Ravi"). A cab driver or a
# small shop is paid under a person's name that is new each time, so only the note can tell.
NOTES: list[tuple[str, str, str]] = [
    (r"\b(cab|taxi|auto(?!\s*pay)|rickshaw|uber|ola|rapido)\b", "Mobility", "Taxi"),
    (r"\b(bus|train|metro)\b", "Mobility", "Public Transport"),
    (r"\b(restaurant|food|breakfast|lunch|dinner)\b", "Dining Out", "Restaurant"),
    (r"\b(cafe|coffee|tea|chai|snacks?)\b", "Dining Out", "Cafe"),
    (r"\b(grocery|groceries|vegetables?|veggies|fruits?|milk)\b", "Groceries", "Supermarket"),
    (r"\b(medicines?|pharmacy)\b", "Health", "Pharmacy"),
    (r"\b(doctor|hospital)\b", "Health", "Doctor"),
    (r"\b(petrol|diesel|fuel)\b", "Car", "Fuel"),
    (r"\b(parking)\b", "Car", "Parking"),
    (r"\b(rent)\b", "Housing", "Rent"),
    (r"\b(movie|cinema)\b", "Leisure", "Cinema"),
    (r"\b(clothes|dress|saree)\b", "Shopping", "Clothing"),
    (r"\b(haircut|salon|parlour)\b", "Lifestyle", "Hairdresser"),
    (r"\b(recharge)\b", "Lifestyle", "Mobile"),
]


# The same for the purpose of a German transfer to a person.
NOTES_DE: list[tuple[str, str, str]] = [
    (r"\b(kaltmiete|warmmiete|miete|nebenkosten)\b", "Housing", "Rent"),
    (r"\b(restaurant|mittagessen|abendessen|essen|pizza)\b", "Dining Out", "Restaurant"),
    (r"\b(einkauf|einkäufe|lebensmittel)\b", "Groceries", "Supermarket"),
    (r"\b(urlaub|reise|hotel|ferienwohnung)\b", "Leisure", "Travel"),
    (r"\b(kino|kinokarten?)\b", "Leisure", "Cinema"),
    (r"\b(taxi)\b", "Mobility", "Taxi"),
    (r"\b(benzin|tanken|spritgeld)\b", "Car", "Fuel"),
    (r"\b(geschenk\w*|geburtstag\w*)\b", "Lifestyle", "Other Lifestyle"),
    (r"\b(nachhilfe|deutschkurs|sprachkurs)\b", "Lifestyle", "Education"),
]


# Words after a company's name in a transfer. The model never sees them, because they can name a person.
PURPOSE_PAID: list[tuple[str, str, str]] = [
    (r"\b(regale?|möbel\w*|kleiderschrank|sofa|matratze)\b", "Housing", "Furniture"),
    (r"\b(renovierung\w*|malerarbeiten)\b", "Housing", "Renovation"),
    (r"\b(hotel\w*|ferienwohnung)\b", "Leisure", "Travel"),
    (r"\b(nachhilfe|deutschkurs|sprachkurs)\b", "Lifestyle", "Education"),
]
# Money that comes in from a company. Here its name counts too: a tax office or a shop pays back.
PURPOSE_RECEIVED: list[tuple[str, str, str]] = [
    (r"\b(\w*erstattung|reisekosten\w*|fahrtkosten\w*|rückzahlung)\b", "Income", "Refunds"),
    (r"\b(amazon\w*|zalando\w*)\b", "Income", "Refunds"),
    (r"\b\w*finanzkasse\w*", "Government", "Taxes"),  # as for "Finanzamt" above
]


def _compile(table: list[tuple[str, str, str]]) -> list[tuple[re.Pattern[str], str, str]]:
    assert all(is_valid_category(m, s) for _, m, s in table), "rule outside the category table"
    return [(re.compile(p, re.I), m, s) for p, m, s in table]


_COMPILED = _compile(RULES)
_COMPILED_INR = _compile(RULES_INR)
_COMPILED_NOTES = _compile(NOTES)
_COMPILED_NOTES_DE = _compile(NOTES_DE)
_COMPILED_PAID = _compile(PURPOSE_PAID)
_COMPILED_RECEIVED = _compile(PURPOSE_RECEIVED)


def from_note(note: str, german: bool = False) -> tuple[str, str] | None:
    """Category from the owner's own payment note; with several known words the first one counts."""
    return _first(_COMPILED_NOTES_DE if german else _COMPILED_NOTES, note)


def from_purpose(words: str, received: bool) -> tuple[str, str] | None:
    """Category from the words a company transfer carries besides the company's name."""
    return _first(_COMPILED_RECEIVED if received else _COMPILED_PAID, words)


def _first(table: list[tuple[re.Pattern[str], str, str]], note: str) -> tuple[str, str] | None:
    hits = [(m.start(), main, sub) for p, main, sub in table if (m := p.search(note or ""))]
    return min(hits)[1:] if hits else None


def match(text: str, currency: str = "EUR") -> tuple[str, str] | None:
    for pattern, main, sub in _COMPILED_INR if currency == "INR" else _COMPILED:
        if pattern.search(text or ""):
            return main, sub
    return None
