import email
import email.policy
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "app"))

import mailer  # noqa: E402
from config import Config, ConfigError  # noqa: E402

from tests.fakes import SmtpServer  # noqa: E402

TO = mailer.addresses("client@example.com")


class AddressesTest(unittest.TestCase):
    def test_what_people_write(self):
        for text, expected in {
            "": [],
            "ana@example.com": [("", "ana@example.com")],
            "ana@example.com, luis@example.com": [("", "ana@example.com"), ("", "luis@example.com")],
            "ana@example.com;luis@example.com,": [("", "ana@example.com"), ("", "luis@example.com")],
            "Ana López <ana@example.com>, luis@example.com": [("Ana López", "ana@example.com"), ("", "luis@example.com")],
            "luis@example.com,Ana López<ana@example.com>": [("", "luis@example.com"), ("Ana López", "ana@example.com")],
            "Your Company, S.L. <billing@example.com>": [("Your Company, S.L.", "billing@example.com")],
            '"Pérez, Ana" <ana@example.com>, <b@example.com>': [("Pérez, Ana", "ana@example.com"), ("", "b@example.com")],
            'Juan "Rubio" Gil <juan@example.com>': [('Juan "Rubio" Gil', "juan@example.com")],
            "ana@example.com <ana@example.com>": [("ana@example.com", "ana@example.com")],
            "hola@peluquería.example": [("", "hola@xn--peluquera-n5a.example")],
            "ana@example.com (Ana López), luis@example.com": [("Ana López", "ana@example.com"), ("", "luis@example.com")],
            '"ana@example.com, luis@example.com"': [("", "ana@example.com"), ("", "luis@example.com")],
            '"Your Company, S.L. <billing@example.com>"': [("Your Company, S.L.", "billing@example.com")],
            "'ana@example.com'": [("", "ana@example.com")],
            "Co 2.0, S.L. <me@example.com>": [("Co 2.0, S.L.", "me@example.com")],
            '"Site.com, Inc." <me@example.com>': [("Site.com, Inc.", "me@example.com")],
        }.items():
            found = [(address.display_name, address.addr_spec) for address in mailer.addresses(text)]
            self.assertEqual(found, expected, text)

    def test_what_is_not_an_address(self):
        for text in ("ana", "Your Company", "Ana <ana>", "ana@example.com luis@example.com", "a@b@example.com",
                     "ana@example.com Luis <luis@example.com>", "luis@example.com, ana", "ana@ñ..example",
                     "luis.example.com, Ana <ana@example.com>", "mailto:ana@example.com", "['ana@example.com']"):
            with self.assertRaises(ValueError, msg=text):
                mailer.addresses(text)
        with self.assertRaises(ConfigError) as raised:
            mailer.recipients(Config(REPORT_TO="ana@example.com, luis"), "REPORT_TO")
        self.assertEqual(str(raised.exception), "REPORT_TO: 'luis' is not an email address")

    def test_a_mailbox_of_the_mail_server_itself(self):
        """Only without security: with a server on the internet, a name on its own is an address that is not finished."""
        for to in ("root", "root, ana@example.com", "ana@example.com, web-master, root"):
            found = mailer.recipients(Config(REPORT_TO=to, SMTP_SECURITY="none"), "REPORT_TO")
            self.assertEqual(mailer.listed(found), to)
            with self.assertRaises(ConfigError):
                mailer.recipients(Config(REPORT_TO=to), "REPORT_TO")
        with self.assertRaises(ConfigError):
            mailer.recipients(Config(REPORT_TO="Ana Pérez, root", SMTP_SECURITY="none"), "REPORT_TO")

    def test_the_name_of_the_sender_may_look_like_anything(self):
        for name in ("J.M.Pérez, S.L.", "Site.com, Inc.", "luis.example.com, Ana", "Acme, S.L."):
            for security in ("starttls", "none"):
                found = mailer.sender(Config(SMTP_FROM=f"{name} <me@example.com>", SMTP_SECURITY=security))
                self.assertEqual((found.display_name, found.addr_spec), (name, "me@example.com"))

    def test_the_sender_is_only_one(self):
        self.assertEqual(mailer.sender(Config(SMTP_FROM="Co, S.L. <me@example.com>")).addr_spec, "me@example.com")
        for text in ("", "me@example.com, you@example.com", "Your Company"):
            with self.assertRaises(ConfigError, msg=text):
                mailer.sender(Config(SMTP_FROM=text))


