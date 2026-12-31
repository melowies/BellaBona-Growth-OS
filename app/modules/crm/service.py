"""The only place that writes a CRM status. Voice, calculator and the CRM page call `record_status`.

The current status of a company is its newest activity with a status, read separately for genuine and simulated entries.
So a simulated entry can neither replace a genuine one nor reach the qualification rules.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import func, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, joinedload

from app.core.errors import ConflictError, InvalidRequestError, NotFoundError
from app.db.base import utc_now
from app.db.models import AppointmentType, Company, CrmActivity, CrmStatus, FollowUpTask, FollowUpTaskStatus
from app.modules.crm.clock import due_in, from_berlin
from app.modules.qualification.service import INTEREST_ACTIVITY_TYPE, INTEREST_WITHDRAWN_ACTIVITY_TYPE, apply_qualification

STATUS_ACTIVITY_TYPE = "crm_status"
ENQUIRY_ACTIVITY_TYPE = "crm_enquiry"
# From here on a new enquiry is one more task. It must not set the company back or cancel what is agreed.
IN_CONTACT = frozenset({CrmStatus.CONTACTED, CrmStatus.CALLBACK, CrmStatus.INTERESTED, CrmStatus.APPOINTMENT_BOOKED})
OPEN_TASKS = (FollowUpTaskStatus.OPEN, FollowUpTaskStatus.IN_PROGRESS)
NOTE_LIMIT = 5000

STATUS_LABELS: dict[str, str] = {
    CrmStatus.NEW_ENQUIRY: "New enquiry",
    CrmStatus.CONTACTED: "Contacted",
    CrmStatus.CALLBACK: "Callback agreed",
    CrmStatus.INTERESTED: "Interested",
    CrmStatus.APPOINTMENT_BOOKED: "Appointment booked",
    CrmStatus.NOT_INTERESTED: "Not interested",
}
APPOINTMENT_LABELS: dict[str, str] = {AppointmentType.DEMO: "Demo", AppointmentType.TASTING: "Tasting"}
# What happens next and in how many days, unless the caller says otherwise.
NEXT_STEPS: dict[str, tuple[str, int]] = {
    CrmStatus.NEW_ENQUIRY: ("Answer the enquiry", 1),
    CrmStatus.CONTACTED: ("Follow up on the first contact", 4),
    CrmStatus.CALLBACK: ("Call back", 2),
    CrmStatus.INTERESTED: ("Offer a demo or a tasting", 1),
    CrmStatus.APPOINTMENT_BOOKED: ("Prepare the {appointment}", 1),
    CrmStatus.NOT_INTERESTED: ("Respect the refusal: check that no further contact is planned", 1),
}


@dataclass(frozen=True)
class StatusResult:
    activity: CrmActivity
    task: FollowUpTask | None
    created: bool  # False if this event was recorded before


def record_status(
    session: Session, company_id: int, status: CrmStatus | str, *, is_simulated: bool, note: str | None = None,
    next_step: str | None = None, next_step_due_at: datetime | None = None, appointment_type: AppointmentType | str | None = None,
    appointment_at: datetime | None = None, external_id: str | None = None, now: datetime | None = None,
) -> StatusResult:
    """Writes status, next step, task and activity together. The caller commits, so all of it is stored or nothing.

    Times without a zone are German time. `external_id` names the event ("voice:12"): recording it again changes nothing.
    Genuine interest needs a note that says how it was expressed; only then the qualification of the company is updated.
    """
    now = now or utc_now()
    if external_id and (known := _recorded(session, external_id)):
        if known.activity.company_id != company_id or known.activity.is_simulated != is_simulated:
            raise ConflictError(f"The entry {external_id} already belongs to another record")
        return known
    company = session.get(Company, company_id)
    if company is None:
        raise NotFoundError(f"Company {company_id} not found")
    if company.is_simulated and not is_simulated:
        raise ConflictError("This is a simulated company. It cannot have a genuine entry")
    status = _member(CrmStatus, status, "status")
    note = (note or "").strip()[:NOTE_LIMIT] or None
    if status == CrmStatus.INTERESTED and not is_simulated and not note:
        raise InvalidRequestError("Genuine interest needs a note: who said it, when and how")
    kind, at = _appointment(status, appointment_type, appointment_at, now)
    step, due = _next_step(status, next_step, next_step_due_at, kind, at, now)

    activity = CrmActivity(
        company_id=company.id, campaign_id=company.campaign_id, activity_type=_activity_type(status, is_simulated),
        title=f"Status: {STATUS_LABELS[status]}", description=note, occurred_at=now, is_simulated=is_simulated, crm_status=status.value,
        next_step=step, next_step_due_at=due, appointment_type=kind and kind.value, appointment_at=at, external_id=external_id,
    )
    session.add(activity)
    try:
        session.flush()
    except IntegrityError as exc:
        raise ConflictError("This entry is already being saved") from exc
    # The step of the previous status is replaced. Tasks from other places stay.
    session.execute(
        update(FollowUpTask)
        .where(FollowUpTask.company_id == company.id, FollowUpTask.is_simulated.is_(is_simulated),
               FollowUpTask.activity_id.is_not(None), FollowUpTask.status.in_(OPEN_TASKS))
        .values(status=FollowUpTaskStatus.CANCELLED))
    task = FollowUpTask(company_id=company.id, title=step, due_at=due, is_simulated=is_simulated, activity_id=activity.id)
    session.add(task)
    session.flush()
    if activity.activity_type in (INTEREST_ACTIVITY_TYPE, INTEREST_WITHDRAWN_ACTIVITY_TYPE):
        apply_qualification(session, company, company.campaign)
    return StatusResult(activity, task, True)


def record_enquiry(
    session: Session, company_id: int, *, is_simulated: bool, note: str, external_id: str, now: datetime | None = None,
) -> StatusResult:
    """An enquiry that arrived by itself. A company already in contact keeps its status, its appointment and its open tasks."""
    current = session.scalar(
        select(CrmActivity.crm_status).where(
            CrmActivity.company_id == company_id, CrmActivity.crm_status.is_not(None), CrmActivity.is_simulated.is_(is_simulated))
        .order_by(CrmActivity.id.desc()).limit(1))
    if current not in IN_CONTACT or _recorded(session, external_id):
        return record_status(session, company_id, CrmStatus.NEW_ENQUIRY, is_simulated=is_simulated, note=note, external_id=external_id, now=now)
    now = now or utc_now()
    company = session.get(Company, company_id)
    step, due = _next_step(CrmStatus.NEW_ENQUIRY, None, None, None, None, now)
    activity = CrmActivity(
        company_id=company.id, campaign_id=company.campaign_id, activity_type=ENQUIRY_ACTIVITY_TYPE, title=STATUS_LABELS[CrmStatus.NEW_ENQUIRY],
        description=note.strip()[:NOTE_LIMIT], occurred_at=now, is_simulated=is_simulated, external_id=external_id)
    session.add(activity)
    session.flush()
    # Not linked to a status, so that the next status change does not cancel an enquiry nobody has answered.
    task = FollowUpTask(company_id=company.id, title=step, due_at=due, is_simulated=is_simulated)
    session.add(task)
    session.flush()
    return StatusResult(activity, task, True)


def _recorded(session: Session, external_id: str) -> StatusResult | None:
    activity = session.scalar(select(CrmActivity).where(CrmActivity.external_id == external_id))
    if activity is None:
        return None
    return StatusResult(activity, session.scalar(select(FollowUpTask).where(FollowUpTask.activity_id == activity.id)), False)


def _activity_type(status: CrmStatus, is_simulated: bool) -> str:
    if not is_simulated and status == CrmStatus.INTERESTED:
        return INTEREST_ACTIVITY_TYPE
    if not is_simulated and status == CrmStatus.NOT_INTERESTED:
        return INTEREST_WITHDRAWN_ACTIVITY_TYPE
    return STATUS_ACTIVITY_TYPE


def _member(kind, value, name: str):
    try:
        return kind(value)
    except ValueError:
        raise InvalidRequestError(f"Unknown {name} '{value}'. Expected one of: {', '.join(kind)}") from None


def _appointment(status: CrmStatus, kind, at: datetime | None, now: datetime) -> tuple[AppointmentType | None, datetime | None]:
    if status != CrmStatus.APPOINTMENT_BOOKED:
        if kind or at:
            raise InvalidRequestError("An appointment belongs to the status 'appointment_booked'")
        return None, None
    if not kind or at is None:
        raise InvalidRequestError("A booked appointment needs its type, date and time")
    at = from_berlin(at)
    if at <= now:
        raise InvalidRequestError("The appointment must be in the future")
    return _member(AppointmentType, kind, "appointment type"), at


def _next_step(status, step: str | None, due: datetime | None, kind, at: datetime | None, now: datetime) -> tuple[str, datetime]:
    default, days = NEXT_STEPS[status]
    step = (step or "").strip()[:300] or default.format(appointment=kind and kind.value)
    if due is not None:
        due = from_berlin(due)
        if due <= now:
            raise InvalidRequestError("The next step must be due in the future")
        return step, due
    if at is not None:  # prepared the day before, or at once for an appointment within a day
        return step, max(at - timedelta(days=1), now)
    return step, due_in(days, now)


def set_task_done(session: Session, task_id: int, done: bool) -> FollowUpTask:
    task = session.get(FollowUpTask, task_id)
    if task is None:
        raise NotFoundError(f"Task {task_id} not found")
    if task.status == FollowUpTaskStatus.CANCELLED:
        raise ConflictError("A newer status has replaced this task")
    if done != (task.status == FollowUpTaskStatus.COMPLETED):
        task.status = FollowUpTaskStatus.COMPLETED if done else FollowUpTaskStatus.OPEN
        task.completed_at = utc_now() if done else None
        session.flush()
    return task


def current_entries(session: Session, campaign_id: int | None, *, is_simulated: bool, status: str | None = None) -> Sequence[CrmActivity]:
    """The newest status of every company, last change first."""
    newest = (
        select(func.max(CrmActivity.id)).where(CrmActivity.crm_status.is_not(None), CrmActivity.is_simulated.is_(is_simulated))
        .group_by(CrmActivity.company_id))
    query = (
        select(CrmActivity).join(Company, Company.id == CrmActivity.company_id)
        .where(CrmActivity.id.in_(newest), Company.campaign_id == campaign_id).options(joinedload(CrmActivity.company))
        .order_by(CrmActivity.id.desc()))
    return session.scalars(query.where(CrmActivity.crm_status == status) if status else query).all()


def open_tasks(session: Session, campaign_id: int | None) -> Sequence[FollowUpTask]:
    return session.scalars(
        select(FollowUpTask).join(Company, Company.id == FollowUpTask.company_id)
        .where(Company.campaign_id == campaign_id, FollowUpTask.status.in_(OPEN_TASKS)).options(joinedload(FollowUpTask.company))
        .order_by(FollowUpTask.due_at, FollowUpTask.id)).all()


def find_companies(session: Session, campaign_id: int | None, words: str, limit: int = 20) -> Sequence[Company]:
    words = words.strip()
    if not words:
        return []
    return session.scalars(
        select(Company)
        .where(Company.campaign_id == campaign_id,
               or_(Company.name.icontains(words, autoescape=True), Company.legal_name.icontains(words, autoescape=True)))
        .order_by(func.lower(Company.name), Company.id).limit(limit)).all()
