import json


class BatchOutputError(ValueError):
    """A safe explanation for an invalid batch."""


def assemble_group(session: dict, user_input: str, limit: int) -> tuple[dict, list[dict]]:
    sources = session["context"]
    roster = [
        {"speaker_id": member["character_id"], "name": member["name"], "card": member["card"]}
        for member in session["participants"] if member["character_id"] != "player"
    ]
    allowed = json.dumps([npc["speaker_id"] for npc in roster], ensure_ascii=False)
    protocol = (
        'Trả đúng một JSON object {"micro_turns":[{"speaker_id":"id","content":"nội dung"}]}. '
        f"Chỉ dùng speaker_id trong {allowed}. Mảng có từ 0 đến {limit} phần tử. "
        "Không thêm khóa, code fence hay văn bản ngoài JSON."
    )
    system = "\n\n".join((
        sources["system_prompt"],
        f"[Batch Protocol]\n{protocol}",
        "[Danh sách NPC]\n" + json.dumps(roster, ensure_ascii=False, separators=(",", ":")),
        f"[Nhân vật người chơi]\n{sources['user_persona']}",
        f"[Thế giới]\n{sources['world_context']}",
        f"[Tình huống]\n{sources['scenario']}",
    ))
    messages = [{"role": "system", "content": system}]
    for round_ in session["rounds"]:
        opener, *events = round_["events"]
        replies = [
            {"speaker_id": event["speaker_id"], "content": event["content"]} for event in events
        ]
        messages.append({"role": "user", "content": opener["content"]})
        messages.append({"role": "assistant", "content": json.dumps(
            {"micro_turns": replies}, ensure_ascii=False, separators=(",", ":"),
        )})
    messages.append({"role": "user", "content": user_input})
    return {
        "sources": sources, "protocol": protocol, "roster": roster,
        "history": session["rounds"], "user_input": user_input,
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
