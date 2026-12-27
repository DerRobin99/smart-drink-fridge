"""One durable database selection for all processes sharing DATABASE_PATH."""

import base64
import fcntl
import hashlib
import hmac
import ipaddress
import json
import os
import re
import secrets
import sqlite3
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from tempfile import NamedTemporaryFile

from cryptography.fernet import Fernet, InvalidToken

ENGINES = {"sqlite": "SQLite", "postgresql": "PostgreSQL", "mariadb": "MariaDB"}
PORTS = {"postgresql": 5432, "mariadb": 3306}


class Unavailable(sqlite3.OperationalError):
    """Safe for logs. Never include a driver exception or a connection string."""

    def __init__(self):
        super().__init__("Database unavailable")


class SwitchError(ValueError):
    """A fixed translation key, never data supplied by the database server."""


@dataclass(frozen=True)
class Profile:
    engine: str = "sqlite"
    generation: str = ""
    host: str = ""
    port: int = 0
    database: str = ""
    user: str = ""
    password: str = field(default="", repr=False)
    tls: bool = True
    receipt: dict = field(default_factory=dict, repr=False)

    def path(self, anchor):
        if self.engine != "sqlite":
            raise ValueError("Not a SQLite database")
        if not self.generation:
            return Path(anchor)
        return directory(anchor) / f"active-{self.generation}.db"

    @property
    def label(self):
        return ENGINES[self.engine]

    @property
    def address(self):
        host = f"[{self.host}]" if ":" in self.host else self.host
        return f"{host}:{self.port}" if host else ""

    def check_transport(self):
        if self.tls:
            return
        allowed = os.environ.get("DATABASE_TRUSTED_HOSTS", "").lower().split(",")
        if self.address not in {s.strip() for s in allowed if s.strip()}:
            raise SwitchError("db_tls_required")


def target_profile(data):
    engine = data.get("engine", "")
    generation = secrets.token_hex(16)
    if engine == "sqlite":
        return Profile(generation=generation)
    if engine not in PORTS:
        raise SwitchError("db_invalid")
    host = data.get("host", "").strip().lower()
    try:
        # Keep connection parameters separate. No libpq URLs, socket paths,
        # multiple hosts, IPv6 scope IDs or user-controlled TLS file names.
        host = ipaddress.ip_address(host).compressed
        if "%" in host:
            raise SwitchError("db_invalid")
    except ValueError:
        if len(host) > 253 or not all(
            re.fullmatch(r"[a-z0-9](?:[a-z0-9_-]{0,61}[a-z0-9])?", part) for part in host.split(".")
        ):
            raise SwitchError("db_invalid") from None
    raw_port = str(data.get("port") or PORTS[engine])
    database = data.get("database", "").strip()
    user = data.get("user", "").strip()
    password = data.get("db_password", "")
    if (
        not re.fullmatch(r"[0-9]{1,5}", raw_port)
        or not 1 <= int(raw_port) <= 65535
        or not re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9_-]{0,62}", database)
        or not re.fullmatch(r"[a-zA-Z0-9_.@-]{1,63}", user)
        or not 1 <= len(password) <= 1024
        or "\x00" in password
        or data.get("transport", "tls") not in {"tls", "private"}
    ):
        raise SwitchError("db_invalid")
    target = Profile(
        engine,
        generation,
        host,
        int(raw_port),
        database,
        user,
        password,
        data.get("transport", "tls") == "tls",
    )
    target.check_transport()
    return target


def directory(anchor):
    return Path(str(anchor) + ".storage")


def lock(anchor, *, exclusive=False, wait=8):
    """Hold until close, across web, scheduler, scanner, NFC and display processes."""
    fd = os.open(str(anchor) + ".storage.lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    handle = os.fdopen(fd, "r+b", buffering=0)
    mode = fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH
    deadline = time.monotonic() + wait
    try:
        while True:
            try:
                fcntl.flock(handle, mode | fcntl.LOCK_NB)
                return handle
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise Unavailable() from None
                time.sleep(0.025)
    except BaseException:
        handle.close()
        raise


def _cipher(purpose):
    secret = os.environ.get("SECRET_KEY")
    if not secret:
        raise Unavailable()
    key = hmac.digest(secret.encode(), b"smart-drink-fridge/storage/v1/" + purpose, hashlib.sha256)
    return Fernet(base64.urlsafe_b64encode(key))


def seal(data, purpose):
    return _cipher(purpose).encrypt(json.dumps(data, ensure_ascii=False).encode())


def unseal(data, purpose, ttl=None):
    return json.loads(_cipher(purpose).decrypt(data, ttl=ttl))


def selected(anchor, handle):
    """The lock file also records whether a configuration is mandatory."""
    path = directory(anchor) / "selection"
    try:
        if path.parent.is_symlink() or path.is_symlink():
            raise Unavailable()
        try:
            token = path.read_bytes()
        except FileNotFoundError:
            if not os.fstat(handle.fileno()).st_size:
                return Profile()
            raise Unavailable() from None
        profile = Profile(**unseal(token, b"selection"))
        if profile.engine not in ENGINES:
            raise Unavailable()
        return profile
    except (InvalidToken, OSError, TypeError, ValueError):
        raise Unavailable() from None


def current(anchor):
    with lock(anchor) as handle:
        return selected(anchor, handle)


def sync(path):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def prepare_directory(anchor):
    root = directory(anchor)
    root.mkdir(mode=0o700, exist_ok=True)
    if root.is_symlink() or not root.is_dir():
        raise Unavailable()
    root.chmod(0o700)
    sync(root.parent)
    return root


def activate(anchor, handle, profile):
    """Publish exactly once, with the exclusive lease held. Never revert on a late error."""
    root = prepare_directory(anchor)
    path = root / "selection"

    def write(value):
        token = seal(asdict(value), b"selection")
        with NamedTemporaryFile(dir=root, delete=False) as temp:
            try:
                temp.write(token)
                temp.flush()
                os.fsync(temp.fileno())
                os.replace(temp.name, path)
            finally:
                Path(temp.name).unlink(missing_ok=True)
        sync(root)

    # A lost profile must stop the app, never silently reopen the old SQLite file.
    if not os.fstat(handle.fileno()).st_size:
        write(selected(anchor, handle))
        handle.write(b"1")
        os.fsync(handle.fileno())
    write(profile)
