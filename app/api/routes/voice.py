"""The simulated call. Same protection as the research routes: own address, own origin, JSON only."""

from __future__ import annotations

import base64
import binascii
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Path, Request, Response
from fastapi.responses import FileResponse
from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.api.origin import require_own_origin
from app.core.errors import InvalidRequestError
from app.modules.crm.words import note_words
from app.modules.voice.service import VoiceService

router = APIRouter(prefix="/voice", tags=["voice"], dependencies=[Depends(require_own_origin)])
Id = Annotated[int, Path(ge=1, lt=2**63)]


def _service(request: Request) -> VoiceService:
    return request.app.state.voice


Voice = Annotated[VoiceService, Depends(_service)]


class StartRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    company_id: int = Field(ge=1, lt=2**63)
    language: Literal["de", "en"] = "de"
    record: bool = Field(default=False, description="The consent to record, given before the call. Never assumed")


class TurnRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    text: str | None = Field(default=None, max_length=1000)
    audio: str | None = Field(default=None, max_length=8_000_000, description="The recording of the browser, base64")

    @model_validator(mode="after")
    def _one(self) -> TurnRequest:
        if (self.text is None) == (self.audio is None):
            raise ValueError("send either text or audio")
        return self


@router.post("/calls")
def start_call(body: StartRequest, voice: Voice) -> dict[str, Any]:
    return voice.start(body.company_id, body.language, record=body.record)


@router.post("/calls/{call_id}/turns")
def take_turn(call_id: Id, body: TurnRequest, voice: Voice) -> dict[str, Any]:
    if body.audio is None:
        return voice.turn(call_id, text=body.text or "")
    try:
        audio = base64.b64decode(body.audio, validate=True)
    except binascii.Error as exc:
        raise InvalidRequestError("This recording cannot be read") from exc
    return voice.turn(call_id, audio=audio)


@router.post("/calls/{call_id}/end")
def end_call(call_id: Id, voice: Voice) -> dict[str, Any]:
    return voice.end(call_id)


@router.get("/calls/{call_id}")
def call_status(call_id: Id, voice: Voice) -> dict[str, Any]:
    data = voice.status(call_id)
    return data | {"summary": note_words(data["summary"])}  # stored in English, shown in the interface language


@router.get("/calls/{call_id}/recording.wav")
def recording(call_id: Id, voice: Voice) -> FileResponse:
    path = voice.recording(call_id)
    return FileResponse(path, media_type="audio/wav", filename=path.name, content_disposition_type="inline", headers={"Cache-Control": "no-store"})


@router.get("/calls/{call_id}/speech/{number}.wav")
def speech(call_id: Id, number: Id, voice: Voice) -> Response:
    return Response(voice.audio(call_id, number), media_type="audio/wav", headers={"Cache-Control": "no-store"})
