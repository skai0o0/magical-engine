import asyncio
import json
from copy import deepcopy
from uuid import UUID, uuid4

import pytest

import magical_engine.decision as decision
from test_l21 import create_group, local_client
from test_l22 import complete, configure
from test_l23 import open_round
from test_l242 import CARDS, CURRENT_INPUT, FUTURE, PRIVATE, RETELLING, UNSEEN, seed_group
from test_l243 import DEBUG, isolated_session, request_npc


NQ = {"kind": "noul", "question_id": "n", "text": "Nên lên tiếng?", "zero_label": "Chờ", "one_label": "Nói"}
CQ = {"kind": "choice", "question_id": "c", "text": "Làm gì tiếp?", "choices": [
    {"id": "wait", "label": "Chờ"}, {"id": "act", "label": "Hành động"},
]}
SQ = {"kind": "score", "question_id": "s", "text": "Mức khẩn cấp?", "levels": [
    {"id": "low", "label": "Thấp"}, {"id": "high", "label": "Cao"},
]}


def evaluate(client, root, *, npc="khanh", question=NQ, fixture="complete", view=DEBUG):
    return client.post(root + "/decisions" + view, json={"npc_id": npc, "question": question, "fixture": fixture})


def adapter_spy(client, monkeypatch):
    adapter = client.app.state.decisions.adapter
    run = adapter.evaluate
    calls = []

    async def evaluate(payload, fixture):
        calls.append(deepcopy(payload))
        return await run(payload, fixture)

    monkeypatch.setattr(adapter, "evaluate", evaluate)
    return calls


@pytest.mark.parametrize("raw", ['{"value":0}', '{"value":1}', '{"value":0.72}'])
def test_noul_domain_accepts_endpoints_and_fraction(raw):
    assert decision.validate_result(raw, NQ) == json.loads(raw)


@pytest.mark.parametrize("raw", [
    '{"value":-0.01}', '{"value":1.01}', '{"value":NaN}', '{"value":Infinity}', '{"value":-Infinity}',
    '{"value":"0.5"}', '{"value":true}', '{"value":null}', '{"value":0.5,"value":0.1}',
    '{"value":0.5,"value_source":"calibrated_probability"}',
    '{"value":0.5,"hidden_reasoning":"fixture"}',
])
def test_noul_rejects_invalid_numeric_and_extra_fields(raw):
    with pytest.raises(ValueError):
        decision.validate_result(raw, NQ)


@pytest.mark.parametrize(("second", "valid"), [
    ("0.499999", True), ("0.499998999999999999", False),
    ("0.500001", True), ("0.500001000000000001", False),
    ("0.499999000000000001", True), ("0.500000999999999999", True),
])
def test_choice_tolerance_measures_exact_json_numbers(second, valid):
    raw = '{"distribution":[{"id":"wait","value":0.5},{"id":"act","value":' + second + '}]}'
    if valid:
        assert decision.validate_result(raw, CQ) == json.loads(raw)
    else:
        with pytest.raises(ValueError, match="within tolerance"):
            decision.validate_result(raw, CQ)


@pytest.mark.parametrize("raw", [
    '{"distribution":[{"id":"wait","value":1}]}',
    '{"distribution":[{"id":"wait","value":0.5},{"id":"wait","value":0.5}]}',
    '{"distribution":[{"id":"wait","value":0.5},{"id":"other","value":0.5}]}',
    '{"distribution":[{"id":"wait","value":1.01},{"id":"act","value":-0.01}]}',
    '{"distribution":[{"id":"wait","value":NaN},{"id":"act","value":0}]}',
    '{"distribution":[{"id":"wait","value":Infinity},{"id":"act","value":0}]}',
    '{"distribution":[{"id":"wait","value":0.5,"value":0},{"id":"act","value":1}]}',
    '{"distribution":{"wait":1,"act":0}}',
])
def test_choice_rejects_bad_ids_format_and_values(raw):
    with pytest.raises(ValueError):
        decision.validate_result(raw, CQ)


@pytest.mark.parametrize("raw", ['{"level_id":"missing"}', '{"level_id":0.2}', '{"level_id":"low","value":0.2}'])
def test_score_rejects_unknown_levels_and_nonordinal_result(raw):
    with pytest.raises(ValueError):
        decision.validate_result(raw, SQ)


