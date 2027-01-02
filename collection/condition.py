"""What wear takes off a card's price. Card Kingdom's own price list marks played cards down by about
this much (the median of its whole list); nobody lists damaged ones, so that rate is a guess."""

from decimal import Decimal

from django.db.models import Case, DecimalField, Q, Value, When
from django.db.models.functions import Round

from .models import Condition

WORTH = {Condition.LP: Decimal("0.80"), Condition.MP: Decimal("0.70"), Condition.HP: Decimal("0.50"), Condition.DMG: Decimal("0.30")}


def worn(price, condition):
    """A near mint price, for a copy in this condition."""
    return None if price is None else (price * WORTH.get(condition, 1)).quantize(Decimal("0.01"))


def worn_expr(price, prefix=""):
    """The same inside a query."""
    money = DecimalField(max_digits=10, decimal_places=2)
    rate = Case(*(When(Q(**{f"{prefix}condition": c}), then=Value(r)) for c, r in WORTH.items()), default=Value(Decimal(1)), output_field=money)
    return Round(price * rate, 2, output_field=money)
