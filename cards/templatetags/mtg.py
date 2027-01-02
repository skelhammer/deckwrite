import re

from django import template
from django.utils.html import escape
from django.utils.safestring import mark_safe

register = template.Library()

SYMBOL = re.compile(r"\{([^}]+)\}")
REMINDER = re.compile(r"\(([^()]*)\)")
PIP = {c: f"var(--s{c})" for c in "WUBRGC"}
# Characters of the Mana font (static/fonts/mana.woff2) for each symbol.
GLYPH = {"W": "e600", "U": "e601", "B": "e602", "R": "e603", "G": "e604", "C": "e904", "X": "e615", "Y": "e616", "Z": "e617",
         "H": "e618", "P": "ea32", "S": "e619", "T": "e61a", "Q": "e61b", "E": "e907",
         "A": "e929", "TK": "e9c4", "CHAOS": "e61d", "½": "e902", "∞": "e903",
         **{str(i): f"{0xe605 + i:x}" for i in range(16)}, **{str(i): f"{0xe62a + i - 16:x}" for i in range(16, 21)}}
TYPE_GLYPH = {"artifact": "e61e", "battle": "e9d1", "commander": "e9c6", "creature": "e61f", "enchantment": "e620", "instant": "e621",
              "land": "e622", "planeswalker": "e623", "sorcery": "e624", "tap": "e61a", "untap": "e61b"}
LOYALTY = re.compile(r"^([+−-]?)(\d+|X): ")
CHAPTERS = re.compile(r"^([IVX]+(?:, [IVX]+)*) — ")


def _glyph(sym):
    return f"&#x{GLYPH[sym]};" if sym in GLYPH else ""


def _symbol(match):
    """One mana symbol: its Magic icon on a coloured pip. Hybrids are split diagonally with both halves' icons."""
    raw = match.group(1)
    sym = raw.upper()
    background, text, css = PIP["C"], _glyph(sym), "pp"
    if sym in ("W", "U", "B", "R", "G"):
        background, css = PIP[sym], f"pp c{sym}"
    elif m := re.fullmatch(r"([WUBRGC]|\d+)/([WUBRGC])", sym):
        background = f"linear-gradient(135deg,{PIP.get(m[1], PIP['C'])} 50%,{PIP[m[2]]} 50%)"
        text, css = f"<b>{_glyph(m[1]) or m[1]}</b><b>{_glyph(m[2])}</b>", "pp hy"
    elif m := re.fullmatch(r"([WUBRG])(?:/([WUBRG]))?/P", sym):
        background = f"linear-gradient(135deg,{PIP[m[1]]} 50%,{PIP[m[2]]} 50%)" if m[2] else PIP[m[1]]
        text = _glyph("H")
    elif not text:  # not in the font: show the letters
        text, css = sym, "pp txt"
    return f'<i class="{css}" style="background:{background}" title="{{{raw}}}" role="img" aria-label="{raw}">{text}</i>'


@register.filter
def mana(text):
    """Render {W}{U}{2} style symbols as small coloured pips. Input is escaped first."""
    if not text:
        return ""
    return mark_safe(SYMBOL.sub(_symbol, escape(text)))


@register.filter
def cost(card):
    """A card's mana cost after its name: the front face's when the card has two. Nothing for a land."""
    faces = getattr(card, "card_faces", None) or [{}]
    text = getattr(card, "mana_cost", "") or faces[0].get("mana_cost", "")
    return mark_safe(f'<span class="mcost">{mana(text)}</span>') if text else ""


@register.filter
def pips(colors):
    """Several colors in a row, in the usual order."""
    return mark_safe("".join(pip(c) for c in "WUBRGC" if c in (colors or ())))


@register.filter
def seticon(item):
    """The symbol of a printing's set in its rarity's color, or of a set code or precon in the color of the text."""
    from django.urls import reverse

    code = str(item if isinstance(item, str) else getattr(item, "set_code", "")).lower()
    if not re.fullmatch(r"[a-z0-9_]{2,10}", code):
        return ""
    rarity = getattr(item, "rarity", "")
    title = f' title="{escape(rarity.capitalize())}"' if rarity else ""
    return mark_safe(f'<i class="si {escape(rarity)}" style="--si:url({reverse("cards:set_icon", args=[code])})"{title} aria-hidden="true"></i>')


