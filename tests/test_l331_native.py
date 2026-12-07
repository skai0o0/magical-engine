import asyncio
import json
import threading
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest

from magical_engine.decision_journal import DecisionConfirmation
from magical_engine.decision_profile import digest
from magical_engine.native_decision_adapter import ENDPOINT, NativeDecisionAdapter
from test_l21 import create_group, local_client
from test_l22 import configure
from test_l31 import NQ
from test_l331 import DEBUG, KEY, ROLEPLAY_KEY, approved, prepared, provider, setup as setup_experimental
from test_l331 import prepare as preview_experimental


MODEL = "typesafe/jev-1.13"
RETURNED = "typesafe/jev-1.13-20260917"
PROFILE_PATH = "/api/decision-native-inference"
GRANT_PATH = "/api/decision-native-grant"
LIMITS = {"max_dispatches": 2, "total_questions": 5, "total_body_bytes": 65000}
PROFILE = {"enabled": True, "model": MODEL, "provider_slug": "typesafe", "returned_models": [RETURNED],
           "returned_provider": "TypeSafe", "route_approved": True, "budget_policy": {**LIMITS, "max_body_bytes": 32000},
           "expected_revision": None}
QUESTIONS = [{"question_id": name, "question_version": 1}
             for name in ("speak_now", "conversation_action", "response_urgency")]
CHOICE = {"type": "choice", "choice": "wait", "confidence": 0.77,
          "probabilities": {"ask": 0.1, "respond": 0.2, "wait": 0.7}}
SCORE = {"type": "score", "score": 1.19, "confidence": 0.8, "probabilities": {"0": 0.4, "1": 0.01, "2": 0.59}}


@pytest.fixture(autouse=True)
def credentials(monkeypatch):
    monkeypatch.setenv("MAGICAL_ENGINE_DECISION_API_KEY", KEY)
    monkeypatch.setenv("MAGICAL_ENGINE_API_KEY", ROLEPLAY_KEY)


def profile(client, **changes):
    response = client.put(PROFILE_PATH + DEBUG, json={**PROFILE, **changes})
    assert response.status_code == 200, response.text
    return response.json()["profile"]["revision"]


def grant(client, revision, expected=None, **limits):
    return client.post(GRANT_PATH + DEBUG, json={
        **LIMITS, **limits, "profile_revision": revision, "expected_grant_id": expected,
    })


def setup(client):
    group = create_group(client)
    scope = f"/api/sessions/{group['id']}"
    storage = client.app.state.engine.sessions
    storage.save_group_card(group["id"], "ha", "PRIVATE_CARD_NATIVE")
    round_ = storage.append_group_round(group["id"], "Visible player café 🕊", [
        {"speaker_id": "ha", "content": "PRIVATE_EVENT_NATIVE", "observer_ids": ["ha", "player"]},
    ])
    return scope, scope + f"/rounds/{round_}"


def preview(client, path, questions=QUESTIONS):
    response = client.post(path + "/native-decision-preview" + DEBUG, json={"npc_id": "khanh", "questions": questions})
    assert response.status_code == 200, response.text
    return response.json()


def confirm(client, path, ids):
    return client.post(path + "/native-decisions" + DEBUG, json=ids)


def response_payload(**values):
    return {"id": "gen-dec-test", "model": RETURNED, "provider": "TypeSafe",
            "answers": {"speak_now": {"type": "noul", "noul": 0.96},
                        "conversation_action": CHOICE, "response_urgency": SCORE},
            "usage": {"cost": 0.000019992, "input_tokens": 476, "output_tokens": 70}, **values}


