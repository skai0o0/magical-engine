import json


class BatchOutputError(ValueError):
    """A safe explanation for an invalid batch."""


def group_roster(session: dict) -> list[dict]:
    return [
        {"speaker_id": member["character_id"], "name": member["name"], "card": member["card"]}
        for member in session["participants"] if member["character_id"] != "player"
    ]


def group_messages(sources: dict, roster: list[dict], label: str, protocol: str, rounds: list[dict]) -> list[dict]:
    system = "\n\n".join((
        sources["system_prompt"],
        f"[{label}]\n{protocol}",
        "[Danh sách NPC]\n" + json.dumps(roster, ensure_ascii=False, separators=(",", ":")),
        f"[Nhân vật người chơi]\n{sources['user_persona']}",
        f"[Thế giới]\n{sources['world_context']}",
        f"[Tình huống]\n{sources['scenario']}",
    ))
    messages = [{"role": "system", "content": system}]
    for round_ in rounds:
        messages.append({"role": "user", "content": round_["events"][0]["content"]})
        messages.append({"role": "assistant", "content": json.dumps(
            {"micro_turns": historical_replies(round_)}, ensure_ascii=False, separators=(",", ":"),
        )})
    return messages


def historical_replies(round_: dict) -> list[dict]:
    return [{"speaker_id": event["speaker_id"], "content": event["content"]} for event in round_["events"][1:]]


def history_snapshot(rounds: list[dict]) -> list[dict]:
    # Persist the L2.2 content shape, without UI counters or Generation summaries.
    return [{
        **{field: round_[field] for field in ("id", "position", "generation_id")},
        "events": [{key: value for key, value in event.items() if key != "observer_ids"}
                   for event in round_["events"]],
    } for round_ in rounds]


def assemble_group(session: dict, user_input: str, limit: int) -> tuple[dict, list[dict]]:
    sources = session["context"]
    roster = group_roster(session)
    allowed = json.dumps([npc["speaker_id"] for npc in roster], ensure_ascii=False)
    protocol = (
        'Trả đúng một JSON object {"micro_turns":[{"speaker_id":"id","content":"nội dung"}]}. '
        f"Chỉ dùng speaker_id trong {allowed}. Mảng có từ 0 đến {limit} phần tử. "
        "Không thêm khóa, code fence hay văn bản ngoài JSON."
    )
    rounds = history_snapshot(session["rounds"])
    messages = group_messages(sources, roster, "Batch Protocol", protocol, rounds)
    messages.append({"role": "user", "content": user_input})
    return {
        "sources": sources, "protocol": protocol, "roster": roster,
        "history": rounds, "user_input": user_input,
    }, messages


def assemble_sequential(session: dict, round_: dict, speaker_id: str) -> tuple[dict, list[dict]]:
    sources = session["context"]
    roster = group_roster(session)
    speaker = json.dumps(speaker_id, ensure_ascii=False)
    protocol = (
        f"Chỉ nhập vai NPC có speaker_id {speaker} trong danh sách NPC. "
        "Dữ liệu JSON cuối chứa player_input và các micro_turns đã xảy ra trong Round đang mở. "
        "Tiếp nối những gì đã xảy ra bằng đúng một micro-turn của NPC đã chọn. "
        "Trả văn bản thuần, không gắn nhãn người nói hay bọc kết quả trong JSON. "
        "Giữ quyền quyết định lời nói và hành động của nhân vật người chơi."
    )
    rounds = history_snapshot([item for item in session["rounds"] if item["position"] < round_["position"]])
    user_input = round_["events"][0]["content"]
    messages = group_messages(sources, roster, "Sequential Protocol", protocol, rounds)
    messages.append({"role": "user", "content": json.dumps(
        {"player_input": user_input, "micro_turns": historical_replies(round_)},
        ensure_ascii=False, separators=(",", ":"),
    )})
    return {
        "sources": sources, "protocol": protocol, "roster": roster, "history": rounds,
        "current_round": history_snapshot([round_])[0], "selected_speaker_id": speaker_id,
        "user_input": user_input,
    }, messages


def unique_keys(pairs: list[tuple]) -> dict:
    result = {}
    for key, value in pairs:
        if key in result:
            raise BatchOutputError("Batch JSON có khóa trùng.")
        result[key] = value
    return result


def parse_batch(text: str, allowed: set[str], limit: int) -> list[dict]:
    try:
        batch = json.loads(text, object_pairs_hook=unique_keys)
    except BatchOutputError:
        raise
    except (ValueError, RecursionError):
        raise BatchOutputError("Phản hồi phải là một JSON object hoàn chỉnh.") from None
    if not isinstance(batch, dict) or batch.keys() != {"micro_turns"}:
        raise BatchOutputError("Batch phải có đúng khóa micro_turns.")
    turns = batch["micro_turns"]
    if not isinstance(turns, list):
        raise BatchOutputError("micro_turns phải là một mảng.")
    if len(turns) > limit:
        raise BatchOutputError(f"Batch vượt giới hạn {limit} micro-turn.")
    for turn in turns:
        if not isinstance(turn, dict) or turn.keys() != {"speaker_id", "content"}:
            raise BatchOutputError("Micro-turn phải có đúng speaker_id và content.")
        speaker, content = turn["speaker_id"], turn["content"]
        if not isinstance(speaker, str) or speaker not in allowed:
            raise BatchOutputError("Micro-turn có speaker_id ngoài danh sách NPC.")
        if not isinstance(content, str) or not content.strip():
            raise BatchOutputError("Micro-turn phải có content dạng văn bản và có nội dung.")
        try:
            content.encode("utf-8")
        except UnicodeEncodeError:
            raise BatchOutputError("Micro-turn chứa Unicode không hợp lệ.") from None
    return turns
