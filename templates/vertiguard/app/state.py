"""Small JSON state file (what was last reported, cursors...) that survives restarts.

Shared module: every template ships an identical copy, so each one stays self-contained.
"""

import json
import logging
import os
import threading

log = logging.getLogger("state")


class State:
    def __init__(self, path):
        self.path = path
        self._lock = threading.Lock()
        self.data = self._load()

    def _load(self):
        try:
            with open(self.path, encoding="utf-8") as f:
                data = json.load(f)
            if not isinstance(data, dict):
                raise ValueError("it is not a JSON object")
            return data
        except FileNotFoundError:
            return {}
        except (ValueError, RecursionError) as e:
            # A disk that filled up, a power cut… Start again, but keep the file: it may be worth a look.
            log.error("%s is damaged (%s): starting without it; it stays as %s.damaged", self.path, e, self.path)
            try:
                os.replace(self.path, self.path + ".damaged")
            except OSError as e:
                log.error("Could not set it aside: %s", e)
            return {}
        except OSError as e:
            log.error("Could not read %s, starting without it: %s", self.path, e)
            return {}

    def get(self, key, default=None):
        with self._lock:
            return self.data.get(key, default)

    def set(self, key, value):
        """Raises OSError if it can't be written (a full disk). The value still counts until a restart."""
        with self._lock:
            self.data[key] = value
            tmp = self.path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(self.data, f, ensure_ascii=False)
                # On disk before it takes the place of the old one: a power cut can't leave it empty.
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, self.path)
