import socket

from django.conf import settings
from django.core.management.base import BaseCommand


def lan_ipv4():
    """Best guess at this computer's address on the home network."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.connect(("192.0.2.1", 9))  # TEST-NET address: no packet is sent for UDP connect
        return sock.getsockname()[0]
    except OSError:
        return None
    finally:
        sock.close()


def has_ipv6_loopback(port):
    """Whether this computer can answer on ::1, the IPv6 address of "localhost"."""
    try:
        with socket.socket(socket.AF_INET6, socket.SOCK_STREAM) as sock:
            sock.bind(("::1", port))
        return True
    except OSError:
        return False


class Command(BaseCommand):
    help = "Serve the app on your home network so a phone on the same Wi-Fi can open it."

    def add_arguments(self, parser):
        parser.add_argument("--port", type=int, default=8000)
        parser.add_argument("--host", default=settings.SERVE_HOST, help="Use 127.0.0.1 to allow only this computer (or set SERVE_HOST in .env).")
        parser.add_argument("--threads", type=int, default=24)  # card pictures being downloaded each hold one

    def handle(self, *args, port, host, threads, **options):
        from waitress import serve

        from config.wsgi import application

        from cards.sync import sync_on_start

        self.stdout.write(self.style.SUCCESS(f"Serving on http://localhost:{port}"))
        ip = lan_ipv4()
        if host == "0.0.0.0" and ip:
            self.stdout.write(self.style.SUCCESS(f"On your phone (same Wi-Fi): http://{ip}:{port}"))
            if ip not in settings.ALLOWED_HOSTS:
                self.stdout.write(self.style.WARNING(f"Add {ip} to DJANGO_ALLOWED_HOSTS in .env, then restart."))
            self.stdout.write("If the phone can't connect, allow Python through Windows Firewall on private networks.")
        if settings.DEBUG:
            self.stdout.write(
                self.style.WARNING("DEBUG is on: error pages show internals. Set DJANGO_DEBUG=0 in .env for everyday use.")
            )
        if sync_on_start():
            self.stdout.write("Syncing card data in the background (once a day). You can use the app meanwhile.")
        self.stdout.write("Press Ctrl+C to stop.")
        listen = f"{host}:{port}"
        # Browsers try ::1 first for "localhost"; with nothing there, every new connection waits before it falls back.
        if host in ("0.0.0.0", "127.0.0.1") and has_ipv6_loopback(port):
            listen += f" [::1]:{port}"
        serve(application, listen=listen, threads=threads, ident="deckwrite")
