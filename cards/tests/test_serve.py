import socket
from unittest import mock

from django.core.management import call_command
from django.test import SimpleTestCase

from cards.management.commands import serve


class ServeTests(SimpleTestCase):
    def listen(self, host, ipv6=True):
        with mock.patch("waitress.serve") as run, mock.patch("cards.sync.sync_on_start", return_value=False), \
                mock.patch.object(serve, "has_ipv6_loopback", return_value=ipv6):
            call_command("serve", host=host, port=8123, stdout=mock.Mock())
        return run.call_args.kwargs["listen"]

    def test_answers_localhost_on_ipv6_too(self):
        """Browsers try ::1 first for "localhost" and lose time on every connection when nothing answers there."""
        self.assertEqual(self.listen("0.0.0.0"), "0.0.0.0:8123 [::1]:8123")
        self.assertEqual(self.listen("127.0.0.1"), "127.0.0.1:8123 [::1]:8123")

    def test_only_what_was_asked_for_otherwise(self):
        self.assertEqual(self.listen("192.168.1.5"), "192.168.1.5:8123")
        self.assertEqual(self.listen("0.0.0.0", ipv6=False), "0.0.0.0:8123")

    def test_a_taken_port_is_noticed(self):
        with socket.socket(socket.AF_INET6, socket.SOCK_STREAM) as s:
            s.bind(("::1", 0))
            s.listen()
            self.assertFalse(serve.has_ipv6_loopback(s.getsockname()[1]))
