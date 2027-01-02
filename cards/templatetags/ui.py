"""The app's building blocks. Pages are put together from these, so the same thing looks the same everywhere.

Every one of them is shown, with its code, on the Building blocks page (Settings > Building blocks). They are
loaded in every template, no {% load %} needed. Anything passed as an argument is escaped; what stands between
the opening and closing tag is template markup.
"""
from django.templatetags.static import static
from django.conf import settings
from django import template
from django.template import Variable
from django.urls import reverse
from django.utils.html import format_html, format_html_join
from django.utils.safestring import mark_safe

from cards.icons import ICONS
from cards.templatetags.mtg import card_img, price_tag

register = template.Library()

UPLOAD = mark_safe(
    '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" '
    'aria-hidden="true"><path d="M12 15V3m0 0L8 7m4-4 4 4M4 15v3a3 3 0 0 0 3 3h10a3 3 0 0 0 3-3v-3"/></svg>')


def _icon(name):
    return format_html('<svg class="ic" viewBox="0 0 24 24" aria-hidden="true">{}</svg>', mark_safe(ICONS[name])) if name else ""


@register.simple_tag
def icon(name):
    """A small line icon, before a button's words. The names are in cards/icons.py."""
    return _icon(name)


@register.simple_tag
def gradering(grade):
    """A deck's grade: the letter, in a ring filled as far as its score out of 100."""
    if not grade:
        return ""
    letter, score = grade["letter"], grade["score"]
    if not letter:
        return format_html('<span class="gring" role="img" aria-label="{0}" title="{0}"><svg viewBox="0 0 44 44" aria-hidden="true">'
                           '<circle cx="22" cy="22" r="19"/></svg><b>?</b></span>', "Not graded yet")
    return format_html(
        '<span class="gring g-{}" role="img" aria-label="Grade {}, {} out of 100" title="{} out of 100"><svg viewBox="0 0 44 44" aria-hidden="true">'
        '<circle cx="22" cy="22" r="19"/><circle class="gfill" cx="22" cy="22" r="19" pathLength="100" stroke-dasharray="{} 100" transform="rotate(-90 22 22)"/></svg><b>{}</b></span>',
        letter, letter, score, score, score, letter)


def _if(value, markup, *args):
    return format_html(markup, *(args or (value,))) if value not in (None, "", False) else ""


def _art(printing):
    src = card_img(printing, "art_crop", 0) if printing else ""
    return format_html('<span class="tile-art">{}</span>', _if(src, '<img src="{}" alt="" loading="lazy">'))


# Where a page sits, for the way back on top of it: {page: (the page above it, its name)}. A name with a dot is looked
# up on the page. The pages in the main menu, and those behind their tabs, have nothing above them.
CARDS, DECKS, DECK = "cards:search", "decks:list", "decks:view"
TOP = {CARDS: "Cards", "collection:list": "Collection", DECKS: "Decks", "collection:import": "Import", "cards:settings": "Settings"}
TABS = {"collection:wishlists": ("collection:list", "Wish lists"), "decks:explore": (DECKS, "Explore precons")}
ABOVE = {
    "cards:detail": (CARDS, ".card.name"), "cards:sets": (CARDS, "Sets"), "cards:set": ("cards:sets", ".set.name"),
    "cards:banned": (CARDS, "Ban list"), "cards:glossary": (CARDS, "Glossary"),
    "collection:copy_edit": ("collection:list", ".card.name"), "collection:import_preview": ("collection:import", "Preview"), "collection:to_manabox": ("collection:import", "Update ManaBox"),
    "collection:reset": ("cards:settings", "Delete my collection"), "collection:wishlist": ("collection:wishlists", ".wl.name"),
    "blocks": ("cards:settings", "Building blocks"),
    DECK: (DECKS, ".deck.name"), "decks:new": (DECKS, "New deck"), "decks:build": (DECKS, "New deck"), "decks:paste": (DECKS, "Paste a list"), "decks:precon": ("decks:explore", ".precon.name"),
    "decks:upgrades": (DECK, "Upgrade"), "decks:plan": ("decks:upgrades", "Plan"), "decks:popular": ("decks:upgrades", "Browse cards"), "decks:ask": ("decks:upgrades", "Ask AI"),
    "decks:combos": (DECK, "Combos"), "decks:wishlist": (DECK, "Wish list"), "decks:history": (DECK, "History"), "decks:settings": (DECK, "Settings"), "decks:edit": (DECK, "Edit"),
    "decks:play": (DECK, "Practice game"), "decks:delete": (DECK, "Delete"),
}


