import json
import sqlite3
from contextlib import closing
from copy import deepcopy
from uuid import uuid4

import pytest

from magical_engine.storage import SessionStore
from magical_engine.visibility import filter_observed_rounds
from test_l21 import create_group, local_client
from test_l22 import complete, configure, send
from test_l23 import change_mode, generate, open_round


def test_filter_preserves_ids_order_text_and_authoritative_history(tmp_path):
    store = SessionStore(tmp_path / "sessions.sqlite3")
    with local_client(tmp_path) as client:
        session_id = create_group(client)["id"]
    public_round = store.append_group_round(session_id, "E1 · Tất cả cùng nghe. ☔", [])
    limited_round = store.append_group_round(session_id, "E2 · Hạ ơi, nói riêng nhé.\r\n ", [
        {"speaker_id": "phuc", "content": "E3 · Trao đổi riêng.", "observer_ids": ["phuc", "khanh"]},
        {"speaker_id": "ha", "content": "E4 · Mình nghe.", "observer_ids": ["player", "ha"]},
        {"speaker_id": "khanh", "content": "E5 · Mọi người vào đi."},
    ], player_observer_ids=["ha", "player"])
    authoritative = store.get_group(session_id)["rounds"]
    before = deepcopy(authoritative)
    assert [round_["id"] for round_ in authoritative] == [public_round, limited_round]
    original = [event for round_ in authoritative for event in round_["events"]]
    for observer, indices in {"khanh": [0, 2, 4], "ha": [0, 1, 3, 4],
                              "phuc": [0, 2, 4], "player": [0, 1, 3, 4]}.items():
        filtered = filter_observed_rounds(authoritative, observer)
        events = [event for round_ in filtered for event in round_["events"]]
        assert events == [original[index] for index in indices]
        assert [round_["id"] for round_ in filtered] == [public_round, limited_round]
        assert all(event["speaker_id"] in event["observer_ids"] for event in original)
    assert authoritative == before
    assert SessionStore(store.path).get_group(session_id)["rounds"] == before


def test_player_and_debug_api_views_include_open_round_without_leaking_private_event(tmp_path):
    with local_client(tmp_path) as client:
        group = create_group(client)
        session_id = group["id"]
        engine = client.app.state.engine
        store = engine.sessions
        store.append_group_round(session_id, "Công khai.", [
            {"speaker_id": "ha", "content": "Chỉ nói với Khánh.", "observer_ids": ["ha", "khanh"]},
        ])
        change_mode(client, session_id, "sequential")
        store.open_sequential_round(session_id, "Tin riêng cho Hạ.", player_observer_ids=["player", "ha"])
        path = f"/api/sessions/{session_id}"
        player = client.get(path).json()
        debug = client.get(path + "?view=authoritative").json()
        assert player["visibility_restricted"] is True and debug["visibility_restricted"] is True
        assert "Chỉ nói với Khánh." not in json.dumps(player, ensure_ascii=False)
        assert "Chỉ nói với Khánh." in json.dumps(debug, ensure_ascii=False)
        assert player["rounds"][-1]["state"] == "open"
        assert player["rounds"][-1]["events"][0]["observer_ids"] == ["player", "ha"]
        assert filter_observed_rounds(debug["rounds"], "phuc")[-1]["events"] == []
        edited = client.put(path + "/context", json={"scenario": "Bối cảnh mới."}).json()
        assert edited["rounds"] == player["rounds"]
        closed = client.post(path + f"/rounds/{player['rounds'][-1]['id']}/close").json()
        assert len(closed["rounds"][0]["events"]) == 1


@pytest.mark.parametrize(("observers", "message"), [
    (["ha", "ha"], "unique"),
    (["ha", "outsider"], "same session"),
    (["player"], "Speaker must"),
    ([], "Speaker must"),
    ("ha", "list of strings"),
])
def test_bad_observers_roll_back_round_and_all_events(tmp_path, observers, message):
    with local_client(tmp_path) as client:
        session_id = create_group(client)["id"]
        store = client.app.state.engine.sessions
        with pytest.raises(sqlite3.IntegrityError, match=message):
            store.append_group_round(session_id, "Công khai.", [
                {"speaker_id": "phuc", "content": "Đã xử lý trước event lỗi."},
                {"speaker_id": "ha", "content": "Event lỗi.", "observer_ids": observers},
            ])
        with closing(store.connect()) as db:
            for table in ("group_rounds", "group_events", "group_event_observers"):
                assert db.execute(f"SELECT COUNT(*) FROM {table} WHERE session_id = ?", (session_id,)).fetchone()[0] == 0


