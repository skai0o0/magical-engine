from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse, Response

from .decision import DecisionRequestError
from .decision_journal import DecisionConfirmation, DecisionGrantInput
from .decision_profile import DecisionProfileEdit
from .live_decision import QUESTIONS, LiveDecisions, LiveQuestionInput
from .native_decision import NativeDecisions, NativeGrantInput, NativeProfileEdit, NativeSelection
from .scheduler import Scheduler


router = APIRouter(prefix="/api")


async def get_live_debug(request: Request, view: Literal["player", "authoritative"] = "player") -> LiveDecisions:
    if view != "authoritative":
        raise DecisionRequestError("Không tìm thấy dữ liệu Decision.", 404, "scope_missing")
    return request.app.state.live_decisions


LiveDebug = Annotated[LiveDecisions, Depends(get_live_debug)]


async def get_native_debug(request: Request, _live: LiveDebug) -> NativeDecisions:
    return request.app.state.native_decisions


NativeDebug = Annotated[NativeDecisions, Depends(get_native_debug)]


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


@router.get("/decision-native-inference")
async def native_configuration(service: NativeDebug):
    return service.configuration()


@router.put("/decision-native-inference")
async def save_native_configuration(profile: NativeProfileEdit, service: NativeDebug):
    return service.save_profile(profile)


@router.post("/decision-native-grant", status_code=201)
async def issue_native_grant(grant: NativeGrantInput, service: NativeDebug):
    return service.issue_grant(grant)


@router.delete("/decision-native-grant/{grant_id}", status_code=204, response_class=Response)
async def revoke_native_grant(grant_id: UUID, service: NativeDebug):
    service.revoke(str(grant_id))
    return Response(status_code=204)


@router.post("/sessions/{session_id}/rounds/{round_id}/native-decision-preview")
async def native_preview(session_id: UUID, round_id: UUID, selection: NativeSelection, service: NativeDebug):
    return service.preview(str(session_id), str(round_id), selection)


@router.post("/sessions/{session_id}/rounds/{round_id}/native-decisions")
async def native_confirmation(
    session_id: UUID, round_id: UUID, confirmation: DecisionConfirmation, service: NativeDebug,
):
    result = await service.confirm(str(session_id), str(round_id), confirmation)
    return JSONResponse(result, status_code=202 if result.get("status") == "pending" else 200)


async def get_scheduler_debug(request: Request, _live: LiveDebug) -> Scheduler:
    return request.app.state.scheduler


SchedulerDebug = Annotated[Scheduler, Depends(get_scheduler_debug)]
SCHEDULER_PATH = "/sessions/{session_id}/rounds/{round_id}/events/{event_id}/scheduler"


@router.get(SCHEDULER_PATH)
async def scheduler_inspect(session_id: UUID, round_id: UUID, event_id: UUID, service: SchedulerDebug):
    return service.inspect((str(session_id), str(round_id), str(event_id)))


@router.post(SCHEDULER_PATH + "/preview")
async def scheduler_preview(session_id: UUID, round_id: UUID, event_id: UUID, service: SchedulerDebug):
    return service.preview((str(session_id), str(round_id), str(event_id)))


@router.post(SCHEDULER_PATH + "/confirm")
async def scheduler_confirm(
    session_id: UUID, round_id: UUID, event_id: UUID, confirmation: DecisionConfirmation, service: SchedulerDebug,
):
    return await service.confirm((str(session_id), str(round_id), str(event_id)), confirmation)
