#!/usr/bin/env python3
"""Keeps the shared modules the same in every template. The originals are in templates/vertiguard/app.

    python3 tools/sync_shared.py            copies the originals over the copies that differ
    python3 tools/sync_shared.py --check    changes nothing, and exits with 1 if a copy differs (CI runs this)

A template only has the modules it uses. To give it one more, copy the file there once; from then on
this script keeps it up to date.
"""

import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
ORIGINALS = pathlib.Path("templates/vertiguard/app")
SHARED = ("check.py", "config.py", "gemini.py", "scheduler.py", "state.py", "telegram.py")


def different(root):
    """(original, copy) for every copy that is not identical, byte by byte."""
    for name in SHARED:
        original = root / ORIGINALS / name
        content = original.read_bytes()
        for copy in sorted(root.glob(f"templates/*/app/{name}")):
            if copy != original and copy.read_bytes() != content:
                yield original, copy


def main(args, root=ROOT):
    if args not in ([], ["--check"]):
        print(__doc__, file=sys.stderr)
        return 2
    found = list(different(root))
    for original, copy in found:
        name = copy.relative_to(root).as_posix()
        if args:
            print(f"{name} is not the same as {original.relative_to(root).as_posix()}", file=sys.stderr)
        else:
            copy.write_bytes(original.read_bytes())
            print(f"updated {name}")
    if not found:
        print("The shared modules are the same in every template.")
    elif args:
        print("Change the originals and run: python3 tools/sync_shared.py", file=sys.stderr)
    return 1 if found and args else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
