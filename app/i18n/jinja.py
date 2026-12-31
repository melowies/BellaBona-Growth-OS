"""Translates the texts that are written in the templates, without marking each of them.

While a template is compiled, every piece of static text and every static `title`, `aria-label`, `placeholder`, `alt` and
`data-label` becomes a dictionary lookup. Values that come from the database are never static, so names, quotations and
evidence cannot be translated by accident. Words a view passes in are translated explicitly with `_()`.
"""

from __future__ import annotations

import html
import re
from collections.abc import Iterator

from jinja2 import Environment, pass_context
from jinja2.ext import Extension
from jinja2.lexer import Token, TokenStream
from markupsafe import Markup, escape

from app import i18n

_ATTRIBUTE = re.compile(r'(?<![\w:.@-])(?:title|aria-label|placeholder|alt|data-label)="([^"]*)"')
_WORD = re.compile(r"[^\W\d_]{2}")
_RAW = ("script", "style")
# Pages for customers. Their language is the language of the content, not of the interface.
CONTENT_TEMPLATES = frozenset({"calculator.html", "calculator_privacy.html"})


def normal(text: str) -> str:
    """The key of a static text: entities as characters, one space between words."""
    return re.sub(r"\s+", " ", html.unescape(text)).strip()


def static_text(raw: str) -> Markup:
    key = normal(raw)
    german = i18n._(key)
    if german == key:
        return Markup(raw)  # noqa: S704 - text of our own template
    before, after = raw[: len(raw) - len(raw.lstrip())], raw[len(raw.rstrip()):]
    return Markup(before + str(escape(german)) + after)  # noqa: S704


class Scanner:
    """Follows the HTML across the pieces of a template: text, inside a tag, or inside a script."""

    def __init__(self) -> None:
        self.state, self.raw_end, self.quote = "text", "", ""

    def pieces(self, data: str) -> Iterator[tuple[bool, str]]:
        """(translate, text). All parts together are exactly `data`."""
        at = 0
        while at < len(data):
            if self.state == "raw":
                end = data.find(self.raw_end, at)
                if end < 0:
                    yield False, data[at:]
                    return
                yield False, data[at:end]
                at, self.state = end, "text"
            elif self.state == "text":
                found = re.compile(r"<(?=[a-zA-Z/!])").search(data, at)
                end = found.start() if found else len(data)
                if end > at:
                    yield bool(_WORD.search(html.unescape(data[at:end]))), data[at:end]
                if not found:
                    return
                name = re.match(r"<(\w+)", data[end:])
                self.raw_end = f"</{name.group(1)}" if name and name.group(1).lower() in _RAW else ""
                at, self.state, self.quote = end, "tag", ""
                if data.startswith("<!--", end):
                    close = data.find("-->", end)
                    close = len(data) if close < 0 else close + 3
                    yield False, data[end:close]
                    at, self.state = close, "text"
            else:
                end = at
                while end < len(data):
                    char = data[end]
                    if self.quote:
                        self.quote = "" if char == self.quote else self.quote
                    elif char in "\"'":
                        self.quote = char
                    elif char == ">":
                        break
                    end += 1
                closed = end < len(data)
                yield from self._attributes(data[at:end + closed])
                at = end + closed
                if closed:
                    self.state = "raw" if self.raw_end else "text"

    @staticmethod
    def _attributes(tag: str) -> Iterator[tuple[bool, str]]:
        at = 0
        for found in _ATTRIBUTE.finditer(tag):
            if not _WORD.search(html.unescape(found.group(1))):
                continue
            yield False, tag[at:found.start(1)]
            yield True, found.group(1)
            at = found.end(1)
        yield False, tag[at:]


@pass_context  # so that Jinja does not apply it once while compiling, in whatever language is current then
def labels(context: object, value: object) -> object:
    return i18n.label(value)


class StaticTexts(Extension):
    def __init__(self, environment: Environment) -> None:
        super().__init__(environment)
        environment.globals.update(_=i18n._, _h=i18n.markup, _n=i18n.plural, _static=static_text, ui_language=i18n.language,
                                   script_texts=i18n.script_texts, LANGUAGES=i18n.LANGUAGES)
        environment.filters.update(number=i18n.number, euro=i18n.euro, percent=i18n.percent, verbatim=i18n.Verbatim)
        environment.finalize = labels

    def filter_stream(self, stream: TokenStream) -> Iterator[Token]:
        scanner = Scanner()
        skip = stream.name in CONTENT_TEMPLATES
        for token in stream:
            if token.type != "data" or skip:
                yield token
                continue
            for translate, text in scanner.pieces(token.value):
                if not translate:
                    if text:
                        yield Token(token.lineno, "data", text)
                    continue
                for kind, value in (("variable_begin", "{{"), ("name", "_static"), ("lparen", "("), ("string", text),
                                    ("rparen", ")"), ("variable_end", "}}")):
                    yield Token(token.lineno, kind, value)


def template_texts(source: str) -> set[str]:
    """Every static text of a template that needs a dictionary entry, for the completeness test."""
    environment, scanner = Environment(), Scanner()
    return {normal(text) for _, kind, value in environment.lex(source) if kind == "data"
            for translate, text in scanner.pieces(value) if translate}
