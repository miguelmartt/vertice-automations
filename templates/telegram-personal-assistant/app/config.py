"""Reads the KEY=value config file of a template (for example /etc/vertiguard/vertiguard.env).

Shared module: every template ships an identical copy, so each one stays self-contained.
"""

import re
import zoneinfo

# What a service exits with when its settings are wrong (EX_CONFIG in sysexits.h). The systemd units do
# not start it again after that: a typo is not fixed by trying every 10 seconds.
EXIT_CODE = 78


class ConfigError(Exception):
    pass


class Config(dict):
    """The parsed file. Missing keys and blank values count as "not set"."""

    notes = ()  # what looked odd in the file, one text each (see load); --check shows them

    def need(self, key):
        value = self.get(key, "").strip()
        if not value:
            raise ConfigError(f"{key} is not set in the config file")
        return value

    def need_int(self, key):
        self.need(key)
        return self.get_int(key)

    def get_str(self, key, default=""):
        return self.get(key, "").strip() or default

    def get_int(self, key, default=None, low=None, high=None):
        """A whole number, from low to high if they are given."""
        value = self.get(key, "").strip()
        if not value:
            return default
        try:
            number = int(value)
        except ValueError:
            raise ConfigError(f"{key} must be a whole number, not {value!r}") from None
        if (low is not None and number < low) or (high is not None and number > high):
            limits = f"{low} or more" if high is None else f"from {low} to {high}"
            raise ConfigError(f"{key} must be {limits}, not {number}")
        return number

    def get_list(self, key, default=""):
        """Comma-separated values, trimmed, empty items dropped."""
        return [item.strip() for item in (self.get(key) or default).split(",") if item.strip()]

    def get_zone(self, key="TIMEZONE", default=None):
        """A time zone such as Europe/Madrid. None if it is not set and there is no default."""
        name = self.get_str(key, default)
        if not name:
            return None
        try:
            return zoneinfo.ZoneInfo(name)
        except (zoneinfo.ZoneInfoNotFoundError, ValueError, OSError):  # OSError: "Europe" is a folder
            raise ConfigError(f"{key} {name!r} is not a known time zone (like Europe/Madrid)") from None

    def unknown(self, example, also=()):
        """The keys that the template's .env.example does not have: most likely typos."""
        try:
            with open(example, encoding="utf-8") as f:
                known = set(re.findall(r"^[#\s]*([A-Z][A-Z0-9_]*)\s*=", f.read(), re.MULTILINE))
        except OSError:
            return []
        return [key for key in self if key not in known and key not in also]


def load(path):
    """One KEY=value per line. The value is literal (no quotes, no escapes); a line starting with # is a comment."""
    config, notes, seen = Config(), [], {}
    try:
        with open(path, encoding="utf-8-sig") as f:  # -sig: Windows editors may start the file with a BOM
            for number, line in enumerate(f, 1):
                line = line.rstrip("\r\n")
                if not line.strip() or line.lstrip().startswith("#"):
                    continue
                key, equals, value = line.partition("=")
                key = key.strip()
                if not equals:
                    # Only its number: it could be a piece of a password.
                    notes.append(f"line {number} is not KEY=value, so it does nothing")
                    continue
                if key in seen:
                    notes.append(f"{key} is there twice (lines {seen[key]} and {number}): the last one counts")
                text = value.strip()
                if len(text) > 1 and text[0] == text[-1] and text[0] in "\"'":
                    notes.append(f"{key} is between quotes, and they count as part of the value")
                seen[key] = number
                config[key] = value
    except UnicodeDecodeError:
        raise ConfigError(f"{path} is not UTF-8 text") from None
    except OSError as e:
        raise ConfigError(f"Cannot read {path}: {e.strerror or e}") from None
    config.notes = notes
    return config
