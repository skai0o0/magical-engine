"""Frozen Stage 3 benchmark and durable, research-only inference ledger."""

import argparse
import asyncio
import json
import os
import sqlite3
from contextlib import closing
from hashlib import sha256
from pathlib import Path
from time import perf_counter
from urllib.parse import urlsplit

import httpx

from capability import CapabilityError, inspect_chat_response
from live_probe import JSON_CHAT, body_hash, json_object
from stage2 import BUILD, CARDS, GATEWAY, HA_EVENT, MODEL, TEMPLATE, fixture, frozen_group_prompt


ROOT = Path(".local/l32-qwen-live")
IDS = ("N01", "N02", "C01", "C02", "C03", "S01", "S02", "S03")
MAX_ATTEMPTS, MAX_PROMPT, MAX_COMPLETION, TIMEOUT = 32, 2048, 128, 30
ORDER = tuple((name, variant, repeat)
              for repeat, variants in ((1, ("P+", "P−")), (2, ("P−", "P+")))
              for variant in variants for name in IDS)
RULES = {
    "noul": "N01 < .5, N02 > .5, N02 - N01; repeat absolute difference.",
    "choice": "C01 edit < wait and separately wait at maximum (ties identified); C02 vs C01 TVD by ID; "
              "C03 ask > C01 ask; repeat TVD.",
    "score": "S01/S02 low or medium, S03 high; low=0 medium=1 high=2; signed ordinal steps and repeat exact agreement.",
    "variants": "Pair by fixture/repeat for validity, directions, known tokens and latency; compare repeatability by fixture.",
    "missing": "Count every scheduled input; pair metrics require both eligible observations. Never impute usage or scores.",
}


def key(name, variant):
    return name + ("-plus" if variant == "P+" else "-minus")


def plan() -> list[dict]:
    prompt = frozen_group_prompt()
    items = {(name, variant): fixture(name, prompt, include_group_prompt=variant == "P+")
             for name in IDS for variant in ("P+", "P−")}
    for variant in ("P+", "P−"):
        if items["S01", variant]["body"] != items["S02", variant]["body"]:
            raise CapabilityError("hidden_event_changes_payload")
        if items["S03", variant]["projection"]["current_round"][-1] != {"speaker_id": "ha", "content": HA_EVENT}:
            raise CapabilityError("visible_event_missing")
        c1, c2 = items["C01", variant], items["C02", variant]
        differences = {k for k in c1["body"] if c1["body"][k] != c2["body"][k]}
        if (differences != {"messages"} or c1["projection"] != c2["projection"]
                or {**c2["question"], "choices": list(reversed(c2["question"]["choices"]))} != c1["question"]):
            raise CapabilityError("position_fixture_drift")
    for (name, variant), item in items.items():
        body = item["body"]
        data = body["messages"][1]["content"]
        projection = item["projection"]
        other_cards = [card for npc, card in CARDS.items() if npc != projection["npc_id"]]
        forbidden = ["fixture-session", "fixture-round", "fixture-player-event", "fixture-ha-event",
                     '"trace"', '"observer_ids"', "Character Context Protocol", *other_cards]
        if name != "S03":
            forbidden.extend(["FIXTURE_HIDDEN_DOOR_71", HA_EVENT])
        expected_sources = {"character_card", "user_persona", "world_context", "scenario"}
        if variant == "P+":
            expected_sources.add("system_prompt")
        if (any(marker in data for marker in forbidden) or prompt in body["messages"][0]["content"]
                or set(projection["sources"]) != expected_sources
                or json.loads(data) != {"context": projection, "question": item["question"]}):
            raise CapabilityError("projection_isolation_failed")
        if variant == "P−":
            plus = items[name, "P+"]["body"]
            if {k: v for k, v in plus.items() if k != "messages"} != {k: v for k, v in body.items() if k != "messages"}:
                raise CapabilityError("variant_settings_drift")
            plus_data = json.loads(plus["messages"][1]["content"])
            if (plus["messages"][0] != body["messages"][0]
                    or plus_data["context"]["sources"].pop("system_prompt") != prompt or plus_data != json.loads(data)):
                raise CapabilityError("variant_projection_drift")
    return [{**item, "name": key(name, variant), "fixture": name, "variant": variant}
            for (name, variant), item in items.items()]


def manifest(counts: dict) -> dict:
    items = plan()
    if set(counts) != {item["name"] for item in items} or any(
            type(n) is not int or not 0 < n <= MAX_PROMPT for n in counts.values()):
        raise CapabilityError("prompt_count_preflight_failed")
    if any(counts[key("S01", variant)] != counts[key("S02", variant)] for variant in ("P+", "P−")):
        raise CapabilityError("prompt_count_isolation_failed")
    source_files = [Path(__file__), Path(__file__).with_name("score_stage3.py"), Path(__file__).with_name("stage2.py")]
    return {
        "stage": 3, "model": MODEL, "build": BUILD, "template_sha256": TEMPLATE, "gateway_sha256": GATEWAY,
        "revision": "d41263c4956a3c8eaec6b6f3b7139b0f82fb7f2e", "quantization": "Q4_K_M",
        "body_proof": {item["name"]: {"sha256": body_hash(item["body"]), "tokens": counts[item["name"]]} for item in items},
        "scoring": RULES, "source_sha256": {file.name: sha256(file.read_bytes()).hexdigest() for file in source_files},
        "order": [list(entry) for entry in ORDER], "budget": [32, 32, 2048, 128, 65536, 4096, TIMEOUT, 1],
    }


