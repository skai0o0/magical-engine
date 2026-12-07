import json
from copy import deepcopy
from uuid import uuid4

import pytest

from magical_engine.context import ContextSelectionError, assemble_isolated
from test_l21 import create_group, local_client
from test_l22 import configure


CARDS = {
    "khanh": "  CARD_KHANH_41F · Khánh cẩn trọng.\r\n",
    "ha": "CARD_HA_7D0 · Hạ thích yên tĩnh.",
    "phuc": "CARD_PHUC_10B · Phúc thích trêu.",
}
PRIVATE = "  EVENT_RIENG_74A · Hạ ơi, nói riêng nhé.\r\n📝  "
RETELLING = "  EVENT_KE_LAI_35B · Hạ chỉ kể lại một phần.\n☔ "
CURRENT_INPUT = "EVENT_CURRENT_AN_F31 · Chưa nói với Khánh."
UNSEEN = "EVENT_VANG_723"
FUTURE = "EVENT_SAU_MOC_50A"


def seed_group(client):
    session_id = create_group(client)["id"]
    engine = client.app.state.engine
    store = engine.sessions
    for npc_id, card in CARDS.items():
        assert store.save_group_card(session_id, npc_id, card)
    public = store.append_group_round(session_id, " Công khai. \n", [
        {"speaker_id": "khanh", "content": "  Được. \n"}, {"speaker_id": "phuc", "content": "Ừ."},
    ])
    private = store.append_group_round(session_id, PRIVATE, [], player_observer_ids=["player", "ha"])
    completely_hidden = store.append_group_round(session_id, UNSEEN, [], player_observer_ids=["player"])
    current = store.append_group_round(session_id, CURRENT_INPUT, [
        {"speaker_id": "ha", "content": RETELLING, "observer_ids": ["ha", "khanh"]},
        {"speaker_id": "khanh", "content": "  Cảm ơn đã kể.  ", "observer_ids": ["khanh", "ha"]},
    ], player_observer_ids=["player", "ha"])
    future = store.append_group_round(session_id, FUTURE, [])
    return engine.get_session(session_id), public, private, completely_hidden, current, future


def test_isolated_projection_preserves_speaker_origin_and_filtered_order(tmp_path):
    with local_client(tmp_path) as client:
        session, public, private, completely_hidden, current, future = seed_group(client)
        original = deepcopy(session)
        rounds = {item["id"]: item for item in session["rounds"]}
        view, messages = assemble_isolated(session, "khanh", current)
        assert (view, messages) == assemble_isolated(session, "khanh", current)
        assert session == original
        assert [item["role"] for item in messages] == ["system", "user"]
        assert [item["round_id"] for item in view["history"]] == [public]
        assert view["current_user_input"] is None
        assert view["current_round"] == {"round_id": current, "events": [
            {"event_id": event["id"], "speaker_id": event["speaker_id"], "content": event["content"]}
            for event in rounds[current]["events"][1:]
        ]}
        assert view["current_round"]["events"][0]["speaker_id"] == "ha"
        assert view["current_round"]["events"][0]["content"] == RETELLING
        assert json.loads(messages[1]["content"]) == {
            "history": view["history"], "current_round": view["current_round"],
        }
        visible_events = view["history"][0]["events"] + view["current_round"]["events"]
        assert [event["event_id"] for event in visible_events] == [
            event["id"] for event in rounds[public]["events"] + rounds[current]["events"][1:]
        ]
        assert all(set(event) == {"event_id", "speaker_id", "content"} for event in visible_events)
        exposed = json.dumps([view, messages], ensure_ascii=False)
        for forbidden in ("EVENT_RIENG_74A", CURRENT_INPUT, UNSEEN, FUTURE,
                          private, completely_hidden, future, rounds[private]["events"][0]["id"],
                          rounds[current]["events"][0]["id"]):
            assert forbidden not in exposed


