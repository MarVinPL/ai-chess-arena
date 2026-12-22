"""#843: one sanitizer for Issue/PR titles, shared by the live inventory, the model and the panel.

A title is the only free text the Arena Graph pipeline keeps. It becomes one printable line of
at most ``MAX_TITLE`` characters with GitHub tokens and private keys redacted. It is still
untrusted text: the page may show it only through ``textContent`` or canvas ``fillText``.
"""
import re

MAX_TITLE = 256
REDACTED = "[usunięto]"
_SECRETS = re.compile(
    r"gh[pousr]_[A-Za-z0-9_.-]{16,}|github_pat_[A-Za-z0-9_]{16,}"
    r"|-----BEGIN [A-Z ]*PRIVATE KEY.*")


def clean_title(value):
    """Return the safe one-line title, or None when there is no usable text."""
    if type(value) is not str:
        return None
    # invisible characters go first, so they cannot split a token and hide it from the redaction
    visible = "".join(c for c in value if c.isspace() or c.isprintable())
    text = _SECRETS.sub(REDACTED, " ".join(visible.split()))
    if len(text) > MAX_TITLE:
        text = text[:MAX_TITLE - 1].rstrip() + "…"
    return text or None
