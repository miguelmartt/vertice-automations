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

TO = ["client@example.com"]


class MailerTest(unittest.TestCase):
    """Against a real SMTP server, on this machine."""

    def server(self, **answers):
        server = SmtpServer({key.replace("_", " "): answer for key, answer in answers.items()})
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
        self.assertEqual((sender, to), ("reports@example.com", TO))
        msg = email.message_from_bytes(text, policy=email.policy.default)
        self.assertEqual(msg["To"], "client@example.com")
        self.assertEqual(msg["From"], "Your Company <reports@example.com>")
        self.assertTrue(msg["Message-ID"].endswith("@example.com>"))
        self.assertEqual(msg.get_body(("html",)).get_content().strip(), "<p>Hello</p>")
        self.assertEqual(msg.get_body(("plain",)).get_content().strip(), "Plain text")
        (attachment,) = list(msg.iter_attachments())
        self.assertEqual((attachment.get_filename(), attachment.get_content()), ("ñ.pdf", b"%PDF-1.7"))

    def test_a_copy_that_the_client_does_not_see(self):
        server = self.server()
        self.send(copy_to=["me@example.com"])
        ((_, to, text),) = server.received
        self.assertEqual(to, ["client@example.com", "me@example.com"])
        self.assertNotIn(b"me@example.com", text)

    def test_a_reference_makes_the_message_id(self):
        server = self.server()
        self.send(reference="invoice-1")
        self.assertIn(b"Message-ID: <invoice-1@example.com>", server.received[0][2])

    def test_a_subject_is_a_single_line(self):
        msg = mailer.build("me@example.com", TO, "Weekly report\r\nBcc: x@example.com", "Text")
        self.assertEqual(msg["Subject"], "Weekly report Bcc: x@example.com")

    def test_some_address_is_refused(self):
        server = self.server(**{"rcpt_to:<bad@": "550 No such user"})
        self.assertEqual(self.send(["bad@example.com", *TO]), {"bad@example.com": "550 No such user"})
        self.assertEqual(server.received[0][1], TO)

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