def test_official_mixed_example():
    # Official OpenAPI mixed request example, expressed in the Engine's three domain contracts.
    questions = {
        "is_bug": {"kind": "noul", "text": "Is the report a bug?", "zero_label": "No", "one_label": "Yes"},
        "team": {"kind": "choice", "text": "Who owns it?", "choices": [
            {"id": key, "label": key.title()} for key in ("account", "frontend", "payments")]},
        "urgency": {"kind": "score", "text": "How urgent is it?", "levels": [
            {"id": key, "label": label} for key, label in zip(("low", "medium", "high"), (
                "Can wait for the next release", "Should be fixed this week", "Blocking revenue right now",
            ))]},
    }
    body = {"model": MODEL, "state": {"ticket": "Checkout is broken"}, "questions": {
        "is_bug": {"type": "noul", "instructions": "Is the report a bug?", "criteria": {"false": "No", "true": "Yes"}},
        "team": {"type": "choice", "instructions": "Who owns it?", "criteria":
                 {"account": "Account", "frontend": "Frontend", "payments": "Payments"}},
        "urgency": {"type": "score", "instructions": "How urgent is it?",
                    "criteria": [level["label"] for level in questions["urgency"]["levels"]]},
    }}
    payload = response_payload(answers={
        "is_bug": {"type": "noul", "noul": 0.96},
        "team": {"type": "choice", "choice": "payments", "confidence": 0.75,
                 "probabilities": {"account": 0, "frontend": 0.16, "payments": 0.84}},
        "urgency": {"type": "score", "score": 1.99, "confidence": 0.99,
                    "probabilities": {"0": 0, "1": 0.01, "2": 0.99},
                    "legend": {str(index): label for index, label in enumerate(body["questions"]["urgency"]["criteria"])}},
    })

    async def check():
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda _: httpx.Response(200, json=payload))) as client:
            return await NativeDecisionAdapter(client).evaluate(
                SimpleNamespace(timeout_ms=30000, returned_models=[RETURNED], returned_provider="TypeSafe"),
                body, questions, KEY)

    actual = asyncio.run(check())
    assert actual["error"] is None
    assert actual["answers"]["is_bug"]["result"] == {"value": 0.96}
    assert actual["answers"]["team"]["native_evidence"]["choice"] == "payments"
    assert actual["answers"]["urgency"]["result"] == {"level_id": "high"}
    assert actual["answers"]["urgency"]["native_evidence"]["score"] == 1.99


def test_native_dispatch_matches_preview_and_keeps_compatibility(tmp_path):
    requests = []

    def transport(request):
        assert str(request.url) == ENDPOINT
        assert request.headers["authorization"] == "Bearer " + KEY
        reservation = client.app.state.native_decisions.journal.lookup(confirmation=ids["confirmation_id"])
        assert len(reservation) == 1 and not reservation[0]["finished"]
        requests.append(request)
        return httpx.Response(200, json=response_payload(usage={
            "input_tokens": 400, "output_tokens": 40, "cost": 0.00001, "is_byok": True,
            "cost_details": {"upstream_inference_cost": 0.002},
        }))

    with local_client(tmp_path, transport) as client:
        configure(client, base_url="https://roleplay.invalid/v1")
        roleplay_config = (tmp_path / "inference.json").read_bytes()
        scope, path = setup(client)
        offline = client.post(path + "/decisions" + DEBUG, json={"npc_id": "khanh", "question": NQ}).json()
        revision = profile(client)
        assert grant(client, revision).status_code == 201
        pre = preview(client, path)
        ids = approved(pre)
        request = pre["request"]
        assert set(request) == {"model", "questions", "state", "provider"}
        assert request["state"] == pre["projection"]
        assert request["provider"] == {"only": ["typesafe"], "order": ["typesafe"],
                                       "allow_fallbacks": False, "data_collection": "deny"}
        assert "system_prompt" in request["state"]["sources"]
        assert '"trace"' not in json.dumps(request)
        assert not any(value in json.dumps(pre) for value in ("PRIVATE_CARD_NATIVE", "PRIVATE_EVENT_NATIVE", KEY, ROLEPLAY_KEY))
        assert not requests
        before = client.get(scope + DEBUG).json()
        data = confirm(client, path, ids).json()
        assert len(requests) == 1
        assert data["schema_version"] == 3 and data["mapping_version"] == 1
        assert data["request"] == request and json.loads(requests[0].content) == request
        assert digest(requests[0].content) == pre["request_hash"] == data["request_hash"] != data["projection_fingerprint"]
        assert data["reservation"] == {"dispatches": 1, "questions": 3, "body_bytes": len(requests[0].content)}
        assert data["answers"]["response_urgency"]["result"] == {"level_id": "high"}
        assert data["answers"]["conversation_action"]["value_source"] == "model_probability"
        assert data["answers"]["speak_now"]["value_source"] == "model_probability"
        assert data["usage"] == {"input_tokens": 400, "output_tokens": 40, "openrouter_cost_credits": 0.00001,
                                 "is_byok": True, "upstream_inference_cost_usd": 0.002}
        assert all("usage" not in entry for entry in data["answers"].values())
        assert not data["stale"] and client.get(scope + DEBUG).json() == before
        assert (tmp_path / "inference.json").read_bytes() == roleplay_config
        assert client.get(scope + "/decisions/" + data["id"]).status_code == 404
        assert client.get(PROFILE_PATH).status_code == 404
        assert confirm(client, path, ids).json() == data
        listing = client.get(path + "/decisions" + DEBUG + "&npc_id=khanh").json()
        assert {entry["id"] for entry in listing} == {offline["id"], data["id"]}
        assert client.get(scope + "/decisions/" + offline["id"] + DEBUG).json() == offline
        assert client.get(f"/api/sessions/{uuid4()}/decisions/{data['id']}" + DEBUG).status_code == 404
    with local_client(tmp_path) as client:
        assert confirm(client, path, ids).json() == data
        status = client.get(PROFILE_PATH + DEBUG).json()
        assert status["grant"]["reserved"] == {"max_dispatches": 1, "total_questions": 3,
                                               "total_body_bytes": len(requests[0].content)}


