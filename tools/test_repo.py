"""What is easy to forget in this repo. Run it with: python3 -m unittest discover -s tools"""

import contextlib
import io
import ipaddress
import pathlib
import re
import subprocess
import tempfile
import unittest

import sync_shared
from sync_shared import ROOT

TEMPLATES = sorted(path.parent.parent for path in ROOT.glob("templates/*/app/config.py"))
RESERVED = re.compile(r"(.+\.)?(example(\.(com|net|org))?|test|invalid)$", re.IGNORECASE)  # nobody's, by RFC 2606


def files():
    names = subprocess.run(["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
                           cwd=ROOT, capture_output=True, check=True).stdout.decode().split("\0")
    return [ROOT / name for name in names if name and (ROOT / name).is_file()]


def read(path):
    return path.read_text(encoding="utf-8")


def outside_code(text):
    return re.sub(r"^```.*?^```", "", text, flags=re.DOTALL | re.MULTILINE)


def headings(text):
    return re.findall(r"^(#+) (.+)$", outside_code(text), re.MULTILINE)


def anchors(text):
    return {re.sub(r"[^\w\- ]", "", title.lower()).replace(" ", "-") for _, title in headings(text)}


def settings(text):
    """The ones a README names: `LANGUAGE`, `LANGUAGE=en`…"""
    return set(re.findall(r"`([A-Z][A-Z0-9_]{2,})(?:=[^`\n]*)?`", text)) - {"KEY", "CLAVE"}  # `KEY=value`


class SharedModulesTest(unittest.TestCase):
    def test_the_script(self):
        def run(*args):
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                return sync_shared.main(list(args), root)

        with tempfile.TemporaryDirectory() as folder:
            root = pathlib.Path(folder)
            for template in ("vertiguard", "another", "without"):
                (root / "templates" / template / "app").mkdir(parents=True)
            for name in sync_shared.SHARED:
                (root / sync_shared.ORIGINALS / name).write_bytes(b"new\n")
            copy = root / "templates/another/app/state.py"
            copy.write_bytes(b"old\n")
            self.assertEqual(run("--check"), 1)
            self.assertEqual(copy.read_bytes(), b"old\n")
            self.assertEqual(run(), 0)
            self.assertEqual(copy.read_bytes(), b"new\n")
            self.assertEqual(run("--check"), 0)
            self.assertEqual(list((root / "templates/without/app").iterdir()), [])
            self.assertEqual(run("--chek"), 2)


class RepoTest(unittest.TestCase):
    def test_the_version_is_the_latest_of_the_changelog(self):
        version = re.search(r'^VERSION = "(.+?)"', read(ROOT / sync_shared.ORIGINALS / "check.py"), re.MULTILINE)
        latest = re.search(r"^## \[(\d.*?)\] - \d{4}-\d\d-\d\d", read(ROOT / "CHANGELOG.md"), re.MULTILINE)
        self.assertEqual(version.group(1), latest.group(1))

    def test_every_setting_is_in_both_readmes(self):
        self.assertEqual(len(TEMPLATES), 4)
        for template in TEMPLATES:
            with self.subTest(template.name):
                example = {name for path in template.glob("*.env.example")
                           for name in re.findall(r"^#?([A-Z][A-Z0-9_]+)=", read(path), re.MULTILINE)}
                english, spanish = (settings(read(template / name)) for name in ("README.md", "README.es.md"))
                self.assertTrue(example)
                self.assertEqual(example - english, set())
                self.assertEqual(english, spanish)

    def test_the_readmes_say_the_same_in_both_languages(self):
        for folder in (ROOT, *TEMPLATES):
            with self.subTest(folder.name):
                english, spanish = read(folder / "README.md"), read(folder / "README.es.md")
                self.assertEqual([level for level, _ in headings(english)], [level for level, _ in headings(spanish)])
                for mark in ("```", "\n|", "\n- "):  # code, rows of a table, points
                    self.assertEqual(english.count(mark), spanish.count(mark), repr(mark))

    def test_the_links_go_somewhere(self):
        for path in files():
            if path.suffix != ".md":
                continue
            for link in re.findall(r"\]\(([^)\s]+)\)", outside_code(read(path))):
                if re.match(r"[a-z]+:", link):
                    continue
                with self.subTest(f"{path.relative_to(ROOT).as_posix()}: {link}"):
                    name, _, anchor = link.partition("#")
                    target = path.parent / name if name else path
                    self.assertTrue(target.exists())
                    if anchor:
                        self.assertIn(anchor, anchors(read(target)))

    def test_nothing_real_in_the_repo(self):
        """Only addresses that belong to nobody: example.com, 192.0.2.7, 127.0.0.1…"""
        for path in files():
            text = read(path)
            for domain in re.findall(r"[\w.+-]+@((?:[\w-]+\.)+[\w-]+)", text):
                self.assertRegex(domain, RESERVED, path)
            for address in re.findall(r"(?<![\d.])(?:\d{1,3}\.){3}\d{1,3}(?![\d.])", text):
                with contextlib.suppress(ipaddress.AddressValueError):  # 999.1.1.1, in a test
                    self.assertFalse(ipaddress.IPv4Address(address).is_global, f"{path}: {address}")


if __name__ == "__main__":
    unittest.main()
