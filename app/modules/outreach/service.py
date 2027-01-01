"""Outreach drafts: write, edit, approve, reject, time and export. "Approved" means that a person agreed with the text.
Nothing in this application can send it.

Every version of a message has one row in `human_approvals`. Its note keeps the text, the facts behind each sentence and who
wrote it, so the history of a draft is complete and an approval always belongs to exactly one text."""

from __future__ import annotations

import json
import logging
import threading
from collections.abc import Iterable, Mapping, Sequence
from typing import Any, Literal

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.ai.registry import create_provider
from app.core.config_loader import AppConfig, config_for_settings
from app.core.errors import ConflictError, GrowthOSError, InvalidRequestError, NotFoundError
from app.db.base import utc_now
from app.db.models import Campaign, Company, DecisionMaker, HumanApproval, OutreachMessage, OutreachSequence
from app.db.models.enums import ApprovalStatus, OutreachMessageStatus, OutreachSequenceStatus, PipelineStage
from app.modules.acceptance.service import approver
from app.modules.companies.service import get_company
from app.modules.outreach.config import OutreachConfig, Step, load_outreach_configs, offer_values
from app.modules.outreach.facts import CompanyFact, company_facts, contact_for, proposed_facts, short_name, suggested_persona
from app.modules.outreach.simulation import SimulationSpace, simulated_companies
from app.modules.outreach.writer import Draft, write
from app.research.service import ResearchService
from app.settings import Settings

log = logging.getLogger(__name__)
Space = Literal["real", "simulation"]
ENTITY = "outreach_message"
SUPERSEDED = ApprovalStatus.CHANGES_REQUESTED  # not "pending", which the overview counts as waiting for somebody
NOT_TOP = "Fit not confirmed, not in the Top 10"
Note = dict[str, Any]


def _version(message: OutreachMessage) -> HumanApproval:
    return max(message.approvals, key=lambda a: a.id)


def _note(row: HumanApproval) -> Note:
    return json.loads(row.review_note or "{}")


def _write_note(row: HumanApproval, note: Mapping[str, Any]) -> None:
    row.review_note = json.dumps(note, ensure_ascii=False)


def _with_texts(config: OutreachConfig, persona: str, texts: Mapping[str, str] | None) -> OutreachConfig:
    """The configuration with persona texts that a visitor of the public demo wrote for this one request."""
    if not texts:
        return config
    return config.model_copy(update={"personas": {**config.personas, persona: config.personas[persona].model_copy(update=dict(texts))}})


