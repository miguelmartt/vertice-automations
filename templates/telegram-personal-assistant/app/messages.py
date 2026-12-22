"""Every text the user reads, in English and Spanish (Spain). Pick one with LANGUAGE=en or es."""

from config import ConfigError

TEXTS = {
    "en": {
        # Used in the Gemini prompts: "Write it in ...".
        "language_name": "English",
        "date_format": "%Y-%m-%d",

        "help_title": "🤖 Your personal assistant. This is what I can do:",
        "help_expenses": "• Log an expense: send \"12 lunch\", \"12€ taxi\" or \"lunch 12,50\".\n"
                         "• /month: this month's expenses by category. /month 11 or /month november: "
                         "another month's.",
        "help_reading": "• Read-it-later: send me a link and I save it with a summary.",
        "help_undo": "• /undo: deletes the last thing I saved.",
        "help_daily": "• Every day: {items}.",
        "help_email": "email digest at {time}",
        "help_calendar": "today's agenda at {time}",
        "help_news": "news digest at {time}",
        "help_nothing": "Nothing is set up yet: fill in the config file and restart the service.",

        # The «/» menu. Telegram only takes lowercase letters, digits and underscores in a command.
        "cmd_month": "month",
        "desc_month": "This month's expenses (/month 11: November's)",
        "cmd_undo": "undo",
        "desc_undo": "Delete the last thing saved",
        "cmd_help": "help",
        "desc_help": "What I can do",

        "job_email": "email digest",
        "job_calendar": "calendar agenda",
        "job_news": "news digest",
        "job_failed": "⚠️ The {job} failed: {error}\nI'll try again a few times and tell you when it works.",
        "job_recovered": "✅ The {job} works again.",
        "error": "Something went wrong: {error}",
        "error_maybe": "Google did not answer, so I don't know whether it was saved. Look at the spreadsheet "
                       "before sending it again.\n({error})",

        "email_title": "📬 Email digest",
        "email_none": "📬 No new email in the last 24 hours.",
        "news_title": "📰 News digest",
        "news_none": "📰 Nothing new in your feeds today.",
        "news_failed": "⚠️ Could not be read: {feeds}",

        "agenda_title": "🗓️ Today's agenda ({date})",
        "agenda_empty": "No events today. Free day. 🎉",
        "agenda_count": "You have {count} event(s):",
        "agenda_all_day": "(all day)",
        "agenda_gaps": "🟢 Free slots ({start}–{end}): {gaps}",
        "no_title": "(no title)",

        "expense_saved": "💸 Logged: {what}",
        "expense_unreadable": "I couldn't read the amount. Write something like «12 lunch», with no spaces inside the "
                              "number.",
        "link_hint": "Or send me a link and I'll save it with a summary.",
        "uncategorized": "(uncategorized)",
        "other_category": "(other)",
        "month_empty": "📊 {month}: no expenses logged.",
        "month_title": "📊 Expenses for {month}",
        "month_total": "Total: {total}{currency} in {count} entries",
        "month_unreadable": "⚠️ {count} more with an amount I can't read, not added.",
        "month_unknown": "Which month? Write /month (this one), /month 11, /month november or /month 2026-11.",
        "off_expenses": "The expense logger is not set up (it needs the Google settings and SPREADSHEET_ID).",

        "undo_done": "🗑️ Deleted: {name}",
        "undo_nothing": "There is nothing to undo.",
        "undo_unknown": "Google did not say whether it saved the last one, so I don't know where it is: {name}\n"
                        "If it is in the spreadsheet, delete it there. The next /undo is for the one before.",
        "undo_changed": "I haven't deleted it, because its row has changed since: {name}\nDo it in the "
                        "spreadsheet if you still want to.",

        "reading_saved": "📑 Saved: {title}\n\n{summary}",
        "reading_unreadable": "I couldn't read this page (it may need JavaScript or block bots), "
                              "but I saved the link anyway.",
        "reading_no_summary": "I saved the link without a summary: {error}",
        "reading_send_link": "Send me a link (http...) and I'll save it with a summary.",
        "off_reading": "Read-it-later is not set up (it needs the Google settings, SPREADSHEET_ID and "
                       "GEMINI_API_KEY).",
    },
    "es": {
        "language_name": "Spanish (Spain)",
        "date_format": "%d/%m/%Y",

        "help_title": "🤖 Tu asistente personal. Esto es lo que sé hacer:",
        "help_expenses": "• Apuntar un gasto: escribe «12 comida», «12€ taxi» o «comida 12,50».\n"
                         "• /mes: los gastos de este mes por categoría. /mes 11 o /mes noviembre: los de "
                         "otro mes.",
        "help_reading": "• Guardar para leer: mándame un enlace y te lo guardo con un resumen.",
        "help_undo": "• /deshacer: borra lo último que he guardado.",
        "help_daily": "• Cada día: {items}.",
        "help_email": "resumen del correo a las {time}",
        "help_calendar": "agenda del día a las {time}",
        "help_news": "resumen de noticias a las {time}",
        "help_nothing": "Todavía no hay nada configurado: rellena el fichero de configuración y reinicia "
                        "el servicio.",

        "cmd_month": "mes",
        "desc_month": "Los gastos de este mes (/mes 11: los de noviembre)",
        "cmd_undo": "deshacer",
        "desc_undo": "Borrar lo último que se ha guardado",
        "cmd_help": "ayuda",
        "desc_help": "Lo que sé hacer",

        "job_email": "el resumen del correo",
        "job_calendar": "la agenda del día",
        "job_news": "el resumen de noticias",
        "job_failed": "⚠️ Ha fallado {job}: {error}\nLo intento unas veces más y te aviso cuando funcione.",
        "job_recovered": "✅ Vuelve a funcionar {job}.",
        "error": "Algo ha fallado: {error}",
        "error_maybe": "Google no ha contestado, así que no sé si se ha guardado. Míralo en la hoja de "
                       "cálculo antes de mandarlo otra vez.\n({error})",

        "email_title": "📬 Resumen del correo",
        "email_none": "📬 No hay correo nuevo en las últimas 24 horas.",
        "news_title": "📰 Resumen de noticias",
        "news_none": "📰 Hoy no hay nada nuevo en tus feeds.",
        "news_failed": "⚠️ No he podido leer: {feeds}",

        "agenda_title": "🗓️ Agenda de hoy ({date})",
        "agenda_empty": "No tienes eventos hoy. Día libre. 🎉",
        "agenda_count": "Tienes {count} evento(s):",
        "agenda_all_day": "(todo el día)",
        "agenda_gaps": "🟢 Huecos libres ({start}–{end}): {gaps}",
        "no_title": "(sin título)",

        "expense_saved": "💸 Registrado: {what}",
        "expense_unreadable": "No he podido leer el importe. Escribe algo como «12 comida», sin espacios dentro del "
                              "número.",
        "link_hint": "O mándame un enlace y te lo guardo con un resumen.",
        "uncategorized": "(sin categoría)",
        "other_category": "(otros)",
        "month_empty": "📊 {month}: no hay gastos registrados.",
        "month_title": "📊 Gastos de {month}",
        "month_total": "Total: {total}{currency} en {count} apuntes",
        "month_unreadable": "⚠️ Hay {count} más con un importe que no entiendo, sin sumar.",
        "month_unknown": "¿Qué mes? Escribe /mes (este), /mes 11, /mes noviembre o /mes 2026-11.",
        "off_expenses": "El registro de gastos no está configurado (necesita los datos de Google y "
                        "SPREADSHEET_ID).",

        "undo_done": "🗑️ Borrado: {name}",
        "undo_nothing": "No hay nada que deshacer.",
        "undo_unknown": "Google no dijo si había guardado lo último, así que no sé dónde está: {name}\n"
                        "Si está en la hoja de cálculo, bórralo allí. El siguiente /deshacer es para lo anterior.",
        "undo_changed": "No lo he borrado, porque su fila ha cambiado desde entonces: {name}\nHazlo en la hoja de "
                        "cálculo si aún quieres.",

        "reading_saved": "📑 Guardado: {title}\n\n{summary}",
        "reading_unreadable": "No he podido leer esta página (puede que necesite JavaScript o que bloquee "
                              "bots), pero te guardo el enlace igualmente.",
        "reading_no_summary": "He guardado el enlace sin resumen: {error}",
        "reading_send_link": "Mándame un enlace (http...) y te lo guardo con un resumen.",
        "off_reading": "Guardar para leer no está configurado (necesita los datos de Google, SPREADSHEET_ID "
                       "y GEMINI_API_KEY).",
    },
}


class Messages:
    """t = Messages("es"); t("expense_saved", what="12€ · comida")."""

    def __init__(self, language="en"):
        if language not in TEXTS:
            raise ConfigError(f"LANGUAGE must be one of {', '.join(TEXTS)}, not {language!r}")
        self.language = language
        self.texts = TEXTS[language]

    def __call__(self, key, **values):
        return self.texts[key].format(**values)
