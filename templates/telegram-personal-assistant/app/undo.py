"""/undo: empties the last rows the bot wrote, newest first, as long as nobody has changed them since."""

import logging

log = logging.getLogger("undo")

KEEP = 10  # how many rows back it can go


class Undo:
    def __init__(self, sheets, t, store=None):
        self.sheets = sheets
        self.t = t
        self.store = store  # a state.State, so it still knows them after a restart
        self.rows = list((store.get("undo") if store is not None else None) or [])

    def remember(self, where, row, name):
        """where is the range the row was written to, as Sheets gave it ('Expenses'!A12:E12)."""
        if where:
            self._save([*self.rows, {"range": where, "row": row, "name": name}][-KEEP:])

    def undo(self):
        if not self.rows:
            return self.t("undo_nothing")
        last = self.rows[-1]
        now = self.sheets.read(last["range"])
        if (now[0] if now else []) != _trimmed(last["row"]):
            self._save(self.rows[:-1])
            return self.t("undo_changed", name=last["name"])
        self.sheets.clear(last["range"])
        self._save(self.rows[:-1])
        return self.t("undo_done", name=last["name"])

    def _save(self, rows):
        self.rows = rows
        if self.store is not None:
            try:
                self.store.set("undo", rows)
            except OSError as e:
                log.error("Could not save what can be undone: %s", e)  # the row itself is in the sheet


def _trimmed(row):
    """As Sheets gives it back: without the empty cells at the end."""
    row = list(row)
    while row and row[-1] == "":
        row.pop()
    return row