@pytest.mark.parametrize(("patch", "expected"), [
    ({"error": {"code": 402, "message": "RAW_ERROR_CANARY"}}, "provider_error"),
    ({"refusal": "RAW_ERROR_CANARY"}, "refusal"),
    ({"usage": None}, "invalid_response"),
    ({"usage": {"input_tokens": 12}}, "invalid_response"),
    ({"model": "unapproved/model"}, "runtime_drift"),
    ({"provider": "Other"}, "runtime_drift"),
    ({"provider": None}, "runtime_drift"),
    ({"answers": {"unexpected": {"type": "refusal"}}}, "invalid_response"),
    ({"answers": []}, "invalid_response"),
])
def test_native_bad_envelope(tmp_path, patch, expected):
    with local_client(tmp_path, lambda _: httpx.Response(200, json=response_payload(**patch))) as client:
        _, path = setup(client)
        assert grant(client, profile(client)).status_code == 201
        snapshot = confirm(client, path, approved(preview(client, path))).json()
        assert snapshot["error"]["code"] == expected
        assert {answer["error"] for answer in snapshot["answers"].values()} == {expected}
        assert "RAW_ERROR_CANARY" not in json.dumps(snapshot)
        if patch == {"usage": None}:
            assert snapshot["usage"] is None
        if patch == {"usage": {"input_tokens": 12}}:
            assert snapshot["usage"] == {"input_tokens": 12}
        if expected == "runtime_drift":
            assert "runtime_drift" in preview(client, path, QUESTIONS[:1])["reasons"]


@pytest.mark.parametrize(("before", "after"), [
    ('"provider":', '"provider":"TypeSafe","provider":'),
    ('"speak_now":', '"speak_now":{},"speak_now":'),
    ('"noul": 0.96', '"noul": 0.95, "noul": 0.96'),
    ('"ask": 0.1', '"ask": 0.1, "ask": 0.1'),
    ('"noul": 0.96', '"noul": NaN'),
])
def test_native_duplicate_or_non_json_keys(tmp_path, before, after):
    raw = json.dumps(response_payload()).replace(before, after)
    with local_client(tmp_path, lambda _: httpx.Response(200, text=raw)) as client:
        _, path = setup(client)
        assert grant(client, profile(client)).status_code == 201
        result = confirm(client, path, approved(preview(client, path))).json()
        assert result["error"]["code"] == "invalid_response"


@pytest.mark.parametrize(("kind", "answer", "code"), [
    ("speak_now", {"type": "refusal"}, "refusal"),
    ("speak_now", {"type": "noul", "noul": True}, "invalid_answer"),
    ("speak_now", {"type": "noul", "noul": 1.01}, "invalid_answer"),
    ("conversation_action", {**CHOICE, "choice": None}, "invalid_answer"),
    ("conversation_action", {"type": "choice", "choice": "wait"}, "native_distribution_unavailable"),
    ("conversation_action", {**CHOICE, "probabilities": {"ask": 0, "nobody": 0, "wait": 1}}, "invalid_answer"),
    ("conversation_action", {**CHOICE, "probabilities": {"ask": 0, "respond": 0, "wait": 0.9999989}}, "invalid_answer"),
    ("response_urgency", {**SCORE, "score": None}, "invalid_answer"),
    ("response_urgency", {**SCORE, "legend": {"0": "Wrong"}}, "invalid_answer"),
    ("response_urgency", {"type": "score", "score": 1.1}, "native_distribution_unavailable"),
    ("response_urgency", {**SCORE, "probabilities": {"0": 0.5, "1": 0, "2": 0.5}}, "ambiguous_ordinal"),
    ("response_urgency", {**SCORE, "probabilities": {"1": 1, "2": 0, "3": 0}}, "invalid_answer"),
    ("response_urgency", None, "missing_answer"),
])
def test_native_partial_answers(tmp_path, kind, answer, code):
    payload = deepcopy(response_payload())
    if answer is None:
        del payload["answers"][kind]
    else:
        payload["answers"][kind] = answer
    with local_client(tmp_path, lambda _: httpx.Response(200, json=payload)) as client:
        _, path = setup(client)
        assert grant(client, profile(client)).status_code == 201
        snapshot = confirm(client, path, approved(preview(client, path))).json()
        assert snapshot["error"] is None and snapshot["answers"][kind]["error"] == code
        assert sum(entry["result"] is not None for entry in snapshot["answers"].values()) == 2
        if code == "ambiguous_ordinal":
            assert snapshot["answers"][kind]["native_evidence"]["probabilities"] == answer["probabilities"]


