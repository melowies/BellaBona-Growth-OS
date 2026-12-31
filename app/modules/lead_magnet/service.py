"""An enquiry from the calculator becomes an inbound lead with a CRM entry and a task, without a click.

The preview in this application and the later import from the public page use the same function.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.errors import ConflictError, InvalidRequestError
from app.db.models import Campaign, Company, FollowUpTask, InboundLead
from app.db.models.company import company_dedupe_key
from app.modules.companies.service import create_company
from app.modules.crm.service import record_enquiry

SOURCE = "calculator"
CITY = "Unknown"
# Its own key: a test entry must never take the place of a company that discovery finds later.
TEST_CITY = "Unknown (test)"


@dataclass(frozen=True)
class Enquiry:
    external_id: str  # the id of the entry in the form, made by the page
    name: str
    company: str
    email: str
    employees: int
    consent: bool
    calculation: str = ""


@dataclass(frozen=True)
class Intake:
    lead: InboundLead
    task: FollowUpTask | None  # None if this enquiry was stored before
    created: bool  # False if this enquiry was stored before


def take_enquiry(session: Session, campaign: Campaign, enquiry: Enquiry, *, is_simulated: bool) -> Intake:
    """Stores lead, company, CRM entry and task together. The caller commits, so all of it is stored or nothing."""
    if not enquiry.consent:
        raise InvalidRequestError("An enquiry needs consent")
    external_id = f"{SOURCE}:{enquiry.external_id}"
    lead = session.scalar(select(InboundLead).where(InboundLead.external_id == external_id))
    if lead is not None:
        if lead.is_simulated != is_simulated:
            raise ConflictError(f"The enquiry {external_id} already belongs to another record")
        return Intake(lead, None, False)
    company = _company(session, campaign, enquiry.company, is_simulated)
    lead = InboundLead(
        company_name=enquiry.company, contact_name=enquiry.name, email=enquiry.email, city=company.city, employees_estimate=enquiry.employees,
        message=enquiry.calculation or None, source=SOURCE, consent_given=True, is_simulated=is_simulated, company_id=company.id, external_id=external_id)
    session.add(lead)
    # Headcount is what the person typed. It stays in the note and does not become a researched fact of the company.
    note = "\n".join(filter(None, (
        "Enquiry from the lunch benefit calculator.", f"Contact: {enquiry.name}, {enquiry.email}", f"Employees, own statement: {enquiry.employees}",
        enquiry.calculation and f"Calculated: {enquiry.calculation}")))
    result = record_enquiry(session, company.id, is_simulated=is_simulated, note=note, external_id=external_id)
    return Intake(lead, result.task, True)


def _company(session: Session, campaign: Campaign, name: str, is_simulated: bool) -> Company:
    """The known company of this name, if there is exactly one. Otherwise a record of its own, never a guess."""
    city = TEST_CITY if is_simulated else CITY
    own = session.scalar(select(Company).where(Company.campaign_id == campaign.id, Company.dedupe_key == company_dedupe_key(name, city)))
    if own is not None and own.is_simulated == is_simulated:
        return own
    known = session.scalars(
        select(Company).where(Company.campaign_id == campaign.id, func.lower(Company.name) == name.lower(), Company.is_simulated.is_(is_simulated)).limit(2)).all()
    if len(known) == 1:
        return known[0]
    company = create_company(session, campaign_id=campaign.id, name=name, industry="unknown", city=city, simulation_mode=is_simulated)
    company.discovery_source = SOURCE
    return company


def recent_leads(session: Session, limit: int = 50) -> Sequence[InboundLead]:
    return session.scalars(select(InboundLead).where(InboundLead.source == SOURCE).order_by(InboundLead.id.desc()).limit(limit)).all()