@pytest.mark.parametrize(("question", "result", "source"), [
    (NQ, {"value": 0.5}, "model_assigned_score"),
    (CQ, {"distribution": [{"id": "wait", "value": 1}, {"id": "act", "value": 0}]}, "model_assigned_score"),
    (SQ, {"level_id": "low"}, "ordinal"),
])
def test_fixture_evaluates_once_persists_and_scopes_snapshot(tmp_path, monkeypatch, question, result, source):
    with local_client(tmp_path) as client:
        session, _, _, _, current, _ = seed_group(client)
        scope = f"/api/sessions/{session['id']}"
        root = f"{scope}/rounds/{current}"
        calls = adapter_spy(client, monkeypatch)
        response = evaluate(client, root, question=question)
        assert response.is_success
        entry = response.json()
        assert entry["result"] == result and entry["error"] is None and entry["value_source"] == source
        assert entry["adapter"] == {"id": "offline-fixture", "offline": True, "fixture": "complete", "model": None}
        assert entry["adapter_calls"] == len(calls) == 1 and entry["latency_ms"] >= 0 and entry["usage"] is None
        assert calls[0] == {"context": entry["projection"], "question": question}
        assert entry["trace"]["round_id"] == current and entry["trace"]["last_observed_event_id"]
        assert str(entry["trace"]["last_observed_event_id"]) not in str(calls)
        snapshot_path = f"{scope}/decisions/{entry['id']}"
        assert client.get(snapshot_path).status_code == 404
        assert client.get(root + "/decisions?npc_id=khanh").status_code == 404
        assert client.get(root + "/decision-context?npc_id=khanh").status_code == 404
        assert evaluate(client, root, view="").status_code == 404 and len(calls) == 1
        assert client.get(f"/api/sessions/{uuid4()}/decisions/{entry['id']}" + DEBUG).status_code == 404
        assert client.get(root + "/decisions" + DEBUG + "&npc_id=phuc").json() == []
        summaries = client.get(root + "/decisions" + DEBUG + "&npc_id=khanh").json()
        assert summaries == [{"id": entry["id"], "created_at": entry["created_at"], "kind": question["kind"], "failed": False}]
        store = client.app.state.decisions.snapshots
        saved = tmp_path / "decision-snapshots" / f"{entry['id']}.json"
        assert json.loads(saved.read_text(encoding="utf-8")) == entry
        with pytest.raises(FileExistsError):
            store.create({**entry, "result": None})
        assert store.read(UUID(entry["id"])) == entry
        assert list(saved.parent.iterdir()) == [saved]

    with local_client(tmp_path) as client:
        assert client.get(snapshot_path + DEBUG).json() == entry


@pytest.mark.parametrize(("fixture", "code", "stage"), [
    ("timeout", "timeout", "adapter"),
    ("provider_error", "provider_error", "adapter"),
    ("invalid_response", "invalid_response", "validation"),
    ("interrupted", "invalid_response", "validation"),
])
def test_fixture_failure_is_persisted_without_retry_or_roleplay(tmp_path, monkeypatch, fixture, code, stage):
    with local_client(tmp_path) as client:
        session, _, _, _, current, _ = seed_group(client)
        scope = f"/api/sessions/{session['id']}"
        root = f"{scope}/rounds/{current}"
        before = client.get(scope + DEBUG).json()
        calls = adapter_spy(client, monkeypatch)
        snapshot = evaluate(client, root, fixture=fixture).json()
        assert snapshot["error"] == {"code": code, "stage": stage}
        assert snapshot["result"] is snapshot["value_source"] is snapshot["usage"] is None
        assert "raw_response" not in snapshot and "hidden_reasoning" not in snapshot
        assert snapshot["adapter_calls"] == len(calls) == 1
        assert client.get(f"{scope}/decisions/{snapshot['id']}" + DEBUG).json() == snapshot
        assert client.get(scope + DEBUG).json() == before


def test_actual_timeout_is_enforced(tmp_path, monkeypatch):
    with local_client(tmp_path) as client:
        session, _, _, _, current, _ = seed_group(client)
        root = f"/api/sessions/{session['id']}/rounds/{current}"
        attempts = []

        async def blocked(*_args):
            attempts.append("started")
            await asyncio.sleep(5)

        monkeypatch.setattr(decision, "TIMEOUT_SECONDS", 0.01)
        monkeypatch.setattr(client.app.state.decisions.adapter, "evaluate", blocked)
        result = evaluate(client, root).json()
        assert attempts == ["started"]
        assert result["error"] == {"code": "timeout", "stage": "adapter"}