class OutreachService:
    def __init__(self, session_factory: sessionmaker[Session], settings: Settings, research: ResearchService) -> None:
        self._live, self.settings, self._research = session_factory, settings, research
        self.simulation = SimulationSpace(settings)
        self._writing = threading.Lock()  # one company at a time, so the local model never gets two questions at once

    @property
    def configs(self) -> dict[str, OutreachConfig]:
        """One configuration for each language, the default first."""
        return load_outreach_configs(self.settings)

    @property
    def config(self) -> OutreachConfig:
        """For everything that is the same in every language: steps, days, limits, personas."""
        return next(iter(self.configs.values()))

    def language(self, language: str | None = None) -> OutreachConfig:
        if language is None:
            return self.config
        if (config := self.configs.get(language)) is None:
            raise InvalidRequestError(f"There are no texts in the language '{language}'. Available: {', '.join(self.configs)}")
        return config

    def _of(self, message: OutreachMessage) -> OutreachConfig:
        """The texts of the language a message is written in. Without them its facts count as changed, so it needs a new decision."""
        return self.configs.get(message.language) or self.config

    @property
    def app_config(self) -> AppConfig:
        return config_for_settings(self.settings)

    def sessions(self, space: Space) -> sessionmaker[Session]:
        return self.simulation.sessions() if space == "simulation" else self._live

    def close(self) -> None:
        self.simulation.close()

    def _current(self, session: Session, company: Company, config: OutreachConfig, proposed: bool) -> list[CompanyFact]:
        """The accepted facts, and with `proposed` also the cited ones of the research that nobody decided about."""
        facts = company_facts(session, company, config)
        if not proposed or company.is_simulated:
            return facts
        found = self._research.results(company.id)["results"]
        found = [{"field": f["field"], "value": f["value"], "state": f["state"], "details": f["details"]} for f in ((found.facts if found else None) or ())]
        ids = [int(i["id"]) for f in found for i in f["details"].get("evidence") or () if not i.get("live") and i.get("id") is not None]
        have = {(f.kind, f.words) for f in facts}
        return facts + [f for f in proposed_facts(session, company, config, found, self._research.doubts(company.id, ids)) if (f.kind, f.words) not in have]

    # -------------------------------------------------------------- writing
    def _provider(self) -> tuple[Any, str | None]:
        """(a way to get the model, why it is not used)."""
        if not self.config.ai.enabled:
            return None, "The local AI model is switched off for outreach."
        health = self._research.runtime()
        if not health.ok:
            return None, health.detail or "The local AI model is not running."
        try:
            busy = self._research.status()["active_job"]
        except GrowthOSError:
            busy = None
        if busy and busy["state"] == "running":
            return None, "The local AI model is busy with a research job."
        return (lambda: create_provider(self.app_config.providers, self.settings)), None

    def _drafts(self, facts: Sequence[CompanyFact], company: Company, persona: str, config: OutreachConfig, *, use_ai: bool, variant: int,
                only: tuple[str, int] | None = None) -> tuple[list[Draft], str | None]:
        words = next(getattr(p, f"title_{config.language}", p.title_en) for p in self.app_config.personas.personas if p.key == persona)
        provider, reason = self._provider() if use_ai else (None, None)
        drafts, problem = write(
            facts, company=short_name(company.name.removesuffix(" (Simulation)")), city=self._campaign_city(company), persona_key=persona, persona_words=words, config=config,
            offer=offer_values(self.app_config.offer, config.words), provider=provider, variant=variant, only=only)
        return drafts, problem or reason

    def _campaign_city(self, company: Company) -> str:
        """The town the campaign is for. A company next door is told about the start there as well."""
        with self.sessions("simulation" if company.is_simulated else "real")() as session:
            campaign = session.get(Campaign, company.campaign_id)
            return campaign.city if campaign else company.city

    def _persona(self, persona: str | None, facts: Sequence[CompanyFact]) -> str:
        if persona is not None and persona not in self.config.personas:
            raise InvalidRequestError(f"Unknown persona '{persona}'")
        return persona or suggested_persona(facts, self.config)

    def generate(self, space: Space, company_id: int, persona: str | None = None, *, language: str | None = None, use_ai: bool = True, replace: bool = False,
                 own_texts: Mapping[str, str] | None = None, proposed: bool = False) -> dict[str, Any]:
        """Writes or replaces the email and the LinkedIn sequence of a company for one persona in one language. Other languages stay as they are."""
        sessions, config = self.sessions(space), self.language(language)
        with self._writing:
            with sessions() as session:
                company = get_company(session, company_id)
                self._own_space(company, space)
                facts = self._current(session, company, config, proposed)
                persona = self._persona(persona, facts)
                config = _with_texts(config, persona, own_texts)
                known = self._sequences(session, company_id, persona, config.language)
                messages = [m for s in known.values() for m in s.messages]
                kept = [m for m in messages if m.status == OutreachMessageStatus.APPROVED or _note(_version(m)).get("edited")]
                if kept and not replace:
                    raise ConflictError("These drafts were approved or edited. Confirm that they may be replaced")
                # New texts start with the strongest fact again; writing the same texts again leads with another one.
                variant = max((_note(_version(m)).get("variant", 0) + 1 for m in messages if _note(_version(m)).get("texts_version") == config.version), default=0)
                session.expunge_all()
            drafts, problem = self._drafts(facts, company, persona, config, use_ai=use_ai, variant=variant)
            with sessions() as session:
                company = get_company(session, company_id)
                if {f.id for f in facts} != {f.id for f in self._current(session, company, config, proposed)}:
                    raise ConflictError("The facts behind the drafts changed while they were written. Try again")
                known = self._sequences(session, company_id, persona, config.language)
                contact = contact_for(facts, persona)
                person = session.scalar(select(DecisionMaker).where(DecisionMaker.company_id == company_id, DecisionMaker.full_name == contact.words)) if contact else None
                for channel, settings in config.channels.items():
                    sequence = known.get(channel)
                    if sequence is None:
                        sequence = OutreachSequence(campaign_id=company.campaign_id, company_id=company_id, persona_key=persona, channel=channel, name=f"{settings.label}: {company.name}"[:200],
                                                    status=OutreachSequenceStatus.DRAFT, is_simulated=company.is_simulated)
                        session.add(sequence)
                        session.flush()
                    sequence.decision_maker_id = person.id if person else None
                    mine = [d for d in drafts if d.channel == channel]
                    old = {m.step_number: m for m in sequence.messages}
                    for number in old.keys() - {d.number for d in mine}:  # the configuration has fewer steps now
                        sequence.messages.remove(old[number])
                    days = [_note(_version(old[d.number]))["day"] if d.number in old else d.step.day for d in mine]
                    if days != sorted(set(days)):
                        days = [d.step.day for d in mine]
                    for draft, day in zip(mine, days):
                        self._store(session, sequence, old.get(draft.number), draft, facts, config, day=day, variant=variant, problem=problem, own_texts=own_texts, proposed=proposed)
                session.commit()
        return {"company_id": company_id, "persona": persona, "language": config.language, "messages": len(drafts), "by_ai": sum(d.by_ai for d in drafts), "ai_problem": problem}

    def regenerate(self, space: Space, message_id: int, version: int, *, use_ai: bool = True) -> dict[str, Any]:
        """One step again, with other facts first if there are any."""
        sessions = self.sessions(space)
        with self._writing:
            with sessions() as session:
                message = self._message(session, message_id, version)
                config = self._of(message)
                company, persona, only = message.sequence.company, message.sequence.persona_key, (message.channel, message.step_number)
                note = _note(_version(message))
                proposed = bool(note.get("proposed"))
                facts = self._current(session, company, config, proposed)
                own_texts = note.get("own_texts")
                config = _with_texts(config, persona, own_texts)
                variant = int(note.get("variant", 0)) + 1
                if message.step_number > len(config.channels[message.channel].steps):
                    raise ConflictError("The configuration has no such step any more. Write the sequences again")
                session.expunge_all()
            drafts, problem = self._drafts(facts, company, persona, config, use_ai=use_ai, variant=variant, only=only)
            with sessions() as session:
                message = self._message(session, message_id, version)
                if {f.id for f in facts} != {f.id for f in self._current(session, message.sequence.company, config, proposed)}:
                    raise ConflictError("The facts behind the draft changed while it was written. Try again")
                self._store(session, message.sequence, message, drafts[0], facts, config, day=note["day"], variant=variant, problem=problem, own_texts=own_texts, proposed=proposed)
                session.commit()
        return {"message_id": message_id, "by_ai": drafts[0].by_ai, "ai_problem": problem}

    def _store(self, session: Session, sequence: OutreachSequence, message: OutreachMessage | None, draft: Draft, facts: Sequence[CompanyFact], config: OutreachConfig, *, day: int,
               variant: int, problem: str | None, own_texts: Mapping[str, str] | None = None, proposed: bool = False) -> None:
        if message is None:
            message = OutreachMessage(sequence=sequence, step_number=draft.number, channel=draft.channel, body="", language=config.language, is_simulated=sequence.is_simulated)
            session.add(message)
        message.subject, message.body, message.status = draft.subject, draft.body, OutreachMessageStatus.PENDING_APPROVAL
        used = {i for s in draft.sentences for i in s["facts"]}
        self._new_version(session, message, {
            "purpose": draft.step.purpose, "label": draft.step.label, "day": day, "variant": variant, "sentences": draft.sentences, "facts": {f.id: f.as_dict() for f in facts if f.id in used},
            "generator": "ai" if draft.by_ai else "template", "ai_problem": problem, "problems": draft.problems, "texts_version": config.version} | ({"own_texts": dict(own_texts)} if own_texts else {}) | ({"proposed": True} if proposed else {}), "Written again")

    def _new_version(self, session: Session, message: OutreachMessage, note: Note, reason: str) -> None:
        for row in message.approvals:
            if row.status in (ApprovalStatus.PENDING, ApprovalStatus.APPROVED, ApprovalStatus.REJECTED):
                old = _note(row) | {"was": row.status.value, "ended": reason, "ended_at": utc_now().isoformat(), "ended_by": approver()}
                row.status = SUPERSEDED
                _write_note(row, old)
        session.flush()
        row = HumanApproval(entity_type=ENTITY, entity_id=message.id, message=message, status=ApprovalStatus.PENDING)
        _write_note(row, note | {"subject": message.subject, "body": message.body, "written_at": utc_now().isoformat()})
        session.add(row)

    # -------------------------------------------------------------- what a person does
    def edit(self, space: Space, message_id: int, version: int, subject: str | None, body: str) -> dict[str, Any]:
        """A changed text needs a new approval. Sentences that were left as they are keep their facts, new ones have none."""
        with self.sessions(space)() as session:
            message = self._message(session, message_id, version)
            subject, body = " ".join((subject or "").split()) or None, "\n".join(line.rstrip() for line in body.replace("\r\n", "\n").strip().split("\n"))
            limit = self._step(message).max_chars
            if not body:
                raise InvalidRequestError("The message is empty")
            if len(body) > limit:
                raise InvalidRequestError(f"The message has {len(body)} characters. This step allows {limit}")
            if message.channel == "email" and (not subject or len(subject) > 300):
                raise InvalidRequestError("An email needs a subject of up to 300 characters")
            if message.channel != "email":
                subject = None
            if (subject, body) == (message.subject, message.body):
                return {"message_id": message_id, "changed": False}
            note = _note(_version(message))
            rest, sentences = body, []
            for s in note["sentences"]:
                before, found, after = rest.partition(str(s["text"]))
                if found:
                    sentences += [_by_person(before), s]
                    rest = after
            sentences = [s for s in (*sentences, _by_person(rest)) if s]
            used = {i for s in sentences for i in s["facts"]}
            message.subject, message.body, message.status = subject, body, OutreachMessageStatus.PENDING_APPROVAL
            self._new_version(session, message, {k: note[k] for k in ("purpose", "label", "day", "variant", "generator", "texts_version", "own_texts", "proposed") if k in note} | {
                "sentences": sentences, "facts": {k: v for k, v in note["facts"].items() if k in used}, "edited": approver(), "problems": [], "ai_problem": None}, "Edited")
            session.commit()
        return {"message_id": message_id, "changed": True}

    def decide(self, space: Space, message_id: int, version: int, *, approve: bool, reason: str = "") -> dict[str, Any]:
        """Agrees with exactly the text a person saw. It is still a draft: this application cannot send anything."""
        with self.sessions(space)() as session:
            message = self._message(session, message_id, version)
            row = _version(message)
            wanted = ApprovalStatus.APPROVED if approve else ApprovalStatus.REJECTED
            if approve and (gone := self._withdrawn(session, message.sequence.company, row)):
                raise ConflictError(f"A fact behind this message was withdrawn or has changed: {', '.join(gone)}. Write the step again or edit it")
            if row.status != wanted:
                row.status, row.reviewed_by, row.decided_at = wanted, approver(), utc_now()
                _write_note(row, _note(row) | {"reason": reason.strip() or None})
                message.status = OutreachMessageStatus.APPROVED if approve else OutreachMessageStatus.REJECTED
                session.commit()
        return {"message_id": message_id, "status": wanted.value, "sent": False}

    def set_days(self, space: Space, sequence_id: int, days: Sequence[int]) -> dict[str, Any]:
        """The timing of a sequence. It does not change a text, so approvals stay."""
        with self.sessions(space)() as session:
            sequence = session.get(OutreachSequence, sequence_id)
            if sequence is None:
                raise NotFoundError(f"Sequence {sequence_id} not found")
            if len(days) != len(sequence.messages) or list(days) != sorted(set(days)) or days[0] < 0 or days[-1] > self.config.max_day:
                raise InvalidRequestError(f"Give one day for each of the {len(sequence.messages)} steps, each later than the one before, from 0 to {self.config.max_day}")
            for message, day in zip(sequence.messages, days):
                row = _version(message)
                note = _note(row)
                if note["day"] != day:
                    note["days"] = [*note.get("days", ()), {"from": note["day"], "to": day, "by": approver(), "at": utc_now().isoformat()}]
                    note["day"] = day
                    _write_note(row, note)
            session.commit()
        return {"sequence_id": sequence_id, "days": list(days)}

    # -------------------------------------------------------------- reading
    @staticmethod
    def _own_space(company: Company, space: Space) -> None:
        if company.is_simulated != (space == "simulation"):
            raise ConflictError("Simulated and real companies are kept apart. This one belongs to the other list")

    @staticmethod
    def _sequences(session: Session, company_id: int, persona: str, language: str) -> dict[str, OutreachSequence]:
        """A sequence has one language, that of its messages."""
        rows = session.scalars(select(OutreachSequence).where(
            OutreachSequence.company_id == company_id, OutreachSequence.persona_key == persona, OutreachSequence.messages.any(OutreachMessage.language == language)).order_by(OutreachSequence.id))
        return {s.channel: s for s in rows}

    def _message(self, session: Session, message_id: int, version: int) -> OutreachMessage:
        message = session.get(OutreachMessage, message_id)
        if message is None:
            raise NotFoundError(f"Message {message_id} not found")
        if _version(message).id != version:
            raise ConflictError("This message was changed in the meantime. Reload the page and read the new text first")
        return message

    def _step(self, message: OutreachMessage) -> Step:
        steps = self.config.channels[message.channel].steps
        return steps[min(message.step_number, len(steps)) - 1]

    def _withdrawn(self, session: Session, company: Company, row: HumanApproval, now: Iterable[CompanyFact] | None = None) -> list[str]:
        """Facts this version still uses although they are not accepted any more, or say something else now."""
        note = _note(row)
        if now is None or note.get("proposed") and not any(f.id.startswith("p:") for f in now):
            now = self._current(session, company, self._of(row.message), bool(note.get("proposed")))
        current = {f.id: f.words for f in now}
        used = {i for s in note["sentences"] for i in s["facts"]}
        return [f["shown"] for i, f in note["facts"].items() if i in used and current.get(i) != f["words"]]

    def _shown(self, session: Session, message: OutreachMessage, facts: Sequence[CompanyFact]) -> dict[str, Any]:
        row = _version(message)
        note, step = _note(row), self._step(message)
        gone = self._withdrawn(session, message.sequence.company, row, facts)
        status = message.status.value
        if gone and status == "approved":
            status = "withdrawn"  # nobody agreed with this text as it stands today
        order = list(note["facts"])
        return {
            "id": message.id, "version": row.id, "step": message.step_number, "channel": message.channel, "label": note["label"], "purpose": note["purpose"], "day": note["day"],
            "subject": message.subject, "body": message.body, "status": status, "limit": step.max_chars, "generator": note["generator"], "edited": note.get("edited"),
            "own_texts": bool(note.get("own_texts")), "written_at": note.get("written_at"),
            "sentences": [s | {"marks": [order.index(i) + 1 for i in s["facts"] if i in order]} for s in note["sentences"]],
            "facts": [note["facts"][i] | {"mark": n, "gone": note["facts"][i]["shown"] in gone} for n, i in enumerate(order, start=1)], "withdrawn": gone,
            "problems": note.get("problems") or [], "ai_problem": note.get("ai_problem"), "by": row.reviewed_by, "at": row.decided_at, "reason": note.get("reason"),
            "versions": [self._earlier(a) for a in sorted(message.approvals, key=lambda a: -a.id)[1:]],
        }

    @staticmethod
    def _earlier(row: HumanApproval) -> dict[str, Any]:
        note = _note(row)
        return {"subject": note.get("subject"), "body": note.get("body"), "was": note.get("was"), "ended": note.get("ended"), "ended_at": note.get("ended_at"), "ended_by": note.get("ended_by"),
                "reviewed_by": row.reviewed_by}

    def company(self, space: Space, company_id: int, persona: str | None = None, language: str | None = None) -> dict[str, Any]:
        """Everything about the drafts of one company for one persona in one language."""
        config = self.language(language)
        with self.sessions(space)() as session:
            company = get_company(session, company_id)
            self._own_space(company, space)
            written = list(session.scalars(select(OutreachSequence).where(OutreachSequence.company_id == company_id).order_by(OutreachSequence.id.desc())))
            in_language = {code: [s for s in written if any(m.language == code for m in s.messages)] for code in self.configs}
            written = in_language[config.language]
            facts = self._current(session, company, config, any(_note(_version(m)).get("proposed") for q in written for m in q.messages))
            suggested = suggested_persona(facts, self.config)
            if persona is None:
                persona = suggested if any(s.persona_key == suggested for s in written) or not written else written[0].persona_key
            persona, contact = self._persona(persona, facts), contact_for(facts, persona)
            titles = {p.key: p.title_en for p in self.app_config.personas.personas}
            known = self._sequences(session, company_id, persona, config.language)
            return {
                "id": company.id, "name": company.name, "city": company.city, "simulated": company.is_simulated, "persona": persona, "suggested": suggested,
                "language": config.language, "language_name": config.language_name, "subject_word": config.words.subject,
                "languages": [{"key": k, "name": c.language_name, "written": any(s.persona_key == persona for s in in_language[k])} for k, c in self.configs.items()],
                "personas": [{"key": k, "title": titles[k], "cares_about": self.config.personas[k].cares_about, "written": any(s.persona_key == k for s in written)} for k in titles],
                "contact": contact.as_dict() if contact else None, "facts": [f.as_dict() for f in facts],
                "sequences": [{"id": s.id, "channel": c, "label": self.config.channels[c].label, "messages": [self._shown(session, m, facts) for m in s.messages]}
                              for c in self.config.channels if (s := known.get(c))],
            }

    def companies(self, space: Space, extra: int | None = None, language: str | None = None, city: str | None = None) -> dict[str, Any]:
        """The Top 10 in their order, then companies a person picked or wrote drafts for. The list is never filled up.
        With a language, only the drafts in this language are counted."""
        if language is not None:
            language = self.language(language).language
        top: list[Mapping[str, Any]] = []
        problem = None
        if space == "real":
            try:
                top = list((self._research.ranking(city=city) if city else self._research.ranking())["top"])
            except GrowthOSError as exc:
                problem = exc.message
        with self.sessions(space)() as session:
            messages: dict[int, list[OutreachMessage]] = {}
            for message in session.scalars(select(OutreachMessage).join(OutreachSequence)):
                messages.setdefault(message.sequence.company_id, []).append(message)
            ranks = {int(e["company_id"]): e for e in top}
            simulated = list(session.scalars(select(Company.id).where(Company.is_simulated.is_(True)).order_by(Company.id))) if space == "simulation" else []
            more = set(messages) | ({extra} if extra else set())
            ids = list(dict.fromkeys([*ranks, *simulated, *sorted(more)]))
            rows = {c.id: c for c in session.scalars(select(Company).where(Company.id.in_(ids)))}
            if city and space == "real":  # drafts of another city stay stored, they are only not listed here
                elsewhere = set(session.scalars(select(Company.id).join(Campaign, Company.campaign_id == Campaign.id).where(Company.id.in_(ids), Campaign.city != city)))
                ids = [i for i in ids if i not in elsewhere or i == extra]
            out, accepted = [], 0
            for i in ids:
                company = rows.get(i)
                if company is None or company.is_simulated != (space == "simulation"):
                    continue
                facts = {code: company_facts(session, company, config) for code, config in self.configs.items()}
                mine = [m for m in messages.get(i, []) if language in (None, m.language)]
                specific = sum(f.kind not in ("location", "decision_maker") for f in facts[self.config.language])
                if i in ranks and company.pipeline_stage not in (PipelineStage.DISCOVERED, PipelineStage.ENRICHED):
                    accepted += 1
                used = [f for m in mine for n in [_note(_version(m))] for k, f in n.get("facts", {}).items() if f["kind"] not in ("location", "decision_maker")]
                out.append({"personalised": bool(used), "unconfirmed": any(str(f["id"]).startswith("p:") for f in used), "specific": specific, "id": i, "name": company.name, "city": company.city, "simulated": company.is_simulated, "rank": ranks[i]["rank"] if i in ranks else None,
                            "fit": None if space == "simulation" else ranks[i]["state_label"] if i in ranks else NOT_TOP,
                            "facts": len(facts[self.config.language]), "messages": len(mine), "languages": sorted({m.language for m in messages.get(i, [])}),
                            "approved": sum(m.status == OutreachMessageStatus.APPROVED and not self._withdrawn(session, company, _version(m), facts.get(m.language)) for m in mine)})
        return {"companies": out, "top": len(ranks), "accepted": accepted, "problem": problem}

    def superseded(self, space: Space, company_id: int) -> set[int]:
        """Sequences a newer set for another persona has replaced. A set a person approved or edited is never one."""
        with self.sessions(space)() as session:
            sets: dict[str, list[OutreachSequence]] = {}
            for sequence in session.scalars(select(OutreachSequence).where(OutreachSequence.company_id == company_id)):
                if sequence.messages:
                    sets.setdefault(sequence.persona_key, []).append(sequence)
            if len(sets) < 2:
                return set()
            current = max(sets, key=lambda p: max((m.updated_at, m.id) for s in sets[p] for m in s.messages))
            return {s.id for persona, group in sets.items() if persona != current for s in group
                    if not any(m.status == OutreachMessageStatus.APPROVED or _note(_version(m)).get("edited") for m in s.messages)}

    def exportable(self, space: Space, company_id: int | None = None) -> list[dict[str, Any]]:
        """Every draft of one list with the company it belongs to, in the order of the page."""
        rows = []
        for entry in self.companies(space, company_id)["companies"]:
            if company_id is not None and entry["id"] != company_id:
                continue
            replaced = self.superseded(space, entry["id"])
            with self.sessions(space)() as session:
                pairs = list(dict.fromkeys((q.persona_key, q.messages[0].language) for q in session.scalars(
                    select(OutreachSequence).where(OutreachSequence.company_id == entry["id"]).order_by(OutreachSequence.id)) if q.messages and q.id not in replaced))
            rows += [entry | {"detail": self.company(space, entry["id"], persona, language)} for persona, language in pairs if language in self.configs]
        return rows

    def simulated_count(self) -> int:
        return len(simulated_companies(self.settings))


def _by_person(text: str) -> dict[str, Any] | None:
    return {"text": text.strip(), "kind": "person", "facts": [], "by": "person"} if text.strip() else None