@register.simple_tag(takes_context=True)
def crumbs(context):
    """The way back on top of a page: a Back button, and the pages above this one. Worked out from ABOVE."""
    match = getattr(context.get("request"), "resolver_match", None)
    page = match.view_name if match else ""
    if page == "collection:list" and context.get("binder"):
        name = context["binder"]
        trail = [(reverse(page), "Collection"), ("", "No binder" if name == "-" else getattr(context.get("binder_deck"), "name", name))]
    elif page == "collection:value" and context.get("deck"):
        deck = context["deck"]
        trail = [(reverse(DECKS), "Decks"), (reverse(DECK, args=[deck.pk]), deck.name), ("", "Value")]
    elif page in ABOVE:
        trail = []
        while page:
            above, name = ABOVE.get(page) or TABS.get(page) or ("", TOP[page])
            if name.startswith("."):
                name = Variable(name[1:]).resolve(context)
            args = [context["deck"].pk] if page in (DECK, "decks:upgrades") else []
            trail.insert(0, (reverse(page, args=args) if trail else "", name))
            page = above
    else:
        return ""
    return format_html(
        '<nav class="crumbs" aria-label="Where you are"><a class="btn sm" href="{}" data-back>{}Back</a><ol>{}<li aria-current="page">{}</li></ol></nav>',
        trail[-2][0], _icon("back"), format_html_join("", '<li><a href="{}">{}</a></li>', trail[:-1]), trail[-1][1])


@register.simple_block_tag
def head(content, title, note="", level=1):
    """The top of a page (level 1) or of a part of it (level 2): title, a line about it, and its buttons."""
    tag = "h2" if int(level) == 2 else "h1"
    return format_html(
        '<header class="pagehead"><div><{}>{}</{}>{}</div>{}</header>',
        mark_safe(tag), title, mark_safe(tag),
        _if(note, '<p class="note">{}</p>'), _if(content.strip(), '<div class="actions">{}</div>', content))


@register.simple_block_tag
def box(content, title="", note="", css=""):
    """A bordered box with an optional title."""
    return format_html('<section class="box {}">{}{}{}</section>', css, _if(title, "<h2>{}</h2>"), _if(note, '<p class="note">{}</p>'), content)


@register.simple_block_tag
def rows(content, title=""):
    """A list of {% row %}s, joined in one frame."""
    return format_html('<section class="rows">{}<div class="rowlist">{}</div></section>', _if(title, "<h2>{}</h2>"), content)


@register.simple_block_tag
def row(content, title, note="", url=""):
    """One line of a list: what it is on the left, its button or badge on the right."""
    name = format_html('<a href="{}">{}</a>', url, title) if url else title
    return format_html('<div class="row-item"><div><b>{}</b>{}</div>{}</div>', name, _if(note, '<p class="note">{}</p>'), content)


@register.simple_block_tag
def blank(content, title, note=""):
    """Shown where a list would be when there is nothing in it: say so, and what to do about it."""
    return format_html('<div class="blank"><b>{}</b>{}{}</div>', title, _if(note, "<p>{}</p>"), _if(content.strip(), '<div class="actions">{}</div>', content))


