import os
import sys
import unittest
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "app"))

from expenses import Expenses, month_summary, number, parse, show, which_month  # noqa: E402
from google import GoogleError  # noqa: E402
from messages import Messages  # noqa: E402
from undo import KEEP, Undo  # noqa: E402

DAY = "2026-10-30"
NOW = datetime(2026, 10, 30, 23, 30, tzinfo=timezone(timedelta(hours=1)))


def amount(text, currency="€"):
    expense = parse(text, DAY, currency, "(uncategorized)")
    return (expense.amount, expense.currency, expense.category, expense.note)


class FakeSheets:
    def __init__(self, rows=()):
        self.appended = []
        self._rows = list(rows)

    def append(self, sheet, row):
        self.appended.append((sheet, list(row)))
        return f"{sheet}!A{len(self.appended)}:E{len(self.appended)}"

    def rows(self, sheet):
        return self._rows

    def read(self, where):
        """As Sheets gives it: without the empty cells at the end, and no row if they are all empty."""
        row = list(self._row(where))
        while row and row[-1] == "":
            row.pop()
        return [row] if row else []

    def clear(self, where):
        self._row(where).clear()

    def _row(self, where):
        return self.appended[int(where.rsplit("E", 1)[1]) - 1][1]


class ParseTest(unittest.TestCase):
    def test_the_examples_of_the_old_workflow(self):
        self.assertEqual(amount("12 lunch"), (12.0, "€", "lunch", "lunch"))
        self.assertEqual(amount("12€ lunch"), (12.0, "€", "lunch", "lunch"))
        self.assertEqual(amount("lunch 12,50"), (12.5, "€", "lunch", "lunch"))

    def test_currency_words_and_symbols(self):
        self.assertEqual(amount("12 euros comida"), (12.0, "€", "comida", "comida"))
        self.assertEqual(amount("12 EUR comida"), (12.0, "€", "comida", "comida"))
        self.assertEqual(amount("15 usd taxi"), (15.0, "$", "taxi", "taxi"))
        self.assertEqual(amount("taxi 15$"), (15.0, "$", "taxi", "taxi"))
        self.assertEqual(amount("$12.5 taxi"), (12.5, "$", "taxi", "taxi"))
        self.assertEqual(amount("12$taxi"), (12.0, "$", "taxi", "taxi"))
        self.assertEqual(amount("3€2 cafés"), (3.0, "€", "cafés", "2 cafés"))

    def test_a_word_that_starts_like_a_currency_is_not_one(self):
        self.assertEqual(amount("12 eurovision tickets"), (12.0, "€", "eurovision", "eurovision tickets"))

    def test_default_currency(self):
        self.assertEqual(amount("12 lunch", currency="$"), (12.0, "$", "lunch", "lunch"))
        self.assertEqual(amount("12 kr lunch", currency="kr"), (12.0, "kr", "lunch", "lunch"))
        for text in ("12 lunch", "12€ lunch", "12 eur lunch", "12 euros lunch"):
            self.assertEqual(amount(text, currency="EUR"), (12.0, "EUR", "lunch", "lunch"))
        self.assertEqual(amount("$12 lunch", currency="EUR")[1], "$")
        self.assertEqual(amount("£12 lunch"), (12.0, "£", "lunch", "lunch"))

    def test_thousands_and_decimals(self):
        for text, expected in (("12", 12), ("12,5", 12.5), ("12.50", 12.5), ("1.200", 1200), ("1,200", 1200),
                               ("12.345", 12345), ("1.234,56", 1234.56), ("1,234.56", 1234.56),
                               ("1.234.567", 1234567), ("1.234.567,8", 1234567.8), ("0.500", 0.5), ("0,125", 0.125),
                               ("1234.567", 1234.567), ("24.12.2026", None), ("1,2,3", None), ("1.23,456.7", None),
                               ("12.34,5", None)):
            self.assertEqual(number(text), expected, text)
        self.assertEqual(amount("alquiler 1.200 €"), (1200.0, "€", "alquiler", "alquiler"))

    def test_other_ways_to_write_the_cents(self):
        for text in ("1'50 café", "1’50€ café", "café 1´50 €", "1`50 café", "1€50 café", "café €1'50", "1,50€café"):
            self.assertEqual(amount(text), (1.5, "€", "café", "café"), text)
        self.assertEqual(amount("alquiler 1'200,50 €"), (1200.5, "€", "alquiler", "alquiler"))
        self.assertEqual(amount("5 o'clock tea 4€"), (4.0, "€", "o'clock", "5 o'clock tea"))

    def test_the_number_with_a_currency_is_the_amount(self):
        self.assertEqual(amount("2 cafés 3,50€"), (3.5, "€", "cafés", "2 cafés"))
        self.assertEqual(amount("cena 24.12.2026 a las 21:30 45 euros"),
                         (45.0, "€", "cena", "cena 24.12.2026 a las 21:30"))
        self.assertEqual(amount("2 entradas 24.12.2026 €18,50"), (18.5, "€", "entradas", "2 entradas 24.12.2026"))

    def test_a_number_stuck_to_a_word_is_not_the_amount(self):
        self.assertEqual(amount("2x1 pizza 12"), (12.0, "€", "pizza", "2x1 pizza"))
        self.assertEqual(amount("3kg naranjas 5"), (5.0, "€", "naranjas", "3kg naranjas"))
        self.assertIsNone(parse("A12", DAY, "€", "-"))
        for text, expected in (("0,5kg gambas 12,30", 12.3), ("aceite 1.5L 8", 8), ("jamón 1.200g 24", 24),
                               ("cena 21.30h 45", 45), ("v1.2 app 3", 3)):
            self.assertEqual(amount(text)[0], expected, text)
        self.assertIsNone(parse("1,5kg naranjas", DAY, "€", "-"))

    def test_other_numbers_that_are_not_the_amount(self):
        for text, expected in (("IVA 21% 30", 30), ("algodón 100 % 15", 15), ("cena 21:30 45", 45), ("Lidl 2/12 23,40", 23.4),
                               ("1/2 kilo gambas 9", 9), ("gasolina 1,459€/l 60€", 60), ("naranjas 1,20 €/kg 3", 3),
                               ("gimnasio 30€/mes", 30), ("factura 2026/001 121€", 121), ("cena: 30", 30), ("cena:30", 30)):
            self.assertEqual(amount(text)[0], expected, text)
        for text in ("21:30", "gasolina 1,459€/l"):
            self.assertIsNone(parse(text, DAY, "€", "-"), text)

    def test_an_amount_with_a_space_inside_is_not_guessed(self):
        for text in ("1 200 € alquiler", "coche 10 000€", "alquiler 1\xa0200,50\xa0€", "€1 200 rent", "iPhone 15 900€",
                     "1 000 alquiler", "coche 10 000", "1 050,50 sofá"):
            self.assertIsNone(parse(text, DAY, "€", "-"), text)
        for text, expected in (("5 100 montaditos", 5), ("12€ 500 folios", 12), ("2 entradas 120€", 120), ("10 1200€ sofás", 1200),
                               ("€12 500g café", 12), ("€3 250g mantequilla", 3),
                               ("a las 21:30 100€ cena", 100), ("3,5 120€ zapatos", 120)):
            self.assertEqual(amount(text)[0], expected, text)

    def test_dollars_and_cents(self):
        for text in ("US$12 taxi", "taxi 12 US$", "12 dólares taxi", "12 dolares taxi", "12 dollars taxi"):
            self.assertEqual(amount(text), (12.0, "$", "taxi", "taxi"), text)
        for text in ("50 céntimos chicle", "50 centimos chicle", "chicle 50 cts", "50 cents chicle", "chicle 50cts"):
            self.assertEqual(amount(text), (0.5, "€", "chicle", "chicle"), text)
        self.assertEqual(amount("2 cafés 90 cts", currency="EUR"), (0.9, "EUR", "cafés", "2 cafés"))
        for text, expected in (("5 céntimos", 0.05), ("100 céntimos", 1), ("0'50 cts pan", 0.5), ("1'50 cts café", 1.5),
                               ("80 CT scan", 80)):
            self.assertEqual(amount(text)[0], expected, text)
        self.assertEqual(amount("0,50 céntimos pan"), (0.5, "€", "pan", "pan"))

    def test_euros_and_cents(self):
        for text in ("3 euros con 20 céntimos pan", "3 euros y 20 céntimos pan", "3 euros 20 cts pan", "pan 3€ 20 cts",
                     "pan 3€ y 20cts", "3 con 20 céntimos pan", "€3 and 20 cents pan"):
            self.assertEqual(amount(text), (3.2, "€", "pan", "pan"), text)
        self.assertEqual(amount("2 dollars 5 cents gum"), (2.05, "$", "gum", "gum"))
        self.assertEqual(amount("alquiler 1.200 euros con 50 céntimos")[0], 1200.5)
        # The cents of something else, or a name
        self.assertEqual(amount("pan 1€ chicle 20 céntimos"), (1.0, "€", "pan", "pan chicle 20 céntimos"))
        self.assertEqual(amount("50 céntimos pan 20 céntimos chicle"), (0.5, "€", "pan", "pan 20 céntimos chicle"))
        self.assertEqual(amount("2 entradas 50 Cent 80€"), (80.0, "€", "entradas", "2 entradas 50 Cent"))

    def test_separators_around_the_note(self):
        self.assertEqual(amount("-12 - lunch,"), (12.0, "€", "lunch", "lunch"))
        self.assertEqual(amount("🍕 12"), (12.0, "€", "🍕", "🍕"))

    def test_category_is_the_first_word_lowercase(self):
        self.assertEqual(amount("Groceries, weekly shop 54.20"),
                         (54.2, "€", "groceries", "Groceries, weekly shop"))

    def test_no_description(self):
        self.assertEqual(amount("12"), (12.0, "€", "(uncategorized)", "(uncategorized)"))

    def test_no_amount(self):
        self.assertIsNone(parse("lunch", DAY, "€", "-"))
        self.assertIsNone(parse("", DAY, "€", "-"))

    def test_the_date_is_kept(self):
        self.assertEqual(parse("12 lunch", DAY, "€", "-").date, DAY)

    def test_show(self):
        self.assertEqual(show(12.0), "12")
        self.assertEqual(show(12.5), "12.5")
        self.assertEqual(show(12.25), "12.25")


