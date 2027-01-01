from django import template

register = template.Library()


@register.simple_tag(takes_context=True)
def deck_head(context):
    """What the header and the deck list around a deck's pages show."""
    from collection.deck_views import deck_header

    return deck_header(context["deck"])


@register.simple_tag
def wish_count(deck):
    """How many cards are on the deck's wish list; nothing for none."""
    from collection.models import WishItem

    return WishItem.objects.filter(wishlist__deck=deck).count() or ""
