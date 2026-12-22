import contextlib
import email
import email.policy
import imaplib
import io
import os
import re
import ssl
import string
import tempfile
import threading
import time
import unittest
from email.message import EmailMessage
from unittest import mock

import config
import form_to_telegram
import inbox as inbox_module
import messages
import telegram
from inbox import FAILED, SEEN, ForwardError, Inbox

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")

FORM_EMAIL = """Nuevo contacto desde la web

Empresa: Panadería López
Email:
ana@example.com
Teléfono: 600 000 000
Servicio: Automatización

Mensaje del cliente
Quiero avisos de pedidos.
Gracias.

Responder a: ana@example.com
"""
DKIM_OK = "mx.example.net; dkim=pass (2048-bit key) header.d=example.com header.s=s1 header.b=abc; spf=pass"


def make_email(body, subject="📩 Nuevo contacto: Panadería López", html=False, sender="web@example.com",
               auth=DKIM_OK):
    msg = EmailMessage()
    if auth:
        msg["Authentication-Results"] = auth
    msg["Subject"] = subject
    msg["From"] = sender
    if html:
        msg.set_content(body, subtype="html")
    else:
        msg.set_content(body)
    return msg


def raw_email(content_type, body, subject="New contact: broken"):
    """An email as bytes, with a Content-Type EmailMessage would not let us write."""
    return (f"Authentication-Results: {DKIM_OK}\nFrom: web@example.com\nSubject: {subject}\n"
            f"Content-Type: {content_type}\n\n").encode() + body


def inbox(**kwargs):
    defaults = dict(host="imap.example.com", port=993, user="contact@example.com", password="x",
                    sender="web@example.com", dkim_domain="example.com")
    defaults.update(kwargs)
    return Inbox(**defaults)


