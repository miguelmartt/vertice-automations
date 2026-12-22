# VertiGuard — VPS monitoring and a Telegram bot

VertiGuard watches a self-hosted Linux server through **one Telegram bot**: it alerts you **only when
something changes**, sends a **daily report** with everything that matters, and answers **commands**
and a panel of buttons to check the server and run a few safe actions from your phone.

It is one small Python service (standard library only, nothing to `pip install`) plus a handful of
root scripts it calls through a narrow `sudo` rule.

> 🇪🇸 [Versión en español](README.es.md)

---

## What it does

**Alerts on changes**, both ways (when something breaks and when it is back), never repeated:

| Check | When |
|---|---|
| Services (systemd units), Docker containers and websites (HTTP 2xx/3xx), with the reason: DNS, connection refused, no answer in time, certificate, HTTP code | every 5 min |
| Disk(s), their inodes and RAM above a threshold (80 % by default) | every hour |
| Certificates about to expire (15 days by default), expired, or renewed but not loaded by the web server | daily |
| Today's backup on an rclone remote: missing, empty or less than half its usual size | daily, 06:00 |
| The server has restarted, and how long it was off | a minute after it is back |
| A check that cannot run (a script fails, a timeout…) | when it starts failing and when it works again |

What fails is looked at again a few seconds later before alerting, so a service that is just restarting
is not an alarm. A daily check or report that fails, or whose time went by with the server off, is not
lost: it is tried again later.

**Daily report** (09:00 by default), one message with:

- an overall light: 🟢 all good, 🟡 warnings or 🔴 problems, with the reasons;
- services and websites, with response times;
- CPU, RAM and disk with bars, load and uptime;
- security in the last 24 h: IPs banned by fail2ban, new bans, failed SSH attempts, SSH logins and the last one;
- today's backup with its size, and how many are stored;
- certificates (the one that expires first), Docker containers with their memory;
- pending updates, how many are security fixes, and whether a reboot is needed to apply what is installed.

It comes with 🔄 *Refresh* and 📋 *Menu* buttons.

**Commands**, registered in Telegram's «/» menu (Spanish names with `LANGUAGE=es`; the English ones always work):

| Command | Shows |
|---|---|
| `/report` | the full report, now |
| `/services` | each service and website, with response times |
| `/resources` | CPU, RAM, swap, every disk, load, uptime, OS and the processes using most memory |
| `/security` | fail2ban (now, 24 h, total, and each jail if you watch several), SSH logins and failed attempts, last logins, banned IPs |
| `/backups` | today's backup and the latest ones with size and date |
| `/ssl` | every certificate, days left and expiry date |
| `/docker` | containers, state (and health), CPU and memory |
| `/updates` | pending packages, security fixes, reboot needed, how to install them |
| `/menu` | a panel of buttons that opens each section in the same message |
| `/restart` | restart one of the services you allow, after a confirmation |
| `/unban` | unban an IP from fail2ban |
| `/help` | all of the above |

Any other message goes to **Gemini** (optional), which can read a live snapshot of the server but cannot
change anything. The bot only answers you, in your private chat with it (never in a group). **UptimeRobot**
alerts can come through it too.

Every message is available in English and Spanish (`LANGUAGE=en|es`).

---

## How it works

```
/opt/vertiguard/app/vertiguard.py  (user: vertiguard, systemd: vertiguard.service)
 ├─ alerts       scheduler → sudo /opt/vertiguard/<probe>.sh → JSON → Telegram if it changed; daily report
 ├─ bot          Telegram long polling → commands, buttons (edit the same message), Gemini → probes
 └─ uptimerobot  http://127.0.0.1:<port>/<path> ← nginx ← UptimeRobot
```

- The **probes** (`/opt/vertiguard/*.sh`) read the server and print one line of JSON: services,
  system, certificates, fail2ban, SSH logins, backups, Docker and updates. They run as root through one
  sudoers rule, `/etc/sudoers.d/vertiguard`, that names each probe: the read-only ones can only be run
  without arguments, `restart_service.sh` and `unban_ip.sh` with the one they check. sudo starts them
  with a clean environment and a fixed `PATH`. The service user can run those scripts and nothing else.
  Several run in parallel, so a command answers in a second or two; the updates check is slow, so it
  is cached for 6 hours (*Refresh* forces it). Each probe has a time limit of its own (3 minutes, 10 for
  the updates), so one that hangs does not stay behind running as root.
- The probes treat what they read as untrusted: numbers from `df`, `ps` and the like are checked before
  any arithmetic, control characters never reach the JSON, the lists in `probes.conf` are never expanded
  as file names, and SSH logins only come from what the SSH service itself logged.
- What the probes look at is set in `/etc/vertiguard/probes.conf`. It is sourced as root, so the
  probes refuse to run if it (or its folder) is not owned by root or is writable by others.
