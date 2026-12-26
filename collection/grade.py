"""A deck grade from S to F: how well a Commander deck covers the basics, from the checks the deck page shows.

It scores structure, not power or synergy (synergy.py does that): land count and colors, each job against its
usual range, answers, curve and tapped lands, and the bracket when the deck aims for one. A deck that breaks the
rules gets F whatever its score. The land math is Frank Karsten's and the job ranges come from common deck-building
guides; the weights and the cutoffs for each letter are our own.
"""

WEIGHTS = {
    "lands": 15, "colors": 15, "ramp": 10, "draw": 10, "removal": 10, "wipes": 5,
    "protection": 5, "answers": 10, "curve": 10, "tapped": 5, "bracket": 5,
}
LETTERS = [(93, "S"), (85, "A"), (75, "B"), (65, "C"), (50, "D"), (0, "F")]


RAMP_PER_LAND = 3  # this many ramp cards past the usual range stand in for a land
LAND_SLACK = 2  # the land target is an estimate, so this far off costs nothing


def letter_for(score):
    return next(letter for floor, letter in LETTERS if score >= floor)


def _range_score(n, low, high):
    if low is None:
        return 1.0
    if n < low:
        return max(0.0, n / low) ** 1.5
    if high and n > high + 3:
        return max(0.7, 1 - 0.03 * (n - high - 3))
    return 1.0


def _land_score(lands, target, ramp, usual_ramp):
    if lands > target:
        return 1 - 0.06 * max(0, lands - target - LAND_SLACK)
    extra = max(0, ramp - usual_ramp) // RAMP_PER_LAND
    return 1 - 0.08 * max(0, target - lands - extra - LAND_SLACK)


def grade(deck, check, jobs, answers, mana):
    if not (deck.format.has_commander and deck.format.deck_size >= 100):
        return None
    parts = []

    def add(key, label, fraction, note):
        points = round(WEIGHTS[key] * max(0.0, min(1.0, fraction)), 1)
        parts.append({"key": key, "label": label, "points": points, "max": WEIGHTS[key], "note": note,
                      "status": "ok" if fraction >= 0.95 else "low" if fraction < 0.6 else "close"})

    by_key = {j["key"]: j for j in jobs}
    ramp = by_key["ramp"]
    add("lands", "Land count", _land_score(mana["lands"], mana["target"], ramp["count"], ramp["high"] or 0), f"{mana['lands']} of about {mana['target']}")
    if mana["colors"]:
        worst = min(mana["colors"], key=lambda r: (r["lands"] / r["need"]) if r["need"] else 9)
        add("colors", "Colored sources", mana["castable"] ** 1.5,
            f"weakest: {worst['color']}, {worst['lands']} lands make it" if worst["need"] else "fine")
    else:
        add("colors", "Colored sources", 1.0, "colorless")
    for key in ("ramp", "draw", "removal", "wipes", "protection"):
        j = by_key[key]
        add(key, j["label"], _range_score(j["count"], j["low"], None if key == "draw" else j["high"]), f"{j['count']}, usual {j['low']}–{j['high']}")
    answer_scores = [_range_score(a["count"], a["low"], None) for a in answers]
    add("answers", "Answers to permanents", sum(answer_scores) / len(answer_scores) if answer_scores else 1.0,
        ", ".join(f"{a['label'].lower()}s {a['count']}" for a in answers))
    avg = mana["avg"]
    target = deck.target_bracket
    easy = 3.5 if target and target <= 2 else 3.2  # slower brackets have time for bigger spells
    add("curve", "Curve", 1.0 if avg <= easy else 1 - (avg - easy) * 0.5, f"average mana value {avg}")
    tapped = len(mana["tapped"])
    add("tapped", "Tapped lands", 1.0 if tapped <= 5 else 1 - (tapped - 5) * 0.12, f"{tapped} enter tapped")
    if target:
        fits = not any(p.key == "bracket" for p in check.problems)
        add("bracket", "Bracket fit", 1.0 if fits else 0.0, "fits its bracket" if fits else "over its bracket")

    score = round(sum(p["points"] for p in parts) / sum(p["max"] for p in parts) * 100)
    letter = letter_for(score)
    if not check.legal:
        letter = "F"
    weakest = sorted((p for p in parts if p["points"] < p["max"]), key=lambda p: p["points"] - p["max"])[:3]
    return {"score": score, "letter": letter, "legal": check.legal, "parts": parts, "weakest": weakest}