def test_three_npcs_get_own_card_and_explicit_public_roster(tmp_path):
    with local_client(tmp_path) as client:
        session, _public, private, _unseen, current, _future = seed_group(client)
        roster = [{"character_id": item["character_id"], "name": item["name"]} for item in session["participants"]]
        for npc, card in CARDS.items():
            view, messages = assemble_isolated(session, npc, current)
            assert view["selected_npc_id"] == npc
            assert view["public_roster"] == roster
            assert view["sources"]["character_card"] == card
            assert card in messages[0]["content"]
            for layer, content in session["context"].items():
                assert view["sources"][layer] == content and content in messages[0]["content"]
            exposed = json.dumps([view, messages], ensure_ascii=False)
            for other, other_card in CARDS.items():
                if other != npc:
                    assert other_card.split(" ·")[0].strip() not in exposed
            if npc == "ha":
                assert view["current_user_input"] == CURRENT_INPUT
                assert view["history"][-1]["round_id"] == private
                assert view["history"][-1]["events"][0]["content"] == PRIVATE
                assert messages[1]["content"].count(CURRENT_INPUT) == 1
            elif npc == "phuc":
                assert view["current_round"] is None and view["current_user_input"] is None
                assert "current_round" not in json.loads(messages[1]["content"])
                assert "EVENT_RIENG_74A" not in exposed and "EVENT_KE_LAI_35B" not in exposed
                assert current not in exposed


def test_first_private_player_event_does_not_create_fake_dialogue(tmp_path):
    with local_client(tmp_path) as client:
        session_id = create_group(client)["id"]
        engine = client.app.state.engine
        round_id = engine.sessions.append_group_round(
            session_id, PRIVATE, [], player_observer_ids=["player", "ha"],
        )
        session = engine.get_session(session_id)
        view, messages = assemble_isolated(session, "phuc", round_id)
        assert view["history"] == [] and view["current_round"] is None and view["current_user_input"] is None
        assert json.loads(messages[1]["content"]) == {"history": []}
        for npc, target in (("player", round_id), ("outside", round_id), ("ha", str(uuid4()))):
            with pytest.raises(ContextSelectionError):
                assemble_isolated(session, npc, target)


def test_preview_debug_gate_scope_budget_and_no_persistence(tmp_path):
    with local_client(tmp_path) as client:
        session, _public, _private, _unseen, current, _future = seed_group(client)
        session_id = session["id"]
        path = f"/api/sessions/{session_id}/rounds/{current}/context-preview"
        others, *_ = seed_group(client)
        assert client.get(path, params={"speaker_id": "khanh"}).status_code == 403
        assert client.get(path, params={"speaker_id": "khanh", "view": "player"}).status_code == 403
        debug = {"speaker_id": "khanh", "view": "authoritative"}
        for npc in ("player", "unknown"):
            assert client.get(path, params={**debug, "speaker_id": npc}).status_code == 404
        assert client.get(path.replace(session_id, others["id"]), params=debug).status_code == 404
        result = client.get(path, params=debug).json()
        assert result["budget"]["bytes_per_token"] == 3.0
        assert result["budget"]["window"] is None and result["budget"]["reserved"] is None
        configure(client, bytes_per_token=2.5, output_includes_reasoning=False, reasoning_reserve=100)
        configured = client.get(path, params=debug).json()
        assert configured["messages"] == result["messages"] and configured["context"] == result["context"]
        expected = 64 + sum(16 + (len(message["content"].encode("utf-8")) * 2 + 4) // 5
                            for message in result["messages"])
        assert configured["budget"] == {
            "estimated_input": expected, "bytes_per_token": 2.5, "reserved": 612, "window": 30000,
        }
        stored = client.app.state.engine.get_session(session_id)
        assert stored == session
        assert all(round_["generation_id"] is None for round_ in stored["rounds"])
        assert send_restricted_batch(client, session_id)["api_calls"] == 0


def send_restricted_batch(client, session_id):
    response = client.post(f"/api/sessions/{session_id}/turns", json={"text": "Kiểm tra chặn inference."})
    error, = response.text.splitlines()
    return json.loads(error)