def test_invalid_requests_dispatch_zero_and_save_nothing(tmp_path, monkeypatch):
    with local_client(tmp_path) as client:
        session, _, _, _, current, _ = seed_group(client)
        root = f"/api/sessions/{session['id']}/rounds/{current}"
        calls = adapter_spy(client, monkeypatch)
        bad = [
            evaluate(client, root, npc="not-in-session"),
            evaluate(client, root, npc="player"),
            evaluate(client, f"/api/sessions/{session['id']}/rounds/{uuid4()}"),
            evaluate(client, root, question={**NQ, "text": " "}),
            evaluate(client, root, question={**NQ, "zero_label": NQ["one_label"]}),
            evaluate(client, root, question={**CQ, "choices": [CQ["choices"][0]] * 2}),
            evaluate(client, root, question={**SQ, "levels": [SQ["levels"][0]] * 2}),
            evaluate(client, root, question={**NQ, "value_source": "calibrated_probability"}),
        ]
        repeated = json.dumps({"npc_id": "khanh", "question": NQ})[:-1] + ',"npc_id":"khanh"}'
        bad.append(client.post(root + "/decisions" + DEBUG, content=repeated, headers={"Content-Type": "application/json"}))
        monkeypatch.setenv("MAGICAL_ENGINE_API_KEY", "fixture-credential-do-not-save")
        bad.append(evaluate(client, root, question={**NQ, "text": "fixture-credential-do-not-save"}))
        assert all(response.status_code in (400, 404, 422) for response in bad)
        assert all(response.json()["adapter_calls"] == 0 and response.json()["code"] == "invalid_request" for response in bad)
        monkeypatch.setattr(decision, "MAX_PAYLOAD_BYTES", 5)
        budget = evaluate(client, root)
        assert budget.status_code == 413 and budget.json()["code"] == "budget_exceeded"
        assert not calls and not (tmp_path / "decision-snapshots").exists()


def test_decision_context_isolates_observed_dialogue_and_internal_trace(tmp_path, monkeypatch):
    with local_client(tmp_path) as client:
        session, _, _, _, current, _ = seed_group(client)
        root = f"/api/sessions/{session['id']}/rounds/{current}"
        calls = adapter_spy(client, monkeypatch)
        expected = {
            "khanh": (RETELLING, PRIVATE),
            "phuc": (None, RETELLING),
            "ha": (CURRENT_INPUT, UNSEEN),
        }
        for npc, (first, hidden) in expected.items():
            result = evaluate(client, root, npc=npc).json()
            projection = result["projection"]
            payload = calls[-1]
            assert client.get(root + "/decision-context" + DEBUG + f"&npc_id={npc}").json() == projection
            assert projection["sources"]["character_card"] == CARDS[npc]
            assert all(set(member) == {"character_id", "name"} for member in projection["public_roster"])
            assert hidden not in str(projection) and FUTURE not in str(projection)
            assert all(card not in str(projection) for other, card in CARDS.items() if other != npc)
            assert set(payload) == {"context", "question"} and payload["question"] == NQ
            assert session["id"] not in str(payload) and current not in str(payload)
            assert not {"event_id", "round_id", "current_user_input", "protocol"} & projection.keys()
            if first is None:
                assert "current_round" not in projection and "EVENT_RIENG_74A" not in str(projection)
            else:
                first_event = projection["current_round"][0]
                assert first_event == {"speaker_id": "ha" if npc == "khanh" else "player", "content": first}
            assert result["result"] == {"value": 0.5}


def test_decision_keeps_roleplay_payload_and_authoritative_state(tmp_path, monkeypatch):
    outbound = []

    def provider(request):
        outbound.append(json.loads(request.content))
        return complete("Phản hồi fixture.")

    with local_client(tmp_path, provider) as client:
        configure(client)
        sid, scope = isolated_session(client)
        opened = open_round(client, sid)
        root = f"{scope}/rounds/{opened['id']}"
        before = client.get(scope + DEBUG).json()
        calls = adapter_spy(client, monkeypatch)
        preview = root + "/context-preview" + DEBUG + "&speaker_id=phuc"
        preview_before = client.get(preview).json()
        marker = "DECISION_PRIVATE_877"
        result = evaluate(client, root, npc="ha", question={**NQ, "text": marker}).json()
        assert result["result"] == {"value": 0.5} and len(calls) == 1
        assert not outbound
        assert client.get(scope + DEBUG).json() == before
        assert client.get(preview).json() == preview_before
        assert marker not in client.get(scope).text and result["id"] not in client.get(scope).text
        _, _, done = request_npc(client, root, "phuc", None, debug=True)
        assert done["type"] == "done" and done["round"]["api_calls"] == 1
        assert len(outbound) == 1 and outbound[0]["messages"] == preview_before["messages"]
        assert marker not in str(outbound) and result["id"] not in str(outbound)
