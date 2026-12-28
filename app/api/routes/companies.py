from __future__ import annotations

from fastapi import APIRouter, Depends, status
from sqlalchemy.orm import Session

from app.api.deps import get_db, get_settings_dep
from app.api.schemas import (
    CompanyCreate,
    CompanyDetail,
    CompanyRead,
    EvidenceCreate,
    EvidenceRead,
)
from app.db.models.enums import PipelineStage
from app.modules.companies import service
from app.modules.qualification.service import evaluate_company
from app.settings import Settings

router = APIRouter(tags=["companies"])


def _detail(session: Session, company) -> CompanyDetail:
    detail = CompanyDetail.model_validate(company)
    detail.qualification = evaluate_company(session, company, company.campaign).as_dict()
    return detail


@router.post("/companies", response_model=CompanyDetail, status_code=status.HTTP_201_CREATED)
def create_company(
    payload: CompanyCreate,
    session: Session = Depends(get_db),
    settings: Settings = Depends(get_settings_dep),
) -> CompanyDetail:
    company = service.create_company(
        session, simulation_mode=settings.simulation_mode, **payload.model_dump()
    )
    session.commit()  # get_db commits only after the response is sent
    return _detail(session, company)


@router.get("/companies", response_model=list[CompanyRead])
def list_companies(
    campaign_id: int | None = None,
    stage: PipelineStage | None = None,
    session: Session = Depends(get_db),
) -> object:
    return service.list_companies(session, campaign_id=campaign_id, stage=stage)


@router.get("/companies/{company_id}", response_model=CompanyDetail)
def get_company(company_id: int, session: Session = Depends(get_db)) -> CompanyDetail:
    return _detail(session, service.get_company(session, company_id))


@router.post(
    "/companies/{company_id}/evidence",
    response_model=EvidenceRead,
    status_code=status.HTTP_201_CREATED,
    tags=["evidence"],
)
def create_evidence(
    company_id: int, payload: EvidenceCreate, session: Session = Depends(get_db)
) -> object:
    evidence = service.add_evidence(session, company_id, **payload.model_dump())
    session.commit()  # get_db commits only after the response is sent
    return evidence


@router.get(
    "/companies/{company_id}/evidence", response_model=list[EvidenceRead], tags=["evidence"]
)
def list_evidence(company_id: int, session: Session = Depends(get_db)) -> object:
    return service.list_evidence(session, company_id)


@router.get("/evidence/{evidence_id}", response_model=EvidenceRead, tags=["evidence"])
def get_evidence(evidence_id: int, session: Session = Depends(get_db)) -> object:
    return service.get_evidence(session, evidence_id)
