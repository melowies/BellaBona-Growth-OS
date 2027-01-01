"""The words of the research pages: job states, stages, results and reasons, each in plain language with a way out."""

from __future__ import annotations

import re
from collections.abc import Mapping
from datetime import datetime
from math import ceil
from typing import Any

from app import i18n
from app.ai import HealthStatus, ProviderHealth
from app.db.base import utc_now
from app.research import queue as q
from app.research.sources.base import BLOCKED, NO_TEXT, OK, RESERVED

STATE_LABELS = {
    q.SEARCHING: "Searching for companies", q.QUEUED: "Starting", q.RUNNING: "Running", q.PAUSING: "Pausing", q.PAUSED: "Paused",
    q.CANCELLED: "Cancelled", q.FINISHED: "Finished",
}
STAGE_LABELS = {
    "plan": "Preparing", "fetch": "Reading the website", "search": "Searching other sources", "extract": "Extracting facts", "resolve": "Combining",
    "score": "Scoring", q.DONE_STAGE: "All steps",
}
COMPANY_LABELS = {q.WAITING: "Waiting", q.WORKING: "Working", q.DONE: "Done", q.FAILED: "Failed", q.BLOCKED: "Waiting for the AI", q.CANCELLED: "Cancelled"}
_COMPANY_ICONS = {q.DONE: "circle-check", q.FAILED: "alert", q.WORKING: "activity", q.BLOCKED: "pause", q.CANCELLED: "circle-slash"}
# Which buttons make sense in which state.
CONTROLS = {q.SEARCHING: ("cancel",), q.QUEUED: ("pause", "cancel"), q.RUNNING: ("pause", "cancel"), q.PAUSING: ("resume", "cancel"), q.PAUSED: ("resume", "cancel")}
# Seconds until the page asks again. A finished job does not change any more.
ASK_AGAIN = {q.SEARCHING: 2, q.QUEUED: 2, q.RUNNING: 2, q.PAUSING: 2, q.PAUSED: 15}

_PLAIN = ("The website does not answer", "The company no longer exists", "The scoring rules have changed")
_SOURCE_FAILED = re.compile(r"(?P<source>[a-z_]+): (?P<code>\w+: .*)", re.DOTALL)


def _count(n: int, one: str, many: str | None = None) -> str:
    return f"{n} {one if n == 1 else many or one + 's'}"


def _span(low: float, high: float) -> str:
    """ "about 30 to 50 minutes". Always a range, unless both ends read the same."""
    if high < 60:
        return "less than a minute"
    if high < 100 * 60:
        ends, unit = (max(1, round(low / 60)), ceil(high / 60)), "minute"
    else:
        ends, unit = (round(low / 3600, 1), round(high / 3600, 1)), "hour"
    a, b = (f"{e:g}" for e in ends)
    return f"about {a} {unit}{'' if a == '1' else 's'}" if a == b else f"about {a} to {b} {unit}s"


def span(low: float, high: float) -> str:
    return i18n._(_span(low, high))


def reason(error: str | None) -> tuple[str, str | None]:
    """The reason of a failure in plain words, and the technical text if it does not explain itself."""
    text = (error or "").strip()
    if not text:
        return "Research could not finish for this company. No further detail is stored.", None
    if text.startswith(_PLAIN):
        return text if text.endswith((".", "yaml")) else f"{text}.", None
    if m := _SOURCE_FAILED.fullmatch(text):
        return ("The website could not be read." if m["source"] == "website" else "A public source did not answer."), m["code"]
    return "An unexpected problem stopped this company.", text


def _home(results: Mapping[str, Any]) -> str | None:
    """Why the company's own website gave nothing."""
    fetched = results.get("fetch") or {}
    home = fetched.get("home") or {}
    status, why = home.get("status"), home.get("reason") or ""
    if status in (None, OK) or (status == NO_TEXT and fetched.get("read", 0) + fetched.get("unchanged", 0)):
        return None  # further pages of the site could be read
    if status == RESERVED:
        return "The website reserves automated evaluation. Nothing was stored."
    if status == NO_TEXT:
        return "The pages need JavaScript; no text could be read."
    if status == BLOCKED and "robots.txt" in why and "could not" not in why:
        return "Not allowed by the website (robots.txt)."
    return f"The website could not be read: {why or status}."


