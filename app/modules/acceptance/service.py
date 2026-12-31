"""A person accepts or rejects proposed facts, one or several. Accepting copies a fact into the company record, together
with its quotation, address, date and approver. Nothing is ever accepted without that decision, every fact has its own
entry even if several were decided at once, and every decision can be undone.

The approval record (`human_approvals`) keeps every changed value as it was before, so no table had to change. A rejected
fact is no longer used by research. Facts only ever come from the server: a request names one by its key, and is refused
if the fact is not the one that was shown.
"""

from __future__ import annotations

import getpass
import json
import threading
import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from sqlalchemy.orm import Session, sessionmaker

from app.core.errors import ConflictError, GrowthOSError, InvalidRequestError, NotFoundError
from app.core.logging import get_logger
from app.db.base import Base, utc_now
from app.db.models import BuyingSignal, Company, CompanyLocation, DecisionMaker, HumanApproval, ResearchEvidence, decision_maker_dedupe_key
from app.db.models.enums import ApprovalStatus, CanteenStatus, ConfidenceLevel, ExtractionMethod, VerificationStatus
from app.db.session import session_scope
from app.discovery import headcount, icp
from app.discovery.employees import field_name as employee_field
from app.discovery.employees import rejected_excerpt
from app.discovery.status import refresh_company_status
from app.modules.companies.service import _default_relevance, evidence_fingerprint, get_company, signal_fingerprint
from app.research import fact_words as say
from app.research.decisions import ENTITY, UNDONE, Decision, decisions_of, fact_key, history_of, is_derived, own_statements, statements_of
from app.research.display import plain_text, web_link
from app.research.facts import AGEING, CONTESTED, CURRENT, ESTIMATED, EXPIRED, ORDER, SITE_HEADCOUNT, UNCERTAIN, UNDATED, UNDATED_LIVE, UPCOMING, VERIFIED
from app.research.recheck import Doubt
from app.research.scoring_config import load_scoring_rules
from app.research.service import ResearchService

logger = get_logger("app.modules.acceptance")

Fact = Mapping[str, Any]
CANTEEN = {"canteen": CanteenStatus.IN_HOUSE, "no_canteen": CanteenStatus.NONE, "external_provider": CanteenStatus.EXTERNAL_PROVIDER}
CANTEEN_WORDS = {CanteenStatus.IN_HOUSE: "in-house canteen", CanteenStatus.NONE: "no canteen", CanteenStatus.EXTERNAL_PROVIDER: "external provider"}
_ACCEPTABLE = frozenset({CURRENT, AGEING, UNDATED_LIVE, UPCOMING, ESTIMATED})
_REFUSED = {
    EXPIRED: "The statement is outdated.", CONTESTED: "The sources disagree.", UNDATED: "Nothing shows when the statement was true.",
    UNCERTAIN: "The headcount is uncertain."}
_TABLES: dict[str, type[Base]] = {m.__tablename__: m for m in (Company, CompanyLocation, DecisionMaker, BuyingSignal, ResearchEvidence)}
_lock = threading.Lock()  # one decision at a time, so that a double click finds the first one


# ------------------------------------------------------------------ what may be decided
def approver() -> str:
    """The application has no login: whoever is logged in to this computer decides."""
    try:
        return getpass.getuser()[:120]
    except (OSError, KeyError, ImportError):
        return "Local user"


def decidable(fact: Fact) -> bool:
    return fact["field"] != "industry" and not say.is_unknown(fact) and fact_key(fact) is not None


def _is_site_statement(fact: Fact) -> bool:
    return fact["field"] == "employee_count" and fact["details"].get("scope") == "location" and not fact["details"].get("machine_readable")


def _elsewhere(fact: Fact, facts: Sequence[Fact]) -> bool:
    """Whether a number for one site is also listed as the headcount of that site, which is where a person decides about it."""
    if not _is_site_statement(fact):
        return False
    mine = {s[1:] for s in statements_of(fact)}
    return any(f["field"] == SITE_HEADCOUNT and decidable(f) and mine & {s[1:] for s in statements_of(f)} for f in facts)


