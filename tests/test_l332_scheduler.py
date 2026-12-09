import asyncio
import json
from contextlib import asynccontextmanager, closing
from hashlib import sha256
from pathlib import Path
from uuid import uuid4

import httpx
import pytest

from magical_engine.api import create_app
from magical_engine.native_decision import DISPOSITION
from magical_engine.native_decision_adapter import ENDPOINT
from magical_engine.qa_mock import QAMock, ROLEPLAY_ENDPOINT, SYNTHETIC_KEY
from magical_engine.scheduler import REQUIRED
from test_l331_native import GRANT_PATH, PROFILE, PROFILE_PATH, RETURNED, SCORE


DEBUG = "?view=authoritative"
ROLEPLAY = "https://synthetic-roleplay.invalid/v1"
DECISION_KEY = "synthetic-scheduler-decision-key"
ROLEPLAY_KEY = "synthetic-scheduler-roleplay-key"


class MockProvider:
    def __init__(self):
        self.native = []
        self.roleplay = []
        self.choices = {}
        self.urgencies = {}
        self.fail = set()
        self.timeout = False
        self.native_hook = lambda: None
        self.roleplay_hook = lambda: None

    async def send(self, request):
        body = json.loads(request.content)
        assert request.method == "POST"
        if str(request.url) == ENDPOINT:
            assert request.headers["authorization"] == f"Bearer {DECISION_KEY}"
            self.native.append((body, len(request.content)))
            self.native_hook()
            if self.timeout:
                raise httpx.ReadTimeout("synthetic", request=request)
            npc = body["state"]["npc_id"]
            choice = self.choices.get(npc, "speak")
            level = self.urgencies.get(npc, 2)
            answers = {"speak_now": {"type": "noul", "noul": 0 if npc == "ha" else 1},
                       "response_urgency": {**SCORE, "probabilities": {
                           str(index): int(index == level) for index in range(3)}},
                       DISPOSITION: {"type": "choice", "choice": choice, "probabilities": {
                           "speak": 0.1 if choice == "speak" else 0.9,
                           "withhold": 0.9 if choice == "speak" else 0.1}},
                       "conversation_action": {"type": "choice", "choice": "wait", "probabilities": {
                           "wait": 0.8, "ask": 0.1, "respond": 0.1}}}
            for failed_npc, name in self.fail:
                if failed_npc == npc:
                    answers[name] = {"type": "refusal"}
            return httpx.Response(200, json={"model": RETURNED, "provider": "TypeSafe",
                                           "answers": {name: answers[name] for name in body["questions"]},
                                           "usage": {"input_tokens": 20, "output_tokens": 5, "cost": 0}})
        assert str(request.url) == ROLEPLAY + "/chat/completions"
        assert request.headers["authorization"] == f"Bearer {ROLEPLAY_KEY}"
        self.roleplay.append(body)
        self.roleplay_hook()
        return httpx.Response(200, json={"model": "synthetic-roleplay", "choices": [
            {"finish_reason": "stop", "message": {"content": "Synthetic reply."}},
        ]})


@asynccontextmanager
async def runtime(data_dir, handler):
    app = create_app(data_dir, httpx.MockTransport(handler) if handler else None,
                     additional_hosts=(), permitted_origins=())
    async with app.router.lifespan_context(app), httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://localhost",
    ) as client:
        yield client, app.state


async def request(client, method, path, data=None):
    response = await client.request(method, path, json=data)
    assert response.is_success, response.text
    return response.json()


async def native_grant(client, *, dispatches=8, questions=24, body_bytes=200000, existing=None):
    config = await request(client, "GET", PROFILE_PATH + DEBUG)
    profile = config["profile"]
    if profile is None:
        profile = (await request(client, "PUT", PROFILE_PATH + DEBUG, {**PROFILE, "budget_policy": {
            "max_dispatches": 20, "total_questions": 60, "total_body_bytes": 700000, "max_body_bytes": 45000,
        }}))["profile"]
    return await request(client, "POST", GRANT_PATH + DEBUG, {
        "profile_revision": profile["revision"], "expected_grant_id": existing,
        "max_dispatches": dispatches, "total_questions": questions, "total_body_bytes": body_bytes,
    })


