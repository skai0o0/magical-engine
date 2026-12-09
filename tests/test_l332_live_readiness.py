import asyncio
import json
from contextlib import asynccontextmanager, closing
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import httpx
import pytest

from magical_engine.api import create_app
from magical_engine.decision_journal import DecisionConfirmation
from magical_engine.scheduler import fingerprint
from test_l332_scheduler import (
    DEBUG, DECISION_KEY, DISPOSITION, ENDPOINT, MockProvider, ROLEPLAY, ROLEPLAY_KEY, authorization,
    confirm, native_grant, preview, request, setup,
)


class MockProviderTransport(httpx.AsyncBaseTransport):
    """Exercise live authorization with a transport that can only call the mock handler."""

    def __init__(self, handler):
        self.mock = httpx.MockTransport(handler)

    async def handle_async_request(self, request):
        return await self.mock.handle_async_request(request)

    async def aclose(self):
        await self.mock.aclose()


@asynccontextmanager
async def runtime(data_dir, handler):
    app = create_app(data_dir, MockProviderTransport(handler), additional_hosts=(), permitted_origins=())
    async with app.router.lifespan_context(app), httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://localhost",
    ) as client:
        yield client, app.state


@pytest.fixture(autouse=True)
def credentials(monkeypatch):
    monkeypatch.setenv("MAGICAL_ENGINE_DECISION_API_KEY", DECISION_KEY)
    monkeypatch.setenv("MAGICAL_ENGINE_API_KEY", ROLEPLAY_KEY)
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)


def permit_for(state, scope, grant):
    pin, _ = state.scheduler.capture(scope)
    profile = pin["roleplay_profile"]
    return {
        "id": str(uuid4()), "synthetic_session_id": scope[0], "round_id": scope[1], "trigger_event_id": scope[2],
        "pin_sha256": fingerprint(pin), "native_grant_id": grant["id"],
        "native_route": pin["native_route"],
        "roleplay_route": {"provider": profile["provider"], "endpoint": pin["roleplay_endpoint"], "model": profile["model"]},
        "expires_at": (datetime.now(UTC) + timedelta(minutes=5)).isoformat(),
        "native_limits": dict(grant["limits"]),
        "roleplay_limits": {"max_dispatches": 1, "max_output_tokens": 256, "timeout_seconds": 90},
    }


def write_permit(state, permit):
    state.scheduler.permit_path.write_text(json.dumps(permit), encoding="utf-8")


def set_profile(state, **changes):
    config = state.engine.config.load()
    state.engine.config.save(type(config).model_validate({**config.model_dump(), **changes}))


def test_no_client_flag_or_native_grant_can_enable_live_execution(tmp_path):
    async def run():
        mock = MockProvider()
        async with runtime(tmp_path, mock.send) as (client, state):
            await native_grant(client)
            path, *_ = await setup(client, state)
            proof = await preview(client, path)
            assert proof["preview_id"] is None and proof["reasons"] == ["mock_transport_required"]
            assert (await request(client, "GET", path + DEBUG))["available"] is False
            approval = {"preview_id": str(uuid4()), "confirmation_id": str(uuid4())}
            response = await client.post(path + "/confirm" + DEBUG, json={**approval, "live": True})
            assert response.status_code == 422
            assert (await confirm(client, path, proof, approval))["reason"] == "mock_transport_required"
            assert not mock.native and not mock.roleplay

    asyncio.run(run())


@pytest.mark.parametrize(("field", "reason"), [
    ("missing", "live_permit_missing"), ("invalid", "live_permit_invalid"),
    ("expires_at", "live_permit_expired"), ("revoked", "live_permit_revoked"),
    ("synthetic_session_id", "live_permit_mismatch"), ("round_id", "live_permit_mismatch"),
    ("trigger_event_id", "live_permit_mismatch"), ("native_grant_id", "live_permit_mismatch"),
    ("pin_sha256", "live_permit_mismatch"), ("native_limits", "live_permit_mismatch"),
])
def test_invalidated_permit_denies_confirmation_before_any_reservation(tmp_path, field, reason):
    async def run():
        mock = MockProvider()
        async with runtime(tmp_path, mock.send) as (client, state):
            grant = await native_grant(client)
            path, *scope = await setup(client, state)
            permit = permit_for(state, scope, grant)
            write_permit(state, permit)
            proof = await preview(client, path)
            if field == "missing":
                state.scheduler.permit_path.unlink()
            elif field == "invalid":
                state.scheduler.permit_path.write_text('{"id": 1, "id": 2}')
            else:
                changes = {"expires_at": "2000-01-01T00:00:00Z", "revoked": True, "pin_sha256": "a" * 64,
                           "native_limits": {**grant["limits"], "max_dispatches": 2}}
                write_permit(state, {**permit, field: changes.get(field, str(uuid4()))})
            assert (await confirm(client, path, proof))["reason"] == reason
            assert state.scheduler.latest(scope) is None
            assert not mock.native and not mock.roleplay

    asyncio.run(run())


