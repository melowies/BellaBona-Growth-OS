"""What the public demo answers. Everything that is not listed here is refused."""

from __future__ import annotations

import re

_API = "/api/v1"
_ID = r"\d{1,12}"


def _any(*patterns: str) -> re.Pattern[str]:
    return re.compile("|".join(f"(?:{p})" for p in patterns))


_READ = _any(
    r"/", r"/partials/overview", rf"/companies(/{_ID}(/drawer)?)?", r"/discovery", rf"/discovery/companies/{_ID}/drawer",
    r"/research", rf"/partials/research/(progress|city|start|ranking)", rf"/partials/research/company/{_ID}(/results|/review|/brief)?",
    r"/outreach", r"/voice", rf"/crm(/companies/{_ID})?", rf"/creative(/{_ID})?", r"/lead-magnet(/calculator)?",
    r"/analytics(/plan)?", r"/settings", r"/context/(campaign|language|reset)",
    rf"{_API}/(health|simulation|capabilities|dashboard/summary|config/(campaign|cities))",
    rf"{_API}/(campaigns(/{_ID})?|companies(/{_ID}(/evidence)?)?|evidence/{_ID})",
    rf"{_API}/discovery/(config|state|runs(/{_ID}(/stats)?)?|campaigns/{_ID}/(companies|map|summary|stats|export\.csv)|companies/{_ID})",
    rf"{_API}/research/(status|jobs(/{_ID})?|ranking|export\.csv|companies/{_ID}/(score|decisions))",
    rf"{_API}/outreach/(real|simulation)/(companies(/{_ID})?|export\.(csv|md))",
    rf"{_API}/voice/calls/{_ID}", rf"{_API}/crm/export\.csv", rf"{_API}/creative/assets/{_ID}/files/[\w.-]+",
)
_CHANGE = {
    "POST": _any(
        r"/context/content-language", rf"/discovery/companies/{_ID}/(restore|industry)",
        rf"{_API}/discovery/companies/{_ID}/(restore|industry)",
        rf"{_API}/research/companies/{_ID}/(facts/[^/]{{1,200}}/(accept|reject)|decisions(/{_ID}/undo)?)",
        rf"{_API}/outreach/(real|simulation)/(companies/{_ID}/generate(-own)?|messages/{_ID}/(regenerate|edit|approve|reject)|sequences/{_ID}/timing)",
        rf"{_API}/voice/calls(/{_ID}/(turns|end))?", rf"{_API}/crm/(companies/{_ID}/status|tasks/{_ID})",
        rf"{_API}/creative/(assets/{_ID}/(decision|figures|winner)|sample-figures)", rf"{_API}/calculator/enquiries",
    ),
    "DELETE": _any(rf"/discovery/companies/{_ID}/industry", rf"{_API}/discovery/companies/{_ID}/industry"),
}


# Requests that send a brief and get an answer without changing anything: they need no copy of the data.
_ASK = _any(r"/creative-draft", r"/creative-concept-live", r"/creative-image-live", r"/discovery-live(-plan|-rank)?", r"/city-research-live", r"/voice-sounds")


def changes_nothing(method: str, path: str) -> bool:
    return method == "POST" and _ASK.fullmatch(path) is not None


def is_read(method: str) -> bool:
    return method in ("GET", "HEAD")


def allowed(method: str, path: str) -> bool:
    if is_read(method):
        return path.startswith("/static/") or _READ.fullmatch(path) is not None
    if changes_nothing(method, path):
        return True
    pattern = _CHANGE.get(method)
    return pattern is not None and pattern.fullmatch(path) is not None