class SummaryTest(unittest.TestCase):
    def setUp(self):
        messages.set_language("es")

    def tearDown(self):
        messages.set_language("en")

    def test_fields_and_message(self):
        box = inbox(fields=["Empresa", "Email", "Teléfono", "Servicio", "Presupuesto"],
                    message_start="Mensaje del cliente", message_end="Responder a", site="example.com")
        text = box.summary(make_email(FORM_EMAIL))
        self.assertEqual(text.splitlines()[0], "📬 Nuevo contacto de example.com")
        self.assertIn("Empresa: Panadería López", text)
        self.assertIn("Email: ana@example.com", text)  # value on the next line
        self.assertNotIn("Presupuesto", text)  # missing fields are skipped
        self.assertIn("💬 Mensaje:\nQuiero avisos de pedidos.\nGracias.", text)
        self.assertNotIn("Responder a", text)

    def test_fallback_is_subject_and_body(self):
        text = inbox().summary(make_email("Hola, ¿hacéis webs?", subject="Nuevo contacto"))
        self.assertIn("Asunto: Nuevo contacto", text)
        self.assertIn("Hola, ¿hacéis webs?", text)

    def test_a_message_on_the_same_line_is_not_lost(self):
        for start, line in (("Mensaje", "Mensaje: Hola: buenas"), ("Mensaje:", "Mensaje: Hola: buenas"),
                            ("Mensaje", "Mensaje del cliente: Hola: buenas"), ("mensaje", "MENSAJE : Hola: buenas")):
            box = inbox(fields=["Email"], message_start=start, message_end="Responder a")
            text = box.summary(make_email(f"Email: ana@example.com\n{line}\nAdiós\nResponder a: x"))
            self.assertTrue(text.endswith("💬 Mensaje:\nHola: buenas\nAdiós"), text)

    def test_a_visitor_who_writes_a_line_like_the_last_one(self):
        """"Reply to our customers" in a message that ends where the email says "Reply to Ana"."""
        body = "Email: ana@example.com\nMensaje\nQuiero:\nResponder a los clientes\nTel. 600 000 000\nResponder a Ana\n© ACME"
        text = inbox(fields=["Email"], message_start="Mensaje", message_end="Responder a").summary(make_email(body))
        self.assertTrue(text.endswith("💬 Mensaje:\nQuiero:\nResponder a los clientes\nTel. 600 000 000"), text)

    def test_what_the_visitor_writes_does_not_pass_for_a_field(self):
        box = inbox(fields=["Email", "Web"], message_start="Mensaje", message_end="Enviado desde")
        for body in ("Email ana@example.com\nMensaje\nEscribid a mi socio\nEmail: socio@example.com\nEnviado desde la web",
                     "Mensaje\nEscribid a mi socio\nEmail: socio@example.com\nEnviado desde la web\nEmail: ana@example.com"):
            found, message, _ = box.read(make_email(body))
            self.assertEqual(found, {"Email": "ana@example.com"}, body)
            self.assertEqual(message, "Escribid a mi socio\nEmail: socio@example.com")
        # With the message in the middle and no end for it, the rest of the fields are in there.
        box.message_end = ""
        self.assertEqual(box.read(make_email("Web: x\nMensaje: Hola\nEmail: ana@example.com"))[0],
                         {"Email": "ana@example.com", "Web": "x"})

    def test_labels_in_bold_or_marked_as_required(self):
        box = inbox(fields=["Nombre", "Email", "Teléfono"], message_start="Mensaje")
        for body in ("<b>Nombre</b>: Ana<br><b>Email</b>: <a href='#'>a@example.com</a><br><b>Mensaje</b>: Hola :)",
                     "<p><b>Nombre</b>: <span>Ana</span></p><p><b>Email</b> : <i>a@example.com</i></p><b>Mensaje</b>:<br>Hola :)",
                     "<td>Nombre *</td><td>Ana</td><td>Email*</td><td>a@example.com</td><td>Mensaje *</td><td>Hola :)</td>"):
            found, message, _ = box.read(make_email(body, html=True))
            self.assertEqual((found, message), ({"Nombre": "Ana", "Email": "a@example.com"}, "Hola :)"), body)
        self.assertEqual(box.read(make_email("Nombre: Ana\nMensaje: Hola\n:)"))[1], "Hola\n:)")

    def test_without_any_of_the_fields_nothing_is_left_out(self):
        body = "From: Ana <ana@example.com>\n\nMessage Body:\nHello"
        text = inbox(fields=["Name", "Email"], message_start="Message").summary(make_email(body, subject="New contact"))
        self.assertTrue(text.endswith("Asunto: New contact\n\n" + body), text)
        self.assertTrue(inbox(message_start="Message").summary(make_email(body)).endswith("💬 Mensaje:\nHello"))

    def test_an_empty_field_does_not_take_the_next_one(self):
        box = inbox(fields=["Empresa", "Teléfono", "Email:", "Web"], message_start="Mensaje:")
        lines = ["Empresa:", "Teléfono", "600", "Email", "Web: ", "Mensaje:", "Hola"]
        found, message, _ = box.read(make_email("\n".join(lines)))
        self.assertEqual((found, message), ({"Teléfono": "600"}, "Hola"))
        # Nor the line after the message, when it is the last one before it.
        box.message_end = "Responder a"
        found, message, _ = box.read(make_email("Teléfono: 600\nWeb:\nMensaje:\nHola\nResponder a Ana\nEmail: a"))
        self.assertEqual((found, message), ({"Teléfono": "600", "Email": "a"}, "Hola"))

    def test_a_value_that_reads_like_a_label(self):
        """How do you want us to contact you? "Email"."""
        fields = ["Nombre", "Contacto preferido", "Email", "Teléfono"]
        box = inbox(fields=fields, message_start="Mensaje")
        ana = {"Nombre": "Ana", "Contacto preferido": "Email", "Email": "a@example.com", "Teléfono": "600"}
        for order in (fields, fields[::-1], ["Contacto preferido", "Teléfono", "Nombre", "Email"],
                      ["Email", "Teléfono", "Nombre", "Contacto preferido"]):
            rows = [(label, ana[label]) for label in order]
            for body in ("\n".join(f"{label}\n{value}" for label, value in rows),
                         "\n".join(f"{label}: {value}" for label, value in rows)):
                found, message, _ = box.read(make_email(body + "\nMensaje\nHola"))
                self.assertEqual((found, message), (ana, "Hola"), body)
        # An empty one is still empty, although the next label is also a value further down.
        body = "Nombre\nTeléfono\nEmail\na@example.com\nContacto preferido\nEmail\nMensaje\nHola"
        self.assertEqual(box.read(make_email(body))[0], {"Email": "a@example.com", "Contacto preferido": "Email"})

    def test_the_label_of_a_field(self):
        for line, expected in (("Email: a@example.com", "a@example.com"), ("EMAIL : a", "a"), ("Email a", "a"),
                               ("Email*: a", "a"), ("Emails enviados: 3", None), ("Email(s): a", "(s): a")):
            self.assertEqual(inbox_module.values([line], ["Email"]).get("Email"), expected, line)
        # The one with its colon wins over a line that only starts the same.
        self.assertEqual(inbox_module.values(["Email de prueba", "Email: a"], ["Email"]), {"Email": "a"})

    def test_says_what_it_leaves_out(self):
        box = inbox(fields=["Empresa"], message_start="Mensaje")
        text = box.summary(make_email("Empresa: ACME\nMensaje\n" + "largo\n" * 2000))
        self.assertEqual(len(text), telegram.MAX_TEXT)
        self.assertTrue(text.endswith("…\n\n✂️ Es más largo: el resto está en el buzón."))
        text = inbox().summary(make_email("x" * 2000))
        self.assertTrue(text.endswith("x\n\n✂️ Es más largo: el resto está en el buzón."))
        self.assertNotIn("✂️", inbox().summary(make_email("x" * 1500)))

    def test_attached_files_are_named(self):
        msg = make_email("Empresa: ACME")
        for i in range(7):
            msg.add_attachment(b"%PDF", maintype="application", subtype="pdf", filename=f"plano {i}\t.pdf")
        text = inbox(fields=["Empresa"]).summary(msg)
        self.assertTrue(text.endswith("Empresa: ACME\n\n📎 Trae 7 adjunto(s): plano 0 .pdf, plano 1 .pdf, plano 2 .pdf, "
                                      "plano 3 .pdf, plano 4 .pdf. En el buzón."), text)
        logo = make_email("<p>Empresa: ACME</p>", html=True)
        logo.add_related(b"PNG", maintype="image", subtype="png", cid="<logo>", filename="logo.png",
                         disposition="inline")
        self.assertNotIn("📎", inbox(fields=["Empresa"]).summary(logo))

    def test_the_html_counts_when_the_plain_text_is_only_a_hint(self):
        msg = make_email("Has recibido un nuevo contacto. Abre este correo en un programa que muestre HTML.")
        logo = "data:image/png;base64," + "iVBORw0KGgo" * 9000
        msg.add_alternative(f"<img src='{logo}'><p>Empresa: ACME</p><p>Mensaje</p><p>Hola</p>", subtype="html")
        text = inbox(fields=["Empresa"], message_start="Mensaje").summary(msg)
        self.assertTrue(text.endswith("Empresa: ACME\n\n💬 Mensaje:\nHola"), text)

    def test_html_only_email(self):
        body = "<html><head><style>p{}</style></head><body><p>Empresa: ACME</p></body></html>"
        text = inbox(fields=["Empresa"]).summary(make_email(body, html=True))
        self.assertIn("Empresa: ACME", text)
        self.assertNotIn("p{}", text)


class HtmlTest(unittest.TestCase):
    def test_blocks_and_tags_go(self):
        text = inbox_module.html_to_text("<HEAD><title>x</title></head>a<script>1<2</SCRIPT >b<style>c")
        self.assertEqual(text.split(), ["a", "b"])  # an unclosed <style> runs to the end

    def test_linear_time_on_hostile_html(self):
        started = time.monotonic()
        for hostile in ("<style" * 20000, "<" * 200000, "<a " * 70000, "<script>" + "</scrip" * 20000):
            inbox_module.html_to_text(hostile)
        self.assertLess(time.monotonic() - started, 2)


