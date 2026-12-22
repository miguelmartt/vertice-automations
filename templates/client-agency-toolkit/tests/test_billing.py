import io
import json
import os
import sys
import tempfile
import unittest
import urllib.error
from datetime import date
from decimal import Decimal
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "app"))

import billing  # noqa: E402
import files  # noqa: E402
import gotenberg  # noqa: E402
import messages  # noqa: E402
from issued import InvoiceError, Issued, NotKept  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
EXAMPLE = os.path.join(HERE, "..", "invoice.example.json")
PDF = b"%PDF-1.7 fake pdf"
EN, ES = messages.load("en"), messages.load("es")


def example(**changes):
    return {**billing.load(EXAMPLE), **changes}


class Response(io.BytesIO):
    status = 200


class TotalsTest(unittest.TestCase):
    def test_example(self):
        totals = billing.compute(example())
        self.assertEqual([line["amount"] for line in totals["lines"]], [Decimal("500.00"), Decimal("150.00")])
        self.assertEqual(totals["subtotal"], Decimal("650.00"))
        self.assertEqual(totals["tax"], Decimal("136.50"))
        self.assertEqual(totals["total"], Decimal("786.50"))

    def test_decimal_and_rounding(self):
        totals = billing.compute({"tax_rate": 21, "items": [
            {"desc": "a", "qty": 3, "price": 0.1},  # 0.30 exactly, no float noise
            {"desc": "b", "qty": 3, "price": "33.333"},  # 99.999 -> 100.00
            {"desc": "c", "qty": "1.5", "price": 0.07},  # 0.105 -> 0.11 (half up)
        ]})
        self.assertEqual([line["amount"] for line in totals["lines"]],
                         [Decimal("0.30"), Decimal("100.00"), Decimal("0.11")])
        self.assertEqual(totals["subtotal"], Decimal("100.41"))
        self.assertEqual(totals["tax"], Decimal("21.09"))  # 21.0861
        self.assertEqual(totals["total"], Decimal("121.50"))

    def test_vat_rounds_half_up(self):
        totals = billing.compute({"tax_rate": 21, "items": [{"desc": "a", "qty": 1, "price": "0.50"}]})
        self.assertEqual(totals["tax"], Decimal("0.11"))  # 0.105, not 0.10

    def test_no_tax_rate(self):
        for rate in ({}, {"tax_rate": 0}, {"tax_rate": ""}, {"tax_rate": None}):
            totals = billing.compute({**rate, "items": [{"desc": "a", "qty": 2, "price": 10}]})
            self.assertEqual((totals["tax"], totals["total"]), (Decimal("0.00"), Decimal("20")))

    def test_withholding(self):
        totals = billing.compute(example(withholding_rate=15))
        self.assertEqual(totals["withholding"], Decimal("97.50"))
        self.assertEqual(totals["total"], Decimal("689.00"))  # 650 + 136.50 - 97.50

    def test_bad_values(self):
        for items in (None, [], [{"desc": "a", "qty": "two", "price": 1}],
                      [{"desc": "a", "qty": True, "price": 1}], [{"desc": "a", "qty": 1}], ["a"]):
            with self.assertRaises(InvoiceError):
                billing.compute({"items": items})
        with self.assertRaises(InvoiceError):
            billing.compute(example(withholding_rate="15%"))


