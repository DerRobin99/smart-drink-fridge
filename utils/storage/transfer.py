"""Lossless, bounded-memory transfer between a portable SQLite copy and native tables."""

import hashlib
import json
import sqlite3
from contextlib import closing, contextmanager

from migrations import MIGRATIONS
from utils.stock_dates import parse_date

from .schema import reference
from .selection import SwitchError

BATCH = 256


def database_objects(db):
    if db.postgres:
        # Include non-public schemas in the emptiness check, even where
        # information_schema would omit objects owned by a different user.
        return {
            r[0]
            for r in db.run("""
            SELECT CASE WHEN n.nspname='public' THEN c.relname ELSE n.nspname||'.'||c.relname END
            FROM pg_catalog.pg_class c JOIN pg_catalog.pg_namespace n ON c.relnamespace=n.oid
            WHERE n.nspname NOT IN ('pg_catalog','information_schema') AND left(n.nspname,3)<>'pg_'
              AND c.relkind IN ('r','p','v','m','f')
        """).fetchall()
        }
    return {
        r[0]
        for r in db.run(
            "SELECT table_name FROM information_schema.tables WHERE table_schema=DATABASE()"
        ).fetchall()
    }


def check_schema(source, *, empty=False, upgrading_from_21=False):
    tables, triggers = reference()
    if isinstance(source, sqlite3.Connection):
        actual = {
            r[0]
            for r in source.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
            )
        }
        definitions = dict(source.execute("SELECT name,sql FROM sqlite_master WHERE type='trigger'"))
        # A trigger with the right name but a different body could silently
        # disable scanner conflict detection or date maintenance after restore.
        if definitions != triggers:
            raise SwitchError("db_schema_error")
        names = set(definitions)
        columns = {t: {r[1] for r in source.execute(f"PRAGMA table_info({t})")} for t in tables}
    else:
        actual = database_objects(source) - {"sdf_metadata"}
        scope = "='public'" if source.postgres else "=DATABASE()"
        names = {
            r[0]
            for r in source.run(
                f"SELECT trigger_name FROM information_schema.triggers WHERE trigger_schema{scope}"
            ).fetchall()
        }
        columns = {t: set() for t in tables}
        for t, column in source.run(
            f"SELECT table_name,column_name FROM information_schema.columns WHERE table_schema{scope}"
        ).fetchall():
            if t in columns:
                columns[t].add(column)
    versions = [] if empty else [m[0] for m in MIGRATIONS]
    if upgrading_from_21:
        # The nullable column may already exist after interrupted MariaDB DDL.
        columns["mobile_push_devices"].add("api_token_id")
        versions = versions[:-1]
    if (
        actual != set(tables)
        or names != set(triggers)
        or any(columns[t.name] != set(t.names) for t in tables.values())
        or [r[0] for r in source.execute("SELECT version FROM schema_migrations ORDER BY version")] != versions
    ):
        raise SwitchError("db_schema_error")


def _validate_stock(db):
    # The DB engine's page check cannot detect contradictory stock totals.
    invalid_location = db.execute("""
        SELECT 1 FROM standort_bestaende s
        LEFT JOIN produkte p ON p.id=s.produkt_id
        LEFT JOIN standorte l ON l.id=s.standort_id
        WHERE l.id IS NULL OR p.id IS NULL OR s.bestand<0 OR typeof(s.bestand)<>'integer' LIMIT 1
    """).fetchone()
    invalid_total = db.execute("""
        SELECT 1 FROM produkte p LEFT JOIN standort_bestaende s ON s.produkt_id=p.id
        GROUP BY p.id HAVING typeof(p.bestand)<>'integer' OR p.bestand<>COALESCE(SUM(s.bestand),0) LIMIT 1
    """).fetchone()
    if invalid_location or invalid_total:
        raise SwitchError("db_compare_error")


