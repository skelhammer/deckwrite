"""Where each "aim for" number comes from, in a sentence or two, shown when you hover or tap it."""

NOTES = {
    "ramp": ("Ramp", "EDHREC's guide says 8–12. The Command Zone's says 10–12."),
    "draw": ("Card draw", "EDHREC's guide says 8–10. The Command Zone's says 12."),
    "removal": ("Removal", "EDHREC's guide says 8–10, counting board wipes. The Command Zone's says 12, without them."),
    "wipes": ("Board wipes", "EDHREC's guide says at least 2. The Command Zone's says 6."),
    "protection": ("Protection", "Our own estimate: the guides we follow don't give a number for it."),
    "tutors": ("Tutors", "No target. How many you want depends on your playgroup and the bracket you aim for."),
}


def note(title, text):
    return f"<b>{title}</b><p>{text}</p>"  # our own words and numbers only, so nothing to escape


def add_notes(jobs, mana):
    """Give each job, and the average mana value, its note."""
    for job in jobs:
        if job["key"] in NOTES:
            job["why"] = note(*NOTES[job["key"]])
    parts = f" − {mana['land_parts']:g} for spells with a land on the back" if mana["land_parts"] else ""
    most = f" We stop at {mana['target']}: past that, cheaper spells and more ramp help more." if mana["capped"] else ""
    jobs[0]["why"] = note("Lands", f"Frank Karsten's formula for this deck, give or take one: 31.42 + 3.13 × {mana['avg']} average mana value "
                                   f"− 0.28 × {mana['cheap']} cheap ramp and card draw{parts}.{most}")
    mana["avg_why"] = note("Average mana value", "No target: it depends on the deck. Lower is quicker and needs fewer lands. "
                                                 "The grade takes points off above 3.2, or above 3.5 when you aim for bracket 1 or 2.")
