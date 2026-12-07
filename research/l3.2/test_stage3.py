import asyncio
import json
import sqlite3
from contextlib import closing
from hashlib import sha256

import httpx
import pytest

from score_stage3 import summarize, tvd
from stage2 import MODEL, BUILD, prepared_fixtures
from stage3 import ORDER, capture, connect, entries, manifest, plan, reserve
import stage3


def test_stage3_isolation_order_and_stage2_compatibility():
    items = {item["name"]: item for item in plan()}
    assert len(items) == 16 and len(set(ORDER)) == 32
    assert [ORDER[i][1:] for i in (0, 8, 16, 24)] == [("P+", 1), ("P−", 1), ("P−", 2), ("P+", 2)]
    for item in prepared_fixtures():
        assert items[item["name"] + "-plus"]["body"] == item["body"]
    for suffix in ("-plus", "-minus"):
        c01, c02 = [items[name + suffix] for name in ("C01", "C02")]
        assert c01["body"]["response_format"] == c02["body"]["response_format"]
        assert c01["question"]["choices"] == list(reversed(c02["question"]["choices"]))
        assert items["S01" + suffix]["body"] == items["S02" + suffix]["body"]


def test_ledger_survives_restart_and_never_reuses_attempt(tmp_path):
    frozen = manifest({item["name"]: 100 for item in plan()})
    with closing(connect(tmp_path, frozen)) as db:
        reserve(db, 1, 100, {"status": "outcome_unknown"})
    with closing(connect(tmp_path, frozen)) as db:
        assert entries(db) == {1: ({"status": "outcome_unknown"}, False)}
        with pytest.raises(sqlite3.IntegrityError):
            reserve(db, 1, 100, {"status": "duplicate"})
        for position in range(2, 33):
            reserve(db, position, 100, {"status": "outcome_unknown"})
        with pytest.raises(ValueError, match="stage3_budget_exhausted"):
            reserve(db, 33, 100, {})
    with pytest.raises(ValueError, match="ledger_manifest_mismatch"):
        connect(tmp_path, {**frozen, "stage": 4})


@pytest.mark.parametrize("prompt,halt", [(100, False), (101, True), (None, False)])
def test_telemetry_distinguishes_missing_usage_and_drift(prompt, halt):
    item = plan()[0]
    data = {"model": MODEL, "system_fingerprint": BUILD,
            "choices": [{"finish_reason": "stop", "message": {"content": '{"value":0.1}'}}]}
    if prompt is not None:
        data["usage"] = {"prompt_tokens": prompt, "completion_tokens": 9, "prompt_tokens_details": {"cached_tokens": 0}}
    response = httpx.Response(200, json=data, request=httpx.Request("POST", "https://test.invalid"))
    entry, should_halt = capture(response, item, 100, "synthetic-secret")
    assert should_halt == halt and entry["contract_valid"]
    assert entry["token_budget_verified"] == (prompt == 100)
    assert entry["cached_prompt_tokens"] == (0 if prompt is not None else None)
    assert entry["seed"] is None and entry["cold_warm"] is None


def test_statistics_align_choice_ids_and_keep_all_missing_rows():
    first = {"distribution": [{"id": "wait", "value": 0.7}, {"id": "edit", "value": 0.3}]}
    second = {"distribution": [{"id": "edit", "value": 0.4}, {"id": "wait", "value": 0.6}]}
    assert tvd(first, second) == 0.1
    report = {"attempts": [{"fixture": name, "variant": variant, "repeat": repeat, "status": "not_dispatched"}
                           for name, variant, repeat in ORDER]}
    report["attempts"][0].update(status="attempted", error="timeout")
    summary = summarize(json.loads(json.dumps(report)))
    assert summary["totals"]["P+"]["planned"] == 16
    assert summary["totals"]["P+"]["completed"] == 1
    assert summary["totals"]["P+"]["contract_valid"] == 0
    assert summary["totals"]["P+"]["prompt_tokens"] == {"known": 0, "sum_known": None}
    assert summary["contrasts"][0]["N02_minus_N01"] is None
    assert len(summary["variant_pairs"]) == 16


def test_runner_sends_only_frozen_slots_and_never_resends(tmp_path, monkeypatch):
    planned = plan()
    frozen = manifest({item["name"]: 100 for item in planned})
    monkeypatch.setattr(stage3, "plan", lambda: planned)
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".local").mkdir()
    (tmp_path / ".local/inference.json").write_text(json.dumps({
        "model": MODEL, "provider": "openai-compatible", "base_url": "https://fixture.invalid/v1",
    }))
    (tmp_path / "stage3-manifest.json").write_text(json.dumps(frozen))
    proof = tmp_path / "proof.json"
    proof.write_text(json.dumps({
        "model": MODEL, "build": BUILD, "template_sha256": stage3.TEMPLATE, "gateway_sha256": stage3.GATEWAY,
        "endpoint_host_fingerprint": sha256(b"fixture.invalid").hexdigest()[:16],
    }))
    monkeypatch.setenv("MAGICAL_ENGINE_API_KEY", "synthetic-secret")
    bodies = {item["name"]: item["body"] for item in planned}
    posts = []

    def respond(request):
        if request.method == "GET":
            return httpx.Response(200, json={"data": [{"id": MODEL}]})
        name, variant, _ = ORDER[len(posts)]
        assert json.loads(request.content) == bodies[stage3.key(name, variant)]
        posts.append(name)
        if len(posts) == 1:
            return httpx.Response(400, json={})
        return httpx.Response(200, json={
            "model": MODEL, "system_fingerprint": BUILD,
            "usage": {"prompt_tokens": 100, "completion_tokens": 8},
            "choices": [{"finish_reason": "stop", "message": {"content": '{"value":0.5}'}}],
        })

    client = httpx.AsyncClient
    monkeypatch.setattr(stage3.httpx, "AsyncClient", lambda **kwargs: client(
        transport=httpx.MockTransport(respond), **kwargs))
    asyncio.run(stage3.evaluate(tmp_path, proof))
    report = json.loads((tmp_path / "stage3-report.json").read_bytes())
    assert report["dispatched_or_reserved"] == len(posts) == 32
    assert report["attempts"][0]["error"] == "provider_error"
    asyncio.run(stage3.evaluate(tmp_path, proof))
    assert len(posts) == 32
