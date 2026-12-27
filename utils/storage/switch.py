"""Preview, snapshot, verify and finally publish a new database selection."""

import hmac
import os
import re
import secrets
import sqlite3
from contextlib import closing
from dataclasses import asdict, replace
from datetime import datetime, timezone
from pathlib import Path
from tempfile import NamedTemporaryFile

from cryptography.fernet import InvalidToken

from . import open_profile
from .schema import create_tables
from .selection import (
    Profile,
    SwitchError,
    Unavailable,
    activate,
    directory,
    lock,
    prepare_directory,
    seal,
    selected,
    sync,
    unseal,
)
from .server import open_server
from .transfer import (
    check_copy,
    check_schema,
    compare,
    database_objects,
    export_server,
    load_server,
    sequences,
    transfer,
)

PREVIEW_SECONDS = 300


def require_empty(db):
    if database_objects(db):
        raise SwitchError("db_not_empty")
    if db.postgres:
        allowed = db.run("""SELECT current_setting('server_encoding')='UTF8'
                  AND has_schema_privilege('public','CREATE')
                  AND has_schema_privilege('public','USAGE')
                  AND EXISTS (SELECT 1 FROM pg_collation WHERE collprovider='i')""").fetchone()[0]
        if not allowed:
            raise SwitchError("db_connect_error")
    else:
        version = db.run("SELECT VERSION()").fetchone()[0]
        if "mariadb" not in version.lower() or tuple(map(int, version.split(".")[:2])) < (11, 4):
            raise SwitchError("db_connect_error")


def preview(anchor, target, authorize):
    """The browser gets only a random handle. A newer preview replaces the old one."""
    with lock(anchor) as handle:
        active = selected(anchor, handle)
        if active.engine == target.engine == "sqlite":
            raise SwitchError("db_invalid")
        with closing(open_profile(anchor, active)) as source:
            binding = authorize(source)
            check_schema(source)
            counts = {
                name: source.execute(f"SELECT COUNT(*) FROM {name}").fetchone()[0]
                for name in ("produkte", "buchungen", "standorte", "benutzer")
            }
        if target.engine != "sqlite":
            with closing(open_server(target, new=True)) as db:
                require_empty(db)
        root = prepare_directory(anchor)
        token = secrets.token_hex(32)
        data = {"target": asdict(target), "source": active.generation, "binding": binding}
        encrypted = seal(data, b"preview/" + token.encode())
        with NamedTemporaryFile(dir=root, delete=False) as pending:
            try:
                pending.write(encrypted)
                pending.flush()
                os.replace(pending.name, root / "pending")
            finally:
                Path(pending.name).unlink(missing_ok=True)
        return token, counts


def _consume(anchor, active, token, binding):
    pending = directory(anchor) / "pending"
    if not re.fullmatch(r"[a-f0-9]{64}", token) or pending.is_symlink():
        raise SwitchError("db_expired")
    try:
        data = unseal(pending.read_bytes(), b"preview/" + token.encode(), ttl=PREVIEW_SECONDS)
    except (OSError, InvalidToken):
        raise SwitchError("db_expired") from None
    if data["source"] != active.generation or not hmac.compare_digest(binding, data["binding"]):
        raise SwitchError("db_expired")
    pending.unlink()
    return Profile(**data["target"])


def portable_copy(source, path):
    """Write a new file, never follow or replace an existing path."""
    fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    os.close(fd)
    try:
        with closing(sqlite3.connect(path)) as copy:
            if isinstance(source, sqlite3.Connection):
                source.backup(copy)
                result = None
            else:
                result = export_server(source, copy)
            if copy.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                raise SwitchError("db_compare_error")
        sync(path)
        sync(Path(path).parent)
        return result
    except BaseException:
        Path(path).unlink(missing_ok=True)
        raise


def _snapshot(anchor, active, source, path):
    if active.engine != "sqlite":
        return portable_copy(source, path)
    # The source has a RESERVED lock. The SQLite backup API must use another
    # reader: using the connection holding BEGIN IMMEDIATE would wait on itself.
    with closing(open_profile(anchor, active)) as reader:
        portable_copy(reader, path)
    return transfer(source), sequences(source)


def _check_writable(db):
    """Catch missing UPDATE/DELETE grants before routing any real bookings."""
    key = "migration_probe_" + secrets.token_hex(16)
    db.execute("BEGIN IMMEDIATE")
    try:
        db.execute("INSERT INTO einstellungen(schluessel,wert) VALUES (?,?)", (key, "1"))
        updated = db.execute("UPDATE einstellungen SET wert=? WHERE schluessel=?", ("2", key))
        removed = db.execute("DELETE FROM einstellungen WHERE schluessel=? AND wert=?", (key, "2"))
        if updated.rowcount != 1 or removed.rowcount != 1:
            raise SwitchError("db_compare_error")
    finally:
        db.rollback()


def _populate(anchor, target, copy, expected, counters):
    if target.engine == "sqlite":
        portable_copy(copy, target.path(anchor))
    else:
        with closing(open_server(target, new=True)) as dest:
            require_empty(dest)
            # PostgreSQL supports transactional DDL. Keep its new schema and
            # imported records together so a failed import leaves an empty DB.
            if dest.postgres:
                dest.begin(creating=True)
            create_tables(dest, target.generation)
            if load_server(copy, dest, counters) != expected:
                raise SwitchError("db_compare_error")
    # Read the committed state from scratch before changing the active pointer.
    with closing(open_profile(anchor, target)) as check:
        _check_writable(check)
        check.execute("BEGIN")
        check_schema(check)
        compare(check, expected, counters)


def switch(anchor, token, authorize, *, wait=15):
    try:
        handle = lock(anchor, exclusive=True, wait=wait)
    except Unavailable:
        raise SwitchError("db_busy") from None
    with handle:
        active = selected(anchor, handle)
        with closing(open_profile(anchor, active)) as source:
            source.execute("BEGIN IMMEDIATE")
            target = _consume(anchor, active, token, authorize(source))
            root = prepare_directory(anchor)
            snapshot = root / f"before-{target.generation}.db"
            expected, counters = _snapshot(anchor, active, source, snapshot)
            with closing(sqlite3.connect(snapshot.resolve().as_uri() + "?mode=ro", uri=True)) as copy:
                check_copy(copy)
                compare(copy, expected, counters)
                _populate(anchor, target, copy, expected, counters)
            receipt = {
                "from": active.label,
                "at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "tables": len(expected),
                "rows": sum(pair[0] for pair in expected.values()),
                "snapshot": snapshot.name,
            }
            activate(anchor, handle, replace(target, receipt=receipt))
            return receipt