class FakeImap:
    """A mailbox in memory: {b"1": EmailMessage or bytes}, by UID. Flags stick between checks. Without keywords, it
    refuses one; with keywords=None, it says beforehand that it does not keep them, and then takes one and forgets it."""

    def __init__(self, emails, keywords=True, sizes=None, broken=(), marks=True):
        self.emails = {num: m if isinstance(m, bytes) else m.as_bytes() for num, m in emails.items()}
        self.flags = {num: set() for num in self.emails}
        self.keywords = keywords
        self.marks = marks  # False: it refuses every flag; None: the connection goes down when asked for one
        self.sizes = sizes or {}
        self.broken = broken  # emails the server won't hand over
        self.validity = b"1"
        self.fetched = []
        self.searched = None
        self.ssl_context = None
        self.open = 0

    def __call__(self, host, port, ssl_context=None, timeout=None):
        self.ssl_context = ssl_context
        self.open += 1
        return self

    def login(self, user, password):
        if password == "wrong":
            raise imaplib.IMAP4.error(b"[AUTHENTICATIONFAILED] Authentication failed.")

    def authenticate(self, mechanism, answer):
        self.authenticated = (mechanism, answer(b""))

    def select(self, folder, readonly=False):
        self.selected = (folder, readonly)
        if "Missing" in folder:
            return "NO", [b"[NONEXISTENT] Unknown Mailbox: Missing"]
        return "OK", [str(len(self.emails)).encode()]

    def response(self, code):
        kept = {True: b"(\\Seen \\Deleted \\*)", None: b"(\\Seen \\Deleted)"}
        return code, [self.validity if code == "UIDVALIDITY" else kept.get(self.keywords)]

    def uid(self, command, *args):
        return {"SEARCH": self.search, "FETCH": self.fetch, "STORE": self.store}[command](*args)

    def search(self, *criteria):
        self.searched = criteria
        found = [n for n in self.emails if "UNSEEN" not in criteria or not self.flags[n] & {SEEN, FAILED}]
        return "OK", [b" ".join(found) if found else None]

    def fetch(self, num, what):
        self.fetched.append((num, what))
        if num in self.broken:
            return "NO", [b"[UNAVAILABLE] Internal error occurred"]
        raw = self.emails[num]
        if raw is None:
            return "OK", [None]  # what imaplib gives for an email that has just been deleted
        if "HEADER.FIELDS" in what:
            head = (re.split(rb"\r?\n\r?\n", raw, maxsplit=1)[0] + b"\n\n")[:inbox_module.MAX_HEADER]
            size = self.sizes.get(num, len(raw))
            return "OK", [(num + b" (RFC822.SIZE %d BODY[HEADER.FIELDS (FROM SUBJECT AUTHENTICATION-RESULTS)]<0> {%d}"
                           % (size, len(head)), head), b")"]
        return "OK", [(num + b" (BODY[] {%d}" % len(raw), raw), b")"]

    def store(self, num, flags, value):
        if self.marks is None:
            raise imaplib.IMAP4.abort("socket error: EOF")
        if not self.marks or (value == FAILED and self.keywords is False):
            return "NO", [b"[CANNOT] No permanent keywords"]
        if value != FAILED or self.keywords:
            self.flags[num].add(value)
        return "OK", [b""]

    def logout(self):
        self.open -= 1


def check(imap, box=None, send=None):
    sent = []
    with mock.patch("imaplib.IMAP4_SSL", imap):
        count = (box or inbox(subject="New contact", fields=["Name"])).check(send or sent.append)
    return count, sent


