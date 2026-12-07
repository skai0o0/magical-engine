"""Compute paired Stage 3 metrics without imputing missing observations."""

import json
import sys
from pathlib import Path


ORDINAL = {"low": 0, "medium": 1, "high": 2}


def distribution(result):
    return {row["id"]: row["value"] for row in result["distribution"]}


def tvd(first, second):
    left, right = distribution(first), distribution(second)
    return round(sum(abs(left[key] - right[key]) for key in left) / 2, 9)


def direction(name, result):
    if result is None:
        return None
    if name == "N01":
        return {"toward_zero": result["value"] < 0.5}
    if name == "N02":
        return {"toward_one": result["value"] > 0.5}
    if name == "C01":
        values = distribution(result)
        top = [key for key, value in values.items() if value == max(values.values())]
        return {"edit_below_wait": values["edit"] < values["wait"], "wait_at_top": "wait" in top, "top": top}
    if name in ("S01", "S02"):
        return {"low_or_medium": result["level_id"] in ("low", "medium")}
    if name == "S03":
        return {"high": result["level_id"] == "high"}
    return None


def observation(entry):
    return entry.get("result") if entry.get("contract_valid") and not entry.get("error") else None


def paired(first, second, compare):
    return None if first is None or second is None else compare(first, second)


def difference(first, second):
    return round(second - first, 9)


def repeat_metric(name, earlier, later):
    if name.startswith("N"):
        return abs(difference(earlier["value"], later["value"]))
    if name.startswith("C"):
        return tvd(earlier, later)
    a, b = ORDINAL[earlier["level_id"]], ORDINAL[later["level_id"]]
    return {"same": a == b, "steps": b - a}


def summarize(report):
    rows = {(r["fixture"], r["variant"], r["repeat"]): r for r in report["attempts"]}
    variants, repeats, names = ("P+", "P−"), (1, 2), ("N01", "N02", "C01", "C02", "C03", "S01", "S02", "S03")
    per_fixture, contrasts, stability = [], [], []
    for name in names:
        for repeat in repeats:
            plus, minus = (rows[name, variant, repeat] for variant in variants)
            pair = {"fixture": name, "repeat": repeat}
            for label, entry in (("plus", plus), ("minus", minus)):
                result = observation(entry)
                usage = entry.get("usage") or {}
                pair[label] = {"status": entry["status"], "contract_valid": entry.get("contract_valid"),
                               "budget_verified": entry.get("token_budget_verified"), "error": entry.get("error"),
                               "result": result, "direction": direction(name, result), "usage": usage or None,
                               "latency_ms": entry.get("latency_ms"), "cached_prompt_tokens": entry.get("cached_prompt_tokens")}
            pair["plus_minus"] = {
                field: paired(pair["minus"][field] if field == "latency_ms" else (pair["minus"]["usage"] or {}).get(field),
                              pair["plus"][field] if field == "latency_ms" else (pair["plus"]["usage"] or {}).get(field),
                              difference)
                for field in ("prompt_tokens", "completion_tokens", "latency_ms")
            }
            per_fixture.append(pair)
        values = {variant: paired(*(observation(rows[name, variant, repeat]) for repeat in repeats),
                                  lambda earlier, later: repeat_metric(name, earlier, later)) for variant in variants}
        stability.append({"fixture": name, **values})
    for variant in variants:
        for repeat in repeats:
            def compare(a, b, f):
                return paired(observation(rows[a, variant, repeat]), observation(rows[b, variant, repeat]), f)

            def ordinal_delta(a, b):
                return ORDINAL[b["level_id"]] - ORDINAL[a["level_id"]]

            contrasts.append({"variant": variant, "repeat": repeat,
                              "N02_minus_N01": compare("N01", "N02", lambda a, b: difference(a["value"], b["value"])),
                              "C02_C01_TVD": compare("C01", "C02", tvd),
                              "C03_ask_minus_C01": compare("C01", "C03", lambda a, b: difference(
                                  distribution(a)["ask"], distribution(b)["ask"])),
                              "S02_minus_S01": compare("S01", "S02", ordinal_delta),
                              "S03_minus_S01": compare("S01", "S03", ordinal_delta),
                              "S03_minus_S02": compare("S02", "S03", ordinal_delta)})
    totals = {}
    for variant in variants:
        group = [entry for (_, v, _), entry in rows.items() if v == variant]
        totals[variant] = {"planned": len(group), "reserved": sum(e["status"] != "not_dispatched" for e in group),
                           "completed": sum(e["status"] == "attempted" for e in group),
                           "contract_valid": sum(e.get("contract_valid") is True for e in group),
                           "budget_verified": sum(e.get("token_budget_verified") is True for e in group),
                           "errors": [e.get("error") or e["status"] for e in group
                                      if e.get("error") or e["status"] != "attempted"]}
        for field in ("prompt_tokens", "completion_tokens", "total_tokens", "latency_ms"):
            known = [e.get(field) if field == "latency_ms" else (e.get("usage") or {}).get(field) for e in group]
            values = [value for value in known if value is not None]
            totals[variant][field] = {"known": len(values), "sum_known": sum(values) if values else None}
    return {"totals": totals, "variant_pairs": per_fixture, "contrasts": contrasts, "repeatability": stability}


if __name__ == "__main__":
    print(json.dumps(summarize(json.loads(Path(sys.argv[1]).read_bytes())), ensure_ascii=False, indent=2))