async def setup(client, state, *, observers=("player", "ha", "khanh"), historical=False):
    group = await request(client, "POST", "/api/sessions", {
        "mode": "group", "world_id": "trien-lam-thang-muoi", "npc_ids": ["ha", "khanh", "phuc"],
    })
    session = group["id"]
    path = "/api/sessions/" + session
    await request(client, "PUT", path + "/generation-mode", {"mode": "sequential", "context_mode": "isolated"})
    state.engine.sessions.save_group_card(session, "ha", "SYNTHETIC_PRIVATE_HA")
    state.engine.sessions.save_group_card(session, "khanh", "SYNTHETIC_PRIVATE_KHANH")
    state.engine.sessions.save_group_card(session, "phuc", "SYNTHETIC_PRIVATE_PHUC")
    if historical:
        previous = state.engine.open_round(session, "SYNTHETIC_EVENT_KHANH", ["player", "khanh"])
        state.engine.close_round(session, previous["rounds"][-1]["id"])
    await request(client, "PUT", "/api/config", {
        "provider": "openai-compatible", "base_url": ROLEPLAY, "model": "synthetic-roleplay",
        "context_window": 24000, "max_output_tokens": 256,
    })
    group = await request(client, "POST", path + "/rounds" + DEBUG, {
        "text": "SYNTHETIC_NOMINATED_EVENT", "observer_ids": list(observers),
    })
    round_ = group["rounds"][-1]
    event = round_["events"][0]
    return path + f"/rounds/{round_['id']}/events/{event['id']}/scheduler", session, round_["id"], event["id"]


async def preview(client, scope):
    return await request(client, "POST", scope + "/preview" + DEBUG)


def authorization(proof):
    assert proof["preview_id"], proof
    return {"preview_id": proof["preview_id"], "confirmation_id": str(uuid4())}


async def confirm(client, scope, proof, approval=None):
    return await request(client, "POST", scope + "/confirm" + DEBUG, approval or authorization(proof))


@pytest.fixture(autouse=True)
def credentials(monkeypatch):
    monkeypatch.setenv("MAGICAL_ENGINE_DECISION_API_KEY", DECISION_KEY)
    monkeypatch.setenv("MAGICAL_ENGINE_API_KEY", ROLEPLAY_KEY)
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)


def test_scheduler_mock_cycle_privacy_tie_and_reload(tmp_path):
    async def run():
        mock = MockProvider()
        async with runtime(tmp_path, mock.send) as (client, state):
            await native_grant(client, dispatches=2, questions=6)
            scope, session, round_id, _ = await setup(client, state, historical=True)
            assert (await client.get(scope)).status_code == 404
            assert (await client.post(scope + "/preview")).status_code == 404
            assert (await request(client, "GET", scope + DEBUG))["outcome"] is None
            manual = await request(client, "GET", "/api/decision-questions" + DEBUG)
            assert {item["question_id"] for item in manual} == {"speak_now", "conversation_action", "response_urgency"}
            assert all(item["question_version"] == 1 for item in manual)
            invalid = await client.post(scope.split("/events/")[0] + "/native-decision-preview" + DEBUG, json={
                "npc_id": "ha", "questions": [{"question_id": DISPOSITION, "question_version": 1}],
            })
            assert invalid.status_code == 422
            proof = await preview(client, scope)
            assert proof["questions_by_npc"] == dict.fromkeys(("ha", "khanh"), list(REQUIRED))
            assert proof["budget"]["total_questions"] == 6
            assert not mock.native and not mock.roleplay
            approval = authorization(proof)
            result = await confirm(client, scope, proof, approval)
            assert result["status"] == "SPEAKER_SELECTED", result
            assert result["finalists"] == ["ha", "khanh"]
            draws = {npc: sha256(json.dumps({"algorithm": "sha256-seeded-draw-v1", "seed": result["seed"], "npc_id": npc},
                                            sort_keys=True, separators=(",", ":")).encode()).hexdigest()
                     for npc in ("ha", "khanh")}
            assert result["tie_draws"] == draws
            assert result["speaker_id"] == min(draws, key=draws.get)
            assert result["native_reservations"] == 2 and result["roleplay_dispatches"] == 1
            assert len(mock.native) == 2 and len(mock.roleplay) == 1
            for body, _ in mock.native:
                npc = body["state"]["npc_id"]
                assert set(body["questions"]) == set(REQUIRED)
                assert body["state"]["sources"]["character_card"] == f"SYNTHETIC_PRIVATE_{npc.upper()}"
                serialized = json.dumps(body)
                assert all(f"SYNTHETIC_PRIVATE_{other.upper()}" not in serialized
                           for other in ("ha", "khanh", "phuc") if other != npc)
                assert ("SYNTHETIC_EVENT_KHANH" in serialized) == (npc == "khanh")
                assert "SYNTHETIC_NOMINATED_EVENT" in serialized
                assert all(value not in serialized for value in (session, round_id, result["id"]))
            assert "SYNTHETIC_PRIVATE" not in json.dumps(result)
            assert set(result["answers"]["ha"]["speak_now"]) == {"snapshot_id", "snapshot_sha256"}
            grant = (await request(client, "GET", PROFILE_PATH + DEBUG))["grant"]
            assert grant["reserved"] == {"max_dispatches": 2, "total_questions": 6,
                                         "total_body_bytes": sum(size for _, size in mock.native)}
            event = state.engine.get_session(session)["rounds"][-1]["events"][-1]
            assert event["speaker_id"] == result["speaker_id"]
            assert set(event["observer_ids"]) == {"ha", "khanh", "player"}
            assert result["output_event_id"] == event["id"]
        async with runtime(tmp_path, mock.send) as (client, _):
            assert (await request(client, "GET", scope + DEBUG))["outcome"] == result
            assert await confirm(client, scope, proof, approval) == result
            assert (await preview(client, scope))["reasons"] == ["cycle_complete"]
            assert len(mock.native) == 2 and len(mock.roleplay) == 1

    asyncio.run(run())


