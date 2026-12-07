import asyncio
import json
import subprocess
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from uuid import uuid4

import httpx
import pytest

from magical_engine.decision import DecisionRequestError
from magical_engine.decision_profile import LocalExactCounter, RuntimeBinding, digest
from test_l21 import WORLD, create_group, local_client
from test_l22 import configure
from test_l31 import NQ


DEBUG = "?view=authoritative"
ENDPOINT = "https://decision.invalid/v1"
MODEL = "dynamic-model"
KEY = "decision-only-secret"
ROLEPLAY_KEY = "roleplay-only-secret"
LIMITS = {"max_dispatches": 3, "total_prompt_tokens": 1800, "total_completion_tokens": 384}
PROFILE = {
    "enabled": True, "expected_revision": None, "base_url": ENDPOINT, "model": MODEL,
    "context_window": 4096, "max_output_tokens": 128,
    "budget_policy": {**LIMITS, "per_input_prompt_tokens": 600, "per_input_completion_tokens": 128},
}
QUESTION = {"npc_id": "khanh", "question_id": "speak_now", "question_version": 1}


def binding(path: Path, template="a" * 64):
    binary = (path / "counter").resolve()
    vocabulary = (path / "vocab.gguf").resolve()
    binary.write_bytes(b"counter")
    vocabulary.write_bytes(b"vocab")
    return RuntimeBinding(
        base_url=ENDPOINT, model=MODEL, runtime_fingerprint="b" * 64, response_fingerprint="runtime-fixture",
        counter_executable=binary, counter_sha256=digest(b"counter"), vocabulary_gguf=vocabulary,
        vocabulary_sha256=digest(b"vocab"), template_sha256=template, gateway_mode="llama_cpp_qwen_chat",
        context_window=4096, max_total_output_tokens=128,
    )


@pytest.fixture
def prepared(tmp_path, monkeypatch):
    monkeypatch.setenv("MAGICAL_ENGINE_DECISION_ALLOWED_BASE_URL", ENDPOINT)
    monkeypatch.setenv("MAGICAL_ENGINE_DECISION_API_KEY", KEY)
    monkeypatch.setenv("MAGICAL_ENGINE_API_KEY", ROLEPLAY_KEY)
    runtime = binding(tmp_path)
    (tmp_path / "decision-runtime-binding.json").write_text(runtime.model_dump_json(), encoding="utf-8")

    async def count(_self, _binding, body):
        assert body["chat_template_kwargs"] == {"enable_thinking": False}
        assert not body["stream"] and body["reasoning_effort"] == "none"
        return 450

    monkeypatch.setattr(LocalExactCounter, "count", count)
    return runtime


def setup(client, *, grant=True):
    group = create_group(client)
    engine = client.app.state.engine
    engine.sessions.save_group_card(group["id"], "ha", "HIDDEN_CARD_331")
    round_id = engine.sessions.append_group_round(group["id"], "Câu hỏi công khai", [
        {"speaker_id": "ha", "content": "HIDDEN_EVENT_331", "observer_ids": ["ha", "player"]},
    ])
    response = client.put("/api/decision-inference" + DEBUG, json=PROFILE)
    assert response.status_code == 200, response.text
    revision = response.json()["profile"]["revision"]
    if grant:
        issue(client, revision)
    return f"/api/sessions/{group['id']}", f"/rounds/{round_id}", revision


def issue(client, revision, expected=None, **limits):
    response = client.post("/api/decision-grant" + DEBUG,
                           json={**LIMITS, **limits, "profile_revision": revision, "expected_grant_id": expected})
    assert response.status_code == 201, response.text
    return response.json()


def prepare(client, path, **question):
    response = client.post(path + "/live-decision-preview" + DEBUG, json={**QUESTION, **question})
    assert response.status_code == 200, response.text
    return response.json()


def approved(preview):
    assert preview["ready"], preview
    return {"preview_id": preview["preview_id"], "confirmation_id": str(uuid4())}


