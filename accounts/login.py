"""The login page, with a pause after too many wrong passwords from one address."""

from django.conf import settings
from django.contrib.auth.views import LoginView
from django.core.cache import cache


class GuardedLoginView(LoginView):
    def _key(self):
        return f"login-failures:{self.request.META.get('REMOTE_ADDR', '')}"

    def _locked(self):
        return cache.get(self._key(), 0) >= settings.LOGIN_MAX_FAILURES

    def post(self, request, *args, **kwargs):
        if self._locked():  # the password isn't even checked
            return self.render_to_response(self.get_context_data(form=self.get_form_class()(request), locked=True), status=429)
        return super().post(request, *args, **kwargs)

    def form_invalid(self, form):
        cache.add(self._key(), 0, settings.LOGIN_LOCKOUT)
        try:
            cache.incr(self._key())
        except ValueError:  # it expired just now
            cache.set(self._key(), 1, settings.LOGIN_LOCKOUT)
        return self.render_to_response(self.get_context_data(form=form, locked=self._locked()))

    def form_valid(self, form):
        cache.delete(self._key())
        return super().form_valid(form)

    def get_context_data(self, **kwargs):
        return super().get_context_data(lockout_minutes=settings.LOGIN_LOCKOUT // 60, **kwargs)