class MailerTest(unittest.TestCase):
    """Against a real SMTP server, on this machine."""

    def server(self, slow=0, **answers):
        server = SmtpServer({key.replace("_", " "): answer for key, answer in answers.items()}, slow)
        self.addCleanup(server.close)
        self.settings = Config(SMTP_HOST="127.0.0.1", SMTP_PORT=str(server.port), SMTP_SECURITY="none",
                               SMTP_USER="user@example.com", SMTP_PASSWORD="TEST_PASSWORD",
                               SMTP_FROM="Your Company <reports@example.com>")
        return server

    def send(self, to=TO, **options):
        return mailer.send(self.settings, to, "Subject", "Plain text", **options)

    def test_an_email(self):
        server = self.server()
        self.assertEqual(self.send(html="<p>Hello</p>", attachments=[("ñ.pdf", b"%PDF-1.7", "application/pdf")]), {})
        ((sender, to, text),) = server.received
        self.assertEqual((sender, to), ("reports@example.com", ["client@example.com"]))
        msg = email.message_from_bytes(text, policy=email.policy.default)
        self.assertEqual(msg["To"], "client@example.com")
        self.assertEqual(msg["From"], "Your Company <reports@example.com>")
        self.assertTrue(msg["Message-ID"].endswith("@example.com>"))
        self.assertEqual(msg.get_body(("html",)).get_content().strip(), "<p>Hello</p>")
        self.assertEqual(msg.get_body(("plain",)).get_content().strip(), "Plain text")
        (attachment,) = list(msg.iter_attachments())
        self.assertEqual((attachment.get_filename(), attachment.get_content()), ("ñ.pdf", b"%PDF-1.7"))

    def test_names_with_commas_and_accents(self):
        """To a server that only wants plain ASCII between the < >, like most."""
        server = self.server()
        self.settings["SMTP_FROM"] = "Peluquería Ana, S.L. <reports@example.com>"
        self.send(mailer.addresses("Ana López <ana@example.com>, luis@example.com"))
        ((sender, to, text),) = server.received
        self.assertEqual((sender, to), ("reports@example.com", ["ana@example.com", "luis@example.com"]))
        msg = email.message_from_bytes(text, policy=email.policy.default)
        ((sender,), to) = (msg[name].addresses for name in ("From", "To"))
        self.assertEqual((sender.display_name, sender.addr_spec), ("Peluquería Ana, S.L.", "reports@example.com"))
        self.assertEqual([address.display_name for address in to], ["Ana López", ""])

    def test_to_and_from_a_mailbox_of_the_server(self):
        server = self.server()
        self.settings["SMTP_FROM"] = "agency"
        self.assertEqual(self.send(mailer.recipients(Config(self.settings, REPORT_TO="root"), "REPORT_TO")), {})
        ((sender, to, text),) = server.received
        self.assertEqual((sender, to), ("agency", ["root"]))
        self.assertTrue(email.message_from_bytes(text)["Message-ID"].endswith("@localhost>"))

    def test_a_copy_that_the_client_does_not_see(self):
        server = self.server()
        self.assertEqual(self.send(copy_to=mailer.addresses("me@example.com, you@example.com")), {})
        self.assertEqual([to for _, to, _ in server.received],
                         [["client@example.com"], ["me@example.com", "you@example.com"]])
        self.assertEqual(server.received[0][2], server.received[1][2])
        self.assertNotIn(b"me@example.com", server.received[0][2])

    def test_no_copy_of_what_the_client_did_not_get(self):
        for answers in ({"rcpt_to:<client": "550 No such user"}, {".": "554 Looks like spam"}, {".": None}):
            server = self.server(**answers)
            with self.assertRaises(mailer.MailError):
                self.send(copy_to=mailer.addresses("me@example.com"))
            self.assertEqual((server.received, server.commands.count("rcpt TO:<me@example.com>")), ([], 0))

    def test_a_copy_that_fails(self):
        for answer, why in (("550 No such user", "550 No such user"), (None, "Connection unexpectedly closed")):
            server = self.server(**{"rcpt_to:<me@": answer})
            refused = self.send(copy_to=mailer.addresses("me@example.com"))
            self.assertEqual(refused, {"me@example.com": why})
            self.assertEqual(mailer.reasons(refused), f"me@example.com ({why})")
            self.assertEqual(len(server.received), 1)

    def test_a_reference_makes_the_message_id(self):
        """Whatever it is called: a file of the reports folder can have any name."""
        def message_id(reference):
            return mailer.build(TO[0], TO, "Subject", "Text", reference=reference)["Message-ID"]

        self.assertRegex(message_id("report peluquería a"), "^<[0-9a-f]{40}@example.com>$")
        self.assertEqual(message_id("report a b"), message_id("report a b"))
        self.assertEqual(len({message_id(name) for name in ("report a b", "report a-b", None, "")}), 4)

    def test_a_subject_is_a_single_line(self):
        msg = mailer.build(TO[0], TO, "Weekly report\r\nBcc: x@example.com", "Text")
        self.assertEqual(msg["Subject"], "Weekly report Bcc: x@example.com")

    def test_some_address_is_refused(self):
        server = self.server(**{"rcpt_to:<bad@": "550 No such user"})
        self.assertEqual(self.send(mailer.addresses("bad@example.com, client@example.com")),
                         {"bad@example.com": "550 No such user"})
        self.assertEqual(server.received[0][1], ["client@example.com"])

    def test_the_server_hangs_up_at_one_of_the_addresses(self):
        """Then nobody has it: neither that one, nor the ones before and after."""
        for first in ("bad@example.com, client@example.com", "client@example.com, bad@example.com, c@example.com"):
            server = self.server(**{"rcpt_to:<bad@": "421 Too busy"})
            with self.assertRaises(mailer.MailError) as raised:
                self.send(mailer.addresses(first))
            self.assertIn("client@example.com: 421 Too busy", str(raised.exception))
            self.assertFalse(raised.exception.maybe)
            self.assertEqual(server.received, [])

    def test_every_address_is_refused(self):
        server = self.server(rcpt="550 No such user")
        with self.assertRaises(mailer.MailError) as raised:
            self.send()
        self.assertEqual(str(raised.exception), "client@example.com: 550 No such user")
        self.assertFalse(raised.exception.maybe)
        self.assertEqual(server.received, [])

    def test_wrong_password(self):
        self.server(auth="535 Bad username or password")
        with self.assertRaises(mailer.MailError) as raised:
            self.send()
        self.assertEqual(str(raised.exception),
                         f"127.0.0.1:{self.settings['SMTP_PORT']}: 535 Bad username or password")

    def test_the_email_is_refused(self):
        self.server(**{".": "554 Looks like spam"})
        with self.assertRaises(mailer.MailError) as raised:
            self.send()
        self.assertEqual((str(raised.exception), raised.exception.maybe), ("554 Looks like spam", False))

    def test_the_answer_to_the_email_is_lost(self):
        self.server(**{".": None})
        with self.assertRaises(mailer.MailError) as raised:
            self.send()
        self.assertTrue(raised.exception.maybe)

    def test_a_server_that_takes_its_time(self):
        """It has the email already: to stop waiting for its answer is to send it twice."""
        with mock.patch.object(mailer, "TIMEOUT", 0.3):
            server = self.server(slow=0.8)
            self.assertEqual(self.send(copy_to=TO), {})
            self.assertEqual(len(server.received), 2)
            with mock.patch.object(mailer, "PATIENCE", 0.3), self.assertRaises(mailer.MailError) as raised:
                self.send()
        self.assertTrue(raised.exception.maybe)

    def test_what_happens_once_it_is_sent_does_not_matter(self):
        for answer in (None, "500 What?"):
            server = self.server(quit=answer)
            self.assertEqual(self.send(), {})
            self.assertEqual(len(server.received), 1)

    def test_nobody_there(self):
        self.server().close()
        with self.assertRaises(mailer.MailError) as raised:
            self.send()
        self.assertIn(f"127.0.0.1:{self.settings['SMTP_PORT']}: ", str(raised.exception))
        self.assertFalse(raised.exception.maybe)

    def test_check_sends_nothing(self):
        server = self.server()
        self.assertEqual(mailer.check(self.settings), "127.0.0.1 takes the login, and reports@example.com as the sender")
        self.assertEqual(server.received, [])
        self.assertEqual([command.split()[0].lower() for command in server.commands],
                         ["ehlo", "auth", "mail", "rset", "quit"])

    def test_check_tells_what_is_wrong(self):
        self.server(mail="553 Sender not allowed")
        with self.assertRaises(mailer.MailError) as raised:
            mailer.check(self.settings)
        self.assertEqual(str(raised.exception),
                         "127.0.0.1 does not take reports@example.com as the sender: 553 Sender not allowed")