def finding_ids(facts: Sequence[Fact]) -> set[int]:
    return {int(i["id"]) for f in facts if decidable(f) for i in own_statements(f)}


def _doubt(fact: Fact, doubts: Mapping[int, Doubt], *, refuses: bool) -> str | None:
    return next((d.reason for i in own_statements(fact) if (d := doubts.get(int(i["id"]))) and d.refuses == refuses), None)


def refusal(company: Company, fact: Fact, doubts: Mapping[int, Doubt]) -> str | None:
    """Why a fact must not enter the record, or None. `doubts` says of which statements the company or the site is unsure."""
    if (state := fact["state"]) not in _ACCEPTABLE or fact["details"].get("label") == UNCERTAIN:
        return _REFUSED.get(state) or _REFUSED[UNCERTAIN]
    if doubt := _doubt(fact, doubts, refuses=True):
        return f"It may not be about this company or site: {doubt}."
    if _is_site_statement(fact):
        return "It is not certain which site of the company this number belongs to."
    if fact["field"] == SITE_HEADCOUNT and _location(company, fact) is None:
        return "The company record has no such site."
    if any(web_link(i.get("url")) is None or not i.get("quotation") for i in own_statements(fact)):
        return "A quotation or a usable address of the source is missing."
    return None


def _location(company: Company, fact: Fact) -> CompanyLocation | None:
    site = fact["details"].get("site") or {}
    wanted = [site.get(k) for k in ("town", "postcode", "street")]
    if not wanted[0]:
        return None
    return next((p for p in company.locations if [plain_text(x) if x else x for x in (p.city, p.postal_code, p.street)] == wanted), None)


# ------------------------------------------------------------------ what the record holds
@dataclass(frozen=True)
class _Place:
    """Where the one value of a fact belongs in the record."""

    evidence_field: str
    value: str  # as stored
    row: Company | CompanyLocation | None = None
    column: str | None = None
    column_value: object = None
    location_id: int | None = None
    single: bool = False  # the record has room for one value only


def _place(company: Company, fact: Fact) -> _Place:
    name, d, words = fact["field"], fact["details"], say.value(fact, {})
    if name == SITE_HEADCOUNT:
        place = _location(company, fact)
        number = int(fact["value"]) if _is_exact(fact) else int(d["low"])
        return _Place(employee_field("location"), str(number), place, "location_employee_count", number, place.id if place else None, True)
    if name == "employee_count":
        scope = str(d.get("scope") or "unspecified")
        whole = scope in ("global", "unspecified")
        return _Place(employee_field(scope), str(fact["value"]), company if whole else None, "company_wide_employee_count", int(fact["value"]), None, True)
    if name == "meals" and fact["value"] in CANTEEN:
        status = CANTEEN[fact["value"]]
        return _Place("canteen_status", status.value, company, "canteen_status", status, None, True)
    if name == "legal_name":
        return _Place(name, str(fact["value"]), company, "legal_name", str(fact["value"])[:200], None, True)
    if name == "location":
        place = _location(company, fact)
        return _Place("address", str(fact["value"]), location_id=place.id if place else None)
    return _Place(name, words)


def _is_exact(fact: Fact) -> bool:
    """Whether the number itself is certain to be reached. "Rund 50" may be 45."""
    d = fact["details"]
    return d.get("label", VERIFIED) == VERIFIED and str(fact["value"]).isdigit() and int(d["low"]) == int(fact["value"])


def _rivals(company: Company, place: _Place) -> list[ResearchEvidence]:
    """Statements in the record that say something else about the same single value."""
    if not place.single:
        return []
    return [r for r in company.research_evidence if r.field_name == place.evidence_field and r.location_id == place.location_id
            and (r.value_text or "").strip() and (r.value_text or "").strip().casefold() != place.value.casefold()]


