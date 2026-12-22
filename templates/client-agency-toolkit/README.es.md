# Toolkit para clientes / agencia

Un servicio pequeño en Python para freelancers y agencias pequeñas que llevan webs de clientes. Vive
en tu servidor, lo arranca systemd y solo necesita Python 3.9 o superior (solo librería estándar,
sin `pip`):

- **Monitor de uptime de clientes**: comprueba las webs de tus clientes cada 5 minutos y te avisa por
  Telegram cuando una se cae, empieza a devolver errores o vuelve a funcionar (y después de cuánto), y
  cuando un certificado está a punto de caducar sin haberse renovado. Guarda el historial: la
  **disponibilidad de cada cliente** y sus caídas, con un resumen semanal.
- **Informe semanal de analítica**: cada cliente recibe un correo HTML con sus visitantes, páginas
  vistas, páginas más vistas y fuentes de tráfico de [Plausible](https://plausible.io/) (o
  [Umami](https://umami.is/)), comparado con la semana anterior y, si quieres, con la disponibilidad de su
  web.
- **Facturas**: un comando que convierte los datos de una factura (JSON) en un PDF con
  [Gotenberg](https://gotenberg.dev/) en tu propio servidor, se lo envía al cliente por correo y guarda
  una copia. Y **facturas recurrentes** (cada mes, trimestre o año), que el servicio envía en su día.

Sin SaaS de pago: los PDF se generan en tu servidor y los datos salen de tu analítica.

> 🇬🇧 [English version](README.md)

---

## Cómo funciona

| Función | Cuándo se ejecuta | Qué necesita |
|---|---|---|
| Monitor de uptime | Dentro del servicio, cada `UPTIME_INTERVAL_MINUTES` (5) | Bot de Telegram |
| Informe semanal | Dentro del servicio, el `REPORT_DAY` a las `REPORT_TIME` (lunes, 09:00) | API key de Plausible o Umami, SMTP |
| Facturas recurrentes | Dentro del servicio, en su día a las `INVOICE_TIME` (09:00) | Gotenberg, SMTP |
| Facturas | Cuando tú quieras: `sudo python3 /opt/agency-toolkit/app/invoice.py factura.json` | Gotenberg, SMTP |

- **Un solo servicio**, `agency-toolkit`, que systemd ejecuta con su propio usuario de sistema. Lee
  `/etc/agency-toolkit/agency-toolkit.env` y programa las comprobaciones, los informes y las facturas.
- **Cada función se apaga sola** mientras sus ajustes estén vacíos. Al arrancar, el servicio anota en
  el log cuáles están activas y, para las demás, qué ajustes faltan (`journalctl -u agency-toolkit`).
- **Uptime**: sin respuesta (timeout, DNS, error de TLS, redirecciones que dan vueltas), HTTP ≥ 500 o una
  página sin el texto que le has dicho que tiene que tener es *caída*, HTTP ≥ 400 es *aviso* y lo demás
  está *bien* (sigue las redirecciones). Cuando una web empeora, **la comprueba dos veces más**, a los 10 y
  a los 30 segundos, antes de decirlo. Recibes **un aviso por cambio**: cuando una web se cae, pasa a aviso
  o se recupera, nunca en cada comprobación, y un reinicio no lo repite. Si una web no contesta y tampoco
  se puede llegar a Telegram, es tu servidor el que está sin conexión: no se da por caída.
- **Informe**: cubre los `REPORT_DAYS` (7) días completos anteriores al día de envío, así que un lunes va
  del lunes al domingo anteriores. Si no se puede enviar (Plausible caído, el servidor apagado...) se
  vuelve a intentar durante las horas siguientes, y sigue cubriendo los mismos días. Nadie recibe dos
  veces el mismo informe: si el servidor de correo rechaza una de las direcciones, solo se reintenta esa. Y
  si se corta la conexión a medias, y nadie sabe si ha salido, te llega el comando que envía ese informe
  otra vez.
- **Facturas**: los totales se calculan con decimales exactos (cada línea redondeada a céntimos, y el
  IVA y la retención sobre la base, redondeando la mitad hacia arriba). En el servidor queda una copia de
  cada factura, y **el mismo número no se envía dos veces** si no lo pides tú.
- Si una tarea programada empieza a fallar (Plausible caído, el SMTP rechaza el login...) te llega un
  mensaje por Telegram, y otro cuando vuelve a funcionar. Una vez por cambio, no en cada pasada.

## Puesta en marcha

Necesitas un servidor Linux con systemd y Python 3.9 o superior (AlmaLinux 9, Debian 11 o posterior y
Ubuntu 22.04 ya lo traen). Configura solo las partes que vayas a usar.

### 1. Instalar

```bash
git clone https://github.com/miguelmartt/vertice-automations.git
cd vertice-automations/templates/client-agency-toolkit
sudo bash install.sh
```

Crea el usuario de sistema `agency-toolkit`, copia el código a `/opt/agency-toolkit`, crea
`/etc/agency-toolkit/agency-toolkit.env` a partir de
[`agency-toolkit.env.example`](agency-toolkit.env.example) (solo si todavía no existe) e instala la
unidad de systemd. La primera vez no arranca el servicio.

### 2. Bot de Telegram (avisos de uptime)

1. Habla con [@BotFather](https://t.me/BotFather), envía `/newbot` y copia el token en
   `TELEGRAM_BOT_TOKEN`.
2. Abre un chat con tu bot nuevo y pulsa **Iniciar**; si no, no puede escribirte.
3. Pide tu ID numérico a [@userinfobot](https://t.me/userinfobot) y ponlo en `TELEGRAM_CHAT_ID`. Para
   un grupo, añade el bot al grupo y usa el ID del grupo (empieza por `-`).

### 3. Webs que vigilar

```ini
UPTIME_SITES=Cliente A|https://example.com, Cliente B|https://shop.example.org|Añadir al carrito, Cliente C|https://example.net/health
```

Cada elemento es `Nombre|URL` o `Nombre|URL|texto`, separados por comas. El nombre es lo que verás en
los avisos. Con un texto, la web también cuenta como caída cuando su página no lo tiene: hay webs que
contestan «200, todo bien» con una página en blanco o un error de la base de datos. No distingue
mayúsculas de minúsculas, y no puede llevar comas.

### 4. API key de Plausible (informe semanal)

En Plausible, entra en los ajustes de tu cuenta > **API keys** > **New API key**, elige la Stats API
y cópiala en `PLAUSIBLE_API_KEY`. `PLAUSIBLE_SITE_ID` es el dominio de la web tal y como aparece en
Plausible (`example.com`). Si tienes Plausible autoalojado, pon también tu instancia en
`PLAUSIBLE_URL`. En Plausible Cloud, comprueba que tu plan incluye la Stats API.

Pon el correo del cliente en `REPORT_TO`. Puedes poner varios, separados por comas, y también sus nombres:
`Ana <ana@example.com>, luis@example.com`.

**¿Usas Umami?** Pon `ANALYTICS_PROVIDER=umami`, `UMAMI_API_URL` (`https://api.umami.is/v1` en Umami
Cloud, `https://umami.example.com/api` si es autoalojado), `UMAMI_WEBSITE_ID` (Settings > Websites >
Edit) y, o bien `UMAMI_API_KEY`, o bien, en un Umami autoalojado sin API keys, `UMAMI_USERNAME` y
`UMAMI_PASSWORD` (de una cuenta sin doble factor). El rebote y la duración media se calculan a partir
de las visitas, los rebotes y el tiempo total que da Umami.

### 5. SMTP (informe y facturas)

Vale cualquier buzón desde el que puedas enviar. Rellena `SMTP_HOST`, `SMTP_USER`, `SMTP_PASSWORD` y
`SMTP_FROM` (`Tu Empresa <facturacion@example.com>`). `SMTP_SECURITY` puede ser `starttls` (puerto
587, el valor por defecto), `ssl` (puerto 465) o `none` (un relay local en el puerto 25, sin login si
`SMTP_USER` está vacío).

### 6. Gotenberg (facturas)

Gotenberg convierte el HTML de la factura en PDF. Con Docker es una línea, y solo se puede llegar a él
desde el propio servidor:

```bash
docker run -d --name gotenberg --restart unless-stopped -p 127.0.0.1:3000:3000 gotenberg/gotenberg:8
```

Después pon `GOTENBERG_URL=http://127.0.0.1:3000`.

### 7. Comprobar y arrancar

```bash
sudo -u agency-toolkit python3 /opt/agency-toolkit/app/toolkit.py --check
```

`--check` prueba los ajustes y todas las conexiones, y no envía nada: el bot y el chat, cada web y su
certificado, el login en el servidor de correo, las cifras de cada informe, Gotenberg y las facturas
recurrentes. También lo puedes usar con el servicio en marcha. Por ejemplo (sus mensajes están en inglés):

```
  ok   Telegram: @my_alerts_bot can write to the chat 123456789
  ok   Site Cliente A: HTTP 200 in 0.3 s, certificate until 2027-03-01
  FAIL Site Cliente B: https://shop.example.org: HTTP 503
  ok   SMTP: smtp.example.com takes the login, and facturacion@example.com as the sender
  ok   Weekly report: Mon at 09:00, to cliente@example.com; Plausible says 1234 visitor(s) from 2026-12-14 to 2026-12-20
  off  Gotenberg: GOTENBERG_URL is empty
```

Cuando no encuentre nada que arreglar:

```bash
sudo systemctl enable --now agency-toolkit
journalctl -u agency-toolkit -f
```

Las primeras líneas dicen qué funciones están activas. Cada vez que cambies la configuración, vuelve a
comprobarla y `sudo systemctl restart agency-toolkit`. Con un ajuste mal puesto el servicio se para y su
log dice cuál es, en vez de intentarlo una y otra vez.

## Disponibilidad

El servicio cuenta las comprobaciones de cada día y apunta todas las caídas de los últimos 92 días. El
**resumen semanal** llega por Telegram el `UPTIME_SUMMARY_DAY`, a las `REPORT_TIME`:

```
📈 Disponibilidad de las webs, del 14/12/2026 al 20/12/2026

⚠️ Cliente A: 99,80% · 1 caída, 20 min · 30 días: 99,95%
✅ Cliente B: 100% · 30 días: 100%
```

En cualquier otro momento, esto enseña todas las webs y sus caídas (`--days` llega hasta 92):

```bash
sudo python3 /opt/agency-toolkit/app/uptime.py --days 30
```

Es el porcentaje de comprobaciones que no encontraron la web caída, redondeado hacia abajo: con una sola
fallida nunca dice 100%. Un *aviso* (HTTP 4xx) cuenta como disponible, porque el servidor ha contestado.
El tiempo que tu propio servidor haya estado apagado o sin conexión no cuenta, ni para bien ni para mal. Y
como mira cada 5 minutos, puede que no vea una caída más corta.

El aviso del certificado llega cuando le quedan menos de `UPTIME_CERT_DAYS` (14) días, y otra vez cerca
del final. Los que se renuevan solos nunca llegan ahí. En los que duran menos de 42 días, el límite es un
tercio de su vida.

## Informes para más clientes

En `agency-toolkit.env` está el informe de una web. Para cada cliente más, un fichero en
`/etc/agency-toolkit/reports/`:

```bash
sudo cp /opt/agency-toolkit/report.env.example /etc/agency-toolkit/reports/acme.env
sudo nano /etc/agency-toolkit/reports/acme.env
sudo python3 /opt/agency-toolkit/app/report.py --client acme --dry-run > /tmp/acme.html
```

Solo necesita lo que cambia: quién lo recibe, el nombre y la web en Plausible o Umami. Lo demás (SMTP, API
key, día y hora...) sale de `agency-toolkit.env`, y cualquiera de esas cosas se puede cambiar para ese
cliente: por ejemplo, `LANGUAGE=en` o `REPORT_DAY=friday`. Reinicia el servicio cuando añadas o cambies
uno. Si a un fichero le falta algo o tiene algo mal, el servicio no arranca y dice cuál es; para dejar un
informe en pausa, cámbiale el nombre para que no acabe en `.env`.

`REPORT_UPTIME=Cliente A` añade al informe la disponibilidad de esa web (su nombre en `UPTIME_SITES`) y
sus caídas.

A mano, `report.py --client acme` lo envía en ese momento. Con `--until 2027-01-03` es el informe que
acababa ese día, y con `--to DIRECCIÓN` solo lo recibe esa dirección.

## Facturas

Copia el ejemplo, rellénalo, pruébalo y envíalo:

```bash
cp /opt/agency-toolkit/invoice.example.json ~/factura-2026-001.json
nano ~/factura-2026-001.json
sudo python3 /opt/agency-toolkit/app/invoice.py ~/factura-2026-001.json --dry-run
sudo python3 /opt/agency-toolkit/app/invoice.py ~/factura-2026-001.json
```

Con `--dry-run` escribe `factura-2026-001.html` y `factura-2026-001.pdf` junto al JSON y no envía
nada (sin `GOTENBERG_URL` solo escribe el HTML). Sin él, el PDF se envía a `client_email` desde
`SMTP_FROM`, con copia oculta a `INVOICE_COPY_TO` si lo has puesto. El `sudo` hace falta porque el comando
lee el fichero de configuración, que solo pueden leer root y el servicio; con `--config RUTA` puedes
indicarle otro.

| Campo | Obligatorio | Notas |
|---|---|---|
| `invoice_number` | sí | Sale en la factura, en el asunto y en el nombre del PDF. `{year}-{n:03}` es el siguiente número libre del año: `2027-001`, `2027-002`... |
| `first_number` | no | Con `{n}`: el número por el que empezar si ya tienes algunas, como `2026-015`. |
| `seller_name`, `seller_taxid`, `seller_address` | el nombre | Tus datos (razón social, NIF, dirección). |
| `client_name`, `client_taxid`, `client_address`, `client_email` | nombre y email | `client_email` es a donde se envía: una dirección, o varias separadas por comas. |
| `items` | sí | Líneas con `desc`, `qty` y `price` (números o textos como `"49.95"`). |
| `tax_rate` | no | Porcentaje de IVA, por ejemplo `21`. Por defecto `0`. |
| `withholding_rate` | no | Porcentaje de retención de IRPF, por ejemplo `15`. Se resta. |
| `currency` | no | Código ISO; por defecto `EUR`. |
| `date` | no | `AAAA-MM-DD`; si falta, la fecha de hoy. |
| `due_days` o `due_date` | no | Cuándo hay que pagarla: días desde la fecha, o una fecha. |
| `payment`, `notes` | no | Textos al final, como tu cuenta del banco. `\n` empieza otra línea. |
| `language` | no | `en` o `es` para esta factura; por defecto, `LANGUAGE`. |

En las líneas y en los textos, `{month}` se convierte en el mes de la factura (`enero de 2027`),
`{last_month}` en el anterior y `{year}` en el año. Todos los valores se escapan antes de meterlos en la
plantilla HTML.

**Las copias.** Cada factura que sale se queda en `/var/lib/agency-toolkit/invoices`, sus datos y su PDF.
Así sabe el comando cuál es el siguiente número, y se niega a enviar el mismo dos veces:

```bash
sudo python3 /opt/agency-toolkit/app/invoice.py --list
sudo python3 /opt/agency-toolkit/app/invoice.py --again 2027-001
```

`--again` envía otra vez el mismo PDF (con `--to DIRECCIÓN`, a otra persona). Si el servidor de correo
rechaza una factura, su número queda libre; si solo rechaza alguna de sus direcciones, te dice cuál. Si se
corta la conexión a medias, nadie sabe si ha salido: se guarda como «puede que no haya llegado», y no se
vuelve a enviar hasta que tú lo digas.

### Facturas recurrentes

Un fichero JSON por cada una en `/etc/agency-toolkit/recurring/`, con los mismos campos y tres más:

```bash
sudo cp /opt/agency-toolkit/recurring.example.json /etc/agency-toolkit/recurring/cliente-a.json
sudo nano /etc/agency-toolkit/recurring/cliente-a.json
sudo python3 /opt/agency-toolkit/app/invoice.py /etc/agency-toolkit/recurring/cliente-a.json --dry-run
```

| Campo | Notas |
|---|---|
| `every` | `month` (mes), `quarter` (trimestre) o `year` (año). |
| `start` | Fecha de la primera. Si es el día 31, en los meses más cortos sale el último día. |
| `end` | Opcional: no hay facturas después de esta fecha. |

`invoice_number` tiene que llevar `{n}`, y no hay `date`: cada factura lleva la fecha del día en que sale, y
`{month}` es el mes al que tocaba. El servicio mira la carpeta todos los días a las `INVOICE_TIME`, así que
nada necesita un reinicio, y te avisa por Telegram de cada factura que envía. Para parar una, borra su
fichero o ponle un `end`; para dejarla en pausa, cámbiale el nombre para que no acabe en `.json`.

- **No sale nada del pasado**: un fichero cuenta desde el día en que lo escribes, así que con un `start`
  antiguo empieza por su próxima fecha. Si pasaron fechas antes de que el servicio viera el fichero (no
  estaba en marcha, o el fichero estaba en pausa o viene de otro servidor), esas no las manda: te
  pregunta. También pregunta si el cliente ya tiene una factura de ese día de un fichero que ya no está:
  quizá le has cambiado el nombre.
- Si una no se puede enviar en su día (Gotenberg caído, el servidor apagado...) se vuelve a intentar
  durante una semana, y te avisa. Después ya no sale sola: te llega el comando para enviarla.
- Si también haces facturas con otro programa, dales a estas su propia serie (`R{year}-{n:03}`): el
  toolkit solo conoce las que ha enviado él.
- **Hace un PDF y lo manda por correo, y nada más.** No es un programa de facturación certificado: no
  lleva tu contabilidad y, en España, no genera los registros de VERI\*FACTU ni los manda a la
  [Agencia Tributaria](https://sede.agenciatributaria.gob.es/Sede/iva/sistemas-informaticos-facturacion-verifactu.html).
  Pregunta a tu gestor qué normas te tocan.

### Tu propio diseño

Copia la página que quieras cambiar junto a tus ajustes y dale estilo ahí. Una actualización no la toca:

```bash
sudo cp /opt/agency-toolkit/app/invoice_template.html /etc/agency-toolkit/   # o report_template.html
```

## Ajustes

Todos están en `/etc/agency-toolkit/agency-toolkit.env`, uno por línea como `CLAVE=valor`, sin
comillas. Vacío significa "sin configurar".

| Ajuste | Por defecto | Qué hace |
|---|---|---|
| `LANGUAGE` | `en` | `en` o `es`: avisos, informe y facturas. |
| `TIMEZONE` | la del servidor | Zona horaria de los horarios y las fechas, como `Europe/Madrid`. |
| `TELEGRAM_BOT_TOKEN` | | Token del bot, de @BotFather. |
| `TELEGRAM_CHAT_ID` | | Chat que recibe los mensajes. |
| `UPTIME_SITES` | | Elementos `Nombre\|URL` o `Nombre\|URL\|texto`, separados por comas. Vacío: monitor apagado. |
| `UPTIME_INTERVAL_MINUTES` | `5` | Minutos entre comprobaciones. |
| `UPTIME_TIMEOUT_SECONDS` | `10` | Segundos de espera antes de dar una web por caída. |
| `UPTIME_CERT_DAYS` | `14` | Avisa cuando a un certificado le quedan menos días. `0`: nunca. |
| `UPTIME_SUMMARY_DAY` | | Día del resumen semanal (`monday` en el fichero de ejemplo), a las `REPORT_TIME`. Vacío: sin resumen. |
| `REPORT_TO` | | Destinatarios del informe, separados por comas. Vacío: informe apagado. |
| `REPORT_SITE_NAME` | el site ID | Nombre en el asunto y el título. |
| `REPORT_DAY` | `monday` | Día de envío (en inglés: `monday` ... `sunday`). |
| `REPORT_TIME` | `09:00` | Hora local de envío. |
| `REPORT_DAYS` | `7` | Días completos que cubre, hasta el día anterior. |
| `REPORT_UPTIME` | | Nombres de las webs cuya disponibilidad va en el informe. |
| `ANALYTICS_PROVIDER` | `plausible` | `plausible` o `umami`. |
| `PLAUSIBLE_URL` | `https://plausible.io` | Tu instancia, si es autoalojado. |
| `PLAUSIBLE_SITE_ID` | | Dominio de la web en Plausible. |
| `PLAUSIBLE_API_KEY` | | API key de la Stats API. |
| `UMAMI_API_URL` | | Raíz de la API: `https://api.umami.is/v1` o `https://umami.example.com/api`. |
| `UMAMI_WEBSITE_ID` | | ID de la web (UUID). |
| `UMAMI_API_KEY` | | API key... |
| `UMAMI_USERNAME`, `UMAMI_PASSWORD` | | ...o un usuario, en Umami autoalojado sin API keys. |
| `GOTENBERG_URL` | | URL base de Gotenberg. Vacío: facturas apagadas. |
| `INVOICE_COPY_TO` | | Quién recibe copia oculta de todas las facturas, separados por comas. |
| `INVOICE_TIME` | `09:00` | Hora local a la que salen las facturas recurrentes que tocan. |
| `SMTP_HOST` | | Servidor SMTP. Vacío: informe y facturas apagados. |
| `SMTP_SECURITY` | `starttls` | `starttls`, `ssl` o `none`. |
| `SMTP_PORT` | 587 / 465 / 25 | Según `SMTP_SECURITY`. |
| `SMTP_USER`, `SMTP_PASSWORD` | | Login SMTP; sin usuario no hace login. |
| `SMTP_FROM` | | Remitente, como `Tu Empresa <facturacion@example.com>`. |

## Cómo probarlo

**Tests unitarios** (sin cuentas y sin internet; Telegram, las webs, el SMTP y Gotenberg son falsos y
están en tu propia máquina):

```bash
cd templates/client-agency-toolkit
python3 -m unittest discover -s tests -t .
```

**En el servidor**, una vez configurado, además de [`--check`](#7-comprobar-y-arrancar):

- **Uptime**: añade `Prueba|https://example.invalid` a `UPTIME_SITES` y reinicia. En menos de 6
  minutos te llega un aviso de "no responde", y nada más en las siguientes comprobaciones. Quítalo
  después.
- **Informe**: `sudo python3 /opt/agency-toolkit/app/report.py --dry-run > /tmp/informe.html` saca
  los datos reales y escribe el HTML del correo sin enviarlo. Sin `--dry-run`, envía el informe en ese
  momento.
- **Facturas**: el `--dry-run` de arriba; luego abre el PDF.

**Sin instalarlo** (en tu portátil, por ejemplo): copia `agency-toolkit.env.example` a `mi.env`,
rellénalo y ejecuta `mkdir -p /tmp/agency-toolkit && STATE_DIRECTORY=/tmp/agency-toolkit python3
app/toolkit.py mi.env`. `report.py`, `invoice.py` y `uptime.py` aceptan `--config mi.env`.

## Actualizar

```bash
git pull
sudo bash install.sh   # conserva tu configuración y reinicia el servicio si está en marcha
```

También te dice qué ajustes trae una versión nueva que tu fichero aún no tiene (todos opcionales) y, si
el servicio no vuelve a arrancar, te enseña por qué.

**Desde la 1.0.0**: no hay que cambiar nada en tu fichero. Si le habías cambiado el estilo a
`invoice_template.html` o `report_template.html` dentro del código, el instalador pasa la tuya a
`/etc/agency-toolkit`. Para lo nuevo de la factura (la retención, la dirección del cliente, el vencimiento y
los textos del final), copia sus huecos de la página nueva: sin ellos, una factura que necesite uno no sale
y el error dice cuál.

## Notas

- **Webs detrás de Cloudflare o de un WAF**: pueden contestar al monitor con un 403 (aviso). El
  monitor se identifica con el User-Agent `Mozilla/5.0 (compatible; agency-toolkit uptime monitor)`;
  déjalo pasar, o vigila una URL de salud que no tenga desafío.
- El informe usa la **Stats API v1 de Plausible** (`/api/v1/stats/aggregate` y `/breakdown`). Plausible la
  llama [legacy](https://plausible.io/docs/stats-api-v1), pero sigue funcionando y no ha anunciado una fecha
  de fin.
- En Umami, las páginas se piden con el tipo de métrica `path` (Umami 3) y, si el servidor no lo
  acepta, con `url` (versiones anteriores).
- **Haz copia de seguridad** de `/etc/agency-toolkit` y `/var/lib/agency-toolkit`: tus ajustes, el
  historial de las webs y las copias de tus facturas.

## Cambios respecto a la versión de n8n

Sustituye a los tres workflows de n8n (A12, A13 y A14), que siguen en la etiqueta de git `n8n-final`.

- **Uptime (A12)**: un aviso por cambio de estado y otro cuando la web se recupera (A12 repetía el
  aviso cada 5 minutos mientras una web estaba caída y nunca decía cuándo volvía). La lista de webs
  pasa al fichero de configuración. Desaparecen el `expectStatus` por web de A12 y su `SLOW_MS`
  (estaba definido, pero no se usaba).
- **Informe (A14)**: se envía a las 09:00 en vez de a las 08:00. El periodo son los 7 últimos días
  completos con fechas explícitas (rango `custom` de Plausible) en vez del `7d` de Plausible, así que
  el correo muestra las fechas. Umami viene de serie en vez de tener que editar los nodos. El correo
  lleva versión en texto plano, y las cuatro tarjetas de cifras son una tabla para que más clientes
  de correo las muestren en fila.
- **Facturas (A13)**: un comando que lee un fichero JSON en vez de un disparador manual con un nodo
  Set. El PDF sale en A4 y con fondos (Gotenberg, por defecto, usa tamaño carta de EE. UU. y no
  imprime fondos, lo que dejaría el texto blanco de la cabecera de la tabla sobre blanco). Los textos
  siguen `LANGUAGE` y los importes usan decimales exactos.

## Estado

Portado desde la versión de n8n el 2026-10-30. Cubierto por tests unitarios, e instalado y usado en
AlmaLinux 9, Debian 12 y Ubuntu 26.04 con sustitutos de Telegram, las webs, Plausible, Gotenberg y el
servidor de correo; todavía no se ha probado contra cuentas reales de Plausible, Umami, Gotenberg ni SMTP.

## Seguridad

- Los secretos y los datos de tus clientes viven solo en `/etc/agency-toolkit` (ficheros con modo `640`,
  `root:agency-toolkit`) y, las copias de las facturas y el historial, en `/var/lib/agency-toolkit`, que
  solo puede leer el servicio. Nada de esta carpeta es real: solo placeholders.
- El servicio no abre ningún puerto: solo hace peticiones salientes. Deja Gotenberg escuchando en
  `127.0.0.1`.
- La unidad de systemd lo ejecuta con un usuario sin privilegios y una vista de solo lectura del
  sistema (solo puede escribir en `/var/lib/agency-toolkit`). Los comandos que lanzas con `sudo` también
  pasan a ese usuario antes de escribir en esa carpeta.

## Licencia

[MIT](../../LICENSE) © [Vérticedev](https://verticedev.es)