@pytest.mark.parametrize(("route", "field"), [
    ("native_route", "model"), ("native_route", "endpoint"), ("native_route", "provider"),
    ("roleplay_route", "model"), ("roleplay_route", "endpoint"), ("roleplay_route", "provider"),
])
def test_unapproved_route_does_not_produce_a_preview(tmp_path, route, field):
    async def run():
        mock = MockProvider()
        async with runtime(tmp_path, mock.send) as (client, state):
            grant = await native_grant(client)
            path, *scope = await setup(client, state)
            permit = permit_for(state, scope, grant)
            permit[route][field] = "https://unapproved.invalid" if field == "endpoint" else "unapproved"
            write_permit(state, permit)
            proof = await preview(client, path)
            assert not proof["preview_id"] and proof["reasons"] == ["live_permit_mismatch"]
            assert not mock.native and not mock.roleplay

    asyncio.run(run())


@pytest.mark.parametrize(("checkpoint", "changes", "native_count", "roleplay_count"), [
    ("preview", {"temperature": 0.6}, 0, 0),
    ("native", {"top_p": 0.75}, 1, 0),
    ("roleplay", {"base_url": "https://different-roleplay.invalid/v1"}, 2, 0),
    ("commit", {"max_output_tokens": 200}, 2, 1),
])
def test_roleplay_profile_drift_at_execution_checkpoints(
    tmp_path, monkeypatch, checkpoint, changes, native_count, roleplay_count,
):
    async def run():
        mock = MockProvider()
        async with runtime(tmp_path, mock.send) as (client, state):
            grant = await native_grant(client)
            path, *scope = await setup(client, state)
            write_permit(state, permit_for(state, scope, grant))
            proof = await preview(client, path)
            assert proof["pin"]["roleplay_profile"] == state.engine.config.load().model_dump()
            assert proof["pin"]["roleplay_endpoint"] == ROLEPLAY + "/chat/completions"

            def drift():
                set_profile(state, **changes)

            if checkpoint == "preview":
                drift()
            elif checkpoint == "native":
                mock.native_hook = drift
            elif checkpoint == "roleplay":
                record_dispatch = state.engine.sessions.record_round_dispatch

                def change_before_dispatch(*args, **kwargs):
                    drift()
                    return record_dispatch(*args, **kwargs)

                monkeypatch.setattr(state.engine.sessions, "record_round_dispatch", change_before_dispatch)
            else:
                mock.roleplay_hook = drift
            result = await confirm(client, path, proof)
            assert result["status"] == "PAUSED" and result["reason"] == "stale_pin"
            assert len(mock.native) == native_count and len(mock.roleplay) == roleplay_count
            assert len(state.engine.get_session(scope[0])["rounds"][-1]["events"]) == 1
            assert not (await preview(client, path))["preview_id"]

    asyncio.run(run())


@pytest.mark.parametrize(("problem", "reason"), [
    ("missing", "roleplay_profile_missing"), ("invalid", "roleplay_profile_invalid"),
    ("context", "roleplay_context_exceeded"), ("credential", "roleplay_credential_missing"),
])
def test_roleplay_must_be_ready_before_any_native_reservation(tmp_path, monkeypatch, problem, reason):
    async def run():
        mock = MockProvider()
        async with runtime(tmp_path, mock.send) as (client, state):
            grant = await native_grant(client)
            path, *scope = await setup(client, state)
            write_permit(state, permit_for(state, scope, grant))
            if problem == "missing":
                state.engine.config.path.unlink()
            elif problem == "invalid":
                state.engine.config.path.write_text("{}")
            elif problem == "context":
                set_profile(state, context_window=257)
            else:
                monkeypatch.delenv("MAGICAL_ENGINE_API_KEY")
            proof = await preview(client, path)
            assert not proof["preview_id"] and proof["reasons"] == [reason]
            assert not mock.native and not mock.roleplay

    asyncio.run(run())


