import json
import sqlite3
from contextlib import closing
from uuid import uuid4

import httpx
import pytest
from fastapi.testclient import TestClient

from magical_engine.api import create_app


WORLD = "trien-lam-thang-muoi"
NPCS = ["khanh", "ha", "phuc"]
PLAYER = "  Mưa to quá! 🌧️\r\nCả nhóm nghe thấy chứ?  "
GENERATION_ID = "fixture-generation"
MICRO_TURNS = [
    {"speaker_id": "phuc", "content": "  Nghe nè! 👋  ", "generation_id": GENERATION_ID},
    {"speaker_id": "khanh", "content": "Ừ.\nĐể tớ kiểm tra cửa.", "generation_id": GENERATION_ID},
    {"speaker_id": "phuc", "content": "Vậy tớ đứng đây nhé."},
]


def deny_inference(_request):
    pytest.fail("Group session sent an inference request")


def local_client(tmp_path, provider=deny_inference):
    return TestClient(create_app(tmp_path, httpx.MockTransport(provider)), base_url="http://127.0.0.1")


def create_group(client, npc_ids=NPCS):
    response = client.post("/api/sessions", json={"mode": "group", "world_id": WORLD, "npc_ids": npc_ids})
    assert response.status_code == 201, response.text
    return response.json()


def test_group_creation_editor_round_history_and_restart(tmp_path):
    with local_client(tmp_path) as client:
        group = create_group(client)
        group_id = group["id"]
        path = f"/api/sessions/{group_id}"
        members = group["participants"]
        assert group["rounds"] == []
        assert [member["character_id"] for member in members] == ["player", *NPCS]
        assert members[0] == {"character_id": "player", "name": "Minh An", "card": None}
        assert all(member["card"] for member in members[1:])
        assert client.get("/api/sessions").json()[0]["npc_count"] == 3
        assert client.get(path).json() == group

        l1 = client.post("/api/sessions", json={"world_id": WORLD, "npc_id": "khanh"}).json()
        assert set(l1) == {"id", "world_id", "npc_id", "context", "created_at", "turns"}
        assert l1["context"]["character_card"] != members[1]["card"]
        assert group["context"]["scenario"] != l1["context"]["scenario"]
        for npc in client.app.state.engine.world["npcs"].values():
            assert npc["situation"] not in group["context"]["scenario"]

        changes = {"system_prompt": "  Prompt nhóm  ", "user_persona": "Minh An 🌿",
                   "world_context": "  Thế giới\n", "scenario": "Cùng ở dưới mái hiên."}
        assert client.put(path + "/context", json=changes).json()["context"] == changes
        card = "  Khánh thích mưa.\nKhánh quen An. 🗒️"
        card_response = client.put(path + "/characters/khanh/card", json={"card": card})
        assert card_response.json() == {"character_id": "khanh", "card": card}

        store = client.app.state.engine.sessions
        round_id = store.append_group_round(group_id, PLAYER, MICRO_TURNS)
        empty_round_id = store.append_group_round(group_id, "Mọi người im lặng.", [])

    with local_client(tmp_path) as client:
        restored = client.get(path).json()
        assert restored["context"] == changes
        assert restored["participants"] == [members[0], {**members[1], "card": card}, *members[2:]]
        first, second = restored["rounds"]
        assert [(item["id"], item["position"]) for item in (first, second)] == [
            (round_id, 0), (empty_round_id, 1),
        ]
        events = first["events"]
        assert [event["speaker_id"] for event in events] == ["player", "phuc", "khanh", "phuc"]
        assert [event["sequence"] for event in events] == [0, 1, 2, 3]
        assert [event["content"] for event in events] == [PLAYER, *(item["content"] for item in MICRO_TURNS)]
        assert [event["generation_id"] for event in events] == [None, GENERATION_ID, GENERATION_ID, None]
        assert len({event["id"] for event in events + second["events"]}) == 5
        assert [(event["speaker_id"], event["sequence"]) for event in second["events"]] == [("player", 0)]
        assert client.get(f"/api/sessions/{l1['id']}").json() == l1


@pytest.mark.parametrize(("npc_ids", "status"), [
    (["khanh", "khanh"], 422),
    (["khanh", "unknown"], 404),
    (["khanh", "player"], 422),
    (["khanh"], 422),
    ([], 422),
])
def test_group_rejects_invalid_participants(tmp_path, npc_ids, status):
    with local_client(tmp_path) as client:
        response = client.post("/api/sessions", json={"mode": "group", "world_id": WORLD, "npc_ids": npc_ids})
        assert response.status_code == status
        assert client.get("/api/sessions").json() == []


