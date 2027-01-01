"""Django settings for Deckwrite.

Everything machine- or person-specific comes from environment variables, loaded
from a local ``.env`` file that is never committed. See ``.env.example``.
"""

import os
import socket
from pathlib import Path

from django.core.exceptions import ImproperlyConfigured
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env")


def env(name, default=None, *, required=False):
    value = os.environ.get(name, default)
    if required and not value:
        raise ImproperlyConfigured(f"Set {name} in .env (see .env.example).")
    return value


def env_bool(name, default=False):
    return str(env(name, "1" if default else "0")).strip().lower() in {"1", "true", "yes", "on"}


SECRET_KEY = env("DJANGO_SECRET_KEY", required=True)
DEBUG = env_bool("DJANGO_DEBUG")



def lan_addresses():
    """This computer's own network names and IPv4 addresses, found at startup."""
    found = set()
    try:
        name = socket.gethostname()
        found.update({name, name.lower(), f"{name.lower()}.local"})
        for info in socket.getaddrinfo(name, None, socket.AF_INET):
            found.add(info[4][0])
    except OSError:
        pass
    return sorted(found)


# The app runs on a laptop and is opened from a phone on the same home network,
# so the laptop's own addresses are allowed automatically. Anything else (e.g. a
# hostname you set up yourself) can be added in .env.
ALLOWED_HOSTS = (
    ["localhost", "127.0.0.1", "[::1]"]
    + lan_addresses()
    + [h.strip() for h in env("DJANGO_ALLOWED_HOSTS", "").split(",") if h.strip()]
)

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "django.contrib.postgres",
    "accounts",
    "cards",
    "collection",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.auth.middleware.LoginRequiredMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

ROOT_URLCONF = "config.urls"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [BASE_DIR / "templates"],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
                "cards.context_processors.last_sync",
            ],
            "builtins": ["cards.templatetags.ui"],
        },
    },
]

WSGI_APPLICATION = "config.wsgi.application"

DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.postgresql",
        "NAME": env("DATABASE_NAME", "mtg_deck_builder"),
        "USER": env("DATABASE_USER", "mtg"),
        "PASSWORD": env("DATABASE_PASSWORD", ""),
        "HOST": env("DATABASE_HOST", "localhost"),
        "PORT": env("DATABASE_PORT", "5432"),
        "CONN_MAX_AGE": 60,
        "CONN_HEALTH_CHECKS": True,  # a restore closes open connections; pages then open new ones
        # The app's queries are small: starting helper processes (slow on Windows) or compiling one costs more than it saves.
        "OPTIONS": {"options": "-c max_parallel_workers_per_gather=0 -c jit=off"},
    }
}

AUTH_USER_MODEL = "accounts.User"
# This many wrong passwords from one address pause its logins for this many seconds.
LOGIN_MAX_FAILURES = 8
LOGIN_LOCKOUT = 600
LOGIN_URL = "login"
LOGIN_REDIRECT_URL = "home"
LOGOUT_REDIRECT_URL = "login"

AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator"},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

LANGUAGE_CODE = "en-us"
TIME_ZONE = env("TIME_ZONE", "UTC")
USE_I18N = True
USE_TZ = True

STATIC_URL = "static/"
STATICFILES_DIRS = [BASE_DIR / "static"]
STATIC_ROOT = BASE_DIR / "staticfiles"
# WhiteNoise serves static files when DEBUG is off (e.g. `manage.py serve`), straight
# from the app folders so no collectstatic step is needed.
WHITENOISE_USE_FINDERS = True
WHITENOISE_AUTOREFRESH = DEBUG

# Who can reach `manage.py serve`: 0.0.0.0 is every device on the network, 127.0.0.1 only this computer.
SERVE_HOST = env("SERVE_HOST", "0.0.0.0")

# Uploaded CSVs are read in memory; ManaBox exports of big collections stay well under this.
DATA_UPLOAD_MAX_MEMORY_SIZE = 25 * 1024 * 1024
FILE_UPLOAD_MAX_MEMORY_SIZE = 25 * 1024 * 1024

# Downloaded bulk files and cached card images live here (gitignored).
DATA_DIR = Path(env("MTG_DATA_DIR", str(BASE_DIR / "data")))

# Backups of the whole database (a copy of everything, logins included: keep the folder private).
BACKUP_DIR = Path(env("BACKUP_DIR", str(DATA_DIR / "backups")))
BACKUP_KEEP = int(env("BACKUP_KEEP", "14"))  # backups from syncs kept; the same number of the others

# Scryfall asks every client to identify itself. Keep this generic: app name,
# version and the public repository, never a personal email address.
SCRYFALL_USER_AGENT = env(
    "SCRYFALL_USER_AGENT",
    "deckwrite/0.1 (+https://github.com/skelhammer/deckwrite)",
)

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "handlers": {"console": {"class": "logging.StreamHandler"}},
    "loggers": {
        "cards": {"handlers": ["console"], "level": "INFO"},
    },
}

# Commander brackets (https://magic.wizards.com/en/content/commander-format), as of December 14, 2026.
# Settings, not code, so they can follow rule changes. First, the most Game Changers a bracket
# allows, and how many of those may be fast mana (None = any).
COMMANDER_BRACKET_GAME_CHANGERS = {1: 0, 2: 0, 3: 3, 4: 6, 5: None}
COMMANDER_BRACKET_FAST_MANA = {1: 0, 2: 0, 3: 0, 4: 3, 5: None}
# The Game Changers Wizards files under "Permanent Fast Mana" (card data doesn't say which they are).
COMMANDER_FAST_MANA = [
    "Ancient Tomb", "Chrome Mox", "Gaea's Cradle", "Gemstone Caverns", "Grim Monolith", "Lion's Eye Diamond",
    "Mana Vault", "Mishra's Workshop", "Mox Amber", "Mox Diamond", "Mox Opal", "Serra's Sanctum",
]
# The highest bracket that still bans each of these. One extra-turn card is fine anywhere; two or more count.
COMMANDER_BRACKET_NO_MASS_LAND_DENIAL = 4
COMMANDER_BRACKET_NO_EXTRA_TURNS = 3
COMMANDER_BRACKET_NO_TWO_CARD_COMBOS = 3

# What a 100-card deck usually wants of each job: (low, high). Counted from Scryfall's
# oracle tags; the deck page shows each count against these. The ranges span what two common guides say:
# EDHREC's "How to Build a Commander Deck" (8-12 ramp, 8-10 card draw, 8-10 removal with at least 2 board
# wipes in it) and the Command Zone's 2025 template (10-12 ramp, 12 card draw, 12 removal, 6 board wipes).
# Neither counts protection by itself; that range is ours. Lands aren't here: they depend on the deck, and
# collection/mana.py works them out with Frank Karsten's formula.
COMMANDER_DECK_TARGETS = {
    "ramp": (8, 12),
    "draw": (8, 12),
    "removal": (7, 12),
    "wipes": (2, 6),
    "protection": (3, 6),
    # Answers to a permanent already on the battlefield.
    "answers-artifact": (3, 99),
    "answers-enchantment": (3, 99),
    "answers-planeswalker": (3, 99),
}

# AI helper ("Ask"): runs the Claude Code command-line tool installed on this computer, signed in with
# your own Claude account, so there's no API key and nothing extra to pay. Its built-in tools are turned
# off: it only reads the deck and collection text the app hands it.
AI_COMMAND = env("AI_COMMAND", "claude")
AI_MODEL = env("AI_MODEL", "")  # empty: the command's own default model
AI_TIMEOUT = int(env("AI_TIMEOUT", "300"))  # seconds