@pytest.mark.parametrize(("limit", "reason"), [
    ("native_dispatches", "live_native_budget_exceeded"), ("native_questions", "live_native_budget_exceeded"),
    ("native_bytes", "live_native_budget_exceeded"), ("native_grant", "budget_exceeded"),
    ("roleplay_dispatches", "live_roleplay_budget_exceeded"), ("roleplay_tokens", "live_roleplay_budget_exceeded"),
    ("roleplay_timeout", "live_roleplay_budget_exceeded"), ("roleplay_reasoning", "live_roleplay_budget_exceeded"),
])
def test_both_budget_boundaries_preflight_before_any_dispatch(tmp_path, limit, reason):
    async def run():
        mock = MockProvider()
        async with runtime(tmp_path, mock.send) as (client, state):
            grant = await native_grant(client, dispatches=1 if limit == "native_grant" else 8)
            path, *scope = await setup(client, state)
            if limit == "roleplay_reasoning":
                set_profile(state, output_includes_reasoning=False, reasoning_reserve=40)
            permit = permit_for(state, scope, grant)
            limits = {
                "native_dispatches": ("native_limits", "max_dispatches", 1),
                "native_questions": ("native_limits", "total_questions", 5),
                "native_bytes": ("native_limits", "total_body_bytes", 1),
                "roleplay_dispatches": ("roleplay_limits", "max_dispatches", 0),
                "roleplay_tokens": ("roleplay_limits", "max_output_tokens", 255),
                "roleplay_timeout": ("roleplay_limits", "timeout_seconds", 89),
            }
            if limit in limits:
                key, field, value = limits[limit]
                permit[key][field] = value
            write_permit(state, permit)
            proof = await preview(client, path)
            assert not proof["preview_id"] and reason in proof["reasons"]
            assert not mock.native and not mock.roleplay

    asyncio.run(run())


def test_successful_cycle_persists_reservations_and_concurrent_confirmations_cannot_dispatch(tmp_path):
    async def run():
        mock = MockProvider()
        started = asyncio.Event()
        finish = asyncio.Event()

        async def provider(request):
            if str(request.url) != ENDPOINT:
                assert request.extensions["timeout"]["read"] == 3
                persisted = state.scheduler.latest(scope)
                assert persisted["execution"] == "started"
                assert persisted["roleplay_reservation"]["max_output_tokens"] == 128
                assert persisted["roleplay_reservation"]["timeout_seconds"] == 3
                started.set()
                await finish.wait()
            return await mock.send(request)

        async with runtime(tmp_path, provider) as (client, state):
            grant = await native_grant(client, dispatches=2, questions=6)
            path, *scope = await setup(client, state)
            set_profile(state, timeout_seconds=3, max_output_tokens=128, temperature=0.25)
            permit = permit_for(state, scope, grant)
            permit["roleplay_limits"].update(timeout_seconds=3, max_output_tokens=128)
            write_permit(state, permit)
            assert (await request(client, "GET", path + DEBUG))["execution_mode"] == "live_authorized"
            proof = await preview(client, path)
            separate = await preview(client, path)
            approval = authorization(proof)
            assert proof["execution_mode"] == "live_authorized"
            assert state.scheduler.latest(scope) is None
            assert not mock.native and not mock.roleplay
            pending = asyncio.create_task(confirm(client, path, proof, approval))
            try:
                await asyncio.wait_for(started.wait(), timeout=5)
                duplicate = await confirm(client, path, proof, approval)
                assert duplicate["reason"] == "execution_outcome_unknown"
                assert duplicate["roleplay_reservation"]["dispatches"] == 1
                assert (await confirm(client, path, separate))["reason"] == "dispatch_busy"
            finally:
                finish.set()
                result = await pending
            assert result["status"] == "SPEAKER_SELECTED" and result["execution_mode"] == "live_authorized"
            assert result["roleplay_reservation"] == duplicate["roleplay_reservation"]
            assert result["live_permit_id"] == permit["id"]
            assert len(mock.native) == 2 and len(mock.roleplay) == 1
            assert all(item["grant_id"] == grant["id"] for item in result["attempts"])
            assert mock.roleplay[0]["max_tokens"] == 128 and mock.roleplay[0]["temperature"] == 0.25
            assert (await confirm(client, path, separate))["reason"] == "stale_pin"
        async with runtime(tmp_path, mock.send) as (client, state):
            assert await confirm(client, path, proof, approval) == result
            assert (await request(client, "GET", path + DEBUG))["outcome"] == result
            assert (await preview(client, path))["reasons"] == ["cycle_complete"]
            assert len(mock.native) == 2 and len(mock.roleplay) == 1

    asyncio.run(run())


@pytest.mark.parametrize("stage", ["native", "roleplay"])
def test_revocation_during_execution_stops_at_the_next_checkpoint(tmp_path, stage):
    async def run():
        mock = MockProvider()
        async with runtime(tmp_path, mock.send) as (client, state):
            grant = await native_grant(client)
            path, *scope = await setup(client, state)
            permit = permit_for(state, scope, grant)
            write_permit(state, permit)

            def revoke():
                write_permit(state, {**permit, "revoked": True})

            if stage == "native":
                mock.native_hook = revoke
            else:
                mock.roleplay_hook = revoke
            result = await confirm(client, path, await preview(client, path))
            assert result["status"] == "PAUSED" and result["reason"] == "live_permit_revoked"
            assert len(mock.native) == (1 if stage == "native" else 2)
            assert len(mock.roleplay) == int(stage == "roleplay")
            assert len(state.engine.get_session(scope[0])["rounds"][-1]["events"]) == 1

    asyncio.run(run())