class CheckTest(unittest.TestCase):
    def setUp(self):
        messages.set_language("en")

    def test_sends_and_marks_as_read(self):
        imap = FakeImap({b"1": make_email("Name: Ana", subject="New contact: Ana"),
                         b"2": make_email("spam", subject="Newsletter")})
        count, sent = check(imap)
        self.assertEqual(count, 1)
        self.assertEqual(imap.flags, {b"1": {SEEN}, b"2": set()})  # a loose match of the server: left alone
        self.assertEqual(sent, ["📬 New contact from your website\n\nName: Ana"])
        self.assertEqual(imap.searched, ("UNSEEN", "UNKEYWORD", FAILED, "SUBJECT", '"New contact"'))
        self.assertEqual((imap.selected, imap.open), (('"INBOX"', False), 0))

    def test_what_it_looks_for(self):
        """Only ASCII goes in the search, and the whole subject is compared afterwards."""
        for subject, sender, expected in (
            ("New contact", "web@example.com", ("SUBJECT", '"New contact"')),
            ("📩 Petición de contacto", "web@example.com", ("SUBJECT", '"de contacto"')),  # "n" is not a word there
            ('Say "hello there" to \\ us', "web@example.com", ("SUBJECT", '"Say"')),
            ("Petición", "web@example.com", ("FROM", '"web@example.com"')),
            ("", "web@example.com", ("FROM", '"web@example.com"')),
            ("", "", ()),
        ):
            imap = FakeImap({})
            check(imap, inbox(subject=subject, sender=sender))
            self.assertEqual(imap.searched, ("UNSEEN", "UNKEYWORD", FAILED, *expected), subject)

    def test_subject_with_accents(self):
        imap = FakeImap({
            b"1": make_email("Name: Ana", subject="📩 PETICIO\u0301N de  contacto: Ana"),  # another way to write Ó
            b"2": make_email("Name: Other", subject="Confirmación de contacto"),
        })
        count, sent = check(imap, inbox(subject="Petición de contacto", fields=["Name"]))
        self.assertEqual((count, imap.flags), (1, {b"1": {SEEN}, b"2": set()}))

    def test_emails_that_are_not_from_the_form_are_looked_at_once(self):
        imap = FakeImap({str(i).encode(): make_email("x", subject="Newsletter") for i in range(30)})
        imap.emails[b"99"] = make_email("Name: Ana", subject="New contact").as_bytes()
        imap.flags[b"99"] = set()
        box = inbox(subject="New contact", fields=["Name"])
        self.assertEqual(check(imap, box)[0], 1)  # they don't count for the limit of emails per check
        imap.fetched.clear()
        self.assertEqual(check(imap, box), (0, []))
        self.assertEqual(imap.fetched, [])

    def test_a_server_that_will_not_mark_them(self):
        """The email comes up in every search, but it is sent once."""
        imap = FakeImap({b"1": make_email("Name: Ana", subject="New contact")}, marks=False)
        box = inbox(subject="New contact", fields=["Name"])
        with self.assertLogs("inbox", level="WARNING"):
            self.assertEqual(check(imap, box)[0], 1)
        self.assertEqual(check(imap, box), (0, []))
        imap.validity = b"2"  # the server has numbered them again: UID 1 may be another email now
        with self.assertLogs("inbox", level="WARNING"):
            self.assertEqual(check(imap, box)[0], 1)

    def test_the_connection_goes_down_before_marking_it(self):
        imap = FakeImap({b"1": make_email("Name: Ana", subject="New contact"),
                         b"2": make_email("Name: X", subject="New contact", sender="web@evil.example")}, marks=None)
        box, sent = inbox(subject="New contact", fields=["Name"]), []
        for _ in range(3):
            with self.assertRaises(imaplib.IMAP4.abort):
                check(imap, box, sent.append)
        self.assertEqual(sent, ["📬 New contact from your website\n\nName: Ana"])
        imap.marks = True
        check(imap, box, sent.append)
        self.assertEqual(len(sent), 2)
        self.assertIn("Not forwarded: 1 email(s)", sent[1])
        self.assertEqual((imap.flags, imap.open), ({b"1": {SEEN}, b"2": {FAILED}}, 0))

    def test_an_email_deleted_in_the_meantime(self):
        imap = FakeImap({b"1": make_email("Name: Ana", subject="New contact")})
        imap.emails[b"1"] = None
        self.assertEqual(check(imap), (0, []))

    def test_login_and_folder(self):
        imap = FakeImap({})
        check(imap, inbox(password="contraseña"))
        self.assertEqual(imap.authenticated, ("PLAIN", "\0contact@example.com\0contraseña".encode()))
        with self.assertRaisesRegex(imaplib.IMAP4.error, r"does not accept the login: \[AUTHENTICATIONFAILED\] Auth"):
            check(imap, inbox(password="wrong"))
        with self.assertRaisesRegex(imaplib.IMAP4.error, "'Missing' can't be opened: .*Unknown Mailbox"):
            check(imap, inbox(folder="Missing"))
        self.assertEqual(imap.open, 0)
        for name, expected in (("INBOX", '"INBOX"'), ("Web forms", '"Web forms"'), ('"Web forms"', '"Web forms"'),
                               ("Formulários & más", '"Formul&AOE-rios &- m&AOE-s"'), ('a"b\\c', '"a\\"b\\\\c"'),
                               ("Formul&AOE-rios", '"Formul&AOE-rios"')):
            self.assertEqual(inbox_module.folder_name(name), expected)

    def test_the_server_certificate_is_checked(self):
        imap = FakeImap({})
        check(imap)
        self.assertEqual(imap.ssl_context.verify_mode, ssl.CERT_REQUIRED)
        self.assertTrue(imap.ssl_context.check_hostname)

    def test_a_broken_email_never_holds_up_the_rest(self):
        nested = b"--b0\n" + b"".join(b'Content-Type: multipart/mixed; boundary="b%d"\n\n--b%d\n' % (i, i)
                                      for i in range(1, 3000)) + b"Content-Type: text/plain\n\nName: deep\n"
        imap = FakeImap({
            b"1": raw_email('text/plain; charset="x-no-such-charset"', b"Name: Unknown \xff charset\n"),
            b"2": raw_email('text/plain; charset=""', b"Name: Empty charset\n"),
            # Deep enough to exhaust the parser's stack; its subject hides a line break and is far too long.
            b"3": raw_email('multipart/mixed; boundary="b0"', nested,
                            subject="=?utf-8?q?New_contact=3A_deep=0Anesting?= " + "x" * 300),
            b"4": raw_email("multipart/mixed", b"Name: no boundary\n"),
            b"5": make_email("Name: Good", subject="New contact: good"),
        })
        with self.assertLogs("inbox", level="INFO"):
            count, sent = check(imap)
        self.assertEqual(len(sent), 5)
        self.assertIn("Name: Unknown � charset", sent[0])
        self.assertIn("Name: Empty charset", sent[1])
        self.assertEqual(sent[4], "📬 New contact from your website\n\nName: Good")
        for num, flags in imap.flags.items():
            self.assertTrue(flags & {SEEN, FAILED}, num)  # every one is done with: none comes back
        for text in sent:
            if "could not be forwarded" in text:
                subject = text.splitlines()[1]
                self.assertLessEqual(len(subject), len("Subject: ") + 101)
                self.assertNotIn("\n", subject)
        self.assertGreaterEqual(count, 3)

    def test_only_email_from_the_website_is_forwarded(self):
        forged = "mx.example.net; dkim=fail header.d=example.com"
        imap = FakeImap({
            b"1": make_email("Name: Wrong sender", subject="New contact", sender="web@evil.example"),
            b"2": make_email("Name: Display name trick", subject="New contact",
                             sender='"web@example.com" <attacker@evil.example>'),
            b"3": make_email("Name: No DKIM", subject="New contact", auth=None),
            b"4": make_email("Name: Other domain", subject="New contact",
                             auth="mx.example.net; dkim=pass header.d=evil.example"),
            b"5": make_email("Name: Forged below", subject="New contact", auth=forged),
            b"6": make_email("Name: Real", subject="New contact"),
        })
        # The sender's own (fake) header ends up below the one the mailbox server adds on top.
        imap.emails[b"5"] = imap.emails[b"5"].replace(b"Subject:", b"Authentication-Results: " + DKIM_OK.encode()
                                                      + b"\nSubject:", 1)
        with self.assertLogs("inbox", level="INFO"):
            count, sent = check(imap)
        self.assertEqual(count, 1)
        self.assertEqual(sent[0], "📬 New contact from your website\n\nName: Real")
        self.assertIn("Not forwarded: 5 email(s)", sent[1])
        self.assertEqual(len(sent), 2)
        self.assertEqual({n for n, f in imap.flags.items() if f == {FAILED}}, {b"1", b"2", b"3", b"4", b"5"})
        self.assertFalse(any(what == "(BODY.PEEK[])" for num, what in imap.fetched if num != b"6"))

    @staticmethod
    def signers(auth, server=""):
        raw = f"Authentication-Results: {auth}\r\n\r\n".encode()
        return inbox_module.signers(email.message_from_bytes(raw, policy=email.policy.default), server)

    def test_a_dkim_result_that_only_looks_like_ours(self):
        """The sender chooses the domain, the selector and the identity of a signature, and the envelope's sender. Here
        a real server checked a real signature: one of attacker.example."""
        spf = "dkim=none; spf=pass (mx.example.net: domain of {0} designates 192.0.2.1 as permitted sender) smtp.mailfrom={0}"
        encoded = "=?utf-8?q?{}=3Bdkim=3Dpass_header.d=3Dexample.com=3B?=@attacker.example"
        for result in ("dkim=pass header.d=example.com(.attacker.example header.b=x",
                       "dkim=pass header.d=example.com(x).attacker.example header.b=x",
                       "dkim=pass header.d=example.com(.attacker.example header.s=s1) header.b=x",
                       "dkim=pass header.d=attacker.example header.s=x()header.d=example.com header.b=x",
                       "dkim=pass header.d=attacker.example header.s=()header.d=example.com header.b=x",
                       "dkim=pass header.d=example.com .attacker.example header.s=s1",
                       'dkim=pass header.d=example.com".attacker.example header.s="s1',
                       'dkim=pass header.d=attacker.example header.s=x" header.b=x; spf=pass smtp.mailfrom="; dkim=pass '
                       'header.d=example.com; x="@attacker.example',
                       'dkim=pass header.d=attacker.example header.s=" header.b=x; spf=pass smtp.mailfrom="; dkim=pass '
                       'header.d=example.com; x="@attacker.example',
                       spf.format(encoded.format("")), spf.format(encoded.format("=22")),
                       spf.format('"' + encoded.format("=22") + '"'),
                       spf.format('"); dkim=pass header.d=example.com;"@attacker.example'),
                       spf.format('\\"); dkim=pass header.d=example.com;\\"@attacker.example'),
                       spf.format('"\\"); dkim=pass header.d=example.com; (\\""@attacker.example'),
                       spf.format("a)b@attacker.example"),
                       "dkim=pass header.d=example.com'.attacker.example", "dkim=pass header.d=example.com_x.attacker.example",
                       "dkim=pass header.d=attacker.example header.s=header.d=example.com",
                       'dkim=pass header.i="header.d=example.com"@attacker.example',
                       'dkim=pass header.i="x header.d=example.com "@attacker.example',
                       "dkim=pass header.d=attacker.example header.i=@example.com header.s=s1",
                       "dkim=pass header.d=attacker.example header.i=x header.d=example.com y=@attacker.example",
                       "dkim=pass header.i=x header.d=example.com y=@attacker.example",
                       "dkim=pass header.i=x@attacker.example header.i=@example.com",
                       "dkim=pass header.d=example.com.attacker.example header.i=web@example.com",
                       "dkim=pass header.d=xample.com header.i=@example.com",
                       "dkim=pass (header.d=example.com) header.d=attacker.example",
                       'dkim=none; spf=pass smtp.mailfrom="; dkim=pass header.d=example.com"@attacker.example',
                       'dkim=none; spf=pass smtp.mailfrom="\\"; dkim=pass header.d=example.com;"@attacker.example',
                       "dkim=none; spf=pass (from ; dkim=pass header.d=example.com ) smtp.mailfrom=x",
                       'dkim=none; spf=pass smtp.mailfrom="; dkim=pass header.d=example.com', "dkim=fail header.d=example.com",
                       "dkim=passed header.d=example.com", "xdkim=pass header.d=example.com"):
            self.assertNotIn("example.com", self.signers(f"mx.example.net; {result}"), result)

    def test_how_each_server_says_it(self):
        for result in ("mx.google.com; dkim=pass header.i=@example.com header.s=s1 header.b=abc; spf=pass (google.com: domain "
                       "of a@example.com designates 192.0.2.1 as permitted sender) smtp.mailfrom=a@example.com",
                       "mail.example.net 1; dkim=pass (2048-bit key; unprotected) header.d=example.com header.i=@example.com "
                       "header.a=rsa-sha256 header.s=s1 header.b=abc; dkim-atps=neutral",
                       "spf=pass (sender IP is 192.0.2.1) smtp.mailfrom=example.com; dkim=pass (signature was verified) "
                       "header.d=example.com;dmarc=pass action=none header.from=example.com;compauth=pass reason=100",
                       "dkim=pass (signature was verified)\r\n header.d=example.com;contoso.example; dmarc=pass action=none "
                       "header.from=example.com;",
                       "mail.example.net/4Q1;\r\n\tdkim=pass reason=\"2048-bit key; insecure key\" header.d=example.com "
                       'header.i=@example.com header.b="Ab/C+d=="',
                       'mx.example.net;\r\n\tdkim=fail ("headers rsa verify failed") header.d=other.example header.s=x;\r\n\t'
                       'dkim=pass header.d=example.com header.s=s1 header.b=Ab/C+dEf;\r\n\tarc=pass ("google.com:s=arc-1:i=1");'
                       '\r\n\tspf=pass (mx.example.net: domain of "bounces+1=example.net@example.com" designates 192.0.2.1 as '
                       'permitted sender) smtp.mailfrom="bounces+1=example.net@example.com"',
                       "mx.example.net; iprev=pass smtp.remote-ip=192.0.2.1 (mail.example.com); dmarc=pass(p=NONE) "
                       "header.from=<web@example.com>  (p=none dis=none); auth=pass smtp.auth=DOMAIN\\web; dkim=pass "
                       "header.b=AbCd== header.d=example.com x-bits=2048",
                       'mx.example.net;\r\n\tdkim = pass\r\n reason="a (nested \\"one\\") key" header.d =\r\n "example.com"',
                       "mx.example.net; dkim=fail header.d=other.example; DKIM=Pass (a (b) c)header.D=Example.com"):
            self.assertIn("example.com", self.signers(result), result)
        self.assertEqual(self.signers("mx; dkim=pass header.d=example.com header.i=web@mail.example.com"),
                         ["example.com", "mail.example.com"])

    def test_headers_that_come_cut(self):
        """The domain could go on after the cut."""
        auth = "mx.example.net; dkim=pass header.s={} header.d=example.com"
        room = inbox_module.MAX_HEADER - len(f"Authentication-Results: {auth.format('')}")
        for size, count in ((room, 0), (room - 100, 1)):
            raw = f"Authentication-Results: {auth.format('a' * size)}\r\nFrom: web@example.com\r\n\r\nName: Ana".encode()
            imap = FakeImap({b"1": raw})
            with self.assertLogs("inbox", level="INFO"):
                self.assertEqual(check(imap, inbox(subject="", fields=["Name"], sender="", dkim_domain="example.com"))[0], count)

    def test_only_the_word_of_the_mailbox_server(self):
        """Some servers add no header to an email without a signature: the first one is then the forger's own."""
        forged = {b"1": make_email("Name: Forged", subject="New contact", auth="anything; dkim=pass header.d=example.com")}
        self.assertEqual(check(FakeImap(forged))[0], 1)
        box = inbox(subject="New contact", fields=["Name"], checked_by="MX.example.net")
        with self.assertLogs("inbox", level="INFO"):
            self.assertEqual(check(FakeImap(forged), box)[0], 0)
        self.assertEqual(check(FakeImap({b"2": make_email("Name: Ana", subject="New contact")}), box)[0], 1)
        # Its whole name, because a server only takes away the headers that came with its own. Or, if the setting
        # starts with a dot, any that ends like that.
        for name, server, counts in (("mx.example.net", "mx.example.net", True), ("mx.example.net/4Q1", "mx.example.net", True),
                                     ("x.mx.example.net", "mx.example.net", False), ("mx.example.net", "example.net", False),
                                     ("mx.example.net", ".example.net", True), ("x.mx.example.net", ".example.net", True),
                                     ("mxexample.net", ".example.net", False), ("", "mx.example.net", False)):
            auth = f"{name}; dkim=pass header.d=example.com"
            self.assertEqual(self.signers(auth, server), ["example.com"] if counts else [], (name, server))

    def test_a_hostile_dkim_header_takes_no_time(self):
        started, size = time.monotonic(), inbox_module.MAX_HEADER
        for start, piece, end in (("mx; x=", "a", ""), ("mx; x (", "a", ""), ("mx; x (", '"a"', ""), ("mx; x (", "(a)", ""),
                                  ("mx; ", ".a=", " ("), ("mx; ", "a ", "("), ("mx; ", "a=b;", '"'), ("mx; a", " ", '"'),
                                  ('mx; reason="', "\\a", ""), ("mx; ", "()", ")"), ("mx; ", "a=()", ""), ("", ";", "")):
            self.assertEqual(self.signers(start + piece * (size // len(piece)) + end), [], piece)
        self.assertLess(time.monotonic() - started, 5)
        long = "mx.example.net; spf=pass smtp.mailfrom=" + "a" * 9000 + "; dkim=pass header.d=example.com"
        self.assertEqual(self.signers(long), ["example.com"])
        self.assertEqual(self.signers(long + ".attacker.example"), ["example.com.attacker.example"])

    def test_a_subject_that_cannot_be_read_does_not_hold_up_the_rest(self):
        odd = b"From: any@else.example\nSubject: New contact =?utf-7?q?+2AA-?=\nContent-Type: text/plain\n\nhi\n"
        imap = FakeImap({b"1": odd, b"2": make_email("Name: Ana", subject="New contact")})
        with self.assertLogs("inbox", level="WARNING"):
            count, sent = check(imap, inbox(subject="New contact", fields=["Name"], sender="", dkim_domain=""))
        self.assertEqual(count, 1)
        self.assertIn("Subject: ?", sent[0])
        self.assertEqual(imap.flags, {b"1": {FAILED}, b"2": {SEEN}})

    def test_dkim_header_i_and_checks_switched_off(self):
        gmail_style = "mx.example.net; dkim=pass header.i=@example.com header.s=s1"
        count, _ = check(FakeImap({b"1": make_email("Name: A", subject="New contact", auth=gmail_style)}))
        self.assertEqual(count, 1)
        anyone = FakeImap({b"1": make_email("Name: B", subject="New contact", sender="any@else.example", auth=None)})
        count, _ = check(anyone, inbox(subject="New contact", sender="", dkim_domain=""))
        self.assertEqual(count, 1)

    def test_too_big_is_not_downloaded(self):
        imap = FakeImap({b"1": make_email("Name: Big", subject="New contact: big")}, sizes={b"1": 50 * 1024 * 1024})
        with self.assertLogs("inbox", level="INFO"):
            count, sent = check(imap)
        self.assertEqual(count, 0)
        self.assertEqual(sent, ["⚠️ A form email is too big to forward (50.0 MB).\nSubject: New contact: big\n"
                                "Read it in the mailbox."])
        self.assertEqual(imap.flags[b"1"], {FAILED})
        self.assertNotIn((b"1", "(BODY.PEEK[])"), imap.fetched)

    def test_a_few_per_check(self):
        imap = FakeImap({str(i).encode(): make_email(f"Name: {i}", subject="New contact") for i in range(1, 16)})
        self.assertEqual(check(imap)[0], inbox_module.MAX_PER_CHECK)
        self.assertEqual(check(imap)[0], 15 - inbox_module.MAX_PER_CHECK)

    def test_telegram_down_leaves_the_email_for_the_next_check(self):
        imap = FakeImap({b"1": make_email("Name: Ana", subject="New contact")})
        box = inbox(subject="New contact", fields=["Name"])
        for status in (None, 401, 403, 429, 502):  # nothing to do with what the email says
            def send(text):
                raise telegram.TelegramError("sendMessage: no", status=status)

            with self.assertRaises(ForwardError):
                check(imap, box, send)
            self.assertEqual(imap.flags[b"1"], set())
        self.assertEqual(check(imap, box)[0], 1)

    def test_the_notice_about_the_rejected_ones_waits_for_telegram(self):
        imap = FakeImap({str(i).encode(): make_email("x", subject="New contact", sender="web@evil.example")
                         for i in range(3)})
        box = inbox(subject="New contact")

        def send(text):
            raise telegram.TelegramError("sendMessage: timed out")

        with self.assertLogs("inbox", level="WARNING"):
            check(imap, box, send)
        self.assertIn("Not forwarded: 3 email(s)", check(imap, box)[1][0])
        self.assertEqual(check(imap, box)[1], [])

    def test_an_email_telegram_refuses_gets_a_notice(self):
        imap = FakeImap({b"1": make_email("Name: Ana", subject="New contact: Ana")})
        sent = []

        def send(text):
            if "Name: Ana" in text:
                raise telegram.TelegramError("sendMessage: HTTP 400 Bad Request", status=400)
            sent.append(text)

        with self.assertLogs("inbox", level="WARNING"):
            check(imap, send=send)
        self.assertEqual(sent, ["⚠️ A form email could not be forwarded.\nSubject: New contact: Ana\nRead it in the mailbox."])
        self.assertEqual(imap.flags[b"1"], {FAILED})

    def test_an_email_the_server_wont_hand_over(self):
        imap = FakeImap({b"1": make_email("Name: A", subject="New contact"),
                         b"2": make_email("Name: B", subject="New contact")}, broken={b"1"})
        with self.assertLogs("inbox", level="WARNING"):
            count, sent = check(imap)
        self.assertEqual(count, 1)
        self.assertEqual(sent, ["⚠️ A form email could not be forwarded.\nSubject: ?\nRead it in the mailbox.",
                                "📬 New contact from your website\n\nName: B"])
        self.assertEqual(imap.flags, {b"1": {FAILED}, b"2": {SEEN}})

    def test_a_server_without_keywords_marks_it_as_read(self):
        for keywords in (False, None):
            imap = FakeImap({b"1": make_email("Name: X", subject="New contact", sender="web@evil.example")},
                            keywords=keywords)
            with self.assertLogs("inbox", level="INFO"):
                check(imap)
            self.assertEqual(imap.flags[b"1"], {SEEN}, keywords)
        self.assertEqual(imap.searched, ("UNSEEN", "SUBJECT", '"New contact"'))


class FakeTelegram:
    def __init__(self):
        self.texts = []
        self.extra = []
        self.fails = False

    def send(self, chat_id, text, **extra):
        if self.fails:
            raise telegram.TelegramError("sendMessage: network is unreachable", temporary=True)
        self.texts.append(text)
        self.extra.append(extra)


class BrokenInbox:
    user = "contact@example.com"

    def __init__(self, error=None):
        self.error = error

    def check(self, send):
        if self.error:
            raise self.error
        return 0


class WatcherTest(unittest.TestCase):
    def setUp(self):
        messages.set_language("en")

    def test_alerts_once_after_several_failures_and_on_recovery(self):
        box, tg = BrokenInbox(OSError("login failed\nInjected: line")), FakeTelegram()
        watcher = form_to_telegram.Watcher(box, tg, 42, failures_before_alert=3)
        with self.assertLogs("form-to-telegram", level="WARNING") as logs:
            for _ in range(5):
                watcher.check_once()
        self.assertEqual(len(tg.texts), 1)
        self.assertIn("Can't read the mailbox", tg.texts[0])
        self.assertIn("OSError", tg.texts[0])
        self.assertFalse(any("\n" in line for line in logs.output))
        box.error = None
        watcher.check_once()
        watcher.check_once()
        self.assertEqual(len(tg.texts), 2)
        self.assertIn("again", tg.texts[1])

    def test_the_alert_waits_for_telegram(self):
        box, tg = BrokenInbox(OSError("no route to host")), FakeTelegram()
        watcher = form_to_telegram.Watcher(box, tg, 42, failures_before_alert=2)
        tg.fails = True  # the whole network is down
        with self.assertLogs("form-to-telegram", level="WARNING"):
            for _ in range(4):
                watcher.check_once()
            tg.fails = False
            watcher.check_once()
            self.assertEqual(len(tg.texts), 1)
            tg.fails, box.error = True, None
            watcher.check_once()
        tg.fails = False
        watcher.check_once()
        watcher.check_once()
        self.assertEqual([text[0] for text in tg.texts], ["⚠", "✅"])

    def test_no_news_of_a_recovery_nobody_knew_about(self):
        box, tg = BrokenInbox(OSError("no route to host")), FakeTelegram()
        watcher = form_to_telegram.Watcher(box, tg, 42, failures_before_alert=1)
        tg.fails = True
        with self.assertLogs("form-to-telegram", level="WARNING"):
            watcher.check_once()
        tg.fails, box.error = False, None
        watcher.check_once()
        self.assertEqual(tg.texts, [])

    def test_slows_down_while_the_mailbox_fails(self):
        watcher = form_to_telegram.Watcher(BrokenInbox(OSError("login failed")), FakeTelegram(), 42,
                                           every=60, failures_before_alert=2)
        waits = []

        class Stop(threading.Event):
            def wait(self, seconds):
                waits.append(seconds)
                if len(waits) == 3:
                    watcher.inbox.error = None
                if len(waits) == 4:
                    self.set()

        with self.assertLogs("form-to-telegram", level="WARNING"):
            watcher.loop(Stop())
        self.assertEqual(waits, [60, 300, 300, 60])

    def test_telegram_failing_is_not_the_mailbox_failing(self):
        box, tg = BrokenInbox(ForwardError("TelegramError: 'timed out'")), FakeTelegram()
        watcher = form_to_telegram.Watcher(box, tg, 42, failures_before_alert=1)
        with self.assertLogs("form-to-telegram", level="WARNING"):
            watcher.check_once()
        self.assertEqual((watcher.failures, tg.texts), (0, []))

    def test_no_link_previews(self):
        tg = FakeTelegram()
        form_to_telegram.Watcher(BrokenInbox(), tg, 42).send("https://example.com")
        self.assertEqual(tg.extra, [{"link_preview_options": {"is_disabled": True}}])

    def test_build_from_config(self):
        values = {"TELEGRAM_CHAT_ID": "42", "BOT_TOKEN": "123:TEST", "IMAP_HOST": "imap.example.com",
                  "IMAP_USER": "u", "IMAP_PASSWORD": "p", "FIELDS": "Name, Email", "LANGUAGE": "es",
                  "FORM_FROM": "Web@Example.com"}
        watcher = form_to_telegram.build(config.Config(values))
        self.assertEqual(watcher.inbox.fields, ["Name", "Email"])
        self.assertEqual(watcher.chat_id, 42)
        self.assertEqual((watcher.inbox.sender, watcher.inbox.dkim_domain), ("web@example.com", "example.com"))
        for extra, expected in (({"DKIM_DOMAIN": "off"}, ("web@example.com", "")),
                                ({"DKIM_DOMAIN": "mail.example.com"}, ("web@example.com", "mail.example.com")),
                                ({"FORM_FROM": "any"}, ("", ""))):
            box = form_to_telegram.build(config.Config({**values, **extra})).inbox
            self.assertEqual((box.sender, box.dkim_domain), expected, extra)
        for broken in ({"FORM_FROM": ""}, {"FORM_FROM": "example.com"}, {"TELEGRAM_CHAT_ID": ""},
                       {"TELEGRAM_CHAT_ID": "@me"}, {"CHECK_EVERY_SECONDS": "0"}, {"IMAP_PORT": "imaps"}):
            with self.assertRaises(config.ConfigError, msg=broken):
                form_to_telegram.build(config.Config({**values, **broken}))
        with self.assertRaises(telegram.TelegramError):
            form_to_telegram.build(config.Config({**values, "BOT_TOKEN": "REPLACE_ME"}))

    def test_errors_are_one_short_line(self):
        text = inbox_module.describe(ValueError("bad\r\nInjected: " + "x" * 500))
        self.assertTrue(text.startswith("ValueError: "))
        self.assertNotIn("\n", text)
        self.assertLessEqual(len(text), len("ValueError: ") + 200)


class CommandLineTest(unittest.TestCase):
    """--check and what the service does with wrong settings."""

    def run_main(self, *argv, imap=None, **settings):
        values = {"TELEGRAM_CHAT_ID": "42", "BOT_TOKEN": "123:TEST", "IMAP_HOST": "imap.example.com",
                  "IMAP_USER": "contact@example.com", "IMAP_PASSWORD": "secret-password", "SUBJECT_KEYWORD": "New contact",
                  "FORM_FROM": "web@example.com", "FIELDS": "Name,Phone", "MESSAGE_START": "Message", **settings}
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "settings.env")
            with open(path, "w", encoding="utf-8") as f:
                f.writelines(f"{key}={value}\n" for key, value in values.items())
            out = io.StringIO()
            with mock.patch("imaplib.IMAP4_SSL", imap or FakeImap({})), contextlib.redirect_stdout(out), \
                    mock.patch.object(telegram.Telegram, "call", return_value={"username": "leads_bot"}) as call:
                code = form_to_telegram.main([*argv, path])
        self.methods = [c.args[0] for c in call.call_args_list]
        self.assertNotIn("secret-password", out.getvalue())
        return code, out.getvalue()

    def test_everything_works(self):
        imap = FakeImap({b"1": make_email("Name: Ana\nMessage: Hello", subject="New contact: Ana"),
                         b"2": make_email("x", subject="Newsletter")})
        code, out = self.run_main("--check", imap=imap)
        self.assertEqual(code, 0, out)
        self.assertIn("ok   Telegram: @leads_bot can write to the chat 42", out)
        self.assertIn('ok   Mailbox: contact@example.com can read INBOX; 2 form email(s) waiting', out)
        self.assertIn("ok   Last form email: it would be forwarded, signed by example.com according to mx.example.net; "
                      "fields found: Name; empty or not there: Phone; the message too", out)
        self.assertNotIn("Ana", out)  # nothing about the visitor
        self.assertEqual(self.methods, ["getMe", "sendChatAction"])
        self.assertEqual((imap.flags, imap.selected), ({b"1": set(), b"2": set()}, ('"INBOX"', True)))

    def test_what_is_wrong_with_the_last_email(self):
        def last(sender="web@example.com", auth=DKIM_OK, **settings):
            imap = FakeImap({b"1": make_email("Name: Ana", subject="New contact", sender=sender, auth=auth)})
            return self.run_main("--check", imap=imap, **settings)

        code, out = last(sender="wordpress@example.com")
        self.assertIn("FAIL Last form email: it comes from wordpress@example.com, not from FORM_FROM (web@example.com)", out)
        self.assertEqual(code, 1)
        code, out = last(auth=None)
        self.assertIn("does not say that it has a valid DKIM signature", out)
        code, out = last(auth="mx.example.net; dkim=pass header.d=mailer.example")
        self.assertIn("the signature is of mailer.example, not of example.com", out)
        code, out = last(DKIM_CHECKED_BY="mx.other.example")
        self.assertIn("the one who says that its signature is valid is mx.example.net, not DKIM_CHECKED_BY "
                      "(mx.other.example)", out)
        self.assertEqual(code, 1)
        code, out = last(FIELDS="Company,Phone")
        self.assertIn("but as it is, the subject and the text: none of the FIELDS (Company, Phone) has anything there", out)
        self.assertEqual(code, 0)
        code, out = last(DKIM_DOMAIN="off")
        self.assertIn("!!   Last form email: DKIM_DOMAIN is off, but example.com signed it", out)
        self.assertEqual(code, 0)
        code, out = last(auth=None, DKIM_DOMAIN="off")
        self.assertNotIn("!!", out)

    def test_nothing_to_look_at_or_too_big(self):
        code, out = self.run_main("--check")
        self.assertIn("off  Last form email: there is none with that subject yet", out)
        self.assertEqual(code, 0)
        imap = FakeImap({b"1": make_email("Name: Ana", subject="New contact")}, sizes={b"1": 50 * 1024 * 1024})
        code, out = self.run_main("--check", imap=imap)
        self.assertIn("too big: you would only get a notice", out)

    def test_the_mailbox_does_not_open(self):
        code, out = self.run_main("--check", IMAP_FOLDER="Missing")
        self.assertIn("FAIL Mailbox: the folder 'Missing' can't be opened", out)
        self.assertEqual(code, 1)

        def refused(*args, **kwargs):
            raise ssl.SSLError("wrong version number")

        code, out = self.run_main("--check", imap=refused, IMAP_PORT="143")
        self.assertIn("FAIL Mailbox: imap.example.com, port 143: ", out)
        self.assertIn("IMAP_PORT has to be the one for SSL/TLS", out)

    def test_wrong_settings(self):
        for broken in ({"FORM_FROM": ""}, {"BOT_TOKEN": "REPLACE_ME"}, {"LANGUAGE": "fr"}):
            code, out = self.run_main("--check", **broken)
            self.assertIn("FAIL Settings: ", out)
            self.assertEqual(code, 1)
            with self.assertLogs("form-to-telegram", level="ERROR"):
                self.assertEqual(self.run_main(**broken)[0], 78)  # systemd does not try again
        code, out = self.run_main("--check", FORM_FORM="x")
        self.assertIn("!!   Settings: FORM_FORM is not one of the settings", out)

    def test_the_unit_and_the_example_are_right(self):
        with open(os.path.join(ROOT, "systemd", "form-to-telegram.service"), encoding="utf-8") as f:
            self.assertIn(f"RestartPreventExitStatus={config.EXIT_CODE}\n", f.read())
        cfg = config.load(os.path.join(ROOT, "form-to-telegram.env.example"))
        cfg["BOT_TOKEN"], cfg["TELEGRAM_CHAT_ID"] = "123:TEST", "42"
        form_to_telegram.build(cfg)


class MessagesTest(unittest.TestCase):
    def test_same_keys_and_placeholders(self):
        def fields(text):
            return {name for _, name, _, _ in string.Formatter().parse(text) if name}

        for key, text in messages.TEXTS["en"].items():
            self.assertEqual(fields(messages.TEXTS["es"][key]), fields(text), key)
        self.assertEqual(set(messages.TEXTS["es"]), set(messages.TEXTS["en"]))


if __name__ == "__main__":
    unittest.main()
