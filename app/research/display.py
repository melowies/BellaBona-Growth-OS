"""Stored website text on its way to a page or a file: untrusted, so it is reduced to plain, visible characters.

Escaping stays with the template or the CSV writer. This removes what escaping leaves alone: characters that reverse or
hide text, contact data that was missed when the text was stored, and addresses that are no plain web links.
"""

from __future__ import annotations

from functools import lru_cache
import unicodedata
from collections.abc import Mapping
from urllib.parse import urlsplit

from app.research.markup import redact

_ADDRESSES = frozenset({"url", "urls", "final_url", "home"})  # a number in an address is no telephone number


def visible(text: str) -> str:
    """Without control, formatting, private and broken characters. Line breaks and tabs become spaces."""
    if text.isascii() and text.isprintable():
        return text
    out = (" " if c in "\n\r\t\u2028\u2029" else "" if unicodedata.category(c) in ("Cc", "Cf", "Cs", "Co", "Cn") else c for c in text)
    return " ".join("".join(out).split())


@lru_cache(maxsize=8192)
def plain_text(text: str) -> str:
    return redact(visible(text))


def plain_tree(value: object, key: str = "") -> object:
    """Every text in nested data. Numbers and names of fields stay."""
    if isinstance(value, str):
        return visible(value) if key in _ADDRESSES else plain_text(value)
    if isinstance(value, Mapping):
        return {k: plain_tree(v, str(k)) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [plain_tree(v, key) for v in value]
    return value


def web_link(url: object) -> dict[str, str] | None:
    """Address and site of an ordinary web link, or None: then the address is only shown as text."""
    text = str(url or "")
    if text != visible(text) or " " in text or "\\" in text:
        return None
    try:
        parts = urlsplit(text)
        host, _ = parts.hostname, parts.port
    except ValueError:
        return None
    # "https://bank.de@evil.test/" leads to evil.test, so an address with a user name is no link.
    if parts.scheme not in ("http", "https") or not host or "@" in parts.netloc:
        return None
    return {"href": text, "site": host.removeprefix("www.")}
