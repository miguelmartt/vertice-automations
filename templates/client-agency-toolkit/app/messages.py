"""Every text a person reads (Telegram alerts, emails, the invoice), in English and Spanish.

LANGUAGE=en or es in the config file; English by default. Number, money and date formats too.
"""

from decimal import ROUND_DOWN, ROUND_HALF_UP, Decimal

from config import ConfigError

TEXTS = {
    "en": {
        "lang": "en",
        # Uptime alerts (Telegram).
        "site_down": "⛔ {label} is down: HTTP {status}\n{url}",
        "site_unreachable": "⛔ {label} is not responding ({reason})\n{url}",
        "site_no_text": "⛔ {label} answers, but its page does not say «{text}»\n{url}",
        "site_warning": "⚠️ {label} responds with HTTP {status}\n{url}",
        "site_recovered": "✅ {label} is back up (HTTP {status}){after}\n{url}",
        "after": " after {duration}",
        "certificate": "🔒 The certificate of {label} expires in {duration}, on {date}, and it has not been "
                       "renewed.\n{url}",
        # Availability: the weekly summary (Telegram) and the client's report (email).
        "summary_title": "📈 Availability of the sites, {start} – {end}",
        "summary_month": "30 days: {percent}",
        "outage": "1 outage, {duration}",
        "outages": "{count} outages, {duration}",
        "no_checks": "no checks",
        "availability": "Availability",
        "no_outages": "no outages",
        # A scheduled job that starts failing or works again (Telegram).
        "job_failed": "⚠️ Agency toolkit: the {job} is failing.\n{error}",
        "job_recovered": "✅ Agency toolkit: the {job} works again.",
        "job_uptime": "uptime monitor",
        "job_summary": "availability summary",
        "job_report": "weekly report",
        "job_report_of": "weekly report of {name}",
        "job_recurring": "recurring invoices job",
        "report_maybe": "❓ The {job} may not have reached {to}: the mail server stopped answering halfway. If it did "
                        "not, send it again:\n{command}",
        # Weekly analytics report (email).
        "report_subject": "Weekly report — {site}",
        "report_title": "Weekly report · {site}",
        "report_period": "Period: {start} – {end}",
        "visitors": "Visitors",
        "pageviews": "Pageviews",
        "bounce_rate": "Bounce rate",
        "visit_duration": "Avg. visit duration",
        "compared": "▲ ▼ compared with the previous {days} days",
        "top_pages": "Top pages",
        "page": "Page",
        "top_sources": "Traffic sources",
        "source": "Source",
        "no_data": "No data",
        "direct": "(direct)",
        "report_footer": "Generated with {provider} data.",
        # Invoice (PDF and email).
        "invoice_title": "INVOICE",
        "invoice_number": "No. {number} · {date}",
        "bill_to": "Bill to",
        "due_date": "Payment due: {date}",
        "payment": "Payment",
        "notes": "Notes",
        "col_item": "Description",
        "col_qty": "Qty",
        "col_price": "Price",
        "col_amount": "Amount",
        "subtotal": "Subtotal",
        "tax": "VAT ({rate}%)",
        "withholding": "Withholding tax ({rate}%)",
        "total": "Total",
        "invoice_footer": "Thank you for your business. Payment due within 30 days unless otherwise agreed.",
        "invoice_footer_due": "Thank you for your business.",
        "invoice_subject": "Invoice {number}",
        "invoice_body": "Hello {client},\n\nPlease find attached invoice {number}.\n\nBest regards.",
        "invoice_file": "invoice-{number}.pdf",
        # Recurring invoices (Telegram).
        "invoice_sent": "🧾 Invoice {number} sent to {client} ({to}): {total}",
        "invoice_maybe": "❓ Invoice {number} may not have reached {client} ({to}): the mail server stopped "
                         "answering halfway. Ask them and, if it did not, send it again:\n{command}",
        "invoice_refused": "⚠️ Invoice {number} for {client} did not go out to {refused}. To send it there, or to another "
                           "address:\n{command}",
        "invoice_missed": "⚠️ {name}: the invoice of {date} was not sent in {days} days, and now I won't send it on "
                          "my own. If you have not sent it, do it with:\n{command}",
        "invoice_unknown": "❓ {name}: I can't tell whether the invoices of {dates} went out, because I did not have "
                           "this file then. If one did not, send it with its date:\n{command}",
        "invoice_other": "❓ {name}: {client} already has an invoice for {date}, {number}, from a file that is no "
                         "longer here. If this is another one, send it with:\n{command}",
        # Formats.
        "months": ("January", "February", "March", "April", "May", "June", "July", "August", "September", "October",
                   "November", "December"),
        "month_year": "{month} {year}",
        "seconds": "less than a minute",
        "minutes": "{m} min",
        "hours": "{h} h {m} min",
        "days": "{d} d {h} h",
        "date_format": "%Y-%m-%d",
        "decimal": ".",
        "thousands": ",",
        "group_from": 4,
        "currency_after": False,
    },
    "es": {
        "lang": "es",
        "site_down": "⛔ {label} caído: HTTP {status}\n{url}",
        "site_unreachable": "⛔ {label} no responde ({reason})\n{url}",
        "site_no_text": "⛔ {label} contesta, pero en su página no pone «{text}»\n{url}",
        "site_warning": "⚠️ {label} responde HTTP {status}\n{url}",
        "site_recovered": "✅ {label} vuelve a funcionar (HTTP {status}){after}\n{url}",
        "after": " después de {duration}",
        "certificate": "🔒 El certificado de {label} caduca en {duration}, el {date}, y no se ha renovado.\n{url}",
        "summary_title": "📈 Disponibilidad de las webs, del {start} al {end}",
        "summary_month": "30 días: {percent}",
        "outage": "1 caída, {duration}",
        "outages": "{count} caídas, {duration}",
        "no_checks": "sin comprobaciones",
        "availability": "Disponibilidad",
        "no_outages": "sin caídas",
        "job_failed": "⚠️ Agency toolkit: falla el {job}.\n{error}",
        "job_recovered": "✅ Agency toolkit: el {job} vuelve a funcionar.",
        "job_uptime": "monitor de uptime",
        "job_summary": "resumen de disponibilidad",
        "job_report": "informe semanal",
        "job_report_of": "informe semanal de {name}",
        "job_recurring": "envío de facturas recurrentes",
        "report_maybe": "❓ Puede que el {job} no haya llegado a {to}: el servidor de correo dejó de contestar a "
                        "medias. Si no ha llegado, mándalo otra vez:\n{command}",
        "report_subject": "Informe semanal — {site}",
        "report_title": "Informe semanal · {site}",
        "report_period": "Periodo: del {start} al {end}",
        "visitors": "Visitantes",
        "pageviews": "Páginas vistas",
        "bounce_rate": "Rebote",
        "visit_duration": "Duración media",
        "compared": "▲ ▼ respecto a los {days} días anteriores",
        "top_pages": "Páginas más vistas",
        "page": "Página",
        "top_sources": "Fuentes de tráfico",
        "source": "Fuente",
        "no_data": "Sin datos",
        "direct": "(directo)",
        "report_footer": "Generado con datos de {provider}.",
        "invoice_title": "FACTURA",
        "invoice_number": "Nº {number} · {date}",
        "bill_to": "Facturar a",
        "due_date": "Vencimiento: {date}",
        "payment": "Forma de pago",
        "notes": "Notas",
        "col_item": "Concepto",
        "col_qty": "Cant.",
        "col_price": "Precio",
        "col_amount": "Importe",
        "subtotal": "Subtotal",
        "tax": "IVA ({rate}%)",
        "withholding": "Retención IRPF ({rate}%)",
        "total": "Total",
        "invoice_footer": "Gracias por su confianza. Pago a 30 días salvo acuerdo.",
        "invoice_footer_due": "Gracias por su confianza.",
        "invoice_subject": "Factura {number}",
        "invoice_body": "Hola {client},\n\nAdjuntamos la factura {number}.\n\nUn saludo.",
        "invoice_file": "factura-{number}.pdf",
        "invoice_sent": "🧾 Factura {number} enviada a {client} ({to}): {total}",
        "invoice_maybe": "❓ Puede que la factura {number} no le haya llegado a {client} ({to}): el servidor de "
                         "correo dejó de contestar a medias. Pregúntale y, si no la tiene, mándala otra vez:\n"
                         "{command}",
        "invoice_refused": "⚠️ La factura {number} de {client} no ha salido para {refused}. Para mandarla ahí, o a otra "
                           "dirección:\n{command}",
        "invoice_missed": "⚠️ {name}: la factura del {date} no se ha podido mandar en {days} días, y ya no la mando "
                          "por mi cuenta. Si no la has mandado tú, hazlo con:\n{command}",
        "invoice_unknown": "❓ {name}: no sé si salieron las facturas de {dates}, porque entonces yo no tenía este "
                           "fichero. Si falta alguna, mándala con su fecha:\n{command}",
        "invoice_other": "❓ {name}: {client} ya tiene una factura del {date}, la {number}, de un fichero que ya no "
                         "está. Si esta es otra, mándala con:\n{command}",
        "months": ("enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto", "septiembre", "octubre",
                   "noviembre", "diciembre"),
        "month_year": "{month} de {year}",
        "seconds": "menos de un minuto",
        "minutes": "{m} min",
        "hours": "{h} h {m} min",
        "days": "{d} d {h} h",
        "date_format": "%d/%m/%Y",
        "decimal": ",",
        "thousands": ".",
        "group_from": 5,  # Spanish style: 1234 but 12.345
        "currency_after": True,
    },
}

