"""Build native tables from the trusted, fully migrated application schema.

Only our own in-memory reference provides SQL identifiers and definitions.
No DDL, triggers or column names from a backup are executed on a server.
"""

import re
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from functools import lru_cache

from migrations import MIGRATIONS

VERSION = MIGRATIONS[-1][0]


@dataclass(frozen=True)
class Table:
    name: str
    columns: tuple
    primary: tuple
    unique: tuple
    indexed: tuple
    nocase: frozenset
    identity: str | None

    @property
    def names(self):
        return tuple(c[1] for c in self.columns)


@lru_cache(maxsize=1)
def reference():
    from database import initialize_sqlite

    with closing(sqlite3.connect(":memory:")) as db:
        initialize_sqlite(db, quiet=True)
        tables = {}
        for name, sql in db.execute(
            "SELECT name,sql FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
        ):
            columns = tuple(db.execute(f"PRAGMA table_info({name})"))
            primary = tuple(c[1] for c in sorted(columns, key=lambda c: c[5]) if c[5])
            identity = primary[0] if "AUTOINCREMENT" in sql or name == "scan_reviews" else None
            unique, indexed, nocase = [], [], set()
            for _, index, is_unique, origin, partial in db.execute(f"PRAGMA index_list({name})"):
                parts = tuple(db.execute(f"PRAGMA index_xinfo({index})"))
                keys = tuple(row[2] for row in parts if row[5])
                nocase.update(row[2] for row in parts if row[4] == "NOCASE" and row[5])
                if origin == "pk":
                    continue
                if is_unique:
                    unique.append(keys)
                else:
                    predicate = ""
                    if partial:
                        ddl = db.execute("SELECT sql FROM sqlite_master WHERE name=?", (index,)).fetchone()[0]
                        predicate = " WHERE " + ddl.split("WHERE", 1)[1]
                    indexed.append((index, keys, predicate))
            tables[name] = Table(
                name, columns, primary, tuple(unique), tuple(indexed), frozenset(nocase), identity
            )
        triggers = dict(db.execute("SELECT name,sql FROM sqlite_master WHERE type='trigger'"))
    return tables, triggers


def table_ddl(t, postgres):
    fields = []
    for _, column, kind, required, default, _ in t.columns:
        if column == t.identity:
            native = "BIGSERIAL" if postgres else "BIGINT AUTO_INCREMENT"
        elif kind == "INTEGER":
            native = "BIGINT"
        elif kind == "REAL":
            native = "DOUBLE PRECISION"
        elif kind in {"TEXT", "DATETIME"}:
            # Keep original ISO strings, including legacy local times, unchanged.
            if postgres:
                native = "TEXT COLLATE " + ("sdf_nocase" if column in t.nocase else '"C"')
            else:
                key = column in t.primary or any(column in cols for cols in t.unique)
                indexed = any(column in cols for _, cols, _ in t.indexed)
                native = "VARCHAR(512)" if key or indexed or kind == "DATETIME" else "LONGTEXT"
                if column in t.nocase:
                    native += " COLLATE utf8mb4_uca1400_nopad_as_ci"
        else:
            raise RuntimeError("Unsupported column type")
        if required:
            native += " NOT NULL"
        if default is not None:
            if default == "CURRENT_TIMESTAMP":
                default = (
                    "to_char(clock_timestamp() AT TIME ZONE 'UTC','YYYY-MM-DD HH24:MI:SS')"
                    if postgres
                    else "(UTC_TIMESTAMP())"
                )
            native += f" DEFAULT {default}"
        if column == "quantity" and t.name in {"booking_dates", "stock_dates"}:
            native += " CHECK (quantity>0)"
        fields.append(f"{column} {native}")
    if t.primary:
        fields.append(f"PRIMARY KEY ({','.join(t.primary)})")
    fields.extend(f"UNIQUE ({','.join(keys)})" for keys in t.unique)
    suffix = "" if postgres else " ENGINE=InnoDB DEFAULT CHARACTER SET=utf8mb4 COLLATE=utf8mb4_nopad_bin"
    return f"CREATE TABLE {t.name} ({','.join(fields)}){suffix}"


