from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request, Response
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt

from app.api.origin import require_own_origin
from app.research.service import ResearchService

router = APIRouter(prefix="/research", tags=["research"], dependencies=[Depends(require_own_origin)])
# SQLite cannot compare larger numbers.
Id = Annotated[int, Field(ge=1, le=2**63 - 1)]


def get_research(request: Request) -> ResearchService:
    return request.app.state.research


Research = Annotated[ResearchService, Depends(get_research)]


class JobOptions(BaseModel):
    """No options exist yet. An unknown one is refused instead of being ignored."""

    model_config = ConfigDict(extra="forbid")


class JobRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    company_ids: list[Annotated[StrictInt, Field(ge=1, le=2**63 - 1)]] = Field(max_length=10_000)
    options: JobOptions = JobOptions()


class CityRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    city: str = Field(min_length=1, max_length=120)
    count: Annotated[StrictInt, Field(ge=1, le=10_000)]
    search: StrictBool = False  # look for new companies first, which saves them to the live records


@router.get("/status")
def status(research: Research) -> dict[str, Any]:
    return research.status()


@router.get("/jobs")
def list_jobs(research: Research) -> dict[str, Any]:
    return {"items": research.jobs()}


@router.post("/jobs", status_code=201)
def start_job(body: JobRequest, research: Research) -> dict[str, Any]:
    return research.start(body.company_ids, body.options.model_dump())


@router.post("/city", status_code=201)
def start_city(body: CityRequest, research: Research) -> dict[str, Any]:
    """Research the next companies of a configured city that were never researched, optionally after a search for new ones."""
    return research.start_city(body.city, body.count, search=body.search)


@router.get("/jobs/{job_id}")
def get_job(job_id: Id, research: Research) -> dict[str, Any]:
    return research.job(job_id)


@router.post("/jobs/{job_id}/pause")
def pause_job(job_id: Id, research: Research) -> dict[str, Any]:
    return research.pause(job_id)


@router.post("/jobs/{job_id}/resume")
def resume_job(job_id: Id, research: Research) -> dict[str, Any]:
    return research.resume(job_id)


@router.post("/jobs/{job_id}/cancel")
def cancel_job(job_id: Id, research: Research) -> dict[str, Any]:
    return research.cancel(job_id)


@router.post("/jobs/{job_id}/companies/{company_id}/retry")
def retry_company(job_id: Id, company_id: Id, research: Research) -> dict[str, Any]:
    return research.retry(job_id, company_id)


@router.get("/ranking")
def ranking(research: Research, city: str | None = None) -> dict[str, Any]:
    """Proposed Top 10 and the companies worth researching next, always for today. With `city`, of that campaign only."""
    return research.ranking(city=city)


@router.post("/ranking/recalculate")
def recalculate_ranking(research: Research) -> dict[str, Any]:
    """Calculate every score again, for example after a company record was corrected."""
    return research.ranking(recalculate=True)


@router.get("/export.csv")
def export(research: Research, city: str | None = None) -> Response:
    """Every researched company with its proposed results, ranked ones first. Nothing in it is confirmed by a person unless it says so."""
    name, body = research.export(city)
    if city and city.isascii() and city.replace("-", "").isalnum():
        name = f"{city}-{name}"
    return Response(body.encode("utf-8"), media_type="text/csv; charset=utf-8", headers={"Content-Disposition": f'attachment; filename="{name}"', "Cache-Control": "no-store"})


@router.get("/companies/{company_id}/score")
def company_score(company_id: Id, research: Research) -> dict[str, Any]:
    """`score` is null if the company was never researched: that is not the same as zero points."""
    return {"company_id": company_id, "score": research.score(company_id)}
