from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse, Response

from .decision import DecisionRequestError
from .decision_journal import DecisionConfirmation, DecisionGrantInput
from .decision_profile import DecisionProfileEdit
from .live_decision import QUESTIONS, LiveDecisions, LiveQuestionInput


router = APIRouter(prefix="/api")


def get_live_debug(request: Request, view: Literal["player", "authoritative"] = "player") -> LiveDecisions:
    if view != "authoritative":
        raise DecisionRequestError("Không tìm thấy dữ liệu Decision.", 404, "scope_missing")
    return request.app.state.live_decisions


LiveDebug = Annotated[LiveDecisions, Depends(get_live_debug)]


@router.get("/decision-inference")
async def decision_inference(service: LiveDebug):
    return service.configuration()


@router.put("/decision-inference")
async def save_decision_inference(profile: DecisionProfileEdit, service: LiveDebug):
    return service.save_profile(profile)


@router.get("/decision-grant")
async def decision_grant(service: LiveDebug):
    profile = service.profiles.load()
    return service.journal.grant(profile.revision if profile else None)


@router.post("/decision-grant", status_code=201)
async def create_decision_grant(grant: DecisionGrantInput, service: LiveDebug):
    return service.issue_grant(grant)


@router.delete("/decision-grant/{grant_id}", status_code=204, response_class=Response)
async def revoke_decision_grant(grant_id: UUID, service: LiveDebug) -> Response:
    service.revoke(str(grant_id))
    return Response(status_code=204)


@router.get("/decision-questions")
async def decision_questions(_service: LiveDebug):
    return [{**entry.model_dump(), "question_version": 1} for entry in QUESTIONS.values()]


@router.post("/sessions/{session_id}/rounds/{round_id}/live-decision-preview")
async def live_preview(session_id: UUID, round_id: UUID, selection: LiveQuestionInput, service: LiveDebug):
    return await service.preview(str(session_id), str(round_id), selection)


@router.post("/sessions/{session_id}/rounds/{round_id}/live-decisions")
async def live_confirmation(session_id: UUID, round_id: UUID, confirmation: DecisionConfirmation, service: LiveDebug):
    result = await service.confirm(str(session_id), str(round_id), confirmation)
    return JSONResponse(result, status_code=202 if result.get("status") == "pending" else 200)
