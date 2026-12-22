# Client / agency toolkit

A small Python service for freelancers and small agencies who look after sites for clients. It
lives on your server, runs under systemd and needs nothing but Python 3.9+ (standard library only,
no `pip`):

- **Client uptime monitor**: checks your clients' sites every 5 minutes and tells you on Telegram
  when one goes down, starts returning errors or comes back (and after how long), and when a
  certificate is about to expire without having been renewed. It keeps the history: the
  **availability of each client** and its outages, with a weekly summary.
- **Weekly analytics report**: each client gets an HTML email with their visitors, pageviews, top pages
  and top sources from [Plausible](https://plausible.io/) (or [Umami](https://umami.is/)), compared with
  the week before and, if you want, with the availability of their site.
- **Invoices**: a command that turns invoice data (JSON) into a PDF with a self-hosted
  [Gotenberg](https://gotenberg.dev/), emails it to the client and keeps a copy. And **recurring
  invoices** (every month, quarter or year), which the service sends on their day.

No paid SaaS: PDFs are rendered on your own server and the stats come from your analytics.

> 🇪🇸 [Versión en español](README.es.md)

---

## How it works

| Feature | Runs | Needs |
|---|---|---|
| Uptime monitor | Inside the service, every `UPTIME_INTERVAL_MINUTES` (5) | Telegram bot |
| Weekly report | Inside the service, `REPORT_DAY` at `REPORT_TIME` (Monday 09:00) | Plausible or Umami API key, SMTP |
| Recurring invoices | Inside the service, on their day at `INVOICE_TIME` (09:00) | Gotenberg, SMTP |
| Invoices | On demand: `sudo python3 /opt/agency-toolkit/app/invoice.py invoice.json` | Gotenberg, SMTP |

- **One service**, `agency-toolkit`, run by systemd as its own system user. It reads
  `/etc/agency-toolkit/agency-toolkit.env` and schedules the checks, the reports and the invoices.
- **Each feature turns itself off** while its settings are empty. At startup the service logs which
  ones are on and, for the others, which settings are missing (`journalctl -u agency-toolkit`).
- **Uptime**: no response (timeout, DNS, TLS error, redirects that go round in circles), HTTP ≥ 500 or
  a page without the text you said it should have is *down*, HTTP ≥ 400 is a *warning*, anything else is
  *up* (redirects are followed). A site that gets worse is **checked twice more**, 10 and 30 seconds
  later, before saying so. You get **one alert per change**: when a site goes down, turns into a warning
  or recovers, never on every check, and a restart does not repeat it. If a site does not answer and
  Telegram can't be reached either, it is your server that has no connection: it is not marked as down.
- **Report**: covers the `REPORT_DAYS` (7) full days before the day it is sent, so on a Monday it is the
  previous Monday to Sunday. If it can't be sent (Plausible down, the server off...) it is tried again over
  the next hours, and it still covers the same days. Nobody gets the same report twice: if the mail
  server refuses one of the addresses, only that one is tried again. And if the connection is lost halfway,
  so that nobody knows whether it went out, you get the command that sends that report again.
- **Invoices**: totals are computed with exact decimals (each line rounded to cents, VAT and
  withholding on the subtotal, half up). A copy of each invoice stays on the server, and the **same
  number is never sent twice** unless you ask for it.
- If a scheduled job starts failing (Plausible down, SMTP refusing the login...) you get a Telegram
  message, and another one when it works again. Once per change, not on every run.

## Setup

You need a Linux server with systemd and Python 3.9 or newer (AlmaLinux 9, Debian 11 or later and
Ubuntu 22.04 already have it). Set up only the parts you want to use.

### 1. Install

```bash
git clone https://github.com/miguelmartt/vertice-automations.git
cd vertice-automations/templates/client-agency-toolkit
sudo bash install.sh
```

It creates the `agency-toolkit` system user, copies the code to `/opt/agency-toolkit`, creates
`/etc/agency-toolkit/agency-toolkit.env` from [`agency-toolkit.env.example`](agency-toolkit.env.example)
(only if it does not exist yet) and installs the systemd unit. It does not start the service the first
time.

### 2. Telegram bot (uptime alerts)

1. Talk to [@BotFather](https://t.me/BotFather), send `/newbot` and copy the token into
   `TELEGRAM_BOT_TOKEN`.
2. Open a chat with your new bot and press **Start**, otherwise it cannot write to you.
3. Ask [@userinfobot](https://t.me/userinfobot) for your numeric ID and put it in
   `TELEGRAM_CHAT_ID`. For a group, add the bot to it and use the group's ID (it starts with `-`).

### 3. Sites to watch

```ini
UPTIME_SITES=Client A|https://example.com, Client B|https://shop.example.org|Add to cart, Client C|https://example.net/health
```

Each item is `Label|URL` or `Label|URL|text`, separated by commas. The label is what you see in the
alerts. With a text, the site is also down when its page does not have it: some sites answer "200, all
fine" with an empty page or a database error. Upper and lower case do not matter, and it can't have
commas.

### 4. Plausible API key (weekly report)

In Plausible, go to your account settings > **API keys** > **New API key**, choose the Stats API,
and copy it into `PLAUSIBLE_API_KEY`. `PLAUSIBLE_SITE_ID` is the site's domain as it appears in
Plausible (`example.com`). Self-hosted Plausible: also set `PLAUSIBLE_URL` to your instance. On
Plausible Cloud, check that your plan includes the Stats API.

Put the client's address in `REPORT_TO`. Several, separated by commas, are fine, and so are their names:
`Ana <ana@example.com>, luis@example.com`.

**Umami instead?** Set `ANALYTICS_PROVIDER=umami`, `UMAMI_API_URL` (`https://api.umami.is/v1` for
Umami Cloud, `https://umami.example.com/api` for self-hosted), `UMAMI_WEBSITE_ID` (Settings >
Websites > Edit) and either `UMAMI_API_KEY` or, for a self-hosted Umami without API keys,
`UMAMI_USERNAME` and `UMAMI_PASSWORD` (an account without two-factor). Bounce rate and average visit
duration are computed from Umami's visits, bounces and total time.

### 5. SMTP (report and invoices)

Any mailbox you can send from works. Fill in `SMTP_HOST`, `SMTP_USER`, `SMTP_PASSWORD` and
`SMTP_FROM` (`Your Company <billing@example.com>`). `SMTP_SECURITY` is `starttls` (port 587, the
default), `ssl` (port 465) or `none` (a local relay on port 25, no login if `SMTP_USER` is empty).

### 6. Gotenberg (invoices)

Gotenberg turns the invoice HTML into a PDF. With Docker, one line, only reachable from the server
itself:

```bash
docker run -d --name gotenberg --restart unless-stopped -p 127.0.0.1:3000:3000 gotenberg/gotenberg:8
```

Then set `GOTENBERG_URL=http://127.0.0.1:3000`.

### 7. Check it and start it

```bash
sudo -u agency-toolkit python3 /opt/agency-toolkit/app/toolkit.py --check
```

`--check` tries the settings and every connection, and sends nothing: the bot and the chat, each site
and its certificate, the login in the mail server, the numbers of each report, Gotenberg and the
recurring invoices. You can also run it while the service is working. For example:

```
  ok   Telegram: @my_alerts_bot can write to the chat 123456789
  ok   Site Client A: HTTP 200 in 0.3 s, certificate until 2027-03-01
  FAIL Site Client B: https://shop.example.org: HTTP 503
  ok   SMTP: smtp.example.com takes the login, and billing@example.com as the sender
  ok   Weekly report: Mon at 09:00, to client@example.com; Plausible says 1234 visitor(s) from 2026-12-14 to 2026-12-20
  off  Gotenberg: GOTENBERG_URL is empty
```

When it finds nothing to fix:

```bash
sudo systemctl enable --now agency-toolkit
journalctl -u agency-toolkit -f
```

The first lines say which features are on. After editing the config, check it again and
`sudo systemctl restart agency-toolkit`. With a wrong setting the service stops and its log says which
one, instead of trying over and over.

## Availability

The service counts the checks of each day and writes down every outage, for the last 92 days. The
**weekly summary** arrives on Telegram on `UPTIME_SUMMARY_DAY`, at `REPORT_TIME`:

```
📈 Availability of the sites, 2026-12-14 – 2026-12-20

⚠️ Client A: 99.80% · 1 outage, 20 min · 30 days: 99.95%
✅ Client B: 100% · 30 days: 100%
```

At any other time, this shows every site and its outages (`--days` goes up to 92):

```bash
sudo python3 /opt/agency-toolkit/app/uptime.py --days 30
```

It is the percentage of checks that did not find the site down, rounded down: with a single failed
check it never says 100%. A *warning* (HTTP 4xx) counts as available, because the server answered. The
time while your own server was off or without a connection does not count, for good or bad. And as it
looks every 5 minutes, it may miss a shorter outage.

The certificate alert comes when it has fewer than `UPTIME_CERT_DAYS` (14) days left, and again near
the end. The ones that are renewed by themselves never get there. For those that last less than 42
days, the limit is a third of their life.

## Reports for more clients

`agency-toolkit.env` has the report of one site. For each other client, a file in
`/etc/agency-toolkit/reports/`:

```bash
sudo cp /opt/agency-toolkit/report.env.example /etc/agency-toolkit/reports/acme.env
sudo nano /etc/agency-toolkit/reports/acme.env
sudo python3 /opt/agency-toolkit/app/report.py --client acme --dry-run > /tmp/acme.html
```

It only needs what is different: who gets it, the name and the site in Plausible or Umami. Everything
else (SMTP, API key, day and time...) comes from `agency-toolkit.env`, and any of it can be changed for
that client: for example, `LANGUAGE=en` or `REPORT_DAY=friday`. Restart the service when you add or
change one. If a file has something wrong or missing, the service does not start and says which one it is;
to put a report on hold, rename it so that it does not end in `.env`.

`REPORT_UPTIME=Client A` adds the availability of that site (its label in `UPTIME_SITES`) and its outages
to the report.

By hand, `report.py --client acme` sends it right now. `--until 2027-01-03` makes it the report whose last
day was that one, and `--to ADDRESS` sends it only to that address.

## Invoices

Copy the example, fill it in, try it, send it:

```bash
cp /opt/agency-toolkit/invoice.example.json ~/invoice-2026-001.json
nano ~/invoice-2026-001.json
sudo python3 /opt/agency-toolkit/app/invoice.py ~/invoice-2026-001.json --dry-run
sudo python3 /opt/agency-toolkit/app/invoice.py ~/invoice-2026-001.json
```

`--dry-run` writes `invoice-2026-001.html` and `invoice-2026-001.pdf` next to the JSON and sends
nothing (without `GOTENBERG_URL` it writes only the HTML). Without it, the PDF is emailed to
`client_email`, from `SMTP_FROM`, with a blind copy to `INVOICE_COPY_TO` if you set it. `sudo` is there
because the command reads the config file, which only root and the service can read; `--config PATH`
points it to another one.

| Field | Required | Notes |
|---|---|---|
| `invoice_number` | yes | Shown on the invoice, in the subject and in the PDF name. `{year}-{n:03}` is the next free number of the year: `2027-001`, `2027-002`... |
| `first_number` | no | With `{n}`: the number to start at if you already have some, like `2026-015`. |
| `seller_name`, `seller_taxid`, `seller_address` | name | Your details. |
| `client_name`, `client_taxid`, `client_address`, `client_email` | name, email | `client_email` is where it is sent: an address, or several separated by commas. |
| `items` | yes | Lines with `desc`, `qty` and `price` (numbers or strings like `"49.95"`). |
| `tax_rate` | no | VAT percentage, for example `21`. Default `0`. |
| `withholding_rate` | no | Percentage that the client withholds and pays for you (the Spanish IRPF, for example `15`). It is subtracted. |
| `currency` | no | ISO code, default `EUR`. |
| `date` | no | `YYYY-MM-DD`; today if missing. |
| `due_days` or `due_date` | no | When it has to be paid: days after the date, or a date. |
| `payment`, `notes` | no | Texts at the end, like your bank account. `\n` starts a new line. |
| `language` | no | `en` or `es` for this invoice; default `LANGUAGE`. |

In the lines and in the texts, `{month}` becomes the month of the invoice (`January 2027`),
`{last_month}` the one before and `{year}` the year. Every value is HTML-escaped before it goes into
the template.

**The copies.** Each invoice that goes out stays in `/var/lib/agency-toolkit/invoices`, its data and its
PDF. That is how the command knows the next number and refuses to send the same one twice:

```bash
sudo python3 /opt/agency-toolkit/app/invoice.py --list
sudo python3 /opt/agency-toolkit/app/invoice.py --again 2027-001
```

`--again` sends the same PDF once more (`--to ADDRESS`, to somebody else). If the mail server refuses an
invoice, its number stays free; if it refuses only some of its addresses, you are told which ones. If the
connection is lost halfway, nobody knows whether it went out: it is kept as "may not have arrived", and it
is not sent again until you say so.

### Recurring invoices

A JSON file for each one in `/etc/agency-toolkit/recurring/`, with the same fields and three more:

```bash
sudo cp /opt/agency-toolkit/recurring.example.json /etc/agency-toolkit/recurring/client-a.json
sudo nano /etc/agency-toolkit/recurring/client-a.json
sudo python3 /opt/agency-toolkit/app/invoice.py /etc/agency-toolkit/recurring/client-a.json --dry-run
```

| Field | Notes |
|---|---|
| `every` | `month`, `quarter` or `year`. |
| `start` | Date of the first one. If it is the 31st, in the shorter months it goes out on the last day. |
| `end` | Optional: no invoices after this date. |

`invoice_number` must have `{n}`, and there is no `date`: each invoice has the date of the day it goes out,
and `{month}` is the month it was due. The service looks at the folder every day at `INVOICE_TIME`, so
nothing needs a restart, and tells you on Telegram about each invoice it sends. To stop one, delete its
file or give it an `end`; to put it on hold, rename it so that it does not end in `.json`.

- **Nothing goes out for the past**: a file counts from the day you write it, so with an old `start` it
  begins with its next date. If dates went by before the service saw the file (it was not running, or the
  file was on hold or comes from another server), it does not send those: it asks you. It also asks if the
  client already has an invoice for that day from a file that is gone: you may have renamed it.
- If one can't be sent on its day (Gotenberg is down, the server is off...) it is tried again for a week,
  and you are told. After that it does not go out on its own: you get the command to send it.
- If you also make invoices with another program, give these their own series (`R{year}-{n:03}`):
  the toolkit only knows about the ones it has sent.
- **It makes a PDF and emails it, and that is all.** It is not certified invoicing software: it does
  not keep your accounts and, in Spain, it does not create VERI\*FACTU records or send them to the
  [tax agency](https://sede.agenciatributaria.gob.es/Sede/iva/sistemas-informaticos-facturacion-verifactu.html).
  Ask your accountant which rules apply to you.

### Your own design

Copy the page you want to change next to your settings and restyle it there. An update never touches it:

```bash
sudo cp /opt/agency-toolkit/app/invoice_template.html /etc/agency-toolkit/   # or report_template.html
```

## Settings

All of them live in `/etc/agency-toolkit/agency-toolkit.env`, one `KEY=value` per line, values
without quotes. Empty means "not set".

| Setting | Default | What it does |
|---|---|---|
| `LANGUAGE` | `en` | `en` or `es`: alerts, report and invoices. |
| `TIMEZONE` | server's | Time zone of the schedules and dates, like `Europe/Madrid`. |
| `TELEGRAM_BOT_TOKEN` | | Bot token from @BotFather. |
| `TELEGRAM_CHAT_ID` | | Chat that receives the messages. |
| `UPTIME_SITES` | | `Label\|URL` or `Label\|URL\|text` items, comma-separated. Empty: monitor off. |
| `UPTIME_INTERVAL_MINUTES` | `5` | Minutes between checks. |
| `UPTIME_TIMEOUT_SECONDS` | `10` | Seconds to wait before counting a site as down. |
| `UPTIME_CERT_DAYS` | `14` | Alert when a certificate has fewer days left. `0`: never. |
| `UPTIME_SUMMARY_DAY` | | Day of the weekly summary (`monday` in the example file), at `REPORT_TIME`. Empty: no summary. |
| `REPORT_TO` | | Report recipients, comma-separated. Empty: report off. |
| `REPORT_SITE_NAME` | site ID | Name in the subject and heading. |
| `REPORT_DAY` | `monday` | Day to send the report. |
| `REPORT_TIME` | `09:00` | Local time to send it. |
| `REPORT_DAYS` | `7` | Full days covered, ending the day before. |
| `REPORT_UPTIME` | | Labels of the sites whose availability goes in the report. |
| `ANALYTICS_PROVIDER` | `plausible` | `plausible` or `umami`. |
| `PLAUSIBLE_URL` | `https://plausible.io` | Your instance if self-hosted. |
| `PLAUSIBLE_SITE_ID` | | Site domain in Plausible. |
| `PLAUSIBLE_API_KEY` | | Stats API key. |
| `UMAMI_API_URL` | | API root: `https://api.umami.is/v1` or `https://umami.example.com/api`. |
| `UMAMI_WEBSITE_ID` | | Website ID (UUID). |
| `UMAMI_API_KEY` | | API key... |
| `UMAMI_USERNAME`, `UMAMI_PASSWORD` | | ...or a login, for self-hosted Umami without API keys. |
| `GOTENBERG_URL` | | Gotenberg base URL. Empty: invoices off. |
| `INVOICE_COPY_TO` | | Who gets a blind copy of every invoice, comma-separated. |
| `INVOICE_TIME` | `09:00` | Local time to send the recurring invoices that are due. |
| `SMTP_HOST` | | SMTP server. Empty: report and invoices off. |
| `SMTP_SECURITY` | `starttls` | `starttls`, `ssl` or `none`. |
| `SMTP_PORT` | 587 / 465 / 25 | Depends on `SMTP_SECURITY`. |
| `SMTP_USER`, `SMTP_PASSWORD` | | SMTP login; empty user = no login. |
| `SMTP_FROM` | | Sender, like `Your Company <billing@example.com>`. |

## How to test it

**Unit tests** (no accounts and no internet; Telegram, the sites, SMTP and Gotenberg are fakes on your
own machine):

```bash
cd templates/client-agency-toolkit
python3 -m unittest discover -s tests -t .
```

**On the server**, once it is configured, besides [`--check`](#7-check-it-and-start-it):

- **Uptime**: add `Test|https://example.invalid` to `UPTIME_SITES` and restart. Within 6 minutes you
  get a "not responding" alert, and nothing more on the next checks. Remove it afterwards.
- **Report**: `sudo python3 /opt/agency-toolkit/app/report.py --dry-run > /tmp/report.html` fetches
  the real numbers and writes the email's HTML without sending it. Without `--dry-run` it emails the
  report now.
- **Invoices**: the `--dry-run` above, then open the PDF.

**Without installing it** (on your laptop, for example): copy `agency-toolkit.env.example` to
`my.env`, fill it in, and run `mkdir -p /tmp/agency-toolkit && STATE_DIRECTORY=/tmp/agency-toolkit
python3 app/toolkit.py my.env`. `report.py`, `invoice.py` and `uptime.py` take `--config my.env`.

## Updating

```bash
git pull
sudo bash install.sh   # keeps your config and restarts the service if it is running
```

It also tells you which settings a new version brings that your file does not have yet (all of them
optional), and if the service does not come back up, it shows why.

**From 1.0.0**: nothing in your file needs to change. If you had restyled `invoice_template.html` or
`report_template.html` among the code, the installer moves yours to `/etc/agency-toolkit`. For what is new
in the invoice (the withholding, the client's address, the due date and the texts at the end), copy its
places from the new page: without them, an invoice that needs one is not sent and the error says which.

## Notes

- **Sites behind Cloudflare or a WAF** may answer the checker with 403 (a warning). The checker
  sends the User-Agent `Mozilla/5.0 (compatible; agency-toolkit uptime monitor)`; allow it, or check
  a health URL that is not challenged.
- The report uses the **Plausible Stats API v1** (`/api/v1/stats/aggregate` and `/breakdown`). Plausible
  calls it [legacy](https://plausible.io/docs/stats-api-v1), but it still works and no end date has been
  announced.
- For Umami, pages are read with the metric type `path` (Umami 3) and, if the server rejects it,
  `url` (older versions).
- **Back up** `/etc/agency-toolkit` and `/var/lib/agency-toolkit`: your settings, the history of the
  sites and the copies of your invoices.

## Changes from the n8n version

This replaces the three n8n workflows (A12, A13, A14), which are kept in the git tag `n8n-final`.

- **Uptime (A12)**: one alert per status change, plus a recovery message (A12 repeated the alert
  every 5 minutes while a site was down and never said when it came back). The site list moved to the
  config file. A12's per-site `expectStatus` and its `SLOW_MS` setting (defined but never used) are
  gone.
- **Report (A14)**: sent at 09:00 instead of 08:00. The period is the explicit last 7 full days
  (Plausible `custom` range) instead of Plausible's `7d`, so the email shows the dates. Umami is
  built in instead of being a manual edit. The email has a plain-text part, and the four stat cards
  are a table so that more email clients show them side by side.
- **Invoices (A13)**: a command reading a JSON file instead of a manual trigger with a Set node. The
  PDF is A4 with backgrounds printed (Gotenberg's defaults are US Letter and no backgrounds, which
  would leave the white text of the table header on white). Labels follow `LANGUAGE`, and amounts
  use exact decimals.

## Status

Ported from the n8n version on 2026-10-30. Covered by unit tests, and installed and used on AlmaLinux 9,
Debian 12 and Ubuntu 26.04 with stand-ins for Telegram, the sites, Plausible, Gotenberg and the mail
server; not yet run against real Plausible, Umami, Gotenberg or SMTP accounts.

## Security

- Secrets and the data of your clients live only in `/etc/agency-toolkit` (files with mode `640`,
  `root:agency-toolkit`) and, the copies of the invoices and the history, in `/var/lib/agency-toolkit`,
  which only the service can read. Nothing in this folder is real: only placeholders.
- The service needs no open port: it only makes outgoing requests. Keep Gotenberg bound to
  `127.0.0.1`.
- The systemd unit runs as an unprivileged user with a read-only view of the system (it can only
  write `/var/lib/agency-toolkit`). The commands you run with `sudo` also become that user before
  writing in that folder.

## License

[MIT](../../LICENSE) © [Vérticedev](https://verticedev.es)