def _loyalty(match):
    """A planeswalker ability's cost, on its arrow-shaped shield."""
    sign, n = match.groups()
    shape = "e627" if sign == "+" else "e625" if sign else "e626"
    return f'<i class="loy" role="img" aria-label="{sign}{n} loyalty"><i>&#x{shape};</i><b>{sign}{n}</b></i> '


def _chapters(match):
    """The chapter numbers of a Saga."""
    return "".join(f'<i class="loy saga" role="img" aria-label="Chapter {n}"><i>&#xe92a;</i><b>{n}</b></i>' for n in match[1].split(", ")) + " "


def _keyword(entry, words):
    """A keyword in a card's text: hover or tap it for what it means."""
    from django.urls import reverse

    tip = f"<b>{escape(entry['name'])}</b><p>{mana(entry['text'])}</p>"
    tab = "?tab=names" if entry["kind"] == "name" else ""
    return f'<a class="kw" href="{reverse("cards:glossary")}{tab}#{entry["slug"]}" data-tip="{escape(tip)}">{escape(words)}</a>'


@register.filter
def rules(text, keywords=None):
    """Oracle text: symbols as pips, reminder text in italics, one paragraph per line.
    Given the card's keywords, each is explained on hover."""
    if not text:
        return ""
    markup = []
    if keywords is None:
        html = escape(text)
    else:
        from cards.glossary import mark

        html, markup = mark(text, keywords, _keyword)
    html = SYMBOL.sub(_symbol, REMINDER.sub(r'<i class="rem">(\1)</i>', html))
    html = re.sub("\x00(\\d+)\x00", lambda m: markup[int(m[1])], html)
    paragraphs = [CHAPTERS.sub(_chapters, LOYALTY.sub(_loyalty, p)) for p in html.split("\n") if p.strip()]
    return mark_safe("".join(f"<p>{p}</p>" if p != "//" else '<hr class="face-break">' for p in paragraphs))


LEGALITY_LABELS = {"legal": "Legal", "not_legal": "Not legal", "banned": "Banned", "restricted": "Restricted"}


@register.filter
def legality_label(status):
    return LEGALITY_LABELS.get(status, str(status).replace("_", " ").capitalize())


@register.filter
def pip(color):
    """A colour on its own, e.g. in a deck's colour identity."""
    return mark_safe(f'<i class="dot-pip" style="background:var(--s{escape(color)})" title="{escape(color)}">{_glyph(str(color))}</i>')


@register.filter
def typeicon(name):
    """The symbol of a card type ("Creature", "Lands") or of a whole type line, or nothing if it names no type."""
    words = str(name).lower().split("—")[0].split("//")[0].split()
    code = next((TYPE_GLYPH[w.removesuffix("s")] for w in reversed(words) if w.removesuffix("s") in TYPE_GLYPH), None)
    return mark_safe(f'<i class="ti" aria-hidden="true">&#x{code};</i>') if code else ""


@register.filter
def is_list(value):
    return isinstance(value, (list, tuple))


@register.filter
def usd(value):
    return "—" if value is None else f"${value:,.2f}"


@register.filter
def price_tag(value, finish="nonfoil"):
    """The price label on a card picture: a dimmed $, and a class for how pricey it is
    (pt-low under $1, pt-mid under $10, pt-high under $50, pt-top from $50) and for foil."""
    if value is None:
        return ""
    tier = "low" if value < 1 else "mid" if value < 10 else "high" if value < 50 else "top"
    foil = finish and finish != "nonfoil"
    chip = f'<i class="fchip" title="{escape(finish.capitalize())}">F</i>' if foil else ""
    return mark_safe(f'{chip}<span class="ptag pt-{tier}{" foil" if foil else ""}"><i class="cur">$</i>{value:,.2f}</span>')


@register.simple_tag
def card_img(printing, size="normal", face=0):
    from django.urls import reverse

    if printing is None or not printing.images:
        return ""
    return reverse("cards:image", args=[printing.pk, size, face])


@register.filter
def getlist(querydict, key):
    return querydict.getlist(key) if hasattr(querydict, "getlist") else []


@register.filter
def price_for(printing, finish):
    return printing.price_for(finish) if printing else None


@register.filter
def get_item(mapping, key):
    try:
        return mapping.get(key)
    except AttributeError:
        return None


@register.filter
def absval(value):
    try:
        return abs(value)
    except TypeError:
        return value