def _validate_dated_stock(source):
    """SQLite integrity alone cannot detect an impossible dated quantity."""
    invalid_stock = source.execute("""
        SELECT 1 FROM stock_dates d LEFT JOIN standort_bestaende s
        ON d.product_id=s.produkt_id AND d.location_id=s.standort_id
        GROUP BY d.product_id,d.location_id
        HAVING s.bestand IS NULL OR SUM(d.quantity)>s.bestand
            OR MIN(d.quantity)<=0 OR MIN(typeof(d.quantity)='integer')=0
        LIMIT 1
    """).fetchone()
    # A reversal may reintroduce the dated units from an earlier withdrawal.
    invalid_history = source.execute("""
        SELECT 1 FROM booking_dates d LEFT JOIN buchungen b ON b.id=d.booking_id
        GROUP BY d.booking_id
        HAVING b.menge IS NULL OR SUM(d.quantity)>ABS(b.menge)
            OR MIN(d.quantity)<=0 OR MIN(typeof(d.quantity)='integer')=0
        LIMIT 1
    """).fetchone()
    dates = source.execute("""
        SELECT best_before FROM stock_dates UNION SELECT best_before FROM booking_dates
    """)
    try:
        valid_dates = all(parse_date(day) for (day,) in dates)
    except ValueError:
        valid_dates = False
    if invalid_stock or invalid_history or not valid_dates:
        raise ValueError("MHD-Daten im Backup sind ungültig.")


def check_copy(db):
    if db.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
        raise SwitchError("db_compare_error")
    check_schema(db)
    # A scanner ticket must belong to exactly one installation.
    if db.execute("SELECT COUNT(*),COUNT(NULLIF(instance,'')) FROM scan_instance").fetchone()[:] != (1, 1):
        raise SwitchError("db_schema_error")
    _validate_stock(db)
    _validate_dated_stock(db)


def sequences(db):
    """Last allocated identity, including gaps left by deletes or failed operations."""
    tables, _ = reference()
    if isinstance(db, sqlite3.Connection):
        values = dict(db.execute("SELECT name,seq FROM sqlite_sequence"))
    elif db.postgres:
        values = {}
        for t in tables.values():
            if t.identity:
                last, used = db.run(f"SELECT last_value,is_called FROM {t.name}_{t.identity}_seq").fetchone()
                values[t.name] = last if used else 0
    else:
        values = dict(
            db.run("""SELECT table_name,auto_increment-1 FROM information_schema.tables
                               WHERE table_schema=DATABASE() AND auto_increment IS NOT NULL""").fetchall()
        )
    # scan_reviews uses INTEGER PRIMARY KEY without AUTOINCREMENT on SQLite.
    return {
        t.name: max(
            values.get(t.name, 0) if t.name != "scan_reviews" else 0,
            db.execute(f"SELECT COALESCE(MAX({t.identity}),0) FROM {t.name}").fetchone()[0],
        )
        for t in tables.values()
        if t.identity
    }


def _query(t, source):
    keys = []
    for key in t.primary or t.names:
        if key in t.nocase:
            # SQLite NOCASE, PostgreSQL ICU and MariaDB Unicode sort differently.
            # Always compare in UTF-8 byte order, including case and trailing spaces.
            if isinstance(source, sqlite3.Connection):
                key += " COLLATE BINARY"
            elif source.postgres:
                key += ' COLLATE "C"'
            else:
                key = "BINARY " + key
        keys.append(key)
    return f"SELECT {','.join(t.names)} FROM {t.name} ORDER BY {','.join(keys)}"


@contextmanager
def _reader(source, table):
    sql = _query(table, source)
    if isinstance(source, sqlite3.Connection):
        with closing(source.execute(sql)) as cursor:
            yield cursor
    else:
        # Both drivers buffer regular cursors by default.
        with source.errors():
            if source.postgres:
                cursor = source.raw.cursor(name="sdf_copy")
            else:
                cursor = source.raw.cursor(source.driver.cursors.SSCursor)
            with cursor:
                cursor.execute(sql)
                yield cursor