def provider(request, content='{"value":0.25}', **overrides):
    assert request.headers["Authorization"] == f"Bearer {KEY}"
    assert str(request.url) == ENDPOINT + "/chat/completions"
    return httpx.Response(200, json={
        "model": MODEL, "system_fingerprint": "runtime-fixture",
        "choices": [{"finish_reason": "stop", "message": {"content": content}}],
        "usage": {"prompt_tokens": 450, "completion_tokens": 12, "total_tokens": 462}, **overrides,
    })


@pytest.mark.parametrize(("name", "content", "value_source"), [
    ("speak_now", '{"value":0.25}', "model_assigned_score"),
    ("conversation_action", '{"distribution":[{"id":"wait","value":0.8},{"id":"ask","value":0.1},{"id":"respond","value":0.1}]}',
     "model_assigned_score"),
    ("response_urgency", '{"level_id":"medium"}', "ordinal"),
])
def test_live_projection_contract_and_credential_isolation(tmp_path, prepared, name, content, value_source):
    posts = []

    def respond(request):
        posts.append(request)
        return provider(request, content)

    with local_client(tmp_path, respond) as client:
        configure(client, base_url="https://roleplay.invalid/v1")
        roleplay_config = (tmp_path / "inference.json").read_bytes()
        scope, round_path, _ = setup(client)
        path = scope + round_path
        pre = prepare(client, path, question_id=name)
        assert pre["budget"]["prompt_exact"] == 450 and not posts
        assert not any(marker in json.dumps(pre) for marker in ("HIDDEN_CARD_331", "HIDDEN_EVENT_331", ROLEPLAY_KEY, KEY))
        assert [msg["role"] for msg in pre["request"]["messages"]] == ["system", "user"]
        assert json.loads(pre["request"]["messages"][1]["content"])["context"] == pre["projection"]
        assert pre["projection"]["sources"]["system_prompt"] not in pre["request"]["messages"][0]["content"]
        before = client.get(scope + DEBUG).json()
        value = approved(pre)
        result = client.post(path + "/live-decisions" + DEBUG, json=value).json()
        assert result["error"] is None and result["value_source"] == value_source
        assert result["schema_version"] == 2 and result["projection_fingerprint"] != result["request_hash"]
        assert result["adapter_calls"] == 1 and result["usage"]["completion_tokens"] == 12
        assert json.loads(posts[0].content) == pre["request"] == result["request"]
        assert client.get(scope + "/decisions/" + result["id"]).status_code == 404
        assert client.get("/api/decision-inference").status_code == 404
        assert client.post(path + "/live-decisions" + DEBUG, json=value).json() == result
        different_scope = f"/api/sessions/{uuid4()}{round_path}/live-decisions{DEBUG}"
        assert client.post(different_scope, json=value).status_code == 404
        assert len(posts) == 1 and client.get(scope + DEBUG).json() == before
        assert (tmp_path / "inference.json").read_bytes() == roleplay_config
        assert KEY not in (tmp_path / "decision-inference.json").read_text(encoding="utf-8")


def test_grant_lifecycle_and_restart(tmp_path, prepared):
    with local_client(tmp_path) as client:
        scope, round_path, revision = setup(client, grant=False)
        assert "grant_unavailable" in prepare(client, scope + round_path)["reasons"]
        old = issue(client, revision)
        replaced = issue(client, revision, old["id"])
        assert replaced["id"] != old["id"]
        assert client.delete("/api/decision-grant/" + old["id"] + DEBUG).status_code == 409
        result = client.put("/api/decision-inference" + DEBUG, json={**PROFILE, "expected_revision": revision})
        assert result.json()["grant"]["state"] == "revision_mismatch"
    with local_client(tmp_path) as client:
        grant = client.get("/api/decision-grant" + DEBUG).json()
        assert grant["id"] == replaced["id"] and grant["state"] == "revision_mismatch"
        assert client.delete("/api/decision-grant/" + grant["id"] + DEBUG).status_code == 204
        assert client.get("/api/decision-grant" + DEBUG).json() is None