def test_native_budget_and_profile_lifecycle(tmp_path, monkeypatch):
    with local_client(tmp_path) as client:
        _, path = setup(client)
        revision = profile(client)
        assert not preview(client, path)["ready"]
        assert grant(client, revision, mode="hard_tokens").json()["code"] == "hard_token_limit_unavailable"
        assert grant(client, revision, total_questions=9).status_code == 422
        first = grant(client, revision, total_questions=2).json()
        assert "budget_exceeded" in preview(client, path)["reasons"]
        assert grant(client, revision).status_code == 409
        second = grant(client, revision, expected=first["id"], total_body_bytes=9).json()
        assert "budget_exceeded" in preview(client, path, QUESTIONS[:1])["reasons"]
        assert client.delete(GRANT_PATH + "/" + second["id"] + DEBUG).status_code == 204
        revision = profile(client, expected_revision=revision, route_approved=False)
        assert grant(client, revision).json()["code"] == "route_not_approved"
        revision = profile(client, expected_revision=revision, budget_policy={**PROFILE["budget_policy"], "max_body_bytes": 9})
        assert grant(client, revision).status_code == 201
        assert "budget_exceeded" in preview(client, path, QUESTIONS[:1])["reasons"]
        monkeypatch.delenv("MAGICAL_ENGINE_DECISION_API_KEY")
        assert "credential_missing" in client.get(PROFILE_PATH + DEBUG).json()["reasons"]
        assert client.get("/api/decision-inference" + DEBUG).json()["grant"] is None


def test_native_invalid_catalog_and_stale(tmp_path):
    with local_client(tmp_path) as client:
        scope, path = setup(client)
        assert grant(client, profile(client)).status_code == 201
        for questions in ([], QUESTIONS * 2, QUESTIONS[:1] * 2, [{"question_id": "custom", "question_version": 1}],
                          [{"question_id": "speak_now", "question_version": True}]):
            response = client.post(path + "/native-decision-preview" + DEBUG, json={"npc_id": "khanh", "questions": questions})
            assert response.status_code == 422
        ids = approved(preview(client, path, QUESTIONS[:1]))
        client.app.state.engine.sessions.save_group_card(scope.rsplit("/", 1)[1], "khanh", "Stale changed card")
        assert confirm(client, path, ids).json()["code"] == "stale_preview"
        assert client.get(PROFILE_PATH + DEBUG).json()["grant"]["reserved"]["max_dispatches"] == 0


def test_native_concurrent_confirmation_and_stale_outcome(tmp_path):
    started, release = threading.Event(), threading.Event()

    async def transport(_):
        started.set()
        assert await asyncio.to_thread(release.wait, 5)
        return httpx.Response(200, json=response_payload())

    with local_client(tmp_path, transport) as client:
        scope, path = setup(client)
        assert grant(client, profile(client)).status_code == 201
        ids = approved(preview(client, path))
        other = approved(preview(client, path, QUESTIONS[:1]))
        with ThreadPoolExecutor() as pool:
            future = pool.submit(confirm, client, path, ids)
            try:
                assert started.wait(5)
                assert confirm(client, path, ids).status_code == 202
                assert confirm(client, path, other).json()["code"] == "dispatch_busy"
                client.app.state.engine.sessions.save_group_card(scope.rsplit("/", 1)[1], "khanh", "Later edits")
            finally:
                release.set()
            snapshot = future.result().json()
        assert snapshot["stale"]
        assert confirm(client, path, ids).json() == snapshot