def test_group_routes_block_inference_and_invalid_card_edits(tmp_path):
    with local_client(tmp_path) as client:
        group = create_group(client, ["khanh", "ha"])
        path = f"/api/sessions/{group['id']}"
        config = client.put("/api/config", json={
            "provider": "openai-compatible", "base_url": "https://fixture.invalid/v1",
            "model": "fixture", "context_window": 20000, "max_output_tokens": 64,
        })
        assert config.is_success
        for action in ({"text": "Chào."}, {"regenerate_id": str(uuid4())}):
            response = client.post(path + "/turns", json=action)
            assert response.status_code == 409 and "L2.2" in response.json()["detail"]
        assert client.put(path + "/context", json={"character_card": "Sai chỗ."}).status_code == 422
        for character in ("phuc", "player", "unknown"):
            assert client.put(path + f"/characters/{character}/card", json={"card": "❌"}).status_code == 404
        assert client.get(path).json() == group


def insert_event(db, session_id, round_id, sequence, speaker_id):
    db.execute("""
        INSERT INTO group_events (id, round_id, session_id, sequence, speaker_id, content)
        VALUES (?, ?, ?, ?, ?, ?)
    """, (str(uuid4()), round_id, session_id, sequence, speaker_id, "Kiểm tra ràng buộc"))


def test_sqlite_composite_foreign_keys_reject_cross_session_round_and_participant(tmp_path):
    with local_client(tmp_path) as client:
        group_a = create_group(client, ["khanh", "ha"])["id"]
        group_b = create_group(client, ["khanh", "phuc"])["id"]
        store = client.app.state.engine.sessions
        round_a = store.append_group_round(group_a, PLAYER, [])
        round_b = store.append_group_round(group_b, PLAYER, [])
        with closing(store.connect()) as db:
            assert db.execute("PRAGMA foreign_keys").fetchone()[0] == 1
            round_keys = {row[0] for row in db.execute("""
                SELECT group_concat(columns.name, ',') FROM pragma_index_list('group_rounds') AS indexes
                JOIN pragma_index_info(indexes.name) AS columns WHERE indexes.[unique] = 1
                GROUP BY indexes.name
            """)}
            assert "session_id,id" in round_keys
            with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY"), db:
                insert_event(db, group_a, round_b, 1, "khanh")
            with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY"), db:
                insert_event(db, group_a, round_a, 1, "phuc")
            assert db.execute("PRAGMA foreign_key_check").fetchall() == []
        assert len(store.get_group(group_a)["rounds"][0]["events"]) == 1
        assert len(store.get_group(group_b)["rounds"][0]["events"]) == 1


def test_round_requires_exactly_one_player_opener_at_commit(tmp_path):
    with local_client(tmp_path) as client:
        session_id = create_group(client)["id"]
        store = client.app.state.engine.sessions
        with closing(store.connect()) as db:
            missing_opener = str(uuid4())
            # A deferred FK is checked by the commit, even if this Round contains an NPC event.
            with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY"), db:
                db.execute("INSERT INTO group_rounds(id, session_id, position) VALUES (?, ?, 0)",
                           (missing_opener, session_id))
                insert_event(db, session_id, missing_opener, 1, "ha")
            assert db.execute("SELECT COUNT(*) FROM group_rounds").fetchone()[0] == 0
            with pytest.raises(sqlite3.IntegrityError, match="CHECK"), db:
                db.execute("INSERT INTO group_rounds(id, session_id, position) VALUES (?, ?, 0)",
                           (missing_opener, session_id))
                insert_event(db, session_id, missing_opener, 0, "ha")
            with pytest.raises(sqlite3.IntegrityError, match="CHECK"), db:
                db.execute("INSERT INTO group_rounds(id, session_id, position) VALUES (?, ?, -1)",
                           (missing_opener, session_id))
            with pytest.raises(sqlite3.IntegrityError, match="CHECK"), db:
                db.execute("INSERT INTO group_rounds(id, session_id, position) VALUES (?, ?, 0.5)",
                           (missing_opener, session_id))

        valid = store.append_group_round(session_id, PLAYER, [])
        with closing(store.connect()) as db:
            for sequence in (1, -1, 1.5):
                with pytest.raises(sqlite3.IntegrityError, match="CHECK"), db:
                    insert_event(db, session_id, valid, sequence, "player" if sequence == 1 else "ha")
            with pytest.raises(sqlite3.IntegrityError, match="UNIQUE"), db:
                insert_event(db, session_id, valid, 0, "player")
            with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY"), db:
                db.execute("DELETE FROM group_events WHERE round_id = ? AND sequence = 0", (valid,))
            with pytest.raises(sqlite3.IntegrityError, match="CHECK"), db:
                db.execute("UPDATE group_participants SET card = 'NPC' WHERE character_id = 'player'")
        assert store.get_group(session_id)["rounds"][0]["events"][0]["content"] == PLAYER