def test_decision_and_roleplay_send_different_keys_to_different_endpoints(tmp_path, prepared):
    destinations = []

    def respond(request):
        destinations.append(request.url.host)
        if request.url.host == "roleplay.invalid":
            assert request.headers["authorization"] == f"Bearer {ROLEPLAY_KEY}"
            assert "response_format" not in json.loads(request.content)
            return httpx.Response(200, json={"model": "solo", "choices": [
                {"message": {"content": "Mình chờ nhé."}, "finish_reason": "stop"},
            ]})
        return provider(request)

    with local_client(tmp_path, respond) as client:
        configure(client, base_url="https://roleplay.invalid/v1", model="solo", streaming=False)
        scope, round_path, _ = setup(client)
        path = scope + round_path
        assert client.post(path + "/live-decisions" + DEBUG, json=approved(prepare(client, path))).json()["error"] is None
        solo = client.post("/api/sessions", json={"world_id": WORLD, "npc_id": "khanh"}).json()
        response = client.post(f"/api/sessions/{solo['id']}/turns", json={"text": "Chào Khánh"})
        assert response.is_success and "Mình chờ nhé." in response.text
        assert destinations == ["decision.invalid", "roleplay.invalid"]


def test_binding_and_budget_prevent_dispatch(tmp_path, prepared, monkeypatch):
    with local_client(tmp_path) as client:
        scope, round_path, revision = setup(client)
        path = scope + round_path
        assert client.post(path + "/live-decision-preview" + DEBUG,
                           json={**QUESTION, "question": "private"}).status_code == 422
        assert client.post(path + "/live-decision-preview" + DEBUG,
                           json={**QUESTION, "question_version": 2}).status_code == 422
        monkeypatch.delenv("MAGICAL_ENGINE_DECISION_API_KEY")
        assert "credential_missing" in prepare(client, path)["reasons"]
        monkeypatch.setenv("MAGICAL_ENGINE_DECISION_API_KEY", KEY)
        monkeypatch.setenv("MAGICAL_ENGINE_DECISION_ALLOWED_BASE_URL", "https://elsewhere.invalid/v1")
        assert "endpoint_unbound" in prepare(client, path)["reasons"]
        grant = client.get("/api/decision-grant" + DEBUG).json()
        issue(client, revision, grant["id"], total_prompt_tokens=449)
        assert "budget_exceeded" in prepare(client, path)["reasons"]
        (tmp_path / "decision-runtime-binding.json").unlink()
        assert "capability_unverified" in prepare(client, path)["reasons"]


