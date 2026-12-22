# Contact form (email) → Telegram

Get a **Telegram** message the moment someone submits the contact form on your website —
**without touching your site's code**. The form already emails you; this small service watches that
mailbox over **IMAP** and forwards each new form email to your chat.

Python 3.9+, standard library only, run by systemd.

> 🇪🇸 [Versión en español](README.es.md)

---

## How it works

```
Website form ──email──▶ your mailbox ◀──IMAP every 60 s── form-to-telegram ──▶ Telegram
```

- Every `CHECK_EVERY_SECONDS` it looks for **unread** emails whose subject contains
  `SUBJECT_KEYWORD`. The rest of the inbox is left exactly as it is.
- Only emails **from your website** go through: sent from `FORM_FROM` and, by default, with a DKIM
  signature of that domain checked by your mailbox server (see [Checking the sender](#checking-the-sender)).
  Anyone can send you an email with the right subject; this keeps fakes out of your chat.
- Each match is turned into a short message and sent to your chat, then **marked as read**, so you
  are not notified twice, not even if the connection drops between one thing and the other.
- If you list the labels your form uses (`FIELDS=Name,Email,Phone`), it pulls those values out
  (`Name: Ana`, or the label on one line and the value on the next). `MESSAGE_START` /
  `MESSAGE_END` grab the free-text message, up to the last line that starts like `MESSAGE_END`: a visitor
  who happens to write one does not cut it short. Without them, or if none of your labels is there, you get
  the subject and the body. The names of the attached files are listed too, and a text too long for Telegram
  says that the rest is in the mailbox.
- Every email is handled on its own, so a broken one never holds up the rest. One that is too big
  (over 5 MB, never downloaded) or can't be read gets a short notice with its subject instead; one
  that does not come from your website is left out, with one message per check saying how many. Those
  emails stay unread in the mailbox with the IMAP keyword `$FormFailed`, so they are not fetched
  again (on a server that does not take keywords, they are marked as read instead).
- At most 10 emails per check; the rest come on the next one. Link previews are off, and if Telegram
  asks to slow down, it waits as asked.
- If the mailbox can't be read several times in a row (`FAILURES_BEFORE_ALERT`, 5 by default), it
  tells you once, and again when it works. Meanwhile it tries every 5 minutes, because many mail
  servers block whoever keeps trying a wrong password. If it is Telegram that fails, the email waits
  for the next check, still unread.
- The IMAP server's certificate is verified, and the bot only sends messages, so you can reuse any
  bot you already have.

Example of what arrives:

```
📬 New contact from example.com

Name: Ana López
Email: ana@example.com
Phone: 600 000 000

💬 Message:
I'd like a quote for a new website.
```

---

## Install

```bash
git clone https://github.com/miguelmartt/vertice-automations.git
cd vertice-automations
sudo bash templates/form-email-to-telegram/install.sh
```

Then edit `/etc/form-to-telegram/form-to-telegram.env`:

| Setting | Meaning |
|---|---|
| `TELEGRAM_CHAT_ID`, `BOT_TOKEN` | your chat ID ([@userinfobot](https://t.me/userinfobot)) and a bot from [@BotFather](https://t.me/BotFather) |
| `IMAP_HOST`, `IMAP_PORT`, `IMAP_USER`, `IMAP_PASSWORD`, `IMAP_FOLDER` | the mailbox that receives the form emails (IMAP over SSL, port 993) |
| `SUBJECT_KEYWORD` | text the form emails have in their subject; empty = every email from `FORM_FROM` |
| `FORM_FROM` | required: the From address your website sends the form emails with; `any` = every sender (not recommended) |
| `DKIM_DOMAIN` | the domain whose DKIM signature must pass; empty = the domain of `FORM_FROM`, `off` = no DKIM check |
| `DKIM_CHECKED_BY` | optional, the server whose word counts for that signature (see [Checking the sender](#checking-the-sender)) |
| `SITE_NAME` | optional, shown in the title |
| `FIELDS` | optional, comma-separated labels to pull out, in order |
| `MESSAGE_START`, `MESSAGE_END` | optional, how the line where the free-text message starts begins, and the one where it ends |
| `LANGUAGE` | `en` or `es` |
| `CHECK_EVERY_SECONDS`, `FAILURES_BEFORE_ALERT` | how often to check, and when to complain |

Send yourself a test through the form, check the settings and start it:

```bash
sudo -u form-to-telegram python3 /opt/form-to-telegram/app/form_to_telegram.py --check
sudo systemctl enable --now form-to-telegram
journalctl -u form-to-telegram -f
```

`--check` opens the mailbox (read-only) and the bot, and says whether the last form email would be
forwarded, which fields it finds in it and, if not, why. It sends no message, marks nothing as read and
never shows what the visitor wrote, so it is just as safe later, with the service running.

Emails that are already unread when it starts are forwarded too: mark the old ones as read first. If you
also use [VertiGuard](../vertiguard/), add `form-to-telegram` to its `SERVICES` and it will tell you if
this service ever stops.

The service runs as its own user with systemd hardening (`ProtectSystem=strict`, `NoNewPrivileges`,
no capabilities, a system call filter, only IP and local sockets…) and caps of 256 MB of memory and
half a CPU; it needs nothing but network access.

### Checking the sender

`--check` tells you if the last form email passes, and which server says so. To see it for yourself, open
one of your form emails in your mail client and look at its source ("Show original", "View source"). The
**first** `Authentication-Results:` line is the one your mailbox server added, and it should say
`dkim=pass` with `header.d=example.com` (or `header.i=@example.com`), your domain. Only that first line
counts: any further down came with the email, and the sender could have written them.

- If it does, set `FORM_FROM` to the address in the email's `From:` and leave `DKIM_DOMAIN` empty (or
  set it to the `header.d` domain if it is not the one in `FORM_FROM`).
- If there is no such line, or it does not pass, your website sends without DKIM. Turn DKIM on for your
  domain at your email provider if you can; until then, `DKIM_DOMAIN=off` checks only `FORM_FROM`,
  which anyone can fake.
- Some servers add no such line to an email without a signature, and then the first one could be the
  sender's own. To close that gap, put in `DKIM_CHECKED_BY` the name your server starts the line with, which
  `--check` shows: `mx.example.net`. If your provider has several and it changes from one email to another,
  start with a dot what they have in common: `.example.net`.

Emails that fail the check stay unread in the mailbox, and the bot says how many were left out.

## Update

```bash
cd vertice-automations && git pull && sudo bash templates/form-email-to-telegram/install.sh
```

Your settings are kept. The installer restarts the service and makes sure it stays up.

From a release before the 2026-10-31 hardening: `FORM_FROM` is now required. Until it is in your
settings file, the installer updates the code but does not restart the service (the old one keeps
running); set it, check `DKIM_DOMAIN`, and run `systemctl restart form-to-telegram`.

The n8n version of this template is kept in the
[`n8n-final`](https://github.com/miguelmartt/vertice-automations/tree/n8n-final) tag.

## Tests

```bash
cd templates/form-email-to-telegram && python3 -m unittest discover -s tests -t .
```
