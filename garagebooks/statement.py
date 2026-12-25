"""A bank or card statement as a CSV file, and which expense each line of it is.

Banks lay these out differently: with or without a heading row, separated by commas, tabs or semicolons, one signed
amount or a debit and a credit column, sometimes a running balance. A line is matched to an expense of exactly its
amount dated within a few days, because a card payment reaches the account days after it is made."""

import csv
import re
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal

from .acar import decode

MATCH_DAYS = 3                  # a payment can take this long to reach the account
NEAR_DAYS = 14                  # further than that, the same amount is only worth a look
NEAR_AMOUNT = Decimal("1.00")   # as is an amount this close, within MATCH_DAYS

CARRIED_LENGTH = 200            # of a description sent back with the preview
DATE_FORMATS = ("%d/%m/%Y", "%d/%m/%y", "%Y-%m-%d", "%d-%m-%Y", "%d %b %Y", "%d %b %y")
# A sum of money has its cents or its dollar sign: a bare number is a card or reference number.
MONEY = re.compile(r"[+-]?\s?\$?\s?[+-]?(\d{1,3}(,\d{3})+|\d+)(\.\d{2})|[+-]?\s?\$\s?[+-]?\d[\d,]*(\.\d{1,2})?")
CHARGING = re.compile(r"charg|tesla|supercharg|chargefox|evie\b", re.I)
GIFT_CARD = re.compile(r"gift\s?card", re.I)
FUEL_WORDS = re.compile(r"fuel|petrol|diesel|unleaded|service station", re.I)


class NotAStatement(ValueError):
    """The file holds no line with a date, an amount and a description."""


@dataclass
class Line:
    date: date
    spent: Decimal          # money out; money in is negative
    description: str
    category: str = ""      # the bank's own, where the file has one


@dataclass
class Statement:
    lines: list             # oldest first
    unreadable: int


def _date(cell):
    for pattern in DATE_FORMATS:
        try:
            return datetime.strptime(cell.strip(), pattern).date()
        except ValueError:
            continue
    return None


def _money(cell):
    text = cell.strip()
    if not MONEY.fullmatch(text):
        return None
    value = Decimal(re.sub(r"[^\d.]", "", text))
    return -value if "-" in text else value


def _delimiter(text):
    head = "\n".join(text.splitlines()[:20])
    return max(",\t;", key=head.count)


def _columns(row):
    """{name: index} from a heading row, or {} when `row` is no heading."""
    names = [cell.strip().lower() for cell in row]
    if any(_date(n) or _money(n) is not None for n in names):
        return {}
    wanted = {"date": ("date",), "amount": ("amount",), "debit": ("debit",), "credit": ("credit",),
              "description": ("description", "merchant", "narrative", "details", "payee"), "category": ("category",)}
    found = {key: next((i for i, name in enumerate(names) if any(w in name for w in words)), None)
             for key, words in wanted.items()}
    found = {key: i for key, i in found.items() if i is not None}
    return found if "date" in found else {}


def _cell(row, index):
    return row[index].strip() if index is not None and index < len(row) else ""


def _headed(row, columns):
    """(date, signed amount, description, category) by the heading's columns; an unknown part is None or ''."""
    amount = _money(_cell(row, columns.get("amount")))
    if amount is None:
        debit, credit = (_money(_cell(row, columns.get(k))) for k in ("debit", "credit"))
        amount = -abs(debit) if debit is not None else abs(credit) if credit is not None else None
    return (_date(_cell(row, columns.get("date"))), amount, _cell(row, columns.get("description")),
            _cell(row, columns.get("category")))


def _headerless(row):
    """The same, by what each cell looks like: the first date, the first sum (a balance comes after it) and the other
    words, the longest of which is the description."""
    cells = [c.strip() for c in row]
    day = next((d for d in map(_date, cells) if d), None)
    amount = next((m for m in map(_money, cells) if m is not None), None)
    words = [c for c in cells if c and not _date(c) and _money(c) is None and re.search("[A-Za-z]", c)]
    description = max(words, key=len, default="")
    category = next((w for w in words if w != description), "")
    return day, amount, description, category


def carried(lines):
    """The lines as a small file of their own, for a form to send back: parse() with a tab reads it."""
    rows = [("date", "amount", "description", "category")]
    rows += [(line.date.isoformat(), f"{-line.spent:.2f}", line.description, line.category) for line in lines]
    return "\n".join("\t".join(" ".join(cell.split())[:CARRIED_LENGTH].replace('"', "'") for cell in row) for row in rows)


