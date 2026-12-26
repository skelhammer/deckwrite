from django import template

register = template.Library()


@register.simple_tag(takes_context=True)
def deck_head(context):
    """What the header and the deck list around a deck's pages show."""
    from collection.deck_views import deck_header

    return deck_header(context["deck"])