def _write_batch(dest, table, rows):
    sqlite = isinstance(dest, sqlite3.Connection)
    placeholders = ",".join(["?" if sqlite else "%s"] * len(table.columns))
    statement = f"INSERT INTO {table.name} ({','.join(table.names)}) VALUES ({placeholders})"
    if sqlite:
        dest.executemany(statement, rows)
    elif dest.postgres:
        # COPY avoids one client/server round trip per record. psycopg handles
        # quoting, NULLs, binary-safe escaping and character encoding.
        with (
            dest.errors(),
            dest.raw.cursor() as cursor,
            cursor.copy(f"COPY {table.name} ({','.join(table.names)}) FROM STDIN") as stream,
        ):
            for row in rows:
                stream.write_row(tuple(row))
    else:
        with dest.errors(), dest.raw.cursor() as cursor:
            cursor.executemany(statement, rows)


def transfer(source, dest=None):
    """Copy, or independently re-read, every typed cell in canonical key order."""
    result = {}
    for table in reference()[0].values():
        digest = hashlib.sha256()
        count = 0
        with _reader(source, table) as cursor:
            while rows := cursor.fetchmany(BATCH):
                for row in rows:
                    digest.update(
                        json.dumps(
                            tuple(row), ensure_ascii=False, allow_nan=False, separators=(",", ":")
                        ).encode()
                    )
                    digest.update(b"\n")
                count += len(rows)
                if dest is not None:
                    _write_batch(dest, table, rows)
        result[table.name] = (count, digest.hexdigest())
    return result


def compare(db, expected, counters):
    if transfer(db) != expected or sequences(db) != counters:
        raise SwitchError("db_compare_error")


def export_server(source, dest):
    """Rebuild a self-contained SQLite backup including the original SQLite triggers."""
    from database import initialize_sqlite

    check_schema(source)
    counters = sequences(source)
    initialize_sqlite(dest, quiet=True)
    tables, triggers = reference()
    with dest:
        dest.execute("BEGIN")
        for trigger in triggers:
            dest.execute(f"DROP TRIGGER {trigger}")
        for table in tables:
            dest.execute(f"DELETE FROM {table}")
        expected = transfer(source, dest)
        dest.execute("DELETE FROM sqlite_sequence")
        dest.executemany(
            "INSERT INTO sqlite_sequence(name,seq) VALUES (?,?)",
            [(k, v) for k, v in counters.items() if k != "scan_reviews" and v],
        )
        for ddl in triggers.values():
            dest.execute(ddl)
    check_copy(dest)
    compare(dest, expected, counters)
    return expected, counters


def load_server(source, dest, counters, *, restore=False):
    """Load under a single data transaction; DDL stays outside it on MariaDB."""
    check_schema(dest, empty=not restore)
    current = sequences(dest)
    targets = {k: max(current[k], v) if restore and k != "scan_reviews" else v for k, v in counters.items()}
    if not dest.postgres:
        for name, value in targets.items():
            if value > current[name]:
                dest.run(f"ALTER TABLE {name} AUTO_INCREMENT={int(value) + 1}")
    if not dest.in_transaction:
        dest.begin()
    if dest.postgres:
        dest.run("SET LOCAL sdf.loading='yes'")
    else:
        dest.run("SET @sdf_loading=1")
    if restore:
        for name in reference()[0]:
            dest.run(f"DELETE FROM {name}")
    expected = transfer(source, dest)
    if dest.postgres:
        for name, value in targets.items():
            if value:
                key = reference()[0][name].identity
                dest.run("SELECT setval(%s,%s,true)", (f"{name}_{key}_seq", value))
    else:
        dest.run("SET @sdf_loading=0")
    compare(dest, expected, targets)
    dest.commit()
    return expected
