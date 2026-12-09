"""Synthetic session data; never used to construct Golden Baselines."""

NPCS = ("khanh", "ha", "phuc")
QUESTIONS = tuple({"question_id": question, "question_version": 1} for question in (
    "speak_now", "conversation_action", "response_urgency",
))


def seed_session(engine):
    """Create one synthetic session in the engine's already-isolated store."""
    group = engine.create_group(engine.world["id"], list(NPCS))
    session_id = group["id"]
    for npc in NPCS:
        engine.save_group_card(session_id, npc, f"SYNTHETIC_PRIVATE_CARD_{npc.upper()}")
    round_id = engine.sessions.append_group_round(
        session_id, "SYNTHETIC_PUBLIC_EVENT: Mọi người cùng trú mưa.",
        [{"speaker_id": "ha", "content": "SYNTHETIC_HA_PLAYER_ONLY",
          "observer_ids": ["ha", "player"]}],
    )
    return {"session_id": session_id, "round_id": round_id, "seeded": True}