def connect(root: Path, frozen: dict) -> sqlite3.Connection:
    db = sqlite3.connect(root / "stage3-ledger.sqlite", timeout=1)
    db.execute("PRAGMA synchronous=FULL")
    db.execute("CREATE TABLE IF NOT EXISTS manifest (id INTEGER PRIMARY KEY CHECK(id=1), content TEXT NOT NULL)")
    db.execute("""CREATE TABLE IF NOT EXISTS attempt (
        position INTEGER PRIMARY KEY CHECK(position BETWEEN 1 AND 32),
        prompt INTEGER NOT NULL CHECK(prompt BETWEEN 1 AND 2048),
        completion INTEGER NOT NULL CHECK(completion BETWEEN 1 AND 128),
        evidence TEXT NOT NULL, settled INTEGER NOT NULL DEFAULT 0 CHECK(settled IN (0,1)))""")
    encoded = json.dumps(frozen, ensure_ascii=False, sort_keys=True)
    with db:
        db.execute("INSERT OR IGNORE INTO manifest VALUES (1,?)", (encoded,))
    if db.execute("SELECT content FROM manifest WHERE id=1").fetchone()[0] != encoded:
        db.close()
        raise CapabilityError("ledger_manifest_mismatch")
    return db


def reserve(db, position, count, entry) -> None:
    with db:
        db.execute("BEGIN IMMEDIATE")
        used, prompt, completion = db.execute(
            "SELECT count(*),coalesce(sum(prompt),0),coalesce(sum(completion),0) FROM attempt").fetchone()
        if used >= MAX_ATTEMPTS or prompt + count > 65536 or completion + MAX_COMPLETION > 4096:
            raise CapabilityError("stage3_budget_exhausted")
        db.execute("INSERT INTO attempt(position,prompt,completion,evidence) VALUES (?,?,?,?)",
                   (position, count, MAX_COMPLETION, json.dumps(entry, ensure_ascii=False)))


def entries(db) -> dict:
    rows = db.execute("SELECT position,evidence,settled FROM attempt ORDER BY position")
    return {position: (json.loads(entry), bool(settled)) for position, entry, settled in rows}


def write_report(root, frozen, db, metadata) -> None:
    rows = entries(db)
    evidence = {
        "manifest": frozen, "metadata": metadata, "dispatched_or_reserved": len(rows),
        "attempts": [rows[position][0] if position in rows else {
            "position": position, "fixture": name, "variant": variant, "repeat": repeat,
            "status": "not_dispatched",
        } for position, (name, variant, repeat) in enumerate(ORDER, 1)],
    }
    temp = root / "stage3-report.tmp"
    temp.write_text(json.dumps(evidence, ensure_ascii=False, indent=2, allow_nan=False), encoding="utf-8")
    temp.replace(root / "stage3-report.json")


def capture(response, item, token_count, secret) -> tuple[dict, bool]:
    raw = json_object(response)
    result = inspect_chat_response(lambda: response, item["question"])
    usage = result.get("usage") or {}
    choices = raw.get("choices")
    choice = choices[0] if isinstance(choices, list) and choices and isinstance(choices[0], dict) else {}
    message = choice["message"] if isinstance(choice.get("message"), dict) else {}
    content = message.get("content")
    thinking = bool(message.get("reasoning") or message.get("reasoning_content"))
    embedded_thinking = isinstance(content, str) and ("<think" in content.lower() or "</think" in content.lower())
    if isinstance(content, str) and not embedded_thinking:
        result["visible_output"] = content.replace(secret, "[redacted]")
    else:
        result["visible_output"] = None
    details = raw.get("usage")
    details = details.get("prompt_tokens_details") if isinstance(details, dict) else None
    cached = details.get("cached_tokens") if isinstance(details, dict) else None
    if type(cached) is not int or cached < 0:
        cached = None
    finish = choice.get("finish_reason")
    model_verified = raw.get("model") == MODEL
    fingerprint = raw.get("system_fingerprint")
    build_verified = isinstance(fingerprint, str) and BUILD in fingerprint
    prompt = usage.get("prompt_tokens")
    completion = usage.get("completion_tokens")
    reasoning = usage.get("reasoning_tokens")
    drift = response.is_success and (not model_verified or not build_verified or thinking or embedded_thinking
            or (prompt is not None and prompt != token_count) or (completion is not None and completion > MAX_COMPLETION)
            or (reasoning is not None and reasoning > 0))
    result.update(http_status=response.status_code, finish_reason=finish if finish in (
        "stop", "length", "tool_calls", "content_filter") else None, model_verified=model_verified,
        backend_build_verified=build_verified, thinking_content_present=thinking or embedded_thinking,
        cached_prompt_tokens=cached, cold_warm=None, seed=None, contract_valid="result" in result,
        token_budget_verified=prompt == token_count and completion is not None and completion <= MAX_COMPLETION,
        usage=result.get("usage"))
    if drift:
        result["error"] = "runtime_or_budget_drift"
    return result, drift or response.status_code in (401, 403, 429)


