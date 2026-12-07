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


def estimate_input(messages: list[dict]) -> int:
    # The byte-based budgeting policy predates the layer inspector.
    return 64 + sum(16 + len(message["content"].encode("utf-8")) for message in messages)
