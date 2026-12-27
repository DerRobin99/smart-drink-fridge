"""Native PostgreSQL and MariaDB connections with the app's SQLite row interface."""

import os
import sqlite3
import ssl
from contextlib import contextmanager, suppress
from datetime import date
from decimal import Decimal

from .dialect import bind, compile_sql
from .schema import VERSION
from .selection import Unavailable


class Row(tuple):
    def __new__(cls, columns, values):
        row = super().__new__(cls, values)
        row.columns = columns
        return row

    def keys(self):
        return self.columns

    def __getitem__(self, key):
        return super().__getitem__(self.columns.index(key) if isinstance(key, str) else key)


def _value(value):
    if isinstance(value, Decimal) and value == int(value):
        return int(value)
    if isinstance(value, date):
        return value.isoformat()
    return value


class Cursor:
    def __init__(self, cursor, returning=False):
        self.cursor = cursor
        self.rowcount = cursor.rowcount
        self.description = cursor.description
        self.columns = tuple(c[0] for c in self.description or ())
        if returning:
            result = cursor.fetchone()
            self.lastrowid = result[0] if result else None
        else:
            self.lastrowid = getattr(cursor, "lastrowid", None)

    def _row(self, values):
        return Row(self.columns, tuple(_value(v) for v in values))

    def fetchone(self):
        row = self.cursor.fetchone()
        return self._row(row) if row is not None else None

    def fetchmany(self, size):
        return [self._row(row) for row in self.cursor.fetchmany(size)]

    def fetchall(self):
        return [self._row(row) for row in self.cursor.fetchall()]

    def __iter__(self):
        return (self._row(row) for row in self.cursor)


def _connection(profile):
    profile.check_transport()
    ca = os.getenv("DATABASE_CA_FILE") or ssl.get_default_verify_paths().cafile
    opts = dict(
        host=profile.host,
        port=profile.port,
        user=profile.user,
        password=profile.password,
        autocommit=True,
        connect_timeout=5,
    )
    if profile.engine == "postgresql":
        import psycopg

        return psycopg.connect(
            **opts,
            dbname=profile.database,
            sslmode="verify-full" if profile.tls else "disable",
            sslrootcert=ca if profile.tls else None,
            gssencmode="disable",
            options="-c search_path=public -c timezone=UTC -c datestyle=ISO,MDY "
            "-c lock_timeout=8000 -c statement_timeout=60000",
            application_name="smart-drink-fridge",
            client_encoding="UTF8",
        )
    import pymysql
    from pymysql.constants import CLIENT

    return pymysql.connect(
        **opts,
        database=profile.database,
        charset="utf8mb4",
        collation="utf8mb4_bin",
        client_flag=CLIENT.FOUND_ROWS,
        read_timeout=60,
        write_timeout=60,
        ssl=ssl.create_default_context(cafile=ca) if profile.tls else None,
        ssl_disabled=not profile.tls,
        local_infile=False,
        sql_mode="STRICT_ALL_TABLES,PIPES_AS_CONCAT,NO_AUTO_VALUE_ON_ZERO,NO_ENGINE_SUBSTITUTION",
        init_command="SET SESSION time_zone='+00:00', collation_connection='utf8mb4_nopad_bin', "
        "innodb_lock_wait_timeout=8, "
        "lock_wait_timeout=8, group_concat_max_len=16777216",
    )


def open_server(profile, *, new=False, cache=None, initialize=False):
    """Check database identity before any application query, including on startup."""
    # A released connection can be reused only in this request, after reading
    # the active generation again under a fresh shared lease.
    if cache is not None and profile.generation in cache:
        return Server(
            cache.pop(profile.generation), profile.engine == "postgresql", cache, profile.generation
        )
    try:
        raw = _connection(profile)
    except Exception:
        raise Unavailable() from None
    db = Server(raw, profile.engine == "postgresql")
    try:
        if not new:
            db.check_identity(profile.generation, initialize=initialize)
        db.cache = cache
        db.generation = profile.generation
        return db
    except Exception:
        db.close()
        raise Unavailable() from None


class Server:
    lease = None
    in_transaction = False
    closed = False

    def __init__(self, raw, postgres, cache=None, generation=None):
        self.cache = cache
        self.generation = generation
        self.raw = raw
        self.postgres = postgres
        if postgres:
            import psycopg as driver
        else:
            import pymysql as driver
        self.driver = driver

    @contextmanager
    def errors(self):
        try:
            yield
        except self.driver.IntegrityError:
            raise sqlite3.IntegrityError("Database constraint failed") from None
        except (self.driver.OperationalError, self.driver.InterfaceError, OSError):
            raise Unavailable() from None
        except self.driver.Error:
            raise sqlite3.OperationalError("Database statement failed") from None

    def run(self, sql, params=None):
        """Driver SQL, for schema setup, control statements and bulk transfer only."""
        if self.closed:
            raise sqlite3.ProgrammingError("Database connection already closed")
        with self.errors():
            cursor = self.raw.cursor()
            cursor.execute(sql, params)
            return cursor

    def check_identity(self, generation, *, initialize=False):
        row = self.run("SELECT generation,schema_version FROM sdf_metadata WHERE id=1").fetchone()
        if initialize and VERSION == 22 and row == (generation, 21):
            from .schema import upgrade_push_devices

            upgrade_push_devices(self, generation)
            return
        if row != (generation, VERSION):
            raise Unavailable()

    def begin(self, *, write=True, creating=False):
        # BEGIN IMMEDIATE's read-modify-write semantics matter for event IDs,
        # FEFO, checkout and stocktakes. Readers can use a consistent snapshot.
        self.run(
            "BEGIN"
            if write
            else (
                "BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY"
                if self.postgres
                else "START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY"
            )
        )
        self.in_transaction = True
        if (
            write
            and not creating
            and not self.run("SELECT id FROM sdf_metadata WHERE id=1 FOR UPDATE").fetchone()
        ):
            raise Unavailable()

    def execute(self, sql, params=()):
        op = sql.strip().split()[0].upper()
        if op == "BEGIN":
            self.begin(write="IMMEDIATE" in sql.upper())
            return
        if op in {"INSERT", "UPDATE", "DELETE"} and not self.in_transaction:
            self.begin()
        statement, identity = compile_sql(sql, self.postgres)
        statement, args = bind(statement, params)
        return Cursor(self.run(statement, args), self.postgres and identity)

    def executemany(self, sql, rows):
        for row in rows:
            self.execute(sql, row)

    def commit(self):
        if self.in_transaction:
            self.run("COMMIT")
            self.in_transaction = False

    def rollback(self):
        if self.in_transaction:
            self.run("ROLLBACK")
            self.in_transaction = False

    def __enter__(self):
        return self

    def __exit__(self, kind, value, tb):
        if kind is None:
            self.commit()
        else:
            self.rollback()

    def close(self):
        if self.closed:
            return
        try:
            if self.cache is not None and self.generation not in self.cache:
                try:
                    self.rollback()
                except sqlite3.Error:
                    pass
                else:
                    self.cache[self.generation] = self.raw
                    return
            with suppress(Exception):
                self.raw.close()
        finally:
            self.closed = True
            if self.lease is not None:
                self.lease.close()
                self.lease = None