def conflict(company: Company, fact: Fact) -> str | None:
    """What the record says instead, or None if nothing would be replaced."""
    place = _place(company, fact)
    held = {str(r.value_text).strip() for r in _rivals(company, place)}
    if place.row is not None and place.column:
        stored = getattr(place.row, place.column)
        if stored not in (None, "", CanteenStatus.UNKNOWN) and str(stored).casefold() != str(place.column_value).casefold():
            held.add(str(stored))
    words = {s.value: w for s, w in CANTEEN_WORDS.items()} if place.evidence_field == "canteen_status" else {}
    return " and ".join(plain_text(words.get(h, h)) for h in sorted(held)) or None


# ------------------------------------------------------------------ writing, so that it can be undone
@dataclass
class _Changes:
    """Writes to the record and remembers every value as it was."""

    session: Session
    log: list[dict[str, Any]] = field(default_factory=list)

    def set(self, row: Base, **values: object) -> None:
        changed = {k: v for k, v in values.items() if getattr(row, k) != v}
        if not changed:
            return
        self.log.append({"table": row.__tablename__, "id": row.id, "before": {k: getattr(row, k) for k in changed}, "after": changed})
        for k, v in changed.items():
            setattr(row, k, v)

    def add(self, row: Base) -> Any:
        self.session.add(row)
        self.session.flush()
        self.log.append({"table": row.__tablename__, "id": row.id, "created": True, "snapshot": _snapshot(row)})
        return row


def _snapshot(row: Base) -> dict[str, object]:
    values = {column.key: getattr(row, column.key) for column in row.__table__.columns if column.key != "updated_at"}
    return {key: value.isoformat() if isinstance(value, datetime) else value for key, value in values.items()}


def _revert(session: Session, log: Sequence[Mapping[str, Any]]) -> None:
    """Everything or nothing: a value that somebody changed since then is never overwritten."""
    rows = [(entry, session.get(_TABLES[entry["table"]], entry["id"])) for entry in reversed(log)]
    for entry, row in rows:
        if (row is None or ("snapshot" in entry and _snapshot(row) != entry["snapshot"])
                or any(getattr(row, k) != v for k, v in entry.get("after", {}).items())):
            raise ConflictError("The company record was changed after this decision. Undo the later decision first", code="changed_since")
    for entry, row in rows:
        if row is None:
            continue
        if entry.get("created"):
            session.delete(row)
        else:
            for k, v in entry["before"].items():
                setattr(row, k, v)
        session.flush()


def _best(fact: Fact) -> Mapping[str, Any]:
    """The statement that stands for the fact: one with its value, and the most current of them."""
    return min(own_statements(fact), key=lambda i: (str(i["value"]) != str(fact["value"]), ORDER.index(i["state"])))


def _evidence(changes: _Changes, company: Company, fact: Fact, place: _Place) -> ResearchEvidence:
    item, d = _best(fact), fact["details"]
    status, value, excerpt = VerificationStatus.VERIFIED, place.value, str(item["quotation"])
    if fact["field"] == SITE_HEADCOUNT and not _is_exact(fact):
        status, method = VerificationStatus.ESTIMATED, "single_site" if is_derived(fact) else "rounded_statement"
        excerpt = " / ".join(dict.fromkeys(str(i["quotation"]) for i in own_statements(fact)))
        excerpt = headcount.with_method(headcount.with_range(excerpt, int(d["low"]), int(d["high"])), method)
    elif fact["field"] == "employee_count" and int(d["low"]) != int(d["high"]):
        # An upper bound that may lie on either side of the minimum decides nothing.
        minimum = icp.criteria_lookup(changes.session)(company).discovery_minimum
        status = VerificationStatus.INFERRED if int(d["low"]) < minimum <= int(d["high"]) else VerificationStatus.ESTIMATED
    values = {"value_text": value, "location_id": place.location_id, "verification_status": status, "extraction_method": ExtractionMethod.MANUAL,
              "confidence_level": ConfidenceLevel(fact["confidence"])}
    mark = evidence_fingerprint(company.id, place.evidence_field, str(item["url"]), excerpt)
    known = next((r for r in company.research_evidence if r.fingerprint == mark), None)
    if known is not None:
        changes.set(known, **values)
        return known
    seen = utc_now().fromisoformat(f"{item['seen_on']}T00:00:00+00:00")
    return changes.add(ResearchEvidence(
        company_id=company.id, field_name=place.evidence_field, source_url=str(item["url"]), excerpt=excerpt, retrieved_at=seen, fingerprint=mark, **values))


