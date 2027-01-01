"""Interface language. English texts in the code are the keys; app/i18n/de/*.yaml holds the German ones.

A key may contain placeholders: "Company {id} was not found". It then also matches the finished sentence of a service,
"Company 12 was not found", so services keep writing plain English and only the edge of the application translates.
A placeholder whose name starts with `t_` stands for a word that is translated itself.
Everything without an entry stays as it is: names, quotations and source documents are never changed.
"""

from __future__ import annotations

import logging
import re
from contextvars import ContextVar
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml
from markupsafe import Markup, escape

LANGUAGES = {"en": "English", "de": "Deutsch"}
DEFAULT = "en"
COOKIE = "bb_lang"
SCRIPT_FILE = "scripts"  # texts of static/js, sent to the browser
LABEL_FILE = "labels"  # words that code and configuration put into pages

_FOLDER = Path(__file__).resolve().parent
_PLACEHOLDER = re.compile(r"\{(\w+)\}")
_current: ContextVar[str] = ContextVar("interface_language", default=DEFAULT)
log = logging.getLogger("app.i18n")


def set_language(value: str | None) -> None:
    _current.set(value if value in LANGUAGES else DEFAULT)


def language() -> str:
    return _current.get()


def read_dictionary(code: str) -> dict[str, dict[str, str]]:
    """File name -> texts. Raises if one text has two different translations."""
    files: dict[str, dict[str, str]] = {}
    seen: dict[str, str] = {}
    for path in sorted((_FOLDER / code).glob("*.yaml")):
        entries = {str(k): str(v) for k, v in (yaml.load(path.read_text(encoding="utf-8"), Loader=getattr(yaml, "CSafeLoader", yaml.SafeLoader)) or {}).items()}
        for key, value in entries.items():
            if seen.setdefault(key, value) != value:
                raise ValueError(f"{path.name}: two translations for '{key}'")
        files[path.stem] = entries
    return files


@lru_cache(maxsize=8)
def _dictionary(code: str, only: str = "") -> tuple[dict[str, str], list[tuple[re.Pattern[str], str, str]]]:
    texts = {key: value for name, entries in read_dictionary(code).items() if only in ("", name) for key, value in entries.items()}
    patterns = []
    # The most specific pattern first: the one with the most fixed text.
    for key in sorted((k for k in texts if _PLACEHOLDER.search(k)), key=lambda k: -len(_PLACEHOLDER.sub("", k))):
        if len(re.sub(r"\W", "", _PLACEHOLDER.sub("", key))) < 4:
            continue  # "{a} of {b}" would match half of all texts
        seen: set[str] = set()
        parts, end = [], 0
        for found in _PLACEHOLDER.finditer(key):
            name = found.group(1)
            parts += [re.escape(key[end:found.start()]), f"(?P={name})" if name in seen else f"(?P<{name}>.+?)"]
            seen.add(name)
            end = found.end()
        patterns.append((re.compile("".join(parts) + re.escape(key[end:]), re.DOTALL), key, texts[key]))
    return texts, patterns


@lru_cache(maxsize=4096)
def _lookup(code: str, text: str, only: str = "") -> tuple[str, tuple[tuple[str, str], ...]] | None:
    """The German text and what fills its placeholders, or None without an entry."""
    texts, patterns = _dictionary(code, only)
    if (exact := texts.get(text)) is not None:
        return exact, ()
    for pattern, _, german in patterns:
        if found := pattern.fullmatch(text):
            return german, tuple(found.groupdict().items())
    return None


def _fill(text: str, values: dict[str, Any], safe: bool = False) -> str:
    def value(found: re.Match[str]) -> str:
        name = found.group(1)
        if name not in values:
            return found.group(0)
        item = _(str(values[name])) if name.startswith("t_") else values[name]
        return str(escape(item)) if safe else str(item)

    return _PLACEHOLDER.sub(value, text) if values else text


def _(text: Any, **values: Any) -> Any:
    """The text in the language of the interface, with its placeholders filled. Anything but a string is returned unchanged."""
    if not isinstance(text, str) or not text:
        return text
    code = language()
    found: dict[str, Any] = {}
    result = str(text)
    if code != DEFAULT and (entry := _lookup(code, result.strip())):
        german, matched = entry
        found, result = dict(matched), german
    return _fill(result, {**found, **values})


class Verbatim(str):
    """Text of a source. It is shown as it is, also where it reads like a label."""


def label(value: Any) -> Any:
    """For everything a template prints: a value that is as a whole one of the labels is shown in the language of the interface.
    Names, quotations and other data have no entry, and longer texts are not looked at."""
    code = language()
    if code == DEFAULT or type(value) is not str or len(value) > 250:
        return value
    entry = _lookup(code, value.strip(), LABEL_FILE)
    return _fill(entry[0], dict(entry[1])) if entry else value


def markup(text: str, **values: Any) -> Markup:
    """For our own texts with HTML inside. The text is trusted, the values are escaped."""
    entry = _lookup(language(), text) if language() != DEFAULT else None
    return Markup(_fill(entry[0] if entry else text, values, safe=True))  # noqa: S704 - values are escaped in _fill


def plural(count: int, one: str, many: str, **values: Any) -> str:
    return _(one if count == 1 else many, n=number(count), **values)


def script_texts() -> dict[str, str]:
    """What static/js needs. Empty in English, because there the keys are the texts."""
    return _script_texts(language())


@lru_cache(maxsize=4)
def _script_texts(code: str) -> dict[str, str]:
    return {} if code == DEFAULT else read_dictionary(code).get(SCRIPT_FILE, {})


# --------------------------------------------------------------- numbers, dates
_MONTHS = {
    "en": ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"),
    "de": ("Jan.", "Feb.", "März", "Apr.", "Mai", "Juni", "Juli", "Aug.", "Sept.", "Okt.", "Nov.", "Dez."),
}


def number(value: Any, digits: int = 0) -> str:
    if value is None or isinstance(value, str):
        return value or ""
    text = f"{value:,.{digits}f}"
    return text.translate(str.maketrans(",.", ".,")) if language() == "de" else text


def euro(value: Any, digits: int = 0) -> str:
    text = number(value, digits)
    return text and (f"{text} €" if language() == "de" else f"€{text}")


def percent(value: Any, digits: int = 1) -> str:
    """`value` is a share: 0.05 is five percent."""
    text = number(None if value is None else value * 100, digits)
    return text and (f"{text} %" if language() == "de" else f"{text}%")


def day(value: Any) -> str:
    if not value:
        return ""
    month = _MONTHS[language()][value.month - 1]
    return f"{value.day}. {month} {value.year}" if language() == "de" else f"{value.day:02d} {month} {value.year}"


def moment(value: Any, zone: str = "") -> str:
    """Date and time as they are in `value`; the caller converts to the right time zone."""
    if not value:
        return ""
    end = f" {zone}" if zone else " Uhr" if language() == "de" else ""
    return f"{day(value)}, {value:%H:%M}{end}"
