# Contributing

Thanks for your interest! / ¡Gracias por tu interés!

## 🇬🇧 English

Every template is a small Python service that lives on your server. No automation platform, no
extra dependencies.

1. **One template per folder** under `templates/<name>/`, self-contained:

   | Path | What goes there |
   |---|---|
   | `app/` | Python **3.9+**, **standard library only** (stock AlmaLinux 9 / Debian 11 can run it without `pip`). One entry point in `app/` (e.g. `app/vertiguard.py`), with the command line of `check.arguments`: `[--check] [--version] [settings file]`. |
   | `app/check.py`, `config.py`, `gemini.py`, `scheduler.py`, `state.py`, `telegram.py` | **Shared modules**, identical copies of the ones in `templates/vertiguard/app/`. Change them there and run `python3 tools/sync_shared.py`; CI fails if the copies differ. A template only ships the shared modules it uses. |
   | `app/messages.py` | Every text a user reads, in English and Spanish (`LANGUAGE=en` or `es`, default `en`). |
   | `tests/` | `unittest`, **no internet**: fake Telegram, HTTP and the clock. A server of your own on `127.0.0.1` is fine. |
   | `systemd/<name>.service` | Runs as a dedicated system user, `Restart=always`, `RestartPreventExitStatus=78`, `StateDirectory=<name>`, and as few permissions as it can work with. |
   | `<name>.env.example` | Every setting, commented, with placeholders only. Installed as `/etc/<name>/<name>.env`. |
   | `install.sh` | Idempotent installer (run as root): user, code in `/opt/<name>`, config in `/etc/<name>` (**never overwrites an existing config**), the systemd unit. It does not start the service the first time; the README says how. Re-running it updates the code, lists the settings that the config does not have yet, restarts the service if it was running and fails with its log if it does not come back up. |
   | `README.md` + `README.es.md` | What it does, setup step by step, every setting, how to test it. |

2. **How a template behaves**
   - **`--check`** tries the settings and every connection, says what is wrong with each, and sends and
     changes nothing. Whoever installs it runs it before starting the service.
   - A wrong setting is a `config.ConfigError`: the service says which one and stops with the exit code
     78, instead of starting again and again.
   - Scheduled jobs use `scheduler.Scheduler`. When a job starts failing it says so on Telegram, and
     again when it recovers — once per change, never on every run.
   - Telegram bots use **long polling** (`Telegram.listen`; no webhooks, no open ports) and only answer the
     configured chat ID.
   - Anything that should not be repeated after a restart (last alert sent, processed items) goes in
     `state.State`, under `/var/lib/<name>/`.
   - Logs go to stdout; systemd sends them to the journal (`journalctl -u <name>`).
   - Secrets live only in `/etc/<name>/<name>.env` (mode `640`, `root:<user>`), never in the repo.
3. **Sanitize everything.** No real hosts, IPs, tokens, chat IDs, emails, bucket names or keys. Use
   placeholders (`YOUR_CHAT_ID`, `example.com`, `192.0.2.1`, `REPLACE_ME`, …).
4. **A new version**: its number goes in `VERSION` (`check.py`), and what changes in `CHANGELOG.md`,
   under that number and its date. An update must work with the settings people already have; if it
   can't, the changelog says what to do.
5. Open a PR describing what the template does and which accounts or keys it needs.

Before committing:

```bash
for t in templates/*/; do python3 -m unittest discover -s "$t/tests" -t "$t"; done
python3 tools/sync_shared.py               # after changing a shared module
python3 -m unittest discover -s tools      # version, both languages, links, nothing real in the repo
```

`sudo bash tools/try_installers.sh` runs the installers and looks at what they leave behind. It installs
the templates for real, so use a container or a machine to throw away. CI runs all of this too.

## 🇪🇸 Español

Cada plantilla es un servicio pequeño en Python que vive en tu servidor. Sin plataforma de
automatización y sin dependencias extra.

1. **Una plantilla por carpeta** en `templates/<nombre>/`, autocontenida:
   - `app/`: Python **3.9+**, **solo librería estándar**. Un punto de entrada en `app/` (por ejemplo
     `app/vertiguard.py`), con la línea de comandos de `check.arguments`: `[--check] [--version] [fichero
     de configuración]`.
   - `check.py`, `config.py`, `gemini.py`, `scheduler.py`, `state.py`, `telegram.py`: **módulos
     compartidos**, copias idénticas de los de `templates/vertiguard/app/`. Se cambian allí y se copian con
     `python3 tools/sync_shared.py`; la CI falla si difieren. Cada plantilla lleva solo los que usa.
   - `app/messages.py`: todos los textos que lee una persona, en inglés y en español (`LANGUAGE=en` o
     `es`; por defecto `en`).
   - `tests/`: `unittest`, **sin internet**: Telegram, HTTP y el reloj, falsos. Un servidor tuyo en
     `127.0.0.1` vale.
   - `systemd/<nombre>.service` (con `RestartPreventExitStatus=78` y los permisos justos),
     `<nombre>.env.example`, `install.sh` idempotente (nunca pisa una configuración existente; al
     actualizar dice qué ajustes nuevos hay, reinicia el servicio si estaba en marcha y, si no vuelve a
     arrancar, enseña por qué) y `README.md` + `README.es.md`.
2. **Cómo se comporta**:
   - **`--check`** prueba los ajustes y todas las conexiones, dice qué falla en cada una, y no envía ni
     cambia nada. Quien la instala lo lanza antes de arrancar el servicio.
   - Un ajuste mal puesto es un `config.ConfigError`: el servicio dice cuál es y se para con el código de
     salida 78, en vez de arrancar una y otra vez.
   - Los trabajos programados usan `scheduler.Scheduler` y avisan por Telegram al empezar a fallar y al
     recuperarse (una vez por cambio).
   - Los bots usan long polling (`Telegram.listen`) y solo atienden al chat configurado.
   - Lo que no debe repetirse tras un reinicio va en `state.State`; los logs, a stdout; los secretos, solo
     en `/etc/<nombre>/<nombre>.env`.
3. **Sanea todo**: sin hosts, IPs, tokens, chat IDs, emails, buckets ni claves reales.
4. **Una versión nueva**: su número va en `VERSION` (`check.py`), y lo que cambia en `CHANGELOG.md`, con
   ese número y su fecha. Una actualización tiene que funcionar con la configuración que la gente ya tiene;
   si no puede, el changelog dice qué hay que hacer.
5. Abre un PR explicando qué hace la plantilla y qué cuentas o claves necesita.

Antes de commitear, ejecuta las comprobaciones de arriba. `sudo bash tools/try_installers.sh` prueba los
instaladores instalando las plantillas de verdad: úsalo en un contenedor o en una máquina que puedas tirar.
La CI también lo lanza todo.