class RenderTest(unittest.TestCase):
    def test_spanish_look(self):
        page = billing.render(example(), ES)
        for expected in ("<h1>FACTURA</h1>", "Nº 2026-001 · 30/10/2026", "Facturar a",
                         "<strong>Client Name</strong> · CLIENT_TAX_ID", "50,00 €", "650,00 €",
                         "IVA (21%)", "136,50 €", "786,50 €", "Pago a 30 días"):
            self.assertIn(expected, page)
        self.assertNotIn("$", page)  # Every placeholder was filled.
        for unused in ("Retención", "Vencimiento", "Forma de pago", "Notas"):
            self.assertNotIn(unused, page)

    def test_everything_that_is_optional(self):
        page = billing.render(example(
            withholding_rate=15, client_address="Street 2\nCity", due_days=15, notes=["First line", "Second <line>"],
            payment="Bank transfer\nto YOUR_IBAN"), ES)
        for expected in ("Street 2 City", "Retención IRPF (15%)", "-97,50 €", "689,00 €", "Vencimiento: 14/11/2026",
                         "<strong>Forma de pago</strong>\nBank transfer\nto YOUR_IBAN",
                         "<strong>Notas</strong>\nFirst line\nSecond &lt;line&gt;", "Gracias por su confianza."):
            self.assertIn(expected, page)
        self.assertNotIn("$", page)
        self.assertNotIn("Pago a 30 días", page)  # It has its own date.

    def test_english(self):
        page = billing.render(example(currency="USD", tax_rate=Decimal("10.5"), withholding_rate=10), EN)
        for expected in ("<h1>INVOICE</h1>", "No. 2026-001 · 2026-10-30", "$650.00", "VAT (10.5%)", "$68.25",
                         "Withholding tax (10%)", "-$65.00"):
            self.assertIn(expected, page)

    def test_numbers_in_spanish(self):
        data = example(tax_rate=Decimal("10.5"), items=[{"desc": "Horas", "qty": Decimal("1.5"), "price": 10000}])
        page = billing.render(data, ES)
        self.assertIn('<td class="r">1,5</td>', page)
        self.assertIn("15.000,00 €", page)
        self.assertIn("IVA (10,5%)", page)
        self.assertIn("1575,00 €", page)  # Spanish style: no separator in four-digit numbers.

    def test_everything_from_the_json_is_escaped(self):
        data = example(
            client_name='<script>alert("x")</script>',
            seller_address="Street & Sons <b>",
            client_address="<b>",
            payment="<b>",
            invoice_number="2026-<001>",
            items=[{"desc": "Design & <i>code</i>", "qty": 1, "price": 10}],
        )
        page = billing.render(data, EN)
        self.assertIn("&lt;script&gt;alert(&quot;x&quot;)&lt;/script&gt;", page)
        self.assertIn("Street &amp; Sons &lt;b&gt;", page)
        self.assertIn("No. 2026-&lt;001&gt;", page)
        self.assertIn("Design &amp; &lt;i&gt;code&lt;/i&gt;", page)
        for tag in ("<script>", "<i>", "<b>"):
            self.assertNotIn(tag, page)

    def test_required_fields(self):
        for key in ("invoice_number", "seller_name", "client_name"):
            with self.assertRaises(InvoiceError):
                billing.render(example(**{key: ""}), EN)

    def test_dates(self):
        self.assertIsNone(billing.due_date(example(), date(2026, 10, 30)))
        self.assertEqual(billing.due_date(example(due_days=0), date(2026, 10, 30)), date(2026, 10, 30))
        self.assertEqual(billing.due_date(example(due_date="2026-12-31"), date(2026, 10, 30)), date(2026, 12, 31))
        for wrong in (dict(date="30/10/2026"), dict(due_date="tomorrow"), dict(due_days="a month"), dict(due_days=1.5)):
            with self.assertRaises(InvoiceError, msg=wrong):
                billing.render(example(**wrong), EN)

    def test_a_template_of_your_own(self):
        own = "<p>$number: $total $withholding_row</p>"
        self.assertEqual(billing.render(example(), EN, own), "<p>2026-001: €786.50 </p>")
        # One from 1.0.0 has no place for what came later: better to say it than to send an invoice that does not add up.
        old = "<p>$number: $total</p>"
        self.assertEqual(billing.render(example(), EN, old), "<p>2026-001: €786.50</p>")
        with self.assertRaises(InvoiceError) as raised:
            billing.render(example(withholding_rate=15), EN, old)
        self.assertIn("$withholding_row", str(raised.exception))

    def test_it_is_next_to_the_settings(self):
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "agency-toolkit.env")
            open(path, "w").close()
            settings = files.load(path)
            self.assertIn("$rows", files.template(settings, "invoice_template.html"))
            with open(os.path.join(folder, "invoice_template.html"), "w", encoding="utf-8") as f:
                f.write("<p>Mine</p>")
            self.assertEqual(files.template(settings, "invoice_template.html"), "<p>Mine</p>")

    def test_file_name(self):
        self.assertEqual(billing.file_name(EN, "2026-001"), "invoice-2026-001.pdf")
        self.assertEqual(billing.file_name(ES, "A/2026 01"), "factura-A-2026-01.pdf")


