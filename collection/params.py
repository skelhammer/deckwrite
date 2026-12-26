"""Reading what a browser sent without trusting it: ids, numbers and return addresses."""

import uuid

from django.utils.http import url_has_allowed_host_and_scheme

MAX_COPIES = 9999


def as_uuid(value):
    """The value as a UUID, or None if it isn't one."""
    try:
        return uuid.UUID(str(value))
    except ValueError:
        return None


def as_int(value, default=0):
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def local_next(request):
    """The page a form asked to go back to, if it's on this site; else an empty string."""
    nxt = request.POST.get("next") or request.GET.get("next") or ""
    return nxt if nxt.startswith("/") and url_has_allowed_host_and_scheme(nxt, allowed_hosts=None) else ""