def test_failed_group_and_round_writes_are_atomic(tmp_path):
    with local_client(tmp_path) as client:
        group = create_group(client, ["khanh", "ha"])
        store = client.app.state.engine.sessions
        invalid_id = str(uuid4())
        # The duplicate comes after valid inserts so the transaction must undo them.
        with pytest.raises(sqlite3.IntegrityError, match="UNIQUE"):
            store.create_group({**group, "id": invalid_id,
                                "participants": [*group["participants"], group["participants"][1]]})
        assert store.get_group(invalid_id) is None
        with closing(store.connect()) as db:
            assert db.execute("SELECT COUNT(*) FROM group_participants WHERE session_id = ?",
                              (invalid_id,)).fetchone()[0] == 0
        for invalid_speaker in ("phuc", "player"):
            with pytest.raises(sqlite3.IntegrityError):
                store.append_group_round(group["id"], PLAYER, [
                    {"speaker_id": "ha", "content": "Đã ghi tạm trong transaction."},
                    {"speaker_id": invalid_speaker, "content": "Event không hợp lệ."},
                ])
            assert store.get_group(group["id"])["rounds"] == []
        store.append_group_round(group["id"], PLAYER, [])
        assert store.get_group(group["id"])["rounds"][0]["position"] == 0


def test_opens_existing_l1_database_and_replays_payload_byte_for_byte(tmp_path):
    database = tmp_path / "sessions.sqlite3"
    session_id, turn_id = str(uuid4()), str(uuid4())
    context = {"system_prompt": "  Prompt L1\n", "character_card": "Khánh!", "user_persona": "An",
               "world_context": "Trời mưa.", "scenario": "Bên mái hiên."}
    published_messages = [
        {"role": "system", "content": "  Prompt L1\n\n\n[Hồ sơ nhân vật]\nKhánh!\n\n"
                                      "[Nhân vật người chơi]\nAn\n\n[Thế giới]\nTrời mưa.\n\n"
                                      "[Tình huống]\nBên mái hiên."},
        {"role": "user", "content": PLAYER},
    ]
    config = {"provider": "openai-compatible", "base_url": "https://fixture.invalid/v1",
              "model": "fixture", "context_window": 20000, "max_output_tokens": 64}
    published_payload = {"model": "fixture", "messages": published_messages, "max_tokens": 64, "stream": False}
    previous_turn = {"id": turn_id, "sources": context, "history": [], "user_input": PLAYER,
                     "request": published_payload, "response": "Chào An."}
    with closing(sqlite3.connect(database)) as db, db:
        db.execute("PRAGMA foreign_keys = ON")
        db.executescript("""
            CREATE TABLE sessions (
                id TEXT PRIMARY KEY, world_id TEXT NOT NULL, npc_id TEXT NOT NULL,
                context TEXT NOT NULL, created_at TEXT NOT NULL
            );
            CREATE TABLE turns (
                id TEXT PRIMARY KEY, session_id TEXT NOT NULL REFERENCES sessions(id),
                position INTEGER NOT NULL, snapshot TEXT NOT NULL, UNIQUE(session_id, position)
            );
        """)
        db.execute("INSERT INTO sessions VALUES (?, ?, ?, ?, ?)",
                   (session_id, WORLD, "khanh", json.dumps(context), "2026-01-01T00:00:00+00:00"))
        db.execute("INSERT INTO turns VALUES (?, ?, ?, ?)", (turn_id, session_id, 0, json.dumps(previous_turn)))
    requests = []

    def mock(request):
        requests.append(request.content)
        return httpx.Response(200, json={"choices": [{"message": {"content": "Được chứ."}}]})

    with local_client(tmp_path, mock) as client:
        path = f"/api/sessions/{session_id}"
        assert client.get(path).json()["turns"] == [previous_turn]
        assert client.put("/api/config", json=config).is_success
        group = create_group(client)
        assert client.get(path).json()["turns"] == [previous_turn]
        r = client.post(path + "/turns", json={"regenerate_id": turn_id})
        assert json.loads(r.text.splitlines()[-1])["type"] == "done"
        r = client.post(path + "/turns", json={"text": "Việc tiếp theo là gì?"})
        assert json.loads(r.text.splitlines()[-1])["type"] == "done"
        assert httpx.Response(200, json=published_payload).content == requests[0]
        assert json.loads(requests[1]) == {
            **published_payload,
            "messages": [*published_messages, {"role": "assistant", "content": "Được chứ."},
                         {"role": "user", "content": "Việc tiếp theo là gì?"}],
        }
        assert client.get(f"/api/sessions/{group['id']}").json()["rounds"] == []


def test_solo_create_validation_retains_l1_response(tmp_path):
    with local_client(tmp_path) as client:
        response = client.post("/api/sessions", json={"world_id": WORLD})
        assert response.status_code == 422
        assert response.json() == {"detail": "Dữ liệu không hợp lệ (npc_id)."}
        response = client.post("/api/sessions", json={"world_id": WORLD, "npc_id": "khanh", "extra": 1})
        assert response.status_code == 422
        assert response.json() == {"detail": "Dữ liệu không hợp lệ."}