def test_db_foreign_keys_and_speaker_observer_constraints(tmp_path):
    with local_client(tmp_path) as client:
        session_id = create_group(client, ["ha", "khanh"])["id"]
        other_id = create_group(client, ["ha", "phuc"])["id"]
        store = client.app.state.engine.sessions
        store.append_group_round(session_id, "Mở.", [], player_observer_ids=["player"])
        event_id = store.get_group(session_id)["rounds"][0]["events"][0]["id"]
        insert = "INSERT INTO group_event_observers (event_id, session_id, observer_id) VALUES (?, ?, ?)"
        with closing(store.connect()) as db:
            with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY"), db:
                db.execute(insert, (event_id, other_id, "ha"))
            with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY"), db:
                db.execute(insert, (event_id, session_id, "phuc"))
            with pytest.raises(sqlite3.IntegrityError, match="UNIQUE"), db:
                db.execute(insert, (event_id, session_id, "player"))
            with pytest.raises(sqlite3.IntegrityError, match="Speaker must"), db:
                db.execute("DELETE FROM group_event_observers WHERE event_id = ?", (event_id,))
            assert db.execute("PRAGMA foreign_key_check").fetchall() == []


def test_batch_and_sequential_block_private_history_before_dispatch(tmp_path):
    with local_client(tmp_path) as client:
        configure(client)
        batch_id = create_group(client)["id"]
        seq_id = create_group(client)["id"]
        store = client.app.state.engine.sessions
        for session_id in (batch_id, seq_id):
            store.append_group_round(session_id, "Mở.", [
                {"speaker_id": "ha", "content": "Chuyện riêng.", "observer_ids": ["ha", "khanh"]},
            ])
        failure, = send(client, batch_id)
        assert failure["stage"] == "preflight" and failure["api_calls"] == 0
        assert "Context Isolation" in failure["message"]
        assert len(store.get_group(batch_id)["rounds"]) == 1

        change_mode(client, seq_id, "sequential")
        opened = open_round(client, seq_id)
        failure, = generate(client, seq_id, opened["id"], "ha")
        assert failure["stage"] == "preflight" and failure["api_calls"] == 0
        assert store.get_group(seq_id)["rounds"][-1] == opened


def test_public_inference_defaults_and_payload_omit_observer_metadata(tmp_path):
    outbound = []

    def provider(request):
        body = json.loads(request.content)
        outbound.append(body)
        return complete("NPC trả lời." if "[Sequential Protocol]" in body["messages"][0]["content"] else
                        '{"micro_turns":[{"speaker_id":"ha","content":"Mình nghe."}]}')

    with local_client(tmp_path, provider) as client:
        configure(client)
        session_id = create_group(client)["id"]
        first = send(client, session_id, "Chào cả nhóm.")[-1]
        another = send(client, session_id, "Còn bạn?")[-1]
        assert first["type"] == another["type"] == "done"
        assert outbound[1]["messages"] == [
            outbound[0]["messages"][0],
            {"role": "user", "content": "Chào cả nhóm."},
            {"role": "assistant", "content": '{"micro_turns":[{"speaker_id":"ha","content":"Mình nghe."}]}'},
            {"role": "user", "content": "Còn bạn?"},
        ]
        change_mode(client, session_id, "sequential")
        opened = open_round(client, session_id)
        final = generate(client, session_id, opened["id"], "khanh")[-1]["round"]
        for item in (first["round"], another["round"], opened, final):
            assert all(set(event["observer_ids"]) == {"player", "khanh", "ha", "phuc"} for event in item["events"])
        assert "observer_ids" not in json.dumps(outbound)