class SecurityTest(unittest.TestCase):
    SETTINGS = Config(SMTP_HOST="smtp.example.com", SMTP_USER="user@example.com", SMTP_PASSWORD="TEST_PASSWORD",
                      SMTP_FROM="reports@example.com")

    def connect(self, **changes):
        with mock.patch.object(mailer, "_Smtp") as plain, mock.patch.object(mailer, "_SmtpSsl") as ssl:
            mailer.connect(Config(self.SETTINGS, **changes))
        return plain, ssl

    def test_starttls_by_default(self):
        plain, ssl = self.connect()
        self.assertEqual(plain.call_args[0], ("smtp.example.com", 587))
        self.assertEqual([call[0] for call in plain.return_value.method_calls], ["starttls", "login"])
        self.assertTrue(plain.return_value.starttls.call_args[1]["context"].check_hostname)
        ssl.assert_not_called()

    def test_ssl(self):
        plain, ssl = self.connect(SMTP_SECURITY="ssl")
        self.assertEqual(ssl.call_args[0], ("smtp.example.com", 465))
        self.assertTrue(ssl.call_args[1]["context"].check_hostname)
        self.assertEqual([call[0] for call in ssl.return_value.method_calls], ["login"])
        plain.assert_not_called()

    def test_plain_relay_without_login(self):
        plain, _ = self.connect(SMTP_SECURITY="none", SMTP_USER="")
        self.assertEqual(plain.call_args[0], ("smtp.example.com", 25))
        self.assertEqual(plain.return_value.method_calls, [])

    def test_custom_port(self):
        plain, _ = self.connect(SMTP_PORT="2525")
        self.assertEqual(plain.call_args[0], ("smtp.example.com", 2525))

    def test_wrong_settings(self):
        for change in (dict(SMTP_SECURITY="tls1"), dict(SMTP_PORT="0"), dict(SMTP_PORT="smtp")):
            with self.assertRaises(ConfigError, msg=change):
                self.connect(**change)

    def test_missing_settings(self):
        self.assertEqual(mailer.missing_settings(Config()), ["SMTP_HOST", "SMTP_FROM"])
        self.assertEqual(mailer.missing_settings(self.SETTINGS), [])


if __name__ == "__main__":
    unittest.main()