def test_live_native_grant_capacity_is_rechecked_at_confirmation(tmp_path):
    async def run():
        mock = MockProvider()
        async with runtime(tmp_path, mock.send) as (client, state):
            grant = await native_grant(client, dispatches=2, questions=6)
            path, *scope = await setup(client, state)
            write_permit(state, permit_for(state, scope, grant))
            proof = await preview(client, path)
            manual_path = path.split("/events/")[0] + "/native-decision"
            manual = await request(client, "POST", manual_path + "-preview" + DEBUG, {
                "npc_id": "ha", "questions": [{"question_id": "conversation_action", "question_version": 1}],
            })
            await request(client, "POST", manual_path + "s" + DEBUG, authorization(manual))
            assert (await confirm(client, path, proof))["reason"] == "budget_exceeded"
            assert state.scheduler.latest(scope) is None
            assert len(mock.native) == 1 and not mock.roleplay

    asyncio.run(run())


@pytest.mark.parametrize("failure", ["native_refusal", "roleplay_timeout", "roleplay_model"])
def test_failed_cycle_does_not_retry_or_fall_back(tmp_path, failure):
    async def run():
        mock = MockProvider()
        if failure == "native_refusal":
            mock.fail.add(("ha", DISPOSITION))

        async def provider(request):
            response = await mock.send(request)
            if str(request.url) != ENDPOINT:
                if failure == "roleplay_timeout":
                    raise httpx.ReadTimeout("synthetic", request=request)
                return httpx.Response(200, json={**response.json(), "model": "unapproved"})
            return response

        async with runtime(tmp_path, provider) as (client, state):
            grant = await native_grant(client)
            path, *scope = await setup(client, state)
            permit = permit_for(state, scope, grant)
            write_permit(state, permit)
            proof = await preview(client, path)
            approval = authorization(proof)
            result = await confirm(client, path, proof, approval)
            expected = {"native_refusal": "mandatory_results_incomplete", "roleplay_timeout": "execution_outcome_unknown",
                        "roleplay_model": "sequential_validation_failed"}
            assert result["status"] == "PAUSED" and result["reason"] == expected[failure]
            assert len(state.engine.get_session(scope[0])["rounds"][-1]["events"]) == 1
            write_permit(state, {**permit, "id": str(uuid4())})
            assert not (await preview(client, path))["preview_id"]
            assert await confirm(client, path, proof, approval) == result
            assert len(mock.native) == (1 if failure == "native_refusal" else 2)
            assert len(mock.roleplay) == int(failure != "native_refusal")

    asyncio.run(run())


@pytest.mark.parametrize("interrupted", ["native", "roleplay"])
def test_interrupted_cycle_stays_closed_across_restart(tmp_path, interrupted):
    async def run():
        mock = MockProvider()

        def interrupt():
            raise asyncio.CancelledError

        async with runtime(tmp_path, mock.send) as (client, state):
            grant = await native_grant(client)
            path, *scope = await setup(client, state)
            permit = permit_for(state, scope, grant)
            write_permit(state, permit)
            proof = await preview(client, path)
            approval = authorization(proof)
            if interrupted == "native":
                mock.native_hook = interrupt
            else:
                mock.roleplay_hook = interrupt
            with pytest.raises(asyncio.CancelledError):
                await state.scheduler.confirm(tuple(scope), DecisionConfirmation(**approval))
        async with runtime(tmp_path, mock.send) as (client, state):
            outcome = (await request(client, "GET", path + DEBUG))["outcome"]
            expected = "dispatch_outcome_unknown" if interrupted == "native" else "execution_outcome_unknown"
            assert outcome["reason"] == expected
            assert ("roleplay_reservation" in outcome) is (interrupted == "roleplay")
            assert not (await preview(client, path))["preview_id"]
            assert (await confirm(client, path, proof, approval))["id"] == outcome["id"]
            # A new permit ID for the same Event cannot rearm the spent cycle.
            write_permit(state, {**permit, "id": str(uuid4())})
            assert not (await preview(client, path))["preview_id"]
            assert len(mock.native) == (1 if interrupted == "native" else 2)
            assert len(mock.roleplay) == int(interrupted == "roleplay")
            assert len(state.engine.get_session(scope[0])["rounds"][-1]["events"]) == 1
            with closing(state.native_decisions.journal.connect()) as db:
                assert db.execute("SELECT count(*) FROM scheduler_live_claim").fetchone()[0] == 1

    asyncio.run(run())