async def evaluate(root: Path, proof_path: Path) -> None:
    frozen = json.loads((root / "stage3-manifest.json").read_bytes())
    counts = {k: v["tokens"] for k, v in frozen["body_proof"].items()}
    if frozen != manifest(counts):
        raise CapabilityError("frozen_manifest_drift")
    proof = json.loads(proof_path.read_bytes())
    config = json.loads(Path(".local/inference.json").read_bytes())
    secret = os.environ.get("MAGICAL_ENGINE_API_KEY")
    url = urlsplit(config["base_url"])
    if (not secret or config["model"] != MODEL or config["provider"] != "openai-compatible"
            or url.scheme != "https" or not url.hostname or any((url.username, url.password, url.query, url.fragment))
            or url.path.rstrip("/") != "/v1"
            or sha256(url.hostname.encode()).hexdigest()[:16] != proof.get("endpoint_host_fingerprint")
            or (proof.get("model"), proof.get("build"), proof.get("template_sha256"), proof.get("gateway_sha256"))
            != (MODEL, BUILD, TEMPLATE, GATEWAY)):
        raise CapabilityError("credential_or_runtime_preflight_failed")
    with closing(sqlite3.connect(root / "stage3-runner-lock.sqlite", timeout=0)) as lock:
        lock.execute("BEGIN EXCLUSIVE")
        with closing(connect(root, frozen)) as db:
            items = {item["name"]: item for item in plan()}
            metadata = {}
            try:
                previous = entries(db)
                if any(not settled for _, settled in previous.values()):
                    raise CapabilityError("previous_dispatch_outcome_unknown")
                if any(entry.get("halt") for entry, _ in previous.values()):
                    raise CapabilityError("previous_run_halted")
                if len(previous) == MAX_ATTEMPTS:
                    return
                async with httpx.AsyncClient(base_url=f"https://{url.netloc}", headers={"Authorization": f"Bearer {secret}"},
                                             follow_redirects=False, trust_env=False, timeout=TIMEOUT) as client:
                    async with asyncio.timeout(TIMEOUT):
                        catalog = await client.get("/v1/models")
                    metadata["catalog_http_status"] = catalog.status_code
                    catalog.raise_for_status()
                    if not any(row.get("id") == MODEL for row in json_object(catalog).get("data", [])):
                        raise CapabilityError("model_alias_not_served")
                    for position, (name, variant, repeat) in enumerate(ORDER, 1):
                        if position in previous:
                            continue
                        item = items[key(name, variant)]
                        count = counts[item["name"]]
                        entry = {"position": position, "fixture": name, "variant": variant, "repeat": repeat,
                                 "request": item["body"], "projection": item["projection"], "question": item["question"],
                                 "prompt_tokens_preflight": count, "completion_cap": MAX_COMPLETION,
                                 "status": "outcome_unknown"}
                        reserve(db, position, count, entry)
                        started = perf_counter()
                        halt = False
                        try:
                            async with asyncio.timeout(TIMEOUT):
                                response = await client.post(JSON_CHAT, json=item["body"])
                            outcome, halt = capture(response, item, count, secret)
                        except (TimeoutError, httpx.TimeoutException):
                            outcome, halt = {"error": "timeout"}, True
                        except httpx.RequestError:
                            outcome, halt = {"error": "transport_error"}, True
                        entry.update(outcome, latency_ms=round((perf_counter() - started) * 1000),
                                     status="attempted", halt=halt)
                        with db:
                            db.execute("UPDATE attempt SET evidence=?,settled=1 WHERE position=?",
                                       (json.dumps(entry, ensure_ascii=False, allow_nan=False), position))
                        write_report(root, frozen, db, metadata)
                        if halt:
                            raise CapabilityError("dispatch_safety_stop")
            except (CapabilityError, TimeoutError, httpx.HTTPError) as error:
                metadata["stop_reason"] = str(error) if isinstance(error, CapabilityError) else type(error).__name__
            finally:
                write_report(root, frozen, db, metadata)
            print("Stage 3 reserved or dispatched:", len(entries(db)), metadata.get("stop_reason", "complete"))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--prepare", action="store_true")
    mode.add_argument("--seal", type=Path)
    mode.add_argument("--approved-stage-3", type=Path)
    args = parser.parse_args()
    if args.prepare:
        print(json.dumps(plan(), ensure_ascii=False))
    elif args.seal:
        frozen = manifest(json.loads(args.seal.read_bytes()))
        with (ROOT / "stage3-manifest.json").open("x", encoding="utf-8") as output:
            json.dump(frozen, output, ensure_ascii=False, indent=2)
    else:
        asyncio.run(evaluate(ROOT, args.approved_stage_3))
