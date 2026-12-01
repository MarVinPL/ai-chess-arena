#!/usr/bin/env python3
"""Build a reviewed-source mdBook and its printable PDF; never publish."""
import argparse
import datetime
import html
from html.parser import HTMLParser
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import tomllib
from urllib.parse import unquote, urlsplit

from pypdf import PdfReader

ROOT = Path(__file__).resolve().parent
PDF = "ai-chess-arena.pdf"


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


def print_toc(path):
    source = path.read_text(encoding="utf-8")
    headings = Page(source).headings
    if not headings or any(not anchor or not title.strip() for anchor, title in headings):
        raise ValueError("Missing printable chapter titles")
    if len({a for a, _ in headings}) != len(headings):
        raise ValueError("Duplicate printable chapter anchors")
    links = "".join(f'<li><a href="#{html.escape(anchor, quote=True)}">{html.escape(title)}</a></li>'
                    for anchor, title in headings)
    toc = ('<section class="arena-print-toc"><h2>Spis treści</h2>'
           f'<ol>{links}</ol></section>')
    # No scripts or network resources are required for printing.
    csp = ("default-src 'none'; script-src 'none'; "
           "style-src 'self' 'unsafe-inline' file:; "
           "font-src 'self' data: file:; img-src 'self' data: file:; "
           "connect-src 'none'; object-src 'none'; frame-src 'none'; base-uri 'none'")
    security = (f'<meta http-equiv="Content-Security-Policy" content="{csp}">'
                '<style>@media print { .arena-print-toc { break-after: page; } }</style>')
    if source.count("<main>") != 1 or source.count("<head>") != 1:
        raise ValueError("Unexpected mdBook print template")
    # Keep the web print view usable; apply the restrictive policy only to the
    # temporary browser input (the web print view still has its own scripts).
    path.write_text(source.replace("<main>", "<main>" + toc, 1), encoding="utf-8")
    restricted = path.with_name(".arena-print-input.html")
    restricted.write_text(source.replace("<main>", "<main>" + toc, 1)
                          .replace("<head>", "<head>" + security, 1), encoding="utf-8")
    return headings, restricted


def verify_pdf(path, headings, sha):
    reader = PdfReader(path, strict=True)
    if len(reader.pages) < 2:
        raise ValueError("Expected multi-page PDF")
    text = " ".join(" ".join((p.extract_text() or "").split()) for p in reader.pages)
    if "Spis treści" not in text or sha not in re.sub(r"\s+", "", text):
        raise ValueError("PDF missing contents or source SHA")
    for _, title in headings:
        if title not in text:
            raise ValueError(f"PDF missing chapter: {title}")
    internal = 0
    external = 0
    for page in reader.pages:
        for ref in page.get("/Annots", []):
            annot = ref.get_object()
            if annot.get("/Subtype") != "/Link":
                continue
            action = annot.get("/A") or {}
            if annot.get("/Dest") is not None or action.get("/S") == "/GoTo":
                internal += 1
            if action.get("/S") == "/URI":
                uri = str(action.get("/URI", ""))
                if not uri.startswith(("https://", "http://", "mailto:")):
                    raise ValueError(f"Unsafe PDF link: {uri}")
                external += 1
    if internal < len(headings):
        raise ValueError(f"PDF contents links incomplete: {internal}")
    print(f"PDF PASS: {len(reader.pages)} pages, {len(headings)} headings, "
          f"{internal} internal links, {external} external links")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mdbook", default="mdbook")
    parser.add_argument("--chrome", required=True)
    parser.add_argument("--output", type=Path, default=ROOT / "book")
    args = parser.parse_args()
    output = args.output.resolve()
    if args.output.is_symlink() or output.exists():
        raise ValueError("Output must be a new directory")
    if not output.parent.is_dir():
        raise ValueError("Output parent must exist")
    lock = tomllib.loads((ROOT / "toolchain.toml").read_text())
    mdbook = run(args.mdbook, "--version", capture_output=True).stdout.strip()
    chrome = run(args.chrome, "--version", capture_output=True).stdout.strip()
    if mdbook != "mdbook v" + lock["mdbook"]["version"]:
        raise ValueError(f"Unexpected mdBook: {mdbook}")
    if re.search(r"\b" + re.escape(lock["chrome"]["version"]) + r"\b", chrome) is None:
        raise ValueError(f"Unexpected Chrome: {chrome}")
    sha = run("git", "-C", str(ROOT), "rev-parse", "HEAD", capture_output=True).stdout.strip()
    date = run("git", "-C", str(ROOT), "show", "-s", "--format=%cs", "HEAD",
               capture_output=True).stdout.strip()
    if not re.fullmatch(r"[a-f0-9]{40}", sha):
        raise ValueError("Unexpected git SHA")
    datetime.date.fromisoformat(date)
    dirty = run("git", "-C", str(ROOT), "status", "--porcelain", "--", ".",
                capture_output=True).stdout
    if dirty:
        raise ValueError("Documentation source must be a clean checkout")
    for p in (ROOT / "src").rglob("*"):
        if p.is_symlink():
            raise ValueError(f"Symlink not allowed in book source: {p}")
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
                    f"- Data commita źródłowego: {date}.\n"
                    "- Status: robocza, bez potwierdzenia wdrożenia i odbioru fizycznego.\n")
        run(args.mdbook, "build", str(source))
        site = source / "book"
        if not (site / "index.html").is_file() or not any(site.glob("searchindex*")):
            raise ValueError("Missing HTML index or search")
        check_links(site)
        headings, print_input = print_toc(site / "print.html")
        pdf = site / PDF
        try:
            run(args.chrome, "--headless", "--disable-gpu",
                "--disable-background-networking", "--disable-extensions",
                "--no-first-run", "--no-default-browser-check",
                "--host-resolver-rules=MAP * ~NOTFOUND", "--no-pdf-header-footer",
                "--user-data-dir=" + str(temp / "profile"), "--print-to-pdf=" + str(pdf),
                print_input.as_uri(), capture_output=True)
        except subprocess.CalledProcessError as exc:
            # Escape untrusted stderr instead of emitting workflow commands.
            print("Chrome renderer stderr:", repr((exc.stderr or "")[-4000:]))
            raise
        print_input.unlink()
        verify_pdf(pdf, headings, sha)
        # Expose the PDF on the HTML landing page, not in the PDF itself.
        for name in ("index.html", "wprowadzenie.html"):
            path = site / name
            s = path.read_text(encoding="utf-8")
            if s.count("<main>") != 1:
                raise ValueError(f"Unexpected page template: {name}")
            path.write_text(s.replace("<main>", f'<main><p><a href="{PDF}">Pobierz PDF</a></p>', 1),
                            encoding="utf-8")
        check_links(site)
        os.replace(site, output)
    print(f"HTML and PDF PASS: {output}")


if __name__ == "__main__":
    main()