@pytest.mark.parametrize(("scenario", "expected"), [
    ("invalid", "invalid_response"), ("refusal", "refusal"), ("length", "incomplete_response"),
    ("thinking", "runtime_drift"), ("identity", "runtime_drift"), ("usage", "runtime_drift"),
    ("timeout", "timeout"), ("redirect", "provider_error"),
    ("top_error", "provider_error"), ("top_refusal", "refusal"), ("error_and_refusal", "provider_error"),
    ("missing_choices", "invalid_response"), ("malformed_choices", "invalid_response"),
    ("malformed_json", "invalid_response"),
])
def test_failed_attempt_is_charged_once(tmp_path, prepared, scenario, expected):
    calls = []

    def respond(request):
        calls.append(request)
        if scenario == "invalid":
            return provider(request, '{"value":2}')
        if scenario == "top_error":
            return provider(request, error={"message": "do not save raw error", "code": KEY})
        if scenario == "top_refusal":
            return provider(request, refusal="do not save raw error")
        if scenario == "error_and_refusal":
            return provider(request, error={}, refusal={"message": KEY})
        if scenario == "missing_choices":
            return httpx.Response(200, json={"model": MODEL, "system_fingerprint": "runtime-fixture"})
        if scenario == "malformed_choices":
            return provider(request, choices={"0": {"message": {"content": '{"value":0.25}'}}})
        if scenario == "malformed_json":
            return httpx.Response(200, content=b'{"choices":')
        if scenario in ("refusal", "length", "thinking"):
            return provider(request, choices=[{"finish_reason": "length" if scenario == "length" else "stop",
                                               "message": {"content": '{"value":0.25}',
                                                           "refusal": "private" if scenario == "refusal" else None,
                                                           "reasoning_content": "hidden" if scenario == "thinking" else None}}])
        if scenario == "identity":
            return provider(request, system_fingerprint="other")
        if scenario == "usage":
            return provider(request, usage={"prompt_tokens": 451, "completion_tokens": 12})
        if scenario == "timeout":
            raise httpx.ReadTimeout("do not save raw error")
        return httpx.Response(307, headers={"Location": "https://untrusted.invalid/"})

    with local_client(tmp_path, respond) as client:
        scope, round_path, _ = setup(client)
        path = scope + round_path
        confirm = approved(prepare(client, path))
        result = client.post(path + "/live-decisions" + DEBUG, json=confirm).json()
        assert result["error"]["code"] == expected and result["result"] is None
        assert "hidden" not in json.dumps(result) and "do not save raw error" not in json.dumps(result)
        assert KEY not in json.dumps(result)
        if scenario in ("top_error", "top_refusal", "error_and_refusal", "malformed_choices"):
            assert result["http_status"] == 200 and result["usage"]["prompt_tokens"] == 450
        assert client.post(path + "/live-decisions" + DEBUG, json=confirm).json() == result
        grant = client.get("/api/decision-grant" + DEBUG).json()
        assert grant["reserved"] == {"max_dispatches": 1, "total_prompt_tokens": 450, "total_completion_tokens": 128}
        assert len(calls) == 1
        if expected == "runtime_drift":
            assert "runtime_drift" in prepare(client, path)["reasons"]
            rotated = client.put("/api/decision-inference" + DEBUG, json={
                **PROFILE, "expected_revision": grant["profile_revision"],
            }).json()["profile"]["revision"]
            issue(client, rotated, grant["id"])
            assert "runtime_drift" in prepare(client, path)["reasons"]


def test_stale_preview_and_concurrent_confirmation(tmp_path, prepared):
    entered = threading.Event()
    release = threading.Event()
    calls = []

    async def respond(request):
        calls.append(request)
        entered.set()
        assert await asyncio.to_thread(release.wait, 5)
        return provider(request)

    with local_client(tmp_path, respond) as client:
        scope, round_path, _ = setup(client)
        path = scope + round_path
        stale = approved(prepare(client, path))
        assert client.put(scope + "/characters/khanh/card", json={"card": "Card khác"}).is_success
        assert client.post(path + "/live-decisions" + DEBUG, json=stale).json()["code"] == "stale_preview"
        assert not calls
        ready = approved(prepare(client, path))
        other = approved(prepare(client, path))
        endpoint = path + "/live-decisions" + DEBUG
        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(client.post, endpoint, json=ready)
            try:
                assert entered.wait(3)
                repeated = client.post(endpoint, json=ready)
                assert repeated.status_code == 202
                assert client.post(endpoint, json=other).json()["code"] == "dispatch_busy"
                assert client.put(scope + "/characters/khanh/card", json={"card": "Card thứ ba"}).is_success
            finally:
                release.set()
            result = future.result(5).json()
        assert result["stale"] and result["projection"]["sources"]["character_card"] == "Card khác"
        assert client.get(scope + "/decisions/" + result["id"] + DEBUG).json()["stale"] and len(calls) == 1