class MonthSummaryTest(unittest.TestCase):
    ROWS = [
        ["Date", "Amount", "Currency", "Category", "Note"],
        ["2026-09-30", 100, "€", "rent", "rent"],
        ["2026-10-01", 12.5, "€", "lunch", "lunch"],
        ["2026-10-02", "7,50", "€", "taxi", "taxi"],
        ["2026-10-03", 20, "€", "lunch", "lunch with friends"],
        ["2026-10-04", 3],  # Sheets leaves out empty cells at the end
    ]

    def test_totals_by_category_sorted(self):
        text = month_summary(self.ROWS, "2026-10", Messages("es"), "€")
        self.assertEqual(text, "📊 Gastos de 2026-10\nTotal: 43.00€ en 4 apuntes\n\n"
                               "• lunch: 32.50€\n• taxi: 7.50€\n• (otros): 3.00€")

    def test_empty_month(self):
        self.assertEqual(month_summary(self.ROWS, "2026-11", Messages("en"), "€"), "📊 2026-11: no expenses logged.")

    def test_each_currency_on_its_own(self):
        rows = [*self.ROWS, ["2026-10-05", 15, "$", "taxi", "taxi"]]
        self.assertEqual(month_summary(rows, "2026-10", Messages("en"), "€"),
                         "📊 Expenses for 2026-10\nTotal: 43.00€ in 4 entries\n\n"
                         "• lunch: 32.50€\n• taxi: 7.50€\n• (other): 3.00€\n\n"
                         "Total: 15.00$ in 1 entries\n\n• taxi: 15.00$")

    def test_a_currency_with_several_names_is_one(self):
        rows = [["2026-10-01", 1, "€", "x"], ["2026-10-01", 2, "EUR", "x"], ["2026-10-01", "4 euros", "", "x"],
                ["2026-10-01", 8, "", "x"], ["2026-10-01", 16, "usd", "x"], ["2026-10-01", 32, "$", "x"]]
        for own in ("€", "EUR"):
            text = month_summary(rows, "2026-10", Messages("en"), own)
            self.assertIn(f"Total: 15.00{own} in 4 entries", text)
            self.assertIn("Total: 48.00$ in 2 entries", text)

    def test_rows_typed_by_hand(self):
        rows = [
            [46325, "1.200,50 €", "", "rent"],  # a real date of the spreadsheet (2026-10-30), and text as amount
            [46325.75, "$5", "", "taxi"],
            ["2026-10-30", "-20", "€", "rent"],  # a refund
            ["2026-10-30", "about ten", "€", "rent"],
            ["2026-10-30", "1 200,00 €", "", "rent"],  # neither 1 nor 200
            ["2026-10-30"],
            [46327, 7, "€", "rent"],  # 2026-11-01
        ]
        self.assertEqual(month_summary(rows, "2026-10", Messages("en"), "€"),
                         "📊 Expenses for 2026-10\nTotal: 1180.50€ in 2 entries\n\n• rent: 1180.50€\n\n"
                         "Total: 5.00$ in 1 entries\n\n• taxi: 5.00$\n\n"
                         "⚠️ 3 more with an amount I can't read, not added.")

    def test_which_month(self):
        for text, expected in (("", "2026-10"), ("10", "2026-10"), ("3", "2026-03"), ("11", "2025-11"),
                               ("noviembre", "2025-11"), ("Sept", "2026-09"), ("last", "2026-09"),
                               ("2025-02", "2025-02"), ("2/2025", "2025-02"), ("febrero de 2025", "2025-02"),
                               ("feb  2025", "2025-02"), ("13", None), ("0", None), ("lunch", None), ("2025", None)):
            self.assertEqual(which_month(text, NOW), expected, text)
        self.assertEqual(which_month("anterior", NOW.replace(month=1)), "2025-12")