- Only two actions change anything: `restart_service.sh` (only units listed in `RESTARTABLE`) and
  `unban_ip.sh` (validates the IP). The bot always asks before a restart.
- The bot uses **long polling**: no webhook and no open port for Telegram. The UptimeRobot webhook
  listens on `127.0.0.1` only and only takes requests that carry `WEBHOOK_TOKEN`.
- The systemd unit adds the hardening that still lets sudo work: root keeps only the capabilities that the
  probes need, the bot can't see the processes of other users, `PrivateTmp`, `ProtectSystem=full`, limits of
  memory and tasks... Its comments say what is left out and why.
- What was last reported is kept in `/var/lib/vertiguard/state.json`, so a restart doesn't repeat
  alerts. So is the last button or command handled: none is ever run twice, and a "Yes, restart" pressed
  while the server had no network does nothing when it is back. Logs go to the journal:
  `journalctl -u vertiguard`.

---

## Requirements

- Linux with systemd, `sudo`, `curl`, `openssl` and **Python 3.9+** (AlmaLinux/RHEL 9, Debian 11+,
  Ubuntu 22.04+ ship it).
- Optional, each one adds its part of the report: fail2ban, rclone (backups), Let's Encrypt, Docker (or
  [Podman](#podman-instead-of-docker-optional)), journald (SSH logins), dnf or apt (updates), a Google AI
  Studio key (Gemini), an UptimeRobot account.
- A Telegram bot from [@BotFather](https://t.me/BotFather) and your chat ID (ask
  [@userinfobot](https://t.me/userinfobot)).

---

## Install

```bash
git clone https://github.com/miguelmartt/vertice-automations.git
cd vertice-automations
sudo bash templates/vertiguard/install.sh
```

The installer creates the `vertiguard` system user, copies the code to `/opt/vertiguard`, writes the
sudoers rule, installs the systemd unit and creates the two settings files (it never overwrites
them). It does not start anything yet.

1. **What to watch** — edit `/etc/vertiguard/probes.conf`:

   | Setting | Example | Meaning |
   |---|---|---|
   | `SERVICES` | `"nginx mariadb"` | systemd units that must be running (empty = none) |
   | `URLS` | `"https://example.com"` | websites that must answer 2xx/3xx; the certificate each `https://` one serves is watched too |
   | `CONTAINERS` | `"app db"` | Docker containers that must be running, and healthy if they have a health check |
   | `RESTARTABLE` | `"nginx"` | units the bot may restart (empty = no restart buttons) |
   | `LE_LIVE` | `"/etc/letsencrypt/live"` | certificates folder |
   | `BACKUP_REMOTE` / `BACKUP_PREFIX` | `"b2:my-backups"` / `"backup-"` | rclone remote:path, and what the file names have before the date (empty = nothing); empty remote = no backup check |
   | `JAIL` | `"sshd nginx-botsearch"` | fail2ban jails |

2. **Secrets and options** — edit `/etc/vertiguard/vertiguard.env`:

   | Setting | Meaning |
   |---|---|
   | `TELEGRAM_CHAT_ID` | your Telegram user ID; everything goes there and the bot only answers you, in your private chat with it |
   | `BOT_TOKEN` | the bot: alerts, report, commands and buttons |
   | `COMMANDS` | `off` = the bot only sends alerts and the report |
   | `SERVER_NAME` | name shown in the messages (default: the hostname) |
   | `GEMINI_API_KEY`, `GEMINI_MODEL` | empty key = commands and buttons only |
   | `HEARTBEAT_URL` | address to request every 5 minutes, so that somebody notices if the whole server is down (see below) |
   | `WEBHOOK_PORT`, `WEBHOOK_PATH`, `WEBHOOK_TOKEN` | UptimeRobot webhook on `127.0.0.1`; empty port = off, and it stays off without a token of 16+ characters |
   | `LANGUAGE`, `TIMEZONE` | `en`/`es`; time zone for the report and the times shown |
   | `REPORT_HOUR` | hour of the daily report (0-23), or `off` |
   | `BACKUP_CHECK_HOUR`, `RESOURCE_ALERT_PCT`, `SSL_ALERT_DAYS` | backup check hour and thresholds |

3. **Check it, then start it**:

   ```bash
   sudo -u vertiguard python3 /opt/vertiguard/app/vertiguard.py --check
   sudo systemctl enable --now vertiguard
   journalctl -u vertiguard -f
   ```

   `--check` tries the settings, every probe, Telegram, Gemini and the webhook port, and says what is
   wrong with each. It sends no message (the chat only shows "typing…" for a moment), so it is just as
   safe later, with the service running. The log shows which parts are running (`alerts, bot, uptimerobot`).
   Open the bot in Telegram, send `/menu`, and type `/` to see every command.

### If the whole server goes down (optional)

VertiGuard runs on the server it watches, so it can't tell you that the server is off or has lost its
network. Something outside has to, and there are two ways:

- **A heartbeat.** Create a check in a service such as [healthchecks.io](https://healthchecks.io), with a
  period of 5 minutes and 15 of grace (a slow check can delay a request), and put its address in
  `HEARTBEAT_URL`. VertiGuard requests it every 5 minutes; if the requests stop, that service tells you.
- **A monitor of your website**, such as UptimeRobot.

### Podman instead of Docker (optional)

If `docker` is Podman on your server (the `podman-docker` package), it needs one more permission than the
service gives to its probes. Run `sudo systemctl edit vertiguard`, add these two lines and restart it:

```ini
[Service]
CapabilityBoundingSet=CAP_SYS_ADMIN
```

VertiGuard sees the containers of root, not the ones that other users run without it (*rootless*).

### UptimeRobot (optional)

The simplest and safest option is not to expose anything: add an alert contact of type **Telegram** in
UptimeRobot itself and leave `WEBHOOK_PORT` empty. If you want its alerts to come through VertiGuard
(in December 2026, UptimeRobot only offers webhooks on its Team and Scale plans):

1. In `vertiguard.env`, set `WEBHOOK_PORT` (e.g. `5678`), a hard-to-guess `WEBHOOK_PATH` and a
   `WEBHOOK_TOKEN` (make one with `openssl rand -hex 32`). Without the token the webhook does not start,
   and the log says so.
2. Put a reverse proxy in front that lets through only `POST` to that exact path. In nginx, ideally in a
   server block of its own (a subdomain just for this):

   ```nginx
   server {
       server_name hooks.example.com;
       # listen 443 ssl; plus your certificate, as in your other server blocks
       location = /webhook/uptimerobot {
           limit_except POST { deny all; }
           client_max_body_size 64k;
           proxy_pass http://127.0.0.1:5678;
       }
       location / { return 404; }
   }
   ```

   In the server block of an existing site, add only the `location = …` block.
3. In UptimeRobot, add an alert contact of type **Webhook**, URL `https://hooks.example.com/<WEBHOOK_PATH>`,
   *Send as JSON*, with this POST value (your token in place of `YOUR_WEBHOOK_TOKEN`):

   ```json
   {"token": "YOUR_WEBHOOK_TOKEN", "monitorFriendlyName": "*monitorFriendlyName*", "monitorURL": "*monitorURL*",
    "alertType": "*alertType*", "alertDetails": "*alertDetails*", "alertDateTime": "*alertDateTime*",
    "alertDuration": "*alertDuration*", "sslExpiryDaysLeft": "*sslExpiryDaysLeft*",
    "sslExpiryDate": "*sslExpiryDate*", "domainExpireDate": "*domainExpireDate*"}
   ```

   The token also works as `?token=` in the URL or in an `X-Webhook-Token` header, but in the body it
   stays out of the web server's access log.

A request without the right token gets a 404, like any other path or a `GET`, and nothing is sent.
Bodies over 64 KiB are refused, and at most 20 alerts a minute reach Telegram: the rest are counted
and summed up in one message when that minute is over. UptimeRobot delivers each alert only once, so if
Telegram can't be reached at that moment VertiGuard keeps it and tries again for almost two hours.

---

## Update and uninstall

```bash
cd vertice-automations && git pull && sudo bash templates/vertiguard/install.sh   # keeps your settings
```

The installer restarts the service, makes sure it stays up and lists the settings of the new version that
your files don't have. All of them are optional.

From the first Python release (two bots): `ALERTS_BOT_TOKEN` is still read as `BOT_TOKEN`, and
`DEVOPS_BOT_TOKEN` is no longer used: commands now live in the same bot as the alerts.

From a release before the 2026-10-31 hardening: the installer rewrites the sudoers rule and the unit,
and restarts the service. If you use the UptimeRobot webhook, add `WEBHOOK_TOKEN` and the token to the
POST value in UptimeRobot (see above), or the webhook stays off. Commands only work in your private
chat with the bot now, not in groups.

To remove it: `systemctl disable --now vertiguard`, then delete `/etc/systemd/system/vertiguard.service`
(and `vertiguard.service.d`, if you have changed it), `/etc/sudoers.d/vertiguard`, `/opt/vertiguard`,
`/etc/vertiguard`, `/var/lib/vertiguard` and the user.

## Coming from the n8n version

The n8n workflows are kept in the [`n8n-final`](https://github.com/miguelmartt/vertice-automations/tree/n8n-final)
tag. The probes and the sudoers rule are the same idea, so moving over is: stop the n8n workflows,
run the installer, fill in the two settings files and start the service. The bot removes the webhook
n8n had set on it by itself. Afterwards, delete the SSH key n8n used to log in as `vertiguard`;
nothing needs it now.

## Tests

```bash
cd templates/vertiguard && python3 -m unittest discover -s tests -t .
```