def test_recovery_respects_process_lock_and_existing_v1_v2(tmp_path, prepared):
    with local_client(tmp_path, provider) as client:
        scope, round_path, _ = setup(client)
        path = scope + round_path
        v1 = client.post(path + "/decisions" + DEBUG, json={"npc_id": "khanh", "question": NQ}).json()
        live = client.post(path + "/live-decisions" + DEBUG, json=approved(prepare(client, path))).json()
        cached = (tmp_path / "decision-snapshots" / f"{live['id']}.json").read_bytes()
        journal = client.app.state.live_decisions.journal
        with journal.transaction() as db:
            db.execute("UPDATE decision_attempt SET finished=0 WHERE id=?", (live["id"],))
        # A separate process can prove that reconciliation must wait on an active owner.
        script = ("import sqlite3,sys; d=sqlite3.connect(sys.argv[1]); "
                  "d.execute('BEGIN EXCLUSIVE'); print('locked',flush=True); sys.stdin.readline()")
        with subprocess.Popen([sys.executable, "-c", script, str(journal.lock_path)],
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True) as child:
            try:
                assert child.stdout.readline().strip() == "locked"
                with journal.worker() as owns_lock:
                    assert not owns_lock
                assert client.get(scope + "/decisions/" + live["id"] + DEBUG).status_code == 200
                assert not journal.lookup(decision=live["id"])[0]["finished"]
            finally:
                child.stdin.write("\n")
                child.stdin.flush()
    with local_client(tmp_path) as client:
        journal = client.app.state.live_decisions.journal
        assert client.get(scope + "/decisions/" + v1["id"] + DEBUG).json() == v1
        assert client.get(scope + "/decisions/" + live["id"] + DEBUG).status_code == 200
        assert journal.lookup(decision=live["id"])[0]["finished"]
        file = tmp_path / "decision-snapshots" / f"{live['id']}.json"
        assert file.read_bytes() == cached
        pending = str(uuid4())
        row = journal.lookup(decision=live["id"])[0]
        snapshot = json.loads(row["pending_snapshot"])
        snapshot.update(id=pending, confirmation_id=str(uuid4()))
        with journal.transaction() as db:
            db.execute("""
                INSERT INTO decision_attempt (id,preview_id,confirmation_id,grant_id,session_id,round_id,
                    prompt_tokens,completion_tokens,pending_snapshot) VALUES (?,?,?,?,?,?,?,?,?)
            """, (pending, str(uuid4()), snapshot["confirmation_id"], row["grant_id"], row["session_id"],
                  row["round_id"], 450, 128, json.dumps(snapshot)))
        recovered = client.get(scope + "/decisions/" + pending + DEBUG).json()
        assert recovered["dispatch_state"] == "outcome_unknown" and recovered["adapter_calls"] is None
        assert recovered["error"]["code"] == "dispatch_outcome_unknown"
        assert client.get("/api/decision-grant" + DEBUG).json()["reserved"]["max_dispatches"] == 2


def test_local_counter_verifies_file_and_template_identity(tmp_path, monkeypatch):
    template = "synthetic-template"
    config = binding(tmp_path, digest(template.encode()))
    seen = []

    class Process:
        returncode = 0

        async def communicate(self, raw):
            seen.append(json.loads(raw))
            return json.dumps({"tokens": 47, "template": template}).encode(), None

    async def run(*args, **options):
        assert args == (str(config.counter_executable), str(config.vocabulary_gguf))
        assert "MAGICAL_ENGINE_DECISION_API_KEY" not in options["env"]
        return Process()

    monkeypatch.setattr(asyncio, "create_subprocess_exec", run)
    counter = LocalExactCounter(tmp_path)
    assert asyncio.run(counter.count(config, {"messages": []})) == 47
    with pytest.raises(DecisionRequestError, match="Không xác minh"):
        asyncio.run(counter.count(config.model_copy(update={"template_sha256": "f" * 64}), {}))
    config.vocabulary_gguf.write_bytes(b"changed")
    with pytest.raises(DecisionRequestError, match="Không xác minh"):
        asyncio.run(counter.count(config, {}))
    assert seen == [{"messages": []}, {}]