def _write(changes: _Changes, company: Company, fact: Fact, signal_shares: Mapping[str, float]) -> ResearchEvidence:
    place = _place(company, fact)
    for row in _rivals(company, place):
        changes.set(row, field_name=f"rejected_{row.field_name}", excerpt=rejected_excerpt(row.excerpt, "a person accepted another statement"))
    evidence = _evidence(changes, company, fact, place)
    if place.row is not None and place.column and evidence.verification_status != VerificationStatus.INFERRED:
        changes.set(place.row, **{place.column: place.column_value})
    if fact["field"] == "decision_maker":
        _person(changes, company, fact, evidence)
    elif fact["field"] == "buying_signal":
        _signal(changes, company, fact, evidence, signal_shares)
    return evidence


def _person(changes: _Changes, company: Company, fact: Fact, evidence: ResearchEvidence) -> None:
    """A title never proves that somebody decides about purchases, so nobody becomes a verified buyer here."""
    name, role = str(fact["value"])[:200], (str(fact["details"].get("title") or "")[:200] or None)
    key, same = decision_maker_dedupe_key(name, role), decision_maker_dedupe_key(name, None)
    known = next((p for p in company.decision_makers if p.dedupe_key == key), None) or next(
        (p for p in company.decision_makers if decision_maker_dedupe_key(p.full_name, None) == same), None)
    if known is None:
        changes.add(DecisionMaker(company_id=company.id, full_name=name, role=role, relevance=_default_relevance(role, False), verification_status=VerificationStatus.VERIFIED,
                                  evidence_id=evidence.id, dedupe_key=key))
    else:
        changes.set(known, role=role or known.role, dedupe_key=key if role else known.dedupe_key, verification_status=VerificationStatus.VERIFIED, evidence_id=evidence.id)


def _signal(changes: _Changes, company: Company, fact: Fact, evidence: ResearchEvidence, shares: Mapping[str, float]) -> None:
    """The strength (1 to 5) follows the weight of its kind in config/research_scoring.yaml."""
    kind, title = str(fact["value"])[:100], say.value(fact, {})[:300]
    mark = signal_fingerprint(company.id, kind, title)
    known = next((s for s in company.buying_signals if s.fingerprint == mark), None)
    if known is not None:
        changes.set(known, evidence_id=evidence.id, verification_status=VerificationStatus.VERIFIED)
        return
    strength = max(1, min(5, round(10 * shares.get(kind, 0.2))))
    changes.add(BuyingSignal(company_id=company.id, evidence_id=evidence.id, signal_type=kind, title=title, description=fact["details"].get("relevance"), strength=strength,
                             verification_status=VerificationStatus.VERIFIED, detected_at=evidence.retrieved_at, fingerprint=mark))


# ------------------------------------------------------------------ the decisions
def _note(fact: Fact) -> dict[str, Any]:
    """The fact as it was when the person decided. Later phases read accepted facts from here."""
    d, best = fact["details"], _best(fact)
    return {
        "key": fact_key(fact), "field": fact["field"], "value": fact["value"], "text": say.value(fact, {}), "label": d.get("label"), "low": d.get("low"), "high": d.get("high"),
        "method": d.get("method_text"), "assumptions": d.get("assumptions"), "confidence": fact["confidence"], "state": fact["state"], "date": say.date_words(fact),
        "stated_on": best.get("date") if best.get("date_basis") in ("text", "published", "posted") else None, "title": d.get("title"), "persona": d.get("persona"), "town": d.get("town"),
        "site": d.get("site"), "derived": is_derived(fact), "statements": statements_of(fact), "quotation": best.get("quotation"), "url": best.get("url"),
        "evidence": [{k: i.get(k) for k in ("field", "value", "quotation", "url", "page", "date", "seen_on")} for i in own_statements(fact)]}