def trigger_ddl(name, sql, postgres):
    # The migration defines these AFTER triggers once for all three databases.
    # Refuse unknown syntax rather than dropping a safety rule during a switch.
    match = re.fullmatch(
        r"CREATE TRIGGER \w+ AFTER (INSERT|DELETE|UPDATE)(?: OF [\w,]+)? ON (\w+)\s+"
        r"(?:WHEN (.*?)\s+)?BEGIN\s+(.*?)\s+END",
        sql,
        re.S,
    )
    if not match:
        raise RuntimeError("Unsupported trigger")
    event, table, condition, body = match.groups()
    if name == "scan_account_updated":
        # Express the old-user check before updating the settings table.
        old_id = "CAST(OLD.id AS TEXT)" if postgres else "CAST(OLD.id AS CHAR) COLLATE utf8mb4_nopad_bin"
        body = (
            body.split("UPDATE einstellungen", 1)[0]
            + f"""
            IF EXISTS (SELECT 1 FROM einstellungen WHERE schluessel='aktiver_scanner_benutzer'
                       AND wert={old_id}) THEN
                UPDATE einstellungen SET wert='' WHERE schluessel IN
                  ('aktiver_scanner_benutzer','aktiver_scanner_benutzer_bis','aktiver_scanner_benutzer_quelle');
            END IF;
        """
        )
    if postgres:
        body = body.replace(
            "DELETE FROM scanner_sessions WHERE scanner_id=OLD.scanner_id",
            'DELETE FROM scanner_sessions WHERE scanner_id=OLD.scanner_id COLLATE "C"',
        )
        for record in ("OLD", "NEW"):
            expression = f"lower({record}.scanner_id)"
            body = body.replace(expression, expression + ' COLLATE "C"')
    if condition and condition != "1":
        body = f"IF {condition} THEN {body} END IF;"
    signature = f"CREATE TRIGGER {name} AFTER {event} ON {table} FOR EACH ROW"
    if postgres:
        yield f"""CREATE FUNCTION sdf_{name}() RETURNS trigger LANGUAGE plpgsql AS $sdf$
            BEGIN
                IF current_setting('sdf.loading', true) IS DISTINCT FROM 'yes' THEN
                    {body}
                END IF;
                RETURN NULL;
            END; $sdf$"""
        yield f"{signature} EXECUTE FUNCTION sdf_{name}()"
    else:
        yield f"{signature} BEGIN IF COALESCE(@sdf_loading,0)=0 THEN {body} END IF; END"


def create_tables(db, generation):
    tables, triggers = reference()
    db.run(
        "CREATE TABLE sdf_metadata (id INTEGER PRIMARY KEY, generation VARCHAR(32) NOT NULL, "
        "schema_version INTEGER NOT NULL)" + ("" if db.postgres else " ENGINE=InnoDB")
    )
    if db.postgres:
        db.run("CREATE COLLATION sdf_nocase (provider=icu, locale='und-u-ks-level2', deterministic=false)")
        db.run("""CREATE FUNCTION sdf_timestamp(value TEXT) RETURNS timestamp LANGUAGE plpgsql AS $sdf$
            BEGIN
                RETURN CAST(value AS timestamp);
            EXCEPTION WHEN data_exception THEN RETURN NULL;
            END; $sdf$""")
    for t in tables.values():
        db.run(table_ddl(t, db.postgres))
        for index, keys, predicate in t.indexed:
            if not db.postgres and predicate:
                continue  # MariaDB can use the regular timestamp index.
            db.run(f"CREATE INDEX {index} ON {t.name} ({','.join(keys)}){predicate}")
    for name, sql in triggers.items():
        for statement in trigger_ddl(name, sql, db.postgres):
            db.run(statement)
    db.run("INSERT INTO sdf_metadata VALUES (1,%s,%s)", (generation, VERSION))


def upgrade_push_devices(db, generation):
    """Upgrade only a verified v21 server under the exclusive startup lease."""
    from .selection import Unavailable
    from .transfer import check_schema

    check_schema(db, upgrading_from_21=True)
    # MariaDB commits ALTER TABLE implicitly. Adding a nullable column is
    # restartable and keeps all registrations, including legacy devices.
    if db.postgres:
        db.begin()
    db.run("ALTER TABLE mobile_push_devices ADD COLUMN IF NOT EXISTS api_token_id BIGINT")
    if not db.postgres:
        db.begin()
    scope = "='public'" if db.postgres else "=DATABASE()"
    column = db.run(f"""SELECT data_type,is_nullable FROM information_schema.columns
                       WHERE table_schema{scope} AND table_name='mobile_push_devices'
                       AND column_name='api_token_id'""").fetchone()
    if column != ("bigint", "YES"):
        raise Unavailable()
    db.run("INSERT INTO schema_migrations (version,name) VALUES (%s,%s)", MIGRATIONS[-1][:2])
    changed = db.run(
        "UPDATE sdf_metadata SET schema_version=22 WHERE id=1 AND generation=%s AND schema_version=21",
        (generation,),
    )
    if changed.rowcount != 1:
        raise Unavailable()
    check_schema(db)
    db.commit()
