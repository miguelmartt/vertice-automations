"""Expense logger: "12 lunch" becomes a row in the Expenses tab; /month (or /mes) sums a month by category.

Tab layout, first row as header: Date | Amount | Currency | Category | Note (columns A to E).
"""

import re
from collections import namedtuple
from datetime import date, timedelta

from undo import Undo

CURRENCIES = {"€": "€", "eur": "€", "euro": "€", "euros": "€", "£": "£", "gbp": "£",
              **dict.fromkeys(("$", "us$", "usd", "dollar", "dollars", "dólar", "dólares", "dolar", "dolares"), "$")}
MARKS = "[.,'’´`]"  # what separates decimals or thousands: 1'50 is as good as 1,50
DATE = r"\d\d?\.\d\d?\.(?:\d\d){1,2}\b"  # 24.12.2026
IN_CENTS = r"\s*(?:c[ée]ntimos?|cts|cents?)(?!\w)"
ONLY_CENTS = re.compile(rf"(?<![\w.,'’´`])(\d{{1,3}}){IN_CENTS}", re.I)  # 50 cents
MONTHS = {"ene": 1, "jan": 1, "feb": 2, "mar": 3, "abr": 4, "apr": 4, "may": 5, "jun": 6, "jul": 7, "ago": 8,
          "aug": 8, "sep": 9, "set": 9, "oct": 10, "nov": 11, "dic": 12, "dec": 12}
LAST_MONTH = ("last", "previous", "anterior", "pasado")
SHEETS_DAY_0 = date(1899, 12, 30)  # what Sheets counts the days of a real date from

Expense = namedtuple("Expense", "date amount currency category note")


def number(text):
    """12,5 and 12.50 -> 12.5; 1.200 and 1,200 -> 1200; 1.234,56 and 1,234.56 -> 1234.56.

    Three digits after the only kind of separator are thousands: no price has three decimals. None for
    what is not an amount, like a date.
    """
    *whole, last = re.split(MARKS, text)
    marks = re.findall(MARKS, text)
    if not whole:
        return float(last)
    if len(set(marks)) == 1 and len(last) == 3 and len(whole[0]) <= 3 and not whole[0].startswith("0"):
        whole, last = [*whole, last], "0"  # there are no decimals
    elif len(marks) > 1 and (marks[-1] == marks[0] or len(set(marks[:-1])) > 1):
        return None
    if len(whole) > 1 and (len(whole[0]) > 3 or any(len(group) != 3 for group in whole[1:])):
        return None
    return float("".join(whole) + "." + last)


def currency_names(own):
    """{what people write, in lowercase: the name it is saved with}. One name for each currency, and for the one of
    the settings, the one it has there: with EXPENSE_CURRENCY=EUR, "12€" is saved as EUR."""
    symbol = CURRENCIES.get(own.lower(), own)
    return {own.lower(): own, **{name: own if its == symbol else its for name, its in CURRENCIES.items()}}


def find_amount(text, currency):
    """(amount, currency, the rest of the text) of the amount in a text: the first number with a currency next to
    it or, if there is none, the first number, in the given currency. None if there are no numbers, or if it
    can't be told which one it is."""
    names = currency_names(currency)
    any_name = "|".join(re.escape(name) for name in sorted(names, key=len, reverse=True))
    # Not an amount: a number stuck to a letter (2x1, 1,5L, A12), a percentage, a time (21:30), a date (2/12) and
    # what a kilo or a litre costs (1,459€/l). After a symbol there can be a letter: 12€taxi.
    pattern = re.compile(rf"(?<![\w.,])(?<!\d[:/])(?:({any_name})\s*)?(?!{DATE})(\d+(?:{MARKS}\d+)*)"
                         rf"(?!{MARKS}\d|[:/]\d|\s*%|\s*(?:{any_name})\s*/\s*(?:kg|l|kilo|litro|litre|liter)\b)"
                         rf"(?:\s*({any_name})(?:(?<!\w)|(?!\w))|(?!\w))", re.I)
    text, found = re.sub(r"(?<=\d)([€$£])(\d\d)(?!\w)", r",\2\1", text), []  # 1€50
    text = re.sub(rf"({MARKS}\d\d?){IN_CENTS}", r"\1", text, flags=re.I)  # 0,50 céntimos: they are not cents
    # 3 euros con 20 céntimos, 3€ 20 cts, 3 con 20 céntimos
    text = re.sub(rf"(\d)\s*(?:({any_name})\s*(?:(?:y|con|and)\s+)?|(?:y|con|and)\s+)(\d\d?){IN_CENTS}",
                  lambda m: f"{m[1]}'{int(m[3]):02d}{m[2] or ''}", text, flags=re.I)
    if not any(match[1] or match[3] for match in pattern.finditer(text)):  # in "50 Cent concert 80€", it is a name
        text = ONLY_CENTS.sub(lambda m: f"{int(m[1]) / 100:.2f}{currency}", text, count=1)
    for match in pattern.finditer(text):
        before, digits, after = match.groups()
        amount = number(digits)
        if amount is not None:
            found.append((match, amount, names[(after or before).lower()] if after or before else None))
    if not found:
        return None
    match, amount, its_currency = next((f for f in found if f[2]), found[0])
    before, after = text[:match.start()], text[match.end():]
    # In "1 200 €", 200 would be wrong, and in "iPhone 15 900€" so would 15900. Without a currency, the amount of
    # "5 100 montaditos" is 5, but there is no such thing as 000 of something.
    if (match[3] and re.match(r"\d{3}(?!\d)", match[2]) and re.search(r"(?<![\w.,:/-])\d{1,3}\s$", before)
            or not match[3] and re.fullmatch(r"\d{1,3}", match[2])
            and re.match(r"\s\d{3}(?!\w)" if match[1] else r"\s0\d\d(?!\w)", after)):
        return None
    return amount, its_currency or currency, before + " " + after