def _result(company: Mapping[str, Any], prospects: Mapping[str, str]) -> list[str]:
    results = company["results"]
    out: list[str] = []
    problem = _home(results)
    if problem:
        out.append(problem)
    if "resolve" in results:
        facts = sum((results["resolve"].get("facts") or {}).values())
        contested = results["resolve"].get("contested", 0)
        found = _count(facts, "fact") if facts else "No facts found"
        out.append(found + (f", {_count(contested, 'contradiction')}" if contested else ""))
    elif "fetch" in results and not problem:
        read = sum(results["fetch"].get(k, 0) for k in ("read", "unchanged"))
        out.append(f"{_count(read, 'page')} read")
    if unanswered := (results.get("extract") or {}).get("unanswered"):
        out.append(f"{_count(len(unanswered), 'question')} left open by the AI")
    if score := results.get("score"):
        points = "" if score.get("total") is None or score["state"] == "excluded" else f", {score['total']:g} points"
        out.append(f"{prospects.get(score['state'], str(score['state']).replace('_', ' ').capitalize())}{points}")
    proposed = (results.get("search") or {}).get("proposed_websites") or []
    if proposed:
        out.append(f"Possible website: {proposed[0]['url']}")
    elif "search" in results and (results.get("plan") or {}).get("website", "") is None:
        out.append("No website found")
    return out


def _next_attempt(when: str, now: datetime) -> str:
    seconds = (datetime.fromisoformat(when) - now).total_seconds()
    return "Next attempt shortly." if seconds < 45 else f"Next attempt in about {_count(max(1, round(seconds / 60)), 'minute')}."


def _worked(seconds: float) -> str:
    if seconds < 1:
        return ""
    return f"{round(seconds)} s" if seconds < 60 else f"{int(seconds // 60)} min {int(seconds % 60):02d} s"


def company_row(company: Mapping[str, Any], job_active: bool, now: datetime, prospects: Mapping[str, str]) -> dict[str, Any]:
    state = company["state"]
    lines, code = _result(company, prospects), None
    if state == q.FAILED:
        text, code = reason(company["last_error"])
        lines = [text]
    elif state == q.WAITING and company["last_error"]:
        text, code = reason(company["last_error"])
        lines = [text, _next_attempt(company["next_attempt_at"], now)] if company["next_attempt_at"] else [text]
    return {
        "id": company["company_id"], "name": company["name"] or f"Company {company['company_id']}", "state": state, "label": COMPANY_LABELS[state],
        "icon": _COMPANY_ICONS.get(state, "circle-dashed"), "stage": STAGE_LABELS.get(company["stage"], company["stage"]), "lines": lines, "code": code,
        "worked": _worked(company["seconds"]), "retry": state == q.FAILED, "retry_here": state == q.FAILED and job_active,
    }


def runtime_notice(health: ProviderHealth, pages_open: bool | None = None) -> dict[str, str | None] | None:
    """What is wrong with the local AI and what to do. `pages_open`: whether pages are still being collected, None before a start."""
    if health.ok:
        return None
    going_on = {
        None: "Pages will be collected; reading starts when it is back.", True: "Pages are still being collected; reading continues when it is back.",
        False: "All pages are collected; reading continues when it is back.",
    }[pages_open]
    if health.status is HealthStatus.DISABLED:
        return {"title": "The local AI is switched off.", "text": f"{going_on} Set mode to local in config/providers.yaml and restart the application.", "command": None}
    if health.status is HealthStatus.MODEL_MISSING:
        return {"title": "The AI model is not installed.", "text": f"{going_on} Install it once with:", "command": "python scripts/ai_setup.py"}
    return {"title": "The local AI is not running.", "text": f"{going_on} Start it with:", "command": "ollama serve"}