class AcceptanceService:
    def __init__(self, session_factory: sessionmaker[Session], research: ResearchService) -> None:
        self._sessions, self._research = session_factory, research

    def _facts(self, company_id: int) -> Sequence[Fact]:
        found = self._research.results(company_id)["results"]
        return (found.facts if found else None) or ()

    def decide(self, company_id: int, key: str, *, accept: bool, replace: bool = False) -> dict[str, Any]:
        """`replace` confirms that a different value of the record may be replaced."""
        with _lock:
            answer = self._decide(company_id, key, accept, replace)
            return answer if answer["repeated"] else answer | {"score_updated": self._recalculate(company_id)}

    def decide_many(self, company_id: int, keys: Sequence[str], *, accept: bool) -> dict[str, Any]:
        """The same decision about several facts a person reviewed together. Each one stands alone: it is checked, stored and
        undone like a single decision, and one that does not pass is left undecided with its reason. Nothing is replaced here."""
        batch = {"id": uuid.uuid4().hex, "size": len(keys)}
        with _lock:
            with session_scope(self._sessions) as session:
                get_company(session, company_id)
            doubts = self._research.doubts(company_id, finding_ids([f for f in self._facts(company_id) if fact_key(f) in keys])) if accept else {}
            done = []
            for key in keys:
                try:
                    done.append({"key": key} | self._decide(company_id, key, accept, False, doubts=doubts, batch=batch))
                except (ConflictError, InvalidRequestError) as exc:
                    done.append({"key": key, "state": "skipped", "reason": exc.message})
            changed = any(d["state"] != "skipped" and not d["repeated"] for d in done)
            return {"results": done, "decided": sum(d["state"] != "skipped" for d in done), "skipped": sum(d["state"] == "skipped" for d in done)} | (
                {"score_updated": self._recalculate(company_id)} if changed else {})

    def _decide(
        self, company_id: int, key: str, accept: bool, replace: bool, *, doubts: Mapping[int, Doubt] | None = None, batch: Mapping[str, object] | None = None,
    ) -> dict[str, Any]:
        with session_scope(self._sessions) as session:
            company = get_company(session, company_id)
            if (known := next((d for d in decisions_of(session, company) if d.key == key), None)) is not None:
                if known.accepted == accept:  # a repeated click
                    return _answer(known.id, accept, repeated=True)
                raise ConflictError("This fact is already decided. Undo that decision first", code="already_decided")
            facts = self._facts(company_id)
            fact = next((f for f in facts if decidable(f) and fact_key(f) == key), None)
            if fact is None:
                raise ConflictError("This fact has changed or is no longer proposed. Reload the page", code="fact_changed")
            if _elsewhere(fact, facts):
                raise InvalidRequestError("Decide about this number under People at the site", code="decide_at_site")
            note = _note(fact) | {"accepted": accept} | ({"batch": batch} if batch else {})
            if accept:
                doubts = self._research.doubts(company_id, finding_ids([fact])) if doubts is None else doubts
                if batch and (look := _doubt(fact, doubts, refuses=False)):
                    raise InvalidRequestError(f"Compare it with its source and accept it on its own: {look}", code="look_first")
                self._accept(session, company, fact, note, replace, doubts)
            row = HumanApproval(entity_type=ENTITY, entity_id=company_id, status=ApprovalStatus.APPROVED if accept else ApprovalStatus.REJECTED, reviewed_by=approver(),
                                review_note=json.dumps(note, ensure_ascii=False), decided_at=utc_now())
            session.add(row)
            session.flush()
            return _answer(row.id, accept)

    def _accept(self, session: Session, company: Company, fact: Fact, note: dict[str, Any], replace: bool, doubts: Mapping[int, Doubt]) -> None:
        if reason := refusal(company, fact, doubts):
            raise InvalidRequestError(f"This fact cannot be accepted. {reason}", code="not_acceptable")
        if (held := conflict(company, fact)) and not replace:
            raise ConflictError(f"The company record says {held}. Confirm that it is replaced", code="record_differs")
        changes = _Changes(session)
        shares = load_scoring_rules(self._research.settings).file.signals.shares if fact["field"] == "buying_signal" else {}
        evidence = _write(changes, company, fact, shares)
        note |= {"evidence_id": evidence.id, "replaced": held, "to_compare": _doubt(fact, doubts, refuses=False), "changes": changes.log}
        _refresh(session, company)

    def undo(self, company_id: int, decision_id: int) -> dict[str, Any]:
        with _lock:
            with session_scope(self._sessions) as session:
                company = get_company(session, company_id)
                row = session.get(HumanApproval, decision_id)
                if row is None or row.entity_type != ENTITY or row.entity_id != company_id:
                    raise NotFoundError(f"Decision {decision_id} not found for company {company_id}")
                if row.status == UNDONE:
                    return {"id": decision_id, "state": "undone", "repeated": True}
                note = json.loads(row.review_note or "{}")
                if row.status == ApprovalStatus.APPROVED:
                    _revert(session, note.get("changes") or ())
                    _refresh(session, company)
                row.status = UNDONE
                row.review_note = json.dumps(note | {"undone_by": approver(), "undone_at": utc_now().isoformat()}, ensure_ascii=False)
            return {"id": decision_id, "state": "undone", "repeated": False, "score_updated": self._recalculate(company_id)}

    def _recalculate(self, company_id: int) -> bool:
        """The score of this company, which is all of the ranking that a decision can change. The decision stands without it."""
        try:
            return self._research.results(company_id)["score_problem"] is None
        except GrowthOSError as exc:
            logger.warning("Decision stored, but the score of company %d was not calculated again: %s", company_id, exc.message)
            return False