class PrepareTest(unittest.TestCase):
    """What the pieces between braces become."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.issued = Issued(tmp.name)
        os.mkdir(self.issued.folder)

    def prepare(self, issued_on=date(2027, 1, 2), about=None, texts=EN, **changes):
        data = example(**changes)
        del data["date"]
        return billing.prepare(data, texts, self.issued, issued_on, about)

    def keep(self, *numbers):
        for number in numbers:
            self.issued.keep({"number": number, "date": "2027-01-01"})

    def test_months(self):
        items = [{"desc": "Hosting, {month}; ads, {last_month}; plan {year}", "qty": 1, "price": 10}]
        ready = self.prepare(items=items, notes=["{month}", "100% of {braces}"])
        self.assertEqual(ready["date"], "2027-01-02")
        self.assertEqual(ready["items"][0]["desc"], "Hosting, January 2027; ads, December 2026; plan 2027")
        self.assertEqual(ready["notes"], "January 2027\n100% of {braces}")
        ready = self.prepare(items=items, about=date(2026, 12, 31), texts=ES)
        self.assertEqual(ready["items"][0]["desc"],
                         "Hosting, diciembre de 2026; ads, noviembre de 2026; plan 2026")

    def test_the_date_of_the_invoice_wins(self):
        ready = billing.prepare(example(invoice_number="{year}/{n}"), EN, self.issued, date(2027, 1, 2))
        self.assertEqual((ready["date"], ready["invoice_number"]), ("2026-10-30", "2026/1"))

    def test_next_number(self):
        pattern = "{year}-{n:03}"
        self.assertEqual(self.prepare(invoice_number=pattern)["invoice_number"], "2027-001")
        self.keep("2027-001", "2027-009", "2026-120", "R2027-050", "2027-0x1", "something else")
        self.assertEqual(self.prepare(invoice_number=pattern)["invoice_number"], "2027-010")
        self.assertEqual(self.prepare(invoice_number="R{year}-{n}")["invoice_number"], "R2027-51")
        self.keep("2027-999")
        self.assertEqual(self.prepare(invoice_number=pattern)["invoice_number"], "2027-1000")

    def test_first_number(self):
        numbers = dict(invoice_number="{year}-{n:03}", first_number="2027-015")
        self.assertEqual(self.prepare(**numbers)["invoice_number"], "2027-015")
        self.keep("2027-015")
        self.assertEqual(self.prepare(**numbers)["invoice_number"], "2027-016")
        # It is only for the year it says. The next one starts again.
        self.assertEqual(self.prepare(date(2028, 1, 1), **numbers)["invoice_number"], "2028-001")
        for wrong in (15, "15", "2027-", "A2027-015"):
            with self.assertRaises(InvoiceError, msg=wrong):
                self.prepare(invoice_number="{year}-{n:03}", first_number=wrong)

    def test_a_number_needs_the_copies(self):
        with self.assertRaises(InvoiceError) as raised:
            billing.prepare(example(invoice_number="{n}"), EN, NotKept())
        self.assertIn("install.sh", str(raised.exception))


class IssuedTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.issued = Issued(tmp.name)

    def test_copies(self):
        self.assertEqual(self.issued.all(), [])
        record = {"number": "A/2027 ñ", "date": "2027-01-02", "total": Decimal("1.10")}
        with self.issued.locked():
            self.issued.keep(record, PDF)
        self.assertEqual(self.issued.get("A/2027 ñ"), {**record, "total": "1.10"})
        self.assertEqual(self.issued.pdf("A/2027 ñ"), PDF)
        self.assertIsNone(self.issued.get("A/2027"))
        self.issued.keep({"number": "1", "date": "2026-12-31", "recurring": "client-a 2027-01-01"})
        self.assertEqual([kept["number"] for kept in self.issued.all()], ["1", "A/2027 ñ"])
        self.assertEqual(self.issued.find("client-a 2027-01-01")["number"], "1")
        self.assertIsNone(self.issued.find("client-a 2027-02-01"))
        self.issued.forget("A/2027 ñ")
        self.issued.forget("A/2027 ñ")
        self.assertEqual(sorted(os.listdir(self.issued.folder)), ["1.json"])

    def test_numbers_stay_in_their_folder(self):
        with self.issued.locked():
            for number in ("../../outside", "..", ".", "/etc/passwd"):
                self.issued.keep({"number": number, "date": "2027-01-02"}, PDF)
                self.assertEqual(self.issued.get(number)["number"], number)
        self.assertEqual(len(os.listdir(self.issued.folder)), 8)

    def test_a_damaged_copy_stops_everything(self):
        with self.issued.locked():
            pass
        for content in ("", "[]", "{}", "null"):
            with open(os.path.join(self.issued.folder, "1.json"), "w") as f:
                f.write(content)
            with self.assertRaises(InvoiceError, msg=content) as raised:
                self.issued.next_number("{n}")
            self.assertIn("1.json is damaged", str(raised.exception))

    @unittest.skipIf(sys.platform == "win32", "no fcntl on Windows")
    def test_one_at_a_time(self):
        import multiprocessing
        context = multiprocessing.get_context("fork")
        entered = context.Event()

        def other():
            with self.issued.locked():
                entered.set()

        with self.issued.locked():
            process = context.Process(target=other, daemon=True)
            process.start()
            self.assertFalse(entered.wait(0.3))
        self.assertTrue(entered.wait(5))
        process.join()


class GotenbergTest(unittest.TestCase):
    def test_multipart_body(self):
        body, content_type = gotenberg.multipart(
            {"printBackground": "true"},
            [("files", "index.html", "text/html; charset=utf-8", "<p>ñ</p>".encode())],
            "BOUNDARY",
        )
        self.assertEqual(content_type, "multipart/form-data; boundary=BOUNDARY")
        self.assertEqual(body, (
            b"--BOUNDARY\r\n"
            b'Content-Disposition: form-data; name="printBackground"\r\n'
            b"\r\n"
            b"true\r\n"
            b"--BOUNDARY\r\n"
            b'Content-Disposition: form-data; name="files"; filename="index.html"\r\n'
            b"Content-Type: text/html; charset=utf-8\r\n"
            b"\r\n"
            b"<p>\xc3\xb1</p>\r\n"
            b"--BOUNDARY--\r\n"
        ))

    def test_request(self):
        with mock.patch("urllib.request.urlopen", return_value=Response(PDF)) as urlopen:
            pdf = gotenberg.html_to_pdf("http://localhost:3000/", "<p>hi</p>", boundary="B")
        self.assertEqual(pdf, PDF)
        req = urlopen.call_args[0][0]
        self.assertEqual(req.full_url, "http://localhost:3000/forms/chromium/convert/html")
        self.assertEqual(req.get_method(), "POST")
        self.assertEqual(req.get_header("Content-type"), "multipart/form-data; boundary=B")
        self.assertIn(b'name="files"; filename="index.html"', req.data)
        self.assertIn(b'name="printBackground"\r\n\r\ntrue', req.data)
        self.assertIn(b'name="preferCssPageSize"\r\n\r\ntrue', req.data)
        self.assertTrue(req.data.endswith(b"--B--\r\n"))

    def test_errors(self):
        error = urllib.error.HTTPError("http://gotenberg", 400, "Bad", {}, io.BytesIO(b"no index.html"))
        for answer in (dict(side_effect=error), dict(return_value=Response(b"<html>not a pdf")),
                       dict(side_effect=ConnectionResetError("reset"))):
            with mock.patch("urllib.request.urlopen", **answer):
                with self.assertRaises(gotenberg.GotenbergError):
                    gotenberg.html_to_pdf("http://localhost:3000", "<p>hi</p>")

    def test_check(self):
        good = Response(json.dumps({"status": "up", "details": {"chromium": {"status": "up"}}}).encode())
        with mock.patch("urllib.request.urlopen", return_value=good) as urlopen:
            self.assertEqual(gotenberg.check("http://localhost:3000/"), "working at http://localhost:3000/")
        self.assertEqual(urlopen.call_args[0][0], "http://localhost:3000/health")
        error = urllib.error.HTTPError("http://gotenberg", 503, "Unavailable", {}, io.BytesIO(b'{"status":"down"}'))
        for answer in (dict(side_effect=error), dict(side_effect=ConnectionRefusedError("refused")),
                       dict(return_value=Response(b"<html>")), dict(return_value=Response(b"[]")),
                       dict(return_value=Response(b'{"status":"down"}'))):
            with mock.patch("urllib.request.urlopen", **answer), self.assertRaises(gotenberg.GotenbergError):
                gotenberg.check("http://localhost:3000")


if __name__ == "__main__":
    unittest.main()