SYMBOLS = {"EUR": "€", "USD": "$", "GBP": "£"}


def load(language):
    """The texts for a LANGUAGE value (en or es)."""
    texts = TEXTS.get((language or "en").strip().lower())
    if texts is None:
        raise ConfigError(f"LANGUAGE must be one of {', '.join(TEXTS)}, not {language!r}")
    return texts


def number(value, texts, places=0):
    """A number with the separators of the language: 12,345.60 in English, 12.345,60 in Spanish."""
    value = Decimal(value).quantize(Decimal(1).scaleb(-places), ROUND_HALF_UP)
    text = format(value, f".{places}f")
    sign = "-" if text.startswith("-") else ""
    whole, _, fraction = text.lstrip("-").partition(".")
    if len(whole) >= texts["group_from"]:
        whole = f"{int(whole):,}".replace(",", texts["thousands"])
    return sign + whole + (texts["decimal"] + fraction if fraction else "")


def percent(value, texts):
    """99.98% in English, 99,98% in Spanish. Rounded down: with a single failure it never says 100%."""
    value = Decimal(value).quantize(Decimal("0.01"), ROUND_DOWN)
    return number(value, texts, 0 if value == int(value) else 2) + "%"


def duration(seconds, texts):
    minutes = int(seconds) // 60
    if minutes < 1:
        return texts["seconds"]
    if minutes < 60:
        return texts["minutes"].format(m=minutes)
    if minutes < 48 * 60:
        return texts["hours"].format(h=minutes // 60, m=minutes % 60)
    return texts["days"].format(d=minutes // 1440, h=minutes % 1440 // 60)


def month_year(day, texts):
    """January 2027, enero de 2027."""
    return texts["month_year"].format(month=texts["months"][day.month - 1], year=day.year)


def money(value, currency, texts):
    """An amount with its currency: €1,234.50 in English, 1234,50 € in Spanish."""
    code = (currency or "EUR").strip().upper()
    symbol = SYMBOLS.get(code)
    amount = number(value, texts, 2)
    if texts["currency_after"]:
        return f"{amount} {symbol or code}"
    if not symbol:
        return f"{code} {amount}"
    return f"-{symbol}{amount[1:]}" if amount.startswith("-") else symbol + amount