def parse(data, delimiter=None):
    """The statement's lines. Money out is positive: a file whose amounts carry no minus sign is all money out."""
    text = decode(data)
    try:
        reader = csv.reader(text.splitlines(), delimiter=delimiter or _delimiter(text))
        table = [row for row in reader if any(c.strip() for c in row)]
    except csv.Error as exc:
        raise NotAStatement("That isn't a CSV file.") from exc
    columns = _columns(table[0]) if table else {}
    found, unreadable = [], 0
    for row in table[1:] if columns else table:
        day, amount, description, category = _headed(row, columns) if columns else _headerless(row)
        if day is None or amount is None or not description:
            unreadable += 1
        else:
            found.append((day, amount, description, category))
    if not found:
        raise NotAStatement("That file has no lines I can read: I couldn't find a date, an amount and a description.")
    sign = -1 if any(amount < 0 for _, amount, _, _ in found) else 1
    lines = [Line(day, amount * sign, description, category) for day, amount, description, category in found]
    return Statement(sorted(lines, key=lambda line: line.date), unreadable)


def kind(line, brand):
    """What a line is: 'fuel', or why it can't be a fill-up ('money_in', 'gift_card', 'charging'), or 'other'.
    `brand` says the description names a fuel retailer."""
    if line.spent <= 0:
        return "money_in"
    if GIFT_CARD.search(line.description):
        return "gift_card"
    if CHARGING.search(line.description):
        return "charging"
    if "fuel" in line.category.lower() or brand or FUEL_WORDS.search(line.description):
        return "fuel"
    return "other"


def match(lines, expenses, fuel_kinds):
    """{line index: expense} for the lines that are an expense already, each expense used once: the closest dates
    first, and for a fuel line a fill-up before anything else of that amount. `expenses` are dicts with `day`,
    `amount` and `has_litres`; `fuel_kinds` is kind() for each line."""
    pairs = []
    for n, line in enumerate(lines):
        for i, expense in enumerate(expenses):
            late = (line.date - expense["day"]).days
            if expense["amount"] == line.spent and abs(late) <= MATCH_DAYS:
                unlike = fuel_kinds[n] == "fuel" and not expense["has_litres"]
                pairs.append((unlike, abs(late), late < 0, n, i))
    found, used = {}, set()
    for *_, n, i in sorted(pairs):
        if n not in found and i not in used:
            found[n] = expenses[i]
            used.add(i)
    return found


def near(line, expenses, matched):
    """The unused fill-up that might be this line, or None. First one of its amount but days out, or of nearly its
    amount; failing that any within MATCH_DAYS, as the rest of one part paid another way (a gift card) is."""
    used = {e["id"] for e in matched.values()}
    found = []
    for expense in expenses:
        days, out = abs((line.date - expense["day"]).days), abs(line.spent - expense["amount"])
        alike = (out == 0 and days <= NEAR_DAYS) or (out <= NEAR_AMOUNT and days <= MATCH_DAYS)
        if expense["has_litres"] and expense["id"] not in used and (alike or days <= MATCH_DAYS):
            found.append((not alike, days, expense["id"], expense))
    return min(found, key=lambda f: f[:3])[3] if found else None


SKIP_WORDS = {"aus", "au", "visa", "aud", "atm", "card", "pty", "ltd", "star", "mart", "service", "station", "servo"}
SUBURB_WORDS = 3


def place_from(description, rest):
    """Where a payment was, as the suburb: in brackets ("BP (Exampleton)"), else the words that follow the retailer
    ("7-eleven 1234 Exampleton"), whose `rest` is the description less the names the vendor list knows, up to the
    first store number or terminal text. '' when none."""
    _, bracketed = suburb(description)
    if bracketed:
        return bracketed
    taken = []
    for word in rest.split():
        if any(c.isdigit() for c in word):
            if taken:
                break
            continue                      # a store number before the suburb
        if word in SKIP_WORDS:
            if taken:
                break
            continue
        taken.append(word)
    return " ".join(taken[:SUBURB_WORDS]).title()


def suburb(description):
    """The place a description ends with in brackets: "BP (Exampleton)" -> ("BP", "Exampleton")."""
    found = re.fullmatch(r"(.*?)\s*\(([^()]+)\)\s*", description)
    return (found.group(1), found.group(2)) if found else (description, "")