@pytest.mark.parametrize("mode", ["silence", "empty", "urgency"])
def test_scheduler_distinguishes_outcomes(tmp_path, mode):
    async def run():
        mock = MockProvider()
        async with runtime(tmp_path, mock.send) as (client, state):
            if mode in ("silence", "urgency"):
                await native_grant(client)
            if mode == "silence":
                mock.choices = dict.fromkeys(("ha", "khanh"), "withhold")
            if mode == "urgency":
                mock.urgencies = {"ha": 2, "khanh": 0}
            observers = ("player",) if mode == "empty" else ("player", "ha", "khanh")
            scope, _, _, _ = await setup(client, state, observers=observers)
            result = await confirm(client, scope, await preview(client, scope))
            expected = {"silence": "VOLUNTARY_SILENCE", "empty": "NO_ELIGIBLE_NPC", "urgency": "SPEAKER_SELECTED"}
            assert result["status"] == expected[mode], result
            assert len(mock.native) == (0 if mode == "empty" else 2)
            assert len(mock.roleplay) == int(mode == "urgency")
            if mode == "urgency":
                assert result["speaker_id"] == "ha"

    asyncio.run(run())


@pytest.mark.parametrize("swap", [False, True])
def test_scheduler_retry_and_swapped_evidence(tmp_path, swap):
    async def run():
        mock = MockProvider()
        async with runtime(tmp_path, mock.send) as (client, state):
            await native_grant(client)
            scope, _, _, _ = await setup(client, state)
            mock.fail = {("khanh", DISPOSITION)}
            first = await confirm(client, scope, await preview(client, scope))
            assert first["status"] == "PAUSED" and first["reason"] == "mandatory_results_incomplete"
            assert first["question_statuses"]["khanh"][DISPOSITION] == "refusal"
            assert len(mock.native) == 2 and not mock.roleplay
            if swap:
                first_id, second_id = (item["snapshot_id"] for item in first["attempts"])
                snapshots = Path(state.decisions.snapshots.directory)
                (snapshots / (first_id + ".json")).write_bytes((snapshots / (second_id + ".json")).read_bytes())
                inspection = (await request(client, "GET", scope + DEBUG))["outcome"]
                assert set(inspection["question_statuses"]["ha"].values()) == {"invalidated"}
            mock.fail.clear()
            retry = await preview(client, scope)
            expected = {"khanh": [DISPOSITION]}
            if swap:
                expected["ha"] = list(REQUIRED)
            assert retry["questions_by_npc"] == expected
            result = await confirm(client, scope, retry)
            assert result["status"] == "SPEAKER_SELECTED", result
            assert result["id"] == first["id"] and result["seed"] == first["seed"]
            assert result["answers"]["khanh"]["speak_now"] == first["answers"]["khanh"]["speak_now"]
            assert (result["answers"]["ha"] == first["answers"]["ha"]) is not swap
            assert len(mock.native) == 3 + int(swap) and len(mock.roleplay) == 1
            assert set(mock.native[-1][0]["questions"]) == {DISPOSITION}

    asyncio.run(run())


