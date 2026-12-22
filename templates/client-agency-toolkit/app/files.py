"""Where the files are: the settings, what goes next to them, and what the toolkit remembers."""

import os
from string import Template

import config

DEFAULT_CONFIG = "/etc/agency-toolkit/agency-toolkit.env"
DEFAULT_STATE_DIR = "/var/lib/agency-toolkit"
APP = os.path.dirname(os.path.abspath(__file__))


def load(path):
    """The settings file. It remembers its folder: the reports of other clients, the recurring invoices and
    your own templates go next to it."""
    settings = config.load(path)
    settings.folder = os.path.dirname(os.path.abspath(path))
    return settings


def beside(settings, *names):
    return os.path.join(getattr(settings, "folder", APP), *names)


def template(settings, name):
    """The text of your own template, next to the settings, or of the one that comes with the toolkit."""
    own = beside(settings, name)
    with open(own if os.path.exists(own) else os.path.join(APP, name), encoding="utf-8") as f:
        return f.read()


def fill(name, template, values):
    """The page of a template, with every $value in its place."""
    try:
        return Template(template).substitute(values)
    except KeyError as e:
        problem = f"there is no ${e.args[0]}"
    except ValueError as e:  # Invalid placeholder in string: line 12, col 5
        problem = str(e)
    raise config.ConfigError(f"your {name}: {problem} (a $ that is only a $ is written $$)")


def state_dir():
    return os.environ.get("STATE_DIRECTORY", DEFAULT_STATE_DIR)


def step_down(folder):
    """The commands run as root (sudo) to read the settings, but what is in the state folder belongs to the
    service: from here on, this process is the user the folder belongs to."""
    if hasattr(os, "geteuid") and os.geteuid() == 0:
        owner = os.stat(folder)
        os.umask(0o077)
        os.setgroups([])
        os.setgid(owner.st_gid)
        os.setuid(owner.st_uid)
