# Changelog

All notable changes to **vertice-automations** are documented here.
Format loosely based on [Keep a Changelog](https://keepachangelog.com/). Since 1.1.0 each entry has its
[version](https://semver.org/) and its date (YYYY-MM-DD); the ones before 1.0.0 only have a date.

> 🇪🇸 Registro de cambios del repo. Cada entrada resume qué se añadió o cambió.

## [Unreleased]

- Nothing pending right now.

## [1.1.0] - 2026-12-22

Every template can be tried before it starts, gets over restarts and network problems without losing or
repeating anything, and says in plain words what is wrong. The agency toolkit keeps the history of each
site and sends recurring invoices.

Your settings files work as they are: every new setting is optional. To update each template, `git pull`
and run its `install.sh` again. In a clone from before 1.0.0 `git pull` stops because of *divergent branches*
(the history of the repo was rewritten on 2026-10-31): there, `git pull --rebase`, once.

### All the templates
- **New: `--check`** tries the settings and every connection (Telegram, the mailbox, Google, Gemini, the
  sites, SMTP...), and says what is wrong with each one. It sends and changes nothing, so it is just as
  safe before the first start as with the service running. Also new: `--version`.
- **Changed**: a wrong setting stops the service with the reason in its log. It used to start again every
  10 seconds, for ever.
- **Changed**: the installers say which settings a new version brings, and if the service does not come
  back up after an update, they fail and show its log.
- **Changed**: a daily job that fails is tried again after 5 minutes, 15 minutes, 1 hour and 3 hours, and
  one whose time went by with the service stopped runs when it is back (`form-email-to-telegram` has no
  daily jobs).
- **Fixed**: the night the clocks went back, an hourly job ran every 10 seconds for an hour. And if the clock of
  the server was ahead when the service started, its jobs waited in silence until the date that it said.
- **Fixed**: an answer from Telegram that was cut halfway took the whole service down until systemd
  started it again. Network problems and errors of Telegram or Gemini that pass are tried again.
- **Fixed**: long messages are cut between lines and not in the middle of one, and what the service
  remembers is written to the disk for real, so a power cut does not lose it.

### `vertiguard`
- **New alerts**: the server has restarted (and how long it was off), Docker containers (`CONTAINERS` in
  `probes.conf`), disks without inodes, a backup that is empty or less than half its usual size, and a
  certificate that has expired, or that was renewed but the web server has not loaded.
- **New**: the alerts say why (DNS, connection refused, no answer, certificate, HTTP code), and when
  something recovers, how long it lasted.
- **New**: `HEARTBEAT_URL`, for a service outside to tell you if the whole server goes down, and several
  fail2ban jails in `JAIL`.
- **Changed**: what fails is looked at again before it counts as down, so a service that is just
  restarting is not an alarm.
- **Fixed**: RAM and CPU were always 0 % on Debian and Ubuntu servers with 2 GB or more.
- **Fixed**: what can't be read is an error, not a zero: fail2ban or Docker stopped, a certificate that
  can't be read, no network to look for updates.
- **Fixed**: false alerts. With the disk full, each one came with a "could not check" that was not true, and
  a disk that is only mounted at times (the one for the backups) seemed to fill up and empty every time.
- **Fixed**: `SERVICES` and `BACKUP_PREFIX` can be empty. They went back to `nginx` and `backup-`.
- **Fixed**: the bans of the last 24 hours were not all counted when fail2ban had just rotated its log (on
  AlmaLinux and the like) or writes it somewhere else.
- **Fixed**: with Podman in place of Docker, a single container was enough for the daily report to fail. The
  README says how to let the service see them.
- **Fixed**: a probe that hung was left running as root after its time was up.
- **Fixed**: UptimeRobot sends each alert only once, so if Telegram can't be reached at that moment it is
  kept and sent later.
- **Fixed**: after a restart it could handle the last button or command again. Now it does not, and a
  "Yes, restart" pressed while the server had no network does nothing when it is back.
- **Security**: the systemd unit leaves root, which is what the probes run as, only the capabilities they
  need (no kernel modules, mounts, network or clock), and the bot can't see the processes of other users.

### `form-email-to-telegram`
- **Fixed**: a message on the same line as its label (`Message: hello`) was lost, and an empty field took
  the next label as its value.
- **Fixed**: if the visitor wrote a line that starts like `MESSAGE_END`, the rest of the message was lost.
  Now it goes up to the last one.
- **Fixed**: labels in bold (`<b>Name</b>: Ana`) or with an asterisk (`Name *`), the emails whose plain text
  only says that there is a message, with the data in the HTML, and the ones with a big image inside.
- **Fixed**: an email stays unread until Telegram takes it, whatever goes wrong, and it is not sent twice
  if the connection drops before it is marked as read, or if the mail server does not keep keywords.
- **Fixed**: accents in the subject to look for, the folder and the password.
- **New**: the names of the attached files, and a note when a text is cut because it is too long.
- **Changed**: the emails that are not from the form are left exactly as they were.
- **Changed**: with the mailbox failing it tries every 5 minutes instead of every minute, because many
  mail servers block whoever keeps trying a wrong password.
- **Security**: a DKIM signature of another domain, written with odd characters or naming yours as well, could
  pass for one of yours. And as some mail servers say nothing about an email without a signature, the new
  setting `DKIM_CHECKED_BY` has the name of the one whose word counts.

### `telegram-personal-assistant`
- **New**: `/undo` deletes the last expense or link it saved, and `/month` takes any month (`/month 11`,
  `/month november`, `/month 2025-11`, `/month last`).
- **Fixed**: `1.200` was saved as 1.2, `1.234,56` as 1.234, `1'50` as 1 and `3 euros and 20 cents` as 3, and in
  `2 coffees 3€` the amount was 2. With an amount that can be read in two ways, like `1 200 €`, it asks you to
  write it again.
- **Fixed**: `/month` added euros and dollars together. Now each currency has its own total, and rows
  typed by hand in the sheet count too.
- **Fixed**: a feed with many news left the others out of the digest, and one in an unusual encoding left you
  without a digest. Now they take turns, and the digest says which ones could not be read.
- **Fixed**: a link is saved even if Gemini fails or the page has something odd, links with accents or behind
  a 308 redirect work, and a page that comes drop by drop does not hold up the bot for more than a minute.
- **Changed**: the agenda leaves out the invitations you declined.
- **Changed**: Google is asked again when the problem is temporary, except to add a row that may already
  be there: the bot tells you instead of writing it twice.
- **Security**: no link previews. Telegram opens the first link of a message to make its preview, so an email
  that fooled Gemini could have sent out what the others say, without you opening anything.
- **Security**: the addresses of the feeds, which may have a key in them, do not go to the log.
- **Security**: a feed can't use entities of its own: a few lines of them could take up all the memory.

### `client-agency-toolkit`
- **New: availability.** The history of each site for the last 92 days, with its outages: a weekly summary
  on Telegram (`UPTIME_SUMMARY_DAY`), the command `uptime.py`, and in the client's report if you want
  (`REPORT_UPTIME`).
- **New: recurring invoices**, every month, quarter or year, with a JSON file for each one in
  `/etc/agency-toolkit/recurring/`.
- **New in the invoices**: automatic numbers (`{year}-{n:03}`), withholding (the Spanish IRPF), the client's
  address, a due date, payment details, notes, and a blind copy for you (`INVOICE_COPY_TO`). A copy of each
  one stays on the server: the same number is not sent twice, `--list` shows them and `--again` sends one
  again.
- **New: a report for each client**, with a file in `/etc/agency-toolkit/reports/`. It compares visitors
  and pageviews with the week before, and nobody gets the same one twice. By hand, `report.py` takes
  `--until` for the one of another week and `--to` for a single address.
- **New in the monitor**: a text that the page must have (`Label|URL|text`), and an alert when a certificate
  is about to expire. That one is on by default (`UPTIME_CERT_DAYS=0` turns it off).
- **Changed**: a site that fails is checked twice more before you are told. If it does not answer and neither
  does Telegram, it is the server that has no connection, and the site does not count as down.
- **Fixed**: a site whose redirects went round in circles counted as up. So did, with Python 3.9 and 3.10,
  whatever was behind a 308 redirect.
- **Fixed**: if the mail server refused one of several addresses, nothing said so. Now you are told which one,
  and a report is tried again with it.
- **Fixed**: the installer did not restart the service after an update, and it wiped the pages of the
  invoice and the report if you had restyled them. Yours now live in `/etc/agency-toolkit/`, and the
  installer moves them there.
- **Security**: the systemd unit has no capabilities, a filter of system calls and limits of memory and CPU
  (the one of `telegram-personal-assistant` too).

### The repo
- `tools/sync_shared.py` copies the shared modules to every template.
- CI also runs the four installers, Python 3.14, and checks that both languages of each README say the
  same. The actions are pinned to a commit, and Dependabot tells when there is a new version.
- `.gitignore` leaves out the copies of the files with keys too, like `vertiguard.env.bak`.

## [1.0.0] - 2026-10-31

First version with a number, and with its [release](https://github.com/miguelmartt/vertice-automations/releases/tag/v1.0.0):
everything below.

## 2026-10-31 — Security hardening: VertiGuard and form → Telegram

### Security
- **`vertiguard`, UptimeRobot webhook**: requires a shared secret, `WEBHOOK_TOKEN` (16+ characters),
  sent as `token` in the JSON body (or `?token=`, or an `X-Webhook-Token` header) and compared in
  constant time; without it the webhook does not start. A missing or wrong token gets the same 404 as
  any other path, and nothing is sent. `Content-Length` must be a number up to 64 KiB (400 / 413),
  clients get 10 s to send their request, deeply nested JSON is not an error, and at most 20 alerts a
  minute reach Telegram (the rest are summed up in one message).
- **`vertiguard`, bot**: answers only when the sender is `TELEGRAM_CHAT_ID` and the chat is your
  private chat with the bot, for messages and buttons alike (not in groups).
- **`vertiguard`, probes** (root through sudo): `system.sh` no longer feeds `df` or `ps` text into
  bash arithmetic, where a crafted mount or process name could run a command as root; it reads `df`
  without the device column and checks every number first. `ssh_logins.sh` reads only what the SSH
  unit logged (`_SYSTEMD_UNIT`, which can't be faked like `_COMM`) and parses logins with a pattern
  anchored on the whole line. The lists in `probes.conf` are split without glob expansion.
  `lib/common.sh` sets a fixed `PATH`, `LC_ALL=C` and `umask 077`, and `json_str` drops every control
  character. Shebangs are `#!/bin/bash`.
- **`vertiguard`, sudoers**: the rule names each probe (the read-only ones without arguments) instead
  of `/opt/vertiguard/*.sh`, with `env_reset`, `!env_keep` and a fixed `secure_path`; `install.sh`
  checks it with `visudo` before putting it in place.
- **`vertiguard`, systemd**: `PrivateTmp`, `ProtectSystem=full`, `UMask=0077`, `MemoryMax=512M`,
  `TasksMax=128` and `StateDirectoryMode=0700`. Directives that imply `NoNewPrivileges` are left out on
  purpose: they would break sudo (the unit explains it).
- **`form-email-to-telegram`**: the IMAP server's certificate is now verified (imaplib's default does
  not check it). Only emails from `FORM_FROM` with a DKIM pass for its domain in the first
  `Authentication-Results` header are forwarded (`DKIM_DOMAIN=off` and `FORM_FROM=any` turn the
  checks off). Every email is handled on its own: an unreadable one (unknown charset, deep nesting, a
  multipart without boundary…) or one over 5 MB gets a short notice with its subject and the
  `$FormFailed` keyword, and the rest still go through. Linear-time HTML to text, at most 64 KiB of
  body looked at, 10 emails per check, no link previews, and errors logged on one line without email
  text. Mailbox failures and Telegram failures are reported apart.
- **`form-email-to-telegram`, systemd**: `MemoryMax=256M`, `CPUQuota=50%`, an empty capability set, a
  system call filter, `RestrictAddressFamilies`, `PrivateDevices`, `ProtectKernel*`, `ProtectProc` and
  more.
- **`telegram.py`** (shared): checks the bot token's format up front, never puts the URL (with the
  token) in an error, waits once when Telegram answers 429 with `retry_after`, and `plain()` takes
  linear time.
- Both installers re-apply `root:<user>` and mode `640` to an existing settings file.

### Changed
- `form-email-to-telegram` needs `FORM_FROM`. Until it is set, its installer does not restart a
  running service, so the old one keeps working.

## 2026-10-30 — VertiGuard: one bot, commands and a daily report

### Changed
- **`vertiguard`** works through **one bot** (`BOT_TOKEN`): alerts, the daily report, commands and
  buttons. `ALERTS_BOT_TOKEN` is still read; `DEVOPS_BOT_TOKEN` is no longer used.
- **Daily report** at `REPORT_HOUR` (or `off`) with an overall light, services and response times,
  CPU/RAM/disk bars, security in the last 24 h (bans, failed attempts, SSH logins), backup size,
  certificates, Docker and pending security updates or a needed reboot. It replaces the separate
  fail2ban and updates messages.
- **Commands** registered in Telegram's «/» menu, in the configured language (English names always
  work): report, services, resources, security, backups, ssl, docker, updates, menu, restart, unban,
  help. The `/menu` panel and the *Refresh* buttons edit the same message.
- Messages in Telegram HTML; `telegram.py` gains `html=True` and `edit()` (copied to every template).

### Added
- Probes `system.sh` (replaces `disk_ram.sh`), `ssh_logins.sh` and `docker_status.sh`. Response times
  in `check_services.sh`, bans of the last 24 h in `fail2ban_report.sh`, every backup with size and
  date in `backup_watchdog.sh`, security fixes and pending reboot in `updates_check.sh`.
- Settings `SERVER_NAME` and `COMMANDS`.

## 2026-10-30 — From n8n workflows to Python services

Every template is now a small Python service that lives on your server, run by systemd. Python 3.9+
and the standard library only: nothing to `pip install`, no automation platform to keep running.
The n8n versions are kept in the [`n8n-final`](https://github.com/miguelmartt/vertice-automations/tree/n8n-final) tag.

### Changed
- **`vertiguard`** replaces `vertiguard-vps-monitoring` and `telegram-vps-devops-agent`: one
  service with the scheduled checks, the DevOps bot (`/menu` + Gemini, read-only for the AI) and the
  UptimeRobot webhook. The root probes stay, now configured in `/etc/vertiguard/probes.conf`, which
  they refuse to load unless only root can write it. One `restart_service.sh` with an allow-list
  replaces the per-service restart scripts. New: an alert when a check itself cannot run.
- **`form-email-to-telegram`**: IMAP watcher as a service, with configurable fields to pull out of
  the form email and an alert when the mailbox can't be read.
- **`telegram-personal-assistant`**: the five assistant workflows as one service with a single
  Telegram bot; Google APIs through a small OAuth refresh-token client plus a one-time helper to get
  the token.
- **`client-agency-toolkit`**: uptime monitor (alerts only on status changes) and weekly analytics
  report (Plausible, or Umami) as a service; the invoice generator as a command
  (`invoice.py invoice.json [--dry-run]`).
- Every message in English and Spanish (`LANGUAGE=en|es`).

### Added
- Unit tests for every template, an idempotent `install.sh`, a systemd unit and an example config.
- CI: tests on Python 3.9 and 3.12, shellcheck, shared modules kept identical across templates,
  leaked-secret checks. A `.gitignore` for `.env` files and keys.

### Removed
- The n8n workflow JSONs (see the `n8n-final` tag) and the SSH key n8n used to reach the server.

## 2026-06-28 — Client / agency toolkit

### Added
- New template family **`client-agency-toolkit`**: three workflows for freelancers and small
  agencies.
  - **Client uptime monitor** (A12): checks a list of client sites every 5 min and sends a Telegram
    alert only on failures (HTTP ≥ 500 / no response → down, HTTP ≥ 400 → warning).
  - **Invoice generator** (A13): invoice data → styled HTML → PDF via self-hosted Gotenberg →
    emailed to the client as an attachment. No paid SaaS.
  - **Weekly analytics report** (A14): every Monday, pulls visitors / pageviews / top pages / top
    sources from Plausible and emails an HTML report. Umami notes included.
  - Bilingual docs (EN/ES), all ship inactive, fully sanitized (placeholders only).

## 2026-06-28 — Telegram personal assistant

### Added
- New template family **`telegram-personal-assistant`**: five independent Telegram assistant
  workflows.
  - **Email daily digest** (A15): Gmail last-24h → Gemini summary grouped by *needs reply / FYI /
    noise* → Telegram, every morning.
  - **Calendar daily digest** (A16): today's Google Calendar events + free gaps in working hours →
    Telegram (no AI).
  - **RSS AI digest** (A10): reads your RSS/Atom feeds → Gemini picks the 5–8 most relevant →
    Telegram.
  - **Expense logger** (A17): text `12 lunch` → row in Google Sheets; `/mes` → monthly total by
    category.
  - **Read-it-later** (A18): send a link → fetch + Gemini summary (key points + tags) → Google
    Sheets + reply.
  - AI on Google Gemini (`gemini-2.5-flash`), data in Google Sheets, allowlisted chat id on the
    interactive ones. Bilingual docs (EN/ES), all ship inactive.
- Removed the generic `telegram-ai-assistant` placeholder template (superseded by
  `telegram-vps-devops-agent` for chat and this family for tasks).

## 2026-06-28 — Contact form → Telegram

### Added
- New template **`form-email-to-telegram`**: instant Telegram alert when a website contact form is
  submitted. Watches the mailbox over IMAP (filtered by subject), formats the sender/subject/body,
  and notifies a Telegram chat — no changes to the website needed. Bilingual docs (EN/ES), ships
  inactive.

## 2026-06-29 — Telegram VPS DevOps agent

### Added
- New template **`telegram-vps-devops-agent`**: run your VPS from Telegram.
  - Free-text chat backed by an AI agent (Google Gemini) with conversation memory and a
    `get_vps_status` tool that fetches a live snapshot over SSH.
  - **`/menu`** button interface: read status (services, disk, RAM, uptime, SSL, fail2ban, backups)
    and run **control actions** (restart nginx / n8n / MariaDB, unban an IP).
  - Every control action is gated by an explicit **Confirm / Cancel** step; access restricted to a
    single allowlisted chat id.
  - Inline keyboards sent via HTTP to the Telegram API for reliability across n8n versions.
  - Two workflows (main + snapshot sub-workflow), helper scripts, and bilingual docs (EN/ES).

## 2026-06-28 — Initial public release

### Added
- Repository scaffolding: MIT `LICENSE`, `CONTRIBUTING`, `.gitignore`, CI (`validate.yml`),
  bilingual root README (EN/ES), category-based `templates/` layout.
- Template **`vertiguard-vps-monitoring`** — the VertiGuard suite: 8 sanitized n8n workflows to
  monitor a self-hosted VPS (service health, disk/RAM, SSL expiry, backup watchdog, fail2ban report,
  external uptime, system updates, on-demand status) with Telegram alerts, plus an installer and
  helper scripts.

[Unreleased]: https://github.com/miguelmartt/vertice-automations/compare/v1.1.0...main
[1.1.0]: https://github.com/miguelmartt/vertice-automations/compare/v1.0.0...v1.1.0
[1.0.0]: https://github.com/miguelmartt/vertice-automations/releases/tag/v1.0.0