class ExpensesTest(unittest.TestCase):
    def test_log_appends_the_row_in_column_order(self):
        sheets = FakeSheets()
        reply = Expenses(sheets, "Expenses", Messages("es"), lambda: NOW).log("12,50€ comida en el centro")
        self.assertEqual(sheets.appended, [("Expenses", ["2026-10-30", 12.5, "€", "comida", "comida en el centro"])])
        self.assertEqual(reply, "💸 Registrado: 12.5€ · comida en el centro")

    def test_log_without_amount_saves_nothing(self):
        sheets = FakeSheets()
        self.assertIsNone(Expenses(sheets, "Expenses", Messages(), lambda: NOW).log("lunch"))
        self.assertEqual(sheets.appended, [])

    def test_month_uses_the_local_month(self):
        sheets = FakeSheets([["2026-10-30", 5, "$", "coffee", "coffee"]])
        text = Expenses(sheets, "Expenses", Messages(), lambda: NOW, currency="$").month()
        self.assertTrue(text.startswith("📊 Expenses for 2026-10\nTotal: 5.00$ in 1 entries"))

    def test_another_month(self):
        sheets = FakeSheets([["2025-11-02", 5, "€", "coffee", "coffee"]])
        expenses = Expenses(sheets, "Expenses", Messages(), lambda: NOW)
        self.assertIn("Total: 5.00€", expenses.month("11"))
        self.assertIn("Which month?", expenses.month("lunch"))


