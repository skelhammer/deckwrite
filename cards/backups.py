"""Local backups: the whole database in one file, made with PostgreSQL's own pg_dump.

One is made at the start of each card data sync, one before a collection is deleted, and more by hand.
`manage.py restore_backup` (or Settings) puts one back: it loads the file into a new database first and only then
swaps the two, so a bad file never touches the data in use.
"""

import datetime as dt
import glob
import os
import re
import shutil
import subprocess
import threading
from dataclasses import dataclass
from pathlib import Path

import psycopg
from django.conf import settings
from psycopg import sql

NAME = re.compile(r"^mtg-(\d{8}-\d{6})-(sync|manual|before-delete|before-restore)\.dump$")
LABELS = {"sync": "Card data sync", "manual": "Made by you", "before-delete": "Before deleting a collection", "before-restore": "Before a restore"}

_lock = threading.Lock()
_restoring = threading.Lock()
last_error = ""  # shown on the Settings page until a backup works again


class BackupError(RuntimeError):
    pass


@dataclass
class Backup:
    path: Path
    made_at: dt.datetime  # this computer's local time
    kind: str

    @property
    def label(self):
        return LABELS[self.kind]

    @property
    def size(self):
        return self.path.stat().st_size


def backups():
    """Every backup in the folder, newest first."""
    found = []
    for path in settings.BACKUP_DIR.glob("mtg-*.dump"):
        if m := NAME.match(path.name):
            found.append(Backup(path, dt.datetime.strptime(m[1], "%Y%m%d-%H%M%S"), m[2]))
    return sorted(found, key=lambda b: b.made_at, reverse=True)


def _tool(name):
    """pg_dump or pg_restore: from the newest PostgreSQL installed on Windows, else from the PATH."""
    installed = glob.glob(rf"C:\Program Files\PostgreSQL\*\bin\{name}.exe")
    version = lambda p: int(re.sub(r"\D", "", Path(p).parts[-3]) or 0)
    path = max(installed, key=version) if installed else shutil.which(name)
    if not path:
        raise BackupError(f"PostgreSQL's {name} program wasn't found on this computer.")
    return path


def _run(tool, *args):
    db = settings.DATABASES["default"]
    command = [_tool(tool), "-w", "-h", db["HOST"], "-p", str(db["PORT"]), "-U", db["USER"], *map(str, args)]
    try:  # the password goes in the environment, where other programs' process lists don't show it
        done = subprocess.run(command, env={**os.environ, "PGPASSWORD": db["PASSWORD"]}, capture_output=True, text=True,
                              timeout=900, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise BackupError(f"{tool} didn't finish: {type(exc).__name__}") from exc
    if done.returncode:
        lines = done.stderr.strip().splitlines()
        raise BackupError(lines[-1] if lines else f"{tool} stopped with code {done.returncode}.")


def make(kind="manual"):
    """Back up the database now. Returns the Backup; raises BackupError."""
    global last_error
    with _lock:
        try:
            folder = settings.BACKUP_DIR
            folder.mkdir(parents=True, exist_ok=True)
            now = dt.datetime.now().replace(microsecond=0)
            path = folder / f"mtg-{now:%Y%m%d-%H%M%S}-{kind}.dump"
            part = path.with_name(path.name + ".part")
            try:
                _run("pg_dump", "-Fc", "-f", part, settings.DATABASES["default"]["NAME"])
                part.replace(path)
            finally:
                part.unlink(missing_ok=True)
            _tidy()
        except (BackupError, OSError) as exc:
            last_error = str(exc)
            raise BackupError(last_error) from exc
        last_error = ""
        return Backup(path, now, kind)


def made_today(kind):
    return any(b.kind == kind and b.made_at.date() == dt.date.today() for b in backups())


def _tidy():
    """Keep the newest BACKUP_KEEP backups made by syncs, and as many of the others."""
    everything = backups()
    for group in ([b for b in everything if b.kind == "sync"], [b for b in everything if b.kind != "sync"]):
        for old in group[max(1, settings.BACKUP_KEEP):]:
            old.path.unlink(missing_ok=True)


# --------------------------------------------------------------------------- restoring


def _admin():
    """A connection beside the app's own database, for creating and renaming databases."""
    db = settings.DATABASES["default"]
    return psycopg.connect(host=db["HOST"], port=db["PORT"], user=db["USER"], password=db["PASSWORD"], dbname="postgres", autocommit=True)


def _drop(conn, name):
    conn.execute(sql.SQL("DROP DATABASE IF EXISTS {}").format(sql.Identifier(name)))


def in_use(name):
    """How many connections other programs (the app, say) have open to a database."""
    with _admin() as conn:
        return conn.execute("SELECT count(*) FROM pg_stat_activity WHERE datname = %s", [name]).fetchone()[0]


def load(path, name):
    """Load a backup file into a new database called ``name``."""
    with _admin() as conn:
        _drop(conn, name)
        conn.execute(sql.SQL("CREATE DATABASE {} TEMPLATE template0 ENCODING 'UTF8'").format(sql.Identifier(name)))
    try:
        _run("pg_restore", "--exit-on-error", "--no-owner", "--no-privileges", "-d", name, path)
    except BackupError:
        with _admin() as conn:
            _drop(conn, name)
        raise


def swap(new, live):
    """Put database ``new`` in the place of ``live``, which is kept as ``live``_old."""
    old = f"{live}_old"
    rename = sql.SQL("ALTER DATABASE {} RENAME TO {}")
    with _admin() as conn:
        _drop(conn, old)
        for attempt in range(5):
            # The app's own open connections would block the rename; it opens new ones by itself.
            conn.execute("SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = %s AND usename = current_user", [live])
            try:
                with conn.transaction():  # both names change, or neither
                    conn.execute(rename.format(sql.Identifier(live), sql.Identifier(old)))
                    conn.execute(rename.format(sql.Identifier(new), sql.Identifier(live)))
                return old
            except psycopg.errors.ObjectInUse:  # a page opened just then
                if attempt == 4:
                    raise BackupError("The database stayed busy. Close other pages of the app and try again.")


def restore(backup):
    """Put the whole app back to a backup. What it has now is backed up first; on failure nothing changes."""
    from django.core.management import call_command
    from django.db import connections

    live = settings.DATABASES["default"]["NAME"]
    new = f"{live}_restoring"
    if not _restoring.acquire(blocking=False):
        raise BackupError("A restore is already running.")
    try:
        # Loaded before the safety backup, whose tidying up could remove an old picked file.
        load(backup.path, new)
        try:
            make("before-restore")
            connections.close_all()
            swap(new, live)
        except Exception:
            with _admin() as conn:
                _drop(conn, new)
            raise
        call_command("migrate", verbosity=0, interactive=False)  # an older backup gets the app's newer columns
    except psycopg.Error as exc:
        raise BackupError(str(exc).strip()) from exc
    finally:
        _restoring.release()
