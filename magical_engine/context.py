import json
from decimal import Decimal

from .visibility import filter_observed_rounds


CONTEXT_LABELS = (
    ("character_card", "Hồ sơ nhân vật"),
    ("user_persona", "Nhân vật người chơi"),
    ("world_context", "Thế giới"),
    ("scenario", "Tình huống"),
)


def world_layers(world: dict, npc: dict) -> dict[str, str]:
    return {
        "world_context": "\n\n".join((world["description"], *world["locations"])),
        "scenario": "\n\n".join((world["opening"], npc["situation"])),
    }


def assemble(sources: dict, history: list[dict], user_input: str) -> list[dict]:
    sections = [sources["system_prompt"]]
    sections.extend(
        f"[{label}]\n{sources[key]}" for key, label in CONTEXT_LABELS if sources[key]
    )
    system = "\n\n".join(section for section in sections if section)
    return [{"role": "system", "content": system}, *history,
            {"role": "user", "content": user_input}]


class ContextSelectionError(ValueError):
    """The NPC or Round is outside the selected group."""


def assemble_isolated(session: dict, npc_id: str, round_id: str) -> tuple[dict, list[dict]]:
    npc = next((member for member in session["participants"]
                if member["character_id"] == npc_id and npc_id != "player"), None)
    if npc is None:
        raise ContextSelectionError("Không tìm thấy NPC trong phiên nhóm.")
    current = next((round_ for round_ in session["rounds"] if round_["id"] == round_id), None)
    if current is None:
        raise ContextSelectionError("Không tìm thấy Round trong phiên nhóm.")

    history = []
    current_projection = None
    rounds = [round_ for round_ in session["rounds"] if round_["position"] <= current["position"]]
    for round_ in filter_observed_rounds(rounds, npc_id):
        if not round_["events"]:
            continue
        projection = {
            "round_id": round_["id"],
            "events": [{"event_id": event["id"], "speaker_id": event["speaker_id"], "content": event["content"]}
                       for event in round_["events"]],
        }
        if round_["id"] == round_id:
            current_projection = projection
        else:
            history.append(projection)

    shared = session["context"]
    sources = {key: shared[key] for key in ("system_prompt", "user_persona", "world_context", "scenario")}
    sources["character_card"] = npc["card"]
    roster = [{"character_id": member["character_id"], "name": member["name"]}
              for member in session["participants"]]
    protocol = (
        f"NPC được chọn: {json.dumps(npc_id, ensure_ascii=False)}. "
        "Chỉ nhập vai NPC được chọn và trả lời bằng văn bản thuần. "
        "Phản ứng dựa trên những thông tin NPC này thực sự biết từ context được cung cấp. "
        "Message dữ liệu JSON chứa những Event NPC này đã quan sát. "
        "speaker_id là người thực sự nói hoặc hành động trong Event; role của message chỉ vận chuyển dữ liệu."
    )
    system = "\n\n".join((
        sources["system_prompt"],
        f"[Character Context Protocol]\n{protocol}",
        f"[Hồ sơ nhân vật]\n{sources['character_card']}",
        "[Danh tính công khai]\n" + json.dumps(roster, ensure_ascii=False, separators=(",", ":")),
        f"[Nhân vật người chơi]\n{sources['user_persona']}",
        f"[Thế giới]\n{sources['world_context']}",
        f"[Tình huống]\n{sources['scenario']}",
    ))
    data = {"history": history}
    current_user_input = None
    if current_projection is not None:
        data["current_round"] = current_projection
        current_user_input = next((event["content"] for event in current_projection["events"]
                                   if event["speaker_id"] == "player"), None)
    return {
        "selected_npc_id": npc_id, "sources": sources, "public_roster": roster, "protocol": protocol,
        "history": history, "current_round": current_projection, "current_user_input": current_user_input,
    }, [
        {"role": "system", "content": system},
        {"role": "user", "content": json.dumps(data, ensure_ascii=False, separators=(",", ":"))},
    ]


def estimate_input(messages: list[dict], bytes_per_token: float) -> int:
    # Compute ceil(bytes / factor) per message without float overflow or rounding at boundaries.
    numerator, denominator = Decimal(str(bytes_per_token)).as_integer_ratio()
    return 64 + sum(
        16 + (len(message["content"].encode("utf-8")) * denominator + numerator - 1) // numerator
        for message in messages
    )