class UndoTest(unittest.TestCase):
    def setUp(self):
        self.sheets, self.store = FakeSheets(), {}
        self.store_set = self.store.__setitem__

    def make(self):
        store = type("Store", (), {"get": self.store.get, "set": lambda _, key, value: self.store_set(key, value)})()
        undo = Undo(self.sheets, Messages(), store)
        return undo, Expenses(self.sheets, "Expenses", Messages(), lambda: NOW, undo=undo)

    def test_deletes_the_last_ones_also_after_a_restart(self):
        _, expenses = self.make()
        expenses.log("12 lunch")
        expenses.log("3,50 coffee")
        undo, _ = self.make()
        self.assertEqual(undo.undo(), "🗑️ Deleted: 3.5€ · coffee")
        self.assertEqual(undo.undo(), "🗑️ Deleted: 12€ · lunch")
        self.assertEqual(self.sheets.appended, [("Expenses", []), ("Expenses", [])])
        self.assertEqual(undo.undo(), "There is nothing to undo.")

    def test_a_row_that_has_changed_stays(self):
        undo, expenses = self.make()
        expenses.log("12 lunch")
        self.sheets.appended[0][1][1] = 13
        self.assertIn("its row has changed since: 12€ · lunch", undo.undo())
        self.assertEqual(self.sheets.appended[0][1][1], 13)
        self.assertEqual(undo.undo(), "There is nothing to undo.")

    def test_one_that_google_did_not_confirm(self):
        """/undo must not delete the one before, as if it were the last."""
        undo, expenses = self.make()
        expenses.log("30 fuel")
        append = self.sheets.append

        def lost(sheet, row):
            append(sheet, row)
            raise GoogleError("sheets.googleapis.com: timed out", temporary=True, maybe=True)

        def refused(sheet, row):
            raise GoogleError("sheets.googleapis.com: HTTP 403 no", 403)

        self.sheets.append = lost
        with self.assertRaises(GoogleError):
            expenses.log("12 lunch")
        self.sheets.append = refused
        with self.assertRaises(GoogleError):
            expenses.log("5 coffee")
        self.assertIn("so I don't know where it is: 12€ · lunch", undo.undo())
        self.assertEqual([row[1:2] for _, row in self.sheets.appended], [[30.0], [12.0]])
        self.assertEqual(undo.undo(), "🗑️ Deleted: 30€ · fuel")
        self.sheets.append = lambda sheet, row: None  # Google answers, but without the place
        expenses.log("1 bread")
        self.assertIn("so I don't know where it is: 1€ · bread", undo.undo())

    def test_only_a_few_are_kept(self):
        undo, expenses = self.make()
        for _ in range(KEEP + 5):
            expenses.log("1 coffee")
        self.assertEqual(len(self.store["undo"]), KEEP)

    def test_a_full_disk_does_not_hide_that_it_was_saved(self):
        undo, expenses = self.make()

        def full(key, value):
            raise OSError(28, "No space left on device")

        self.store_set = full
        with self.assertLogs("undo", "ERROR"):
            self.assertEqual(expenses.log("12 lunch"), "💸 Logged: 12€ · lunch")
        with self.assertLogs("undo", "ERROR"):
            self.assertEqual(undo.undo(), "🗑️ Deleted: 12€ · lunch")


if __name__ == "__main__":
    unittest.main()