@register.simple_block_tag
def popup(content, label, css="", align="", icon=""):
    """A button that opens a small form."""
    return format_html('<details class="popform {}"><summary class="btn {}">{}{}</summary><div class="popbody">{}</div></details>', align, css, _icon(icon), label, content)


@register.simple_tag
def dropfile(label, note="or click to choose it", accept=".csv,text/csv", button="Upload"):
    """Goes inside <form data-dropform enctype="multipart/form-data">: drop a file or click; it uploads right away."""
    return format_html(
        '<label class="dropzone"><input type="file" name="file" accept="{}" required aria-label="{}">{}<b data-dropname>{}</b>'
        '<span class="note">{}</span></label><button class="btn primary" type="submit">{}</button>', accept, label, UPLOAD, label, note, button)


@register.simple_block_tag
def tile(content, title, url, note="", art=None, plain=False):
    """A picture with a name under it, in a <ul class="tiles">. ``plain`` leaves the picture out."""
    return format_html('<li><a class="tile" href="{}">{}<span class="tile-body"><b>{}</b>{}{}</span></a></li>',
                       url, "" if plain else _art(art), title, _if(note, "<small>{}</small>"), content)


@register.simple_block_tag
def banner(content, title, note="", art=None):
    """The top of a page about one deck: its art behind the name."""
    src = card_img(art, "art_crop", 0) if art else ""
    return format_html(
        '<section class="banner">{}<div><h1>{}</h1>{}{}</div></section>', _if(src, '<img src="{}" alt="" aria-hidden="true">'),
        title, _if(note, '<p class="note">{}</p>'), content)


@register.simple_block_tag
def cardpic(content, card, printing=None, own=None, qty=1, price=None, finish="nonfoil", share=None, dim=False, link=True):
    """A card's picture in a <ul class="cardgrid">, with its badges: copies you own, copies here, price, share of decks.
    What stands inside the tag is the caption."""
    finish = finish or "nonfoil"
    printing = printing or card.default_printing
    src = card_img(printing, "normal", 0)
    pic = format_html('<img src="{}" alt="{}" loading="lazy" width="244" height="340">', src, card.name) if src else format_html('<span class="noimg">{}</span>', card.name)
    url = reverse("cards:detail", args=[card.pk])
    href = format_html('href="{}" data-panel="{}panel/{}"', url, url, f"?printing={card.shown}" if getattr(card, "shown", None) else "") if link else mark_safe('href="#"')
    foil = finish != "nonfoil"
    glow = format_html(' class="foilfx{}" data-foil="{}"', " etched" if finish == "etched" else "", finish) if foil else ""
    return format_html(
        '<li class="{}{}"><a {} title="{}"{}>{}</a>{}{}{}{}{}</li>', "foil " if foil else "", "dim" if dim else "", href, card.name, glow, pic,
        _if(qty and qty > 1, '<b class="pqty">×{}</b>', qty), _if(own, '<b class="pown" title="You own {}">{}</b>', own, own),
        _if(price is not None, '<span class="pprice">{}</span>', price_tag(price, finish) if price is not None else ""),
        _if(share is not None, '<span class="pprice share">{}%</span>', share),
        _if(content.strip(), '<span class="cap">{}</span>', content))


@register.simple_tag
def tabrow(label, *tabs, now=""):
    """Tabs that swap the page in place: "key", "Label", "url" for each. ``now`` is the key of the current one."""
    links = [format_html('<a href="{}"{}>{}</a>', url, mark_safe(' aria-current="page"') if key == now else "", text)
             for key, text, url in zip(tabs[::3], tabs[1::3], tabs[2::3])]
    return format_html('<nav class="xtabs" aria-label="{}" data-inplace>{}</nav>', label, mark_safe("".join(links)))


@register.simple_tag
def asset(path):
    """The address of one of the app's own style or script files. It changes whenever the file does, so a browser never
    shows a new page with an old stylesheet it kept."""
    return f"{static(path)}?v={int((settings.BASE_DIR / 'static' / path).stat().st_mtime)}"
