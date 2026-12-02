#!/usr/bin/env python3
"""Build a reviewed-source mdBook with its native print view; never publish."""
import argparse
import datetime
from html.parser import HTMLParser
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import tomllib
from urllib.parse import unquote, urlsplit
from zoneinfo import ZoneInfo

import public_scope

ROOT = Path(__file__).resolve().parent


def run(*args, **kwargs):
    return subprocess.run(args, check=True, text=True, timeout=90, **kwargs)


class Page(HTMLParser):
    def __init__(self, source):
        super().__init__(convert_charrefs=True)
        self.ids = set()
        self.headings = []
        self.links = []
        self.in_main = False
        self.heading = None
        self.feed(source)

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if "id" in attrs:
            self.ids.add(attrs["id"])
        if tag == "main":
            self.in_main = True
        if not self.in_main:
            return
        if tag == "h1":
            self.heading = [attrs.get("id"), ""]
        for attr in ("href", "src"):
            if attr in attrs:
                self.links.append((tag, attr, attrs[attr]))

    def handle_data(self, data):
        if self.heading is not None:
            self.heading[1] += data

    def handle_endtag(self, tag):
        if tag == "h1" and self.heading is not None:
            self.headings.append(tuple(self.heading))
            self.heading = None
        if tag == "main":
            self.in_main = False


def check_links(output):
    pages = {p.resolve(): Page(p.read_text(encoding="utf-8"))
             for p in output.rglob("*.html")}
    for path, page in pages.items():
        for tag, attr, value in page.links:
            target = urlsplit(value)
            if target.scheme or target.netloc:
                if tag == "a" and attr == "href" and target.scheme in ("https", "http", "mailto"):
                    continue
                if attr == "src" and value.startswith("data:image/"):
                    continue
                raise ValueError(f"Forbidden external resource in {path.name}: {value}")
            dest = (path.parent / unquote(target.path)).resolve() if target.path else path
            if not dest.is_relative_to(output.resolve()) or not dest.is_file():
                raise ValueError(f"Missing or escaping local link in {path.name}: {value}")
            if dest in pages and target.fragment and unquote(target.fragment) not in pages[dest].ids:
                raise ValueError(f"Missing anchor in {path.name}: {value}")


def format_commit_timestamp(value):
    stamp = datetime.datetime.fromisoformat(value)
    if stamp.utcoffset() is None:
        raise ValueError("Commit timestamp must contain a UTC offset")
    local = stamp.astimezone(ZoneInfo("Europe/Warsaw"))
    return local.isoformat(sep=" ", timespec="seconds") + " (Europe/Warsaw)"


def validate_output(output, sha, timestamp):
    index = output / "index.html"
    printable = output / "print.html"
    if not index.is_file() or not printable.is_file() or not any(output.glob("searchindex*")):
        raise ValueError("Missing HTML index, native print view or search")
    print_source = printable.read_text(encoding="utf-8")
    headings = Page(print_source).headings
    if not headings or any(not anchor or not title.strip() for anchor, title in headings):
        raise ValueError("Missing printable chapter titles")
    if len({a for a, _ in headings}) != len(headings):
        raise ValueError("Duplicate printable chapter anchors")
    if sha not in index.read_text(encoding="utf-8") or sha not in print_source:
        raise ValueError("Missing source commit in HTML or native print view")
    for page in (index, printable, output / "wprowadzenie.html"):
        if timestamp not in page.read_text(encoding="utf-8"):
            raise ValueError(f"Missing source commit timestamp in {page.name}")
    # Each chapter's headings must also be present in the complete print view.
    printed = {title.strip() for _, title in headings}
    for path in output.rglob("*.html"):
        if path.name in ("index.html", "print.html", "404.html"):
            continue
        chapter = Page(path.read_text(encoding="utf-8"))
        if any(title.strip() not in printed for _, title in chapter.headings):
            raise ValueError(f"Missing chapter heading in native print view: {path.name}")
    check_links(output)
    print(f"Native print view PASS: {len(headings)} chapter headings")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mdbook", default="mdbook")
    parser.add_argument("--output", type=Path, default=ROOT / "book")
    args = parser.parse_args()
    output = args.output.resolve()
    if args.output.is_symlink() or output.exists():
        raise ValueError("Output must be a new directory")
    if not output.parent.is_dir():
        raise ValueError("Output parent must exist")
    lock = tomllib.loads((ROOT / "toolchain.toml").read_text())
    mdbook = run(args.mdbook, "--version", capture_output=True).stdout.strip()
    if mdbook != "mdbook v" + lock["mdbook"]["version"]:
        raise ValueError(f"Unexpected mdBook: {mdbook}")
    sha = run("git", "-C", str(ROOT), "rev-parse", "HEAD", capture_output=True).stdout.strip()
    date = run("git", "-C", str(ROOT), "show", "-s", "--format=%cI", sha,
               capture_output=True).stdout.strip()
    if not re.fullmatch(r"[a-f0-9]{40}", sha):
        raise ValueError("Unexpected git SHA")
    timestamp = format_commit_timestamp(date)
    dirty = run("git", "-C", str(ROOT), "status", "--porcelain", "--", ".",
                capture_output=True).stdout
    if dirty:
        raise ValueError("Documentation source must be a clean checkout")
    public_scope.validate_sources(ROOT)
    with tempfile.TemporaryDirectory(prefix=".arena-docs-", dir=output.parent) as temp:
        temp = Path(temp)
        source = temp / "source"
        source.mkdir()
        shutil.copy2(ROOT / "book.toml", source)
        shutil.copytree(ROOT / "src", source / "src")
        intro = source / "src" / "wprowadzenie.md"
        with intro.open("a", encoding="utf-8") as f:
            f.write(f"\n## Identyfikacja dokumentacji\n\n"
                    f"- Commit źródłowy: `{sha}`.\n"
                    f"- Data i czas commita źródłowego: {timestamp}.\n"
                    "- Status: robocza, bez potwierdzenia wdrożenia i odbioru fizycznego.\n")
        run(args.mdbook, "build", str(source))
        site = source / "book"
        validate_output(site, sha, timestamp)
        public_scope.validate_site(site)
        os.replace(site, output)
    print(f"HTML PASS: {output}")


if __name__ == "__main__":
    main()