def parse(text, day, currency, uncategorized):
    """"12 lunch", "12€ lunch", "lunch 12,50", "2 coffees 3€"... -> Expense, or None if there is no amount.

    Whatever is not the amount is the note, and its first word (lowercase, not a number) the category.
    day is the date to log (YYYY-MM-DD), currency the one used when the message names none.
    """
    found = find_amount(text, currency)
    if not found:
        return None
    amount, currency, rest = found
    words = rest.strip(" -–:,;\n").split()
    names = [word.strip(".,;:!?¡¿()\"'«»") for word in words]
    category = next((name for name in names if name[:1].isalpha()), names[0] if names else "").lower()
    return Expense(day, amount, currency, category or uncategorized, " ".join(words) or uncategorized)


def show(amount):
    """12.0 -> "12", 12.5 -> "12.5"."""
    return f"{amount:.2f}".rstrip("0").rstrip(".")


def _cell(row, i):
    return str(row[i]).strip() if i < len(row) else ""  # Sheets leaves out empty cells at the end


def _month(row):
    """YYYY-MM of a row. The bot writes the date as text; one typed by hand is a real date, a number for Sheets."""
    if row and isinstance(row[0], (int, float)) and 0 < row[0] < 200000:
        return (SHEETS_DAY_0 + timedelta(days=int(row[0]))).strftime("%Y-%m")
    return _cell(row, 0)[:7]


def _amount(row, currency):
    """(amount or None, currency) of a row, whoever wrote it. None if there is anything else in the cell: adding up
    the 200 of "1 200 €" would be worse than saying that it can't be read."""
    value, named = row[1] if len(row) > 1 else "", _cell(row, 2)
    named = currency_names(currency).get(named.lower(), named)
    if isinstance(value, (int, float)):
        return float(value), named or currency
    found = find_amount(value.strip().lstrip("-"), named or currency)
    if not found or found[2].strip():
        return None, named or currency
    return -found[0] if value.strip().startswith("-") else found[0], named or found[1]


def month_summary(rows, month, t, currency):
    """Total and per-category sums of the rows of a month (YYYY-MM), each currency on its own.

    The header row never matches, so it does not need to be skipped.
    """
    mine = [row for row in rows if _month(row) == month]
    if not mine:
        return t("month_empty", month=month)
    found, unreadable = {}, 0  # {currency: {category: [amounts]}}
    for row in mine:
        amount, its_currency = _amount(row, currency)
        if amount is None:
            unreadable += 1
            continue
        found.setdefault(its_currency, {}).setdefault(_cell(row, 3) or t("other_category"), []).append(amount)
    text = t("month_title", month=month)
    for its_currency, categories in sorted(found.items(), key=lambda c: -sum(map(len, c[1].values()))):
        sums = sorted(((sum(amounts), name) for name, amounts in categories.items()), key=lambda s: -s[0])
        text += "\n" + t("month_total", total=f"{sum(s for s, _ in sums):.2f}", currency=its_currency,
                         count=sum(map(len, categories.values()))) + "\n\n"
        text += "\n".join(f"• {name}: {total:.2f}{its_currency}" for total, name in sums) + "\n"
    if unreadable:
        text += "\n" + t("month_unreadable", count=unreadable)
    return text.rstrip("\n")


def which_month(text, today):
    """What comes after /month, as YYYY-MM: nothing (this month), "last", 11, november, 2025-11 or 11/2025.
    Without a year, the latest one. None if it is not a month."""
    text = re.sub(r"\s+(?:del?|of)\s+|\s+", " ", text.strip().lower())
    if not text:
        return today.strftime("%Y-%m")
    if text in LAST_MONTH:
        return (today.replace(day=1) - timedelta(days=1)).strftime("%Y-%m")
    match = re.fullmatch(r"(?:(\d{4})[-/. ])?(\d{1,2}|[a-z]+)(?:[-/. ](\d{4}))?", text)
    if not match:
        return None
    before, name, after = match.groups()
    month = int(name) if name.isdigit() else MONTHS.get(name[:3], 0)
    if not 1 <= month <= 12:
        return None
    year = int(before or after or (today.year if month <= today.month else today.year - 1))
    return f"{year}-{month:02d}"


class Expenses:
    def __init__(self, sheets, sheet, t, now, currency="€", undo=None):
        self.sheets = sheets
        self.sheet = sheet
        self.t = t
        self.now = now
        self.currency = currency
        self.undo = undo or Undo(sheets, t)

    def log(self, text):
        """Saves the expense and returns the confirmation, or None if the text has no amount."""
        expense = parse(text, self.now().strftime("%Y-%m-%d"), self.currency, self.t("uncategorized"))
        if expense is None:
            return None
        what = f"{show(expense.amount)}{expense.currency} · {expense.note}"
        self.undo.append(self.sheet, list(expense), what)
        return self.t("expense_saved", what=what)

    def month(self, which=""):
        month = which_month(which, self.now())
        if month is None:
            return self.t("month_unknown")
        return month_summary(self.sheets.rows(self.sheet), month, self.t, self.currency)