@pytest.mark.parametrize("point", ["preview", "native", "roleplay"])
def test_scheduler_revision_checkpoints(tmp_path, point):
    async def run():
        mock = MockProvider()
        async with runtime(tmp_path, mock.send) as (client, state):
            await native_grant(client)
            scope, session, round_id, event_id = await setup(client, state)
            proof = await preview(client, scope)

            def change_observers():
                with closing(state.engine.sessions.connect()) as db, db:
                    db.execute("DELETE FROM group_event_observers WHERE event_id=? AND observer_id='khanh'", (event_id,))

            if point == "preview":
                change_observers()
            elif point == "native":
                mock.native_hook = change_observers
            else:
                mock.roleplay_hook = change_observers
            result = await confirm(client, scope, proof)
            assert result["status"] == "PAUSED" and result["reason"] in ("stale_preview", "stale_pin"), result
            assert len(mock.native) == {"preview": 0, "native": 1, "roleplay": 2}[point]
            assert len(mock.roleplay) == int(point == "roleplay")
            assert len(state.engine.get_session(session)["rounds"][-1]["events"]) == 1
            if point != "roleplay":
                retry = await preview(client, scope)
                assert retry["questions_by_npc"] == {"ha": list(REQUIRED)}
                renewed = await confirm(client, scope, retry)
                assert renewed["status"] == "SPEAKER_SELECTED" and renewed["speaker_id"] == "ha"
                assert renewed["pin"]["round_id"] == round_id
                assert renewed["id"] != result.get("id")
            else:
                assert (await preview(client, scope))["reasons"] == ["execution_closed"]

    asyncio.run(run())


def test_scheduler_preflights_shared_grant_and_rechecks_after_manual_dispatch(tmp_path):
    async def run():
        mock = MockProvider()
        async with runtime(tmp_path, mock.send) as (client, state):
            scope, *_ = await setup(client, state)
            grant = await native_grant(client, dispatches=2, questions=5)
            too_small = await preview(client, scope)
            assert not too_small["preview_id"] and "budget_exceeded" in too_small["reasons"]
            assert not mock.native
            await native_grant(client, dispatches=2, questions=6, existing=grant["id"])
            scheduler_proof = await preview(client, scope)
            round_scope = scope.split("/events/")[0]
            manual_proof = await request(client, "POST", round_scope + "/native-decision-preview" + DEBUG, {
                "npc_id": "ha", "questions": [{"question_id": "conversation_action", "question_version": 1}],
            })
            await request(client, "POST", round_scope + "/native-decisions" + DEBUG, authorization(manual_proof))
            result = await confirm(client, scope, scheduler_proof)
            assert result == {"status": "PAUSED", "reason": "budget_exceeded"}
            assert len(mock.native) == 1 and not mock.roleplay

    asyncio.run(run())


def test_scheduler_never_replays_unknown_dispatch_after_reload(tmp_path):
    async def run():
        mock = MockProvider()
        mock.timeout = True
        async with runtime(tmp_path, mock.send) as (client, state):
            await native_grant(client)
            scope, *_ = await setup(client, state)
            proof = await preview(client, scope)
            approval = authorization(proof)
            result = await confirm(client, scope, proof, approval)
            assert result["reason"] == "dispatch_outcome_unknown"
        mock.timeout = False
        async with runtime(tmp_path, mock.send) as (client, _):
            assert (await request(client, "GET", scope + DEBUG))["outcome"]["reason"] == "dispatch_outcome_unknown"
            assert (await preview(client, scope))["reasons"] == ["dispatch_outcome_unknown"]
            assert await confirm(client, scope, proof, approval) == result
            assert len(mock.native) == 1 and not mock.roleplay

    asyncio.run(run())


def test_scheduler_requires_mock_transport_even_with_manual_grant(tmp_path):
    async def run():
        async with runtime(tmp_path, None) as (client, state):
            await native_grant(client)
            scope, *_ = await setup(client, state)
            assert (await request(client, "GET", scope + DEBUG)) == {"available": False, "outcome": None}
            assert (await preview(client, scope))["reasons"] == ["mock_transport_required"]
            result = await confirm(client, scope, {}, {"preview_id": str(uuid4()), "confirmation_id": str(uuid4())})
            assert result["reason"] == "mock_transport_required"
            assert not state.native_decisions.journal.lookup()

    asyncio.run(run())


def test_scheduler_executes_through_the_qa_mock(tmp_path, monkeypatch):
    monkeypatch.setenv("MAGICAL_ENGINE_DECISION_API_KEY", SYNTHETIC_KEY)
    monkeypatch.setenv("MAGICAL_ENGINE_API_KEY", SYNTHETIC_KEY)

    async def run():
        mock = QAMock()
        async with runtime(tmp_path, mock) as (client, state):
            await native_grant(client)
            scope, *_ = await setup(client, state)
            await request(client, "PUT", "/api/config", {
                "provider": "openai-compatible", "base_url": ROLEPLAY_ENDPOINT, "model": "qa-scheduler-roleplay",
                "context_window": 24000, "max_output_tokens": 256,
            })
            outcome = await confirm(client, scope, await preview(client, scope))
            assert outcome["status"] == "SPEAKER_SELECTED"
            assert (mock.mock_dispatches, mock.roleplay_mock_dispatches, mock.rejected_requests) == (2, 1, 0)

    asyncio.run(run())