def _message(job: Mapping[str, Any]) -> str | None:
    """One sentence on why the job is in this state, if that needs one."""
    state, options = job["state"], job["options"]
    city, note = options.get("city_name") or "this city", options.get("note")
    if state == q.SEARCHING:
        return f"Searching for companies in {city}. Research starts by itself afterwards."
    if state == q.PAUSING:
        return "Finishing the current step."
    if state == q.PAUSED:
        if job["reason"] == q.RESTARTED:
            return "Paused because the application was restarted."
        return "Nothing is being read. Resume to go on where it stopped."
    if note == "search_cancelled" or (state == q.CANCELLED and not job["requested"]):
        return "The search for companies was cancelled, so nothing was researched. Companies saved so far are kept."
    failed = {"search_failed": "The search for companies failed", "search_interrupted": "The search for companies was interrupted"}.get(note or "")
    if state == q.FINISHED and not job["requested"]:
        nothing = f"No company left to research in {city}."
        return f"{failed}. {nothing}" if failed else nothing
    if failed:
        return f"{failed}. Companies that were already saved are researched."
    if state == q.CANCELLED:
        return "Finished results are kept."
    return None


def job_view(
    job: Mapping[str, Any], health: ProviderHealth | None = None, now: datetime | None = None, prospects: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """`prospects` names the states of a score."""
    now = now or utc_now()
    state, counts, total = job["state"], job["counts"], job["requested"]
    active = state in q.ACTIVE
    ended = counts[q.DONE] + counts[q.FAILED]
    open_rows = [c for c in job["companies"] if c["state"] in (q.WAITING, q.WORKING, q.BLOCKED)]
    notice = None
    # Only while reading is still ahead: combining and scoring need no AI.
    if active and health is not None and any(c["stage"] in ("plan", "fetch", "search", "extract") for c in open_rows):
        collecting = state in (q.QUEUED, q.RUNNING) and any(c["stage"] in ("plan", "fetch", "search") for c in open_rows)
        notice = runtime_notice(health, collecting)
    left = job.get("time_left")
    # A company that waits for its next attempt says so itself; the time of the work left would be too short.
    only_waiting = all(c["state"] == q.WAITING and c["next_attempt_at"] for c in open_rows)
    show_time = state in (q.QUEUED, q.RUNNING) and left and notice is None and not only_waiting
    finished = f"{ended} of {_count(total, 'company', 'companies')} finished" + (f", {counts[q.FAILED]} failed" if counts[q.FAILED] else "")
    label = STATE_LABELS[state]
    return {
        "id": job["id"], "state": state, "label": label, "active": active, "city": job["options"].get("city"), "city_name": job["options"].get("city_name"),
        "finished": finished if total else None, "percent": round(100 * ended / total) if total else 0, "message": _message(job), "search_step": job.get("search_step"),
        "controls": CONTROLS.get(state, ()), "ask_again": ASK_AGAIN.get(state, 0), "rows": [company_row(c, active, now, prospects or {}) for c in job["companies"]],
        "notice": notice, "time_left": i18n._(f"{_span(left['low'], left['high'])} left".capitalize()) if show_time else None,
        "time_is_projected": bool(show_time and not left["measured"]), "created_at": datetime.fromisoformat(job["created_at"]), "elapsed": job.get("elapsed"),
        "announce": f"Research {label.lower()}. {finished if total else ''}".strip(),
    }


def job_line(job: Mapping[str, Any]) -> dict[str, Any]:
    """One earlier job in the list."""
    counts, total = job["counts"], job["requested"]
    parts = [f"{counts[q.DONE]} of {_count(total, 'company', 'companies')} done"] if total else ["No companies"]
    if counts[q.FAILED]:
        parts.append(f"{counts[q.FAILED]} failed")
    return {"id": job["id"], "label": STATE_LABELS[job["state"]], "city_name": job["options"].get("city_name"), "result": ", ".join(parts),
            "created_at": datetime.fromisoformat(job["created_at"])}