def _refresh(session: Session, company: Company) -> None:
    """Stage and status follow the evidence, as after every other change of the record."""
    session.flush()
    session.expire(company)
    refresh_company_status(session, company)


def _answer(number: int, accepted: bool, *, repeated: bool = False) -> dict[str, Any]:
    return {"id": number, "state": "accepted" if accepted else "rejected", "repeated": repeated}


# ------------------------------------------------------------------ reading
def accepted_facts(session: Session, company: Company) -> list[Decision]:
    """The only facts that messages and calls may use."""
    return [d for d in decisions_of(session, company) if d.accepted]


def accepted_evidence(session: Session, company: Company) -> dict[int, Decision]:
    return {int(d.note["evidence_id"]): d for d in accepted_facts(session, company)}


def history(session: Session, company_id: int) -> list[Decision]:
    """Every decision about a company, newest first, also the undone ones."""
    return history_of(session, get_company(session, company_id))[::-1]


def overview(
    session: Session, company_id: int, facts: Sequence[Fact], words: Callable[[Decision], object], doubts: Mapping[int, Doubt],
) -> tuple[dict[int, dict[str, Any]], list[object]]:
    """(what can be done with each fact, by its position; the decisions whose fact is no longer proposed)."""
    company = get_company(session, company_id)
    decisions = {d.key: d for d in decisions_of(session, company)}
    shown: dict[int, dict[str, Any]] = {}
    seen: set[str] = set()
    for n, fact in enumerate(facts):
        if not decidable(fact):
            continue
        key = str(fact_key(fact))
        if _elsewhere(fact, facts):
            shown[n] = {"key": key, "elsewhere": True}
            continue
        seen.add(key)
        if key in decisions:
            shown[n] = {"key": key, "made": words(decisions[key]), "accepted": decisions[key].accepted}
        else:
            reason = refusal(company, fact, doubts)
            shown[n] = {"key": key, "refused": reason, "conflict": None if reason else conflict(company, fact), "look": _doubt(fact, doubts, refuses=False)}
    return shown, [words(d) for k, d in decisions.items() if k not in seen]