def test_native_reconciles_interrupted_reservation(tmp_path):
    with local_client(tmp_path) as client:
        scope, path = setup(client)
        assert grant(client, profile(client)).status_code == 201
        service = client.app.state.native_decisions
        ids = approved(preview(client, path))
        pending = service.previews[ids["preview_id"]]
        decision_id = str(uuid4())
        snapshot = {**pending.proof, "id": decision_id, "schema_version": 3, "created_at": "clock",
                    "answers": {}, "mode": "native", "profile_revision": pending.revision, "mapping_version": 1}
        with service.journal.transaction() as db:
            service.journal.reserve(db, DecisionConfirmation(**ids), pending.grant_id, snapshot)
    with local_client(tmp_path) as client:
        saved = confirm(client, path, ids).json()
        assert saved["id"] == decision_id and saved["dispatch_state"] == "outcome_unknown"
        assert saved["adapter_calls"] is None and len(saved["answers"]) == 3
        assert confirm(client, path, ids).json() == saved
        assert client.get(scope + "/decisions/" + decision_id + DEBUG).json() == saved
        assert client.get(PROFILE_PATH + DEBUG).json()["grant"]["reserved"]["max_dispatches"] == 1


def test_native_npc_without_player_event_and_exact_single_question(tmp_path):
    posts = []

    def transport(request):
        posts.append(request)
        return httpx.Response(200, json=response_payload(
            answers={"speak_now": {"type": "noul", "noul": 0.25}}))

    with local_client(tmp_path, transport) as client:
        group = create_group(client)
        session = group["id"]
        storage = client.app.state.engine.sessions
        round_id = storage.append_group_round(session, "PRIVATE_PLAYER_INPUT", [
            {"speaker_id": "ha", "content": "VISIBLE_NPC_INPUT", "observer_ids": ["ha", "khanh"]},
        ], player_observer_ids=["ha", "player"])
        path = f"/api/sessions/{session}/rounds/{round_id}"
        assert grant(client, profile(client)).status_code == 201
        data = confirm(client, path, approved(preview(client, path, QUESTIONS[:1]))).json()
        assert data["answers"]["speak_now"]["result"] == {"value": 0.25}
        assert data["projection"]["current_round"] == [{"speaker_id": "ha", "content": "VISIBLE_NPC_INPUT"}]
        assert b"PRIVATE_PLAYER_INPUT" not in posts[0].content


@pytest.mark.parametrize(("status", "error", "dispatch_state"), [
    (302, "provider_error", "completed"),
    (None, "timeout", "outcome_unknown"),
])
def test_native_dispatch_fails_once_without_retry_or_redirect(tmp_path, status, error, dispatch_state):
    calls = []

    async def transport(request):
        calls.append(request)
        if status is None:
            await asyncio.sleep(1)
        return httpx.Response(status, headers={"location": "https://elsewhere.invalid/receive"}, json={})

    with local_client(tmp_path, transport) as client:
        _, path = setup(client)
        assert grant(client, profile(client, timeout_ms=50)).status_code == 201
        ids = approved(preview(client, path))
        value = confirm(client, path, ids).json()
        assert value["error"]["code"] == error and value["dispatch_state"] == dispatch_state
        assert confirm(client, path, ids).json() == value
        assert len(calls) == 1


def test_v2_snapshot_bytes_and_quota_are_unchanged_by_native(tmp_path, prepared):
    def transport(request):
        return httpx.Response(200, json=response_payload()) if str(request.url) == ENDPOINT else provider(request)

    with local_client(tmp_path, transport) as client:
        scope, relative, _ = setup_experimental(client)
        path = scope + relative
        confirmation = approved(preview_experimental(client, path))
        v2 = client.post(path + "/live-decisions" + DEBUG, json=confirmation).json()
        v2_path = tmp_path / "decision-snapshots" / (v2["id"] + ".json")
        original_bytes = v2_path.read_bytes()
        experimental_grant = client.get("/api/decision-grant" + DEBUG).json()
        assert grant(client, profile(client)).status_code == 201
        v3 = confirm(client, path, approved(preview(client, path))).json()
        assert v3["schema_version"] == 3
        assert v2_path.read_bytes() == original_bytes
        assert client.get("/api/decision-grant" + DEBUG).json() == experimental_grant
        assert client.get(scope + "/decisions/" + v2["id"] + DEBUG).json() == v2