def test_private_generation_snapshot_and_links_are_debug_only(tmp_path):
    with local_client(tmp_path) as client:
        session_id = create_group(client)["id"]
        store = client.app.state.engine.sessions
        snapshot = {
            "id": str(uuid4()), "created_at": "2026-12-07T00:00:00+00:00", "api_calls": 1,
            "raw_visible_output": "Tin riêng trong snapshot.",
            "micro_turns": [{"speaker_id": "ha", "content": "Tin riêng trong snapshot.", "observer_ids": ["ha"]}],
        }
        round_ = store.append_group_batch(session_id, "Câu hỏi.", snapshot, None)
        url = f"/api/sessions/{session_id}/generations/{snapshot['id']}"
        assert client.get(url).status_code == 404
        assert client.get(url + "?view=authoritative").json()["raw_visible_output"] == snapshot["raw_visible_output"]
        player = client.get(f"/api/sessions/{session_id}").json()["rounds"][0]
        assert player["generation_id"] is None
        assert player["events"] == round_["events"][:1]

        # A synthetic snapshot may refer to a hidden event even when its own output is public.
        public = {
            "id": str(uuid4()), "created_at": snapshot["created_at"], "api_calls": 1,
            "raw_visible_output": "Lời nói công khai.",
            "micro_turns": [{"speaker_id": "ha", "content": "Lời nói công khai."}],
            "context": {"history": [{"events": round_["events"]}]},
        }
        store.append_group_batch(session_id, "Câu sau.", public, None)
        assert client.get(f"/api/sessions/{session_id}/generations/{public['id']}").status_code == 404


def test_observer_failure_rolls_back_generation_together_with_round(tmp_path):
    with local_client(tmp_path) as client:
        session_id = create_group(client)["id"]
        store = client.app.state.engine.sessions
        snapshot = {
            "id": str(uuid4()), "created_at": "2026-12-07T00:00:00+00:00", "api_calls": 1,
            "micro_turns": [{"speaker_id": "ha", "content": "Lỗi.", "observer_ids": ["ha", "outsider"]}],
        }
        with pytest.raises(sqlite3.IntegrityError, match="same session"):
            store.append_group_batch(session_id, "Câu hỏi.", snapshot, None)
        assert store.get_group(session_id)["rounds"] == []
        assert store.get_group_generation(session_id, snapshot["id"]) is None


def test_migration_backfills_legacy_events_once_without_rewriting_snapshots(tmp_path):
    with local_client(tmp_path, lambda _request: complete('{"micro_turns":[{"speaker_id":"ha","content":"Xong."}]}')) as client:
        configure(client)
        session_id = create_group(client)["id"]
        result = send(client, session_id)[-1]
        assert result["type"] == "done"
        store = client.app.state.engine.sessions
        path = store.path
    with closing(store.connect()) as db, db:
        for trigger in ("group_event_add_speaker_observer", "group_event_keep_speaker_observer",
                        "group_event_observer_identity_update", "group_event_visibility_identity_update"):
            db.execute(f"DROP TRIGGER {trigger}")
        db.execute("DROP TABLE group_event_observers")
        db.execute("DROP INDEX group_events_session_identity")
        old_events = [tuple(row) for row in db.execute("SELECT * FROM group_events ORDER BY sequence")]
        old_snapshot = db.execute("SELECT snapshot FROM group_generations").fetchone()[0]
    migrated = SessionStore(path)
    public = migrated.get_group(session_id)["rounds"][0]
    assert all(set(item["observer_ids"]) == {"player", "khanh", "ha", "phuc"} for item in public["events"])
    private_id = migrated.append_group_round(session_id, "Tin riêng.", [], player_observer_ids=["player", "ha"])
    reopened = SessionStore(path)
    assert reopened.get_group(session_id)["rounds"][-1]["events"][0]["observer_ids"] == ["player", "ha"]
    with closing(reopened.connect()) as db:
        assert [tuple(row) for row in db.execute("SELECT * FROM group_events WHERE round_id <> ? ORDER BY sequence",
                                                (private_id,))] == old_events
        assert db.execute("SELECT snapshot FROM group_generations").fetchone()[0] == old_snapshot
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []
