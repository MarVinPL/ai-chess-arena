"""Fail-closed boundary for the public mdBook; not a substitute for review."""
import json
from pathlib import PurePosixPath
import re
import tomllib

SENSITIVE = (
    r"-----BEGIN (?:[A-Z0-9 ]+ )?PRIVATE KEY-----",
    r"\b(?:gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|AKIA[A-Z0-9]{16})\b",
    r"\b(?:password|client_secret|api_key|access_token)\s*[:=]\s*['\"]?[A-Za-z0-9+/_.-]{16,}",
)
ACTIVE_HTML = r"<\s*(?:script|iframe|object|embed|form|base|meta|link|style)\b"
NOJEKYLL = b"This file makes sure that Github Pages doesn't process mdBook's output.\n"


def checked_files(root):
    if root.is_symlink() or not root.is_dir():
        raise ValueError("Expected ordinary directory")
    result = set()
    for path in root.rglob("*"):
        relative = path.relative_to(root)
        if path.is_symlink() or any(p.startswith(".") for p in relative.parts):
            raise ValueError("Symlink or hidden entry is outside public scope")
        if path.is_dir():
            continue
        if not path.is_file() or path.stat().st_nlink != 1:
            raise ValueError("Only ordinary files without hardlinks are allowed")
        result.add(relative.as_posix())
    return result


def validate_sources(root):
    for name in ("public-scope.json", "book.toml"):
        if (root / name).is_symlink() or not (root / name).is_file():
            raise ValueError("Invalid public scope configuration")
    manifest = json.loads((root / "public-scope.json").read_text(encoding="utf-8"))
    if set(manifest) != {"schema", "files"} or manifest["schema"] != 1:
        raise ValueError("Invalid public scope schema")
    files = manifest["files"]
    if not isinstance(files, list) or not files or len(files) != len(set(files)):
        raise ValueError("Invalid public source list")
    for name in files:
        p = PurePosixPath(name)
        if (p.is_absolute() or p.as_posix() != name or
                any(part in (".", "..") or part.startswith(".") for part in p.parts)
                or p.suffix != ".md"):
            raise ValueError("Only explicitly reviewed Markdown files are allowed")
    if "SUMMARY.md" not in files or "wprowadzenie.md" not in files:
        raise ValueError("Missing required public chapters")
    src = root / "src"
    if checked_files(src) != set(files):
        raise ValueError("Public source differs from the explicit reviewed file list")
    config = tomllib.loads((root / "book.toml").read_text(encoding="utf-8"))
    if (set(config) != {"book", "build"} or
            set(config["book"]) != {"title", "language", "src"} or
            config["book"]["src"] != "src" or
            config["build"] != {"build-dir": "book", "create-missing": False}):
        raise ValueError("Unexpected mdBook configuration; review public scope first")
    for name in files:
        text = (src / name).read_text(encoding="utf-8")
        if re.search(r"\{\{\s*#", text) or re.search(ACTIVE_HTML, text, re.I):
            raise ValueError(f"Unreviewed inclusion or active HTML in {name}")
        if any(re.search(p, text, re.I) for p in SENSITIVE):
            raise ValueError(f"Potential sensitive credential in {name}")
    print(f"Public source scope PASS: {len(files)} Markdown files")


def validate_site(root):
    if root.is_symlink() or not root.is_dir():
        raise ValueError("Invalid site output")
    for path in root.rglob("*"):
        relative = path.relative_to(root)
        if path.is_symlink() or (path.is_file() and path.stat().st_nlink != 1):
            raise ValueError("Linked output cannot be packaged")
        if any(p.startswith(".") for p in relative.parts):
            # The pinned mdBook emits this exact harmless marker. Pages'
            # custom upload action excludes hidden files, including this one.
            if (relative.as_posix() == ".nojekyll" and path.is_file()
                    and path.read_bytes() in (b"", NOJEKYLL)):
                continue
            raise ValueError("Unexpected hidden site entry")
        if path.is_dir():
            continue
        if not path.is_file() or path.suffix.lower() not in {
            ".html", ".css", ".js", ".json", ".svg", ".png", ".jpg",
            ".jpeg", ".ico", ".woff", ".woff2", ".ttf", ".eot", ".txt"
        }:
            raise ValueError("Unexpected non-static site file")
    print("Public static artifact scope PASS")
