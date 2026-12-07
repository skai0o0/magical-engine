def has_restricted_events(session: dict) -> bool:
    members = {member["character_id"] for member in session["participants"]}
    return any(
        not members <= set(event["observer_ids"])
        for round_ in session["rounds"] for event in round_["events"]
    )


def filter_observed_rounds(rounds: list[dict], observer_id: str) -> list[dict]:
    visible_rounds = []
    for round_ in rounds:
        events = []
        hidden_generations = {
            event["generation_id"] for event in round_["events"]
            if event["generation_id"] is not None and observer_id not in event["observer_ids"]
        }
        for event in round_["events"]:
            if observer_id in event["observer_ids"]:
                visible = {**event, "observer_ids": list(event["observer_ids"])}
                if visible["generation_id"] in hidden_generations:
                    visible["generation_id"] = None
                events.append(visible)
        visible_round = {**round_, "events": events}
        if visible_round["generation_id"] in hidden_generations:
            visible_round["generation_id"] = None
        if "generations" in visible_round:
            visible_round["generations"] = [
                item for item in visible_round["generations"] if item["id"] not in hidden_generations
            ]
        visible_rounds.append(visible_round)
    return visible_rounds


def session_view(session: dict, *, authoritative: bool = False) -> dict:
    if session.get("mode") != "group" or not has_restricted_events(session):
        return session
    rounds = session["rounds"] if authoritative else filter_observed_rounds(session["rounds"], "player")
    return {**session, "rounds": rounds, "visibility_restricted": True}
