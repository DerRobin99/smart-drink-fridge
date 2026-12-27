import os
import sqlite3
from contextlib import closing
from migrations import run_migrations
from utils.storage import connect

BASE_DIR = os.path.dirname(os.path.abspath(__file__))

DB = os.environ.get(
    "DATABASE_PATH",
    os.path.join(BASE_DIR, "getraenke.db")
)


def get_db_connection():
    return connect(DB)


def get_settings(defaults):
    """Read the selected settings together, with a default for each missing key."""
    if not defaults:
        return {}
    placeholders = ", ".join("?" for _ in defaults)
    with closing(get_db_connection()) as conn:
        rows = conn.execute(
            f"SELECT schluessel, wert FROM einstellungen WHERE schluessel IN ({placeholders})",
            tuple(defaults),
        ).fetchall()
    return {**defaults, **dict(rows)}


def get_setting(key, default=None):
    with closing(get_db_connection()) as conn:
        row = conn.execute(
            "SELECT wert FROM einstellungen WHERE schluessel = ?", (key,)
        ).fetchone()
    return row["wert"] if row else default


def set_settings(values):
    with closing(get_db_connection()) as conn, conn:
        conn.executemany(
            """
            INSERT INTO einstellungen (schluessel, wert)
            VALUES (?, ?)
            ON CONFLICT(schluessel)
            DO UPDATE SET wert=excluded.wert
            """,
            ((key, str(value)) for key, value in values.items()),
        )


def set_setting(key, value):
    set_settings({key: value})


def init_db():
    with closing(connect(DB, initialize=True)) as conn:
        if isinstance(conn, sqlite3.Connection):
            initialize_sqlite(conn)


def initialize_sqlite(conn, *, quiet=False):
    conn.execute("BEGIN IMMEDIATE")

    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS produkte (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            marke TEXT NOT NULL DEFAULT '',
            verpackungsinfo TEXT NOT NULL DEFAULT '',
            bestand INTEGER NOT NULL DEFAULT 0
        )
        """
    )

    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS buchungen (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            ean TEXT NOT NULL,
            produkt TEXT NOT NULL,
            aktion TEXT NOT NULL,
            zeitpunkt DATETIME DEFAULT CURRENT_TIMESTAMP,
            menge INTEGER,
            bestand_vorher INTEGER,
            bestand_nachher INTEGER,
            quelle TEXT,
            storniert INTEGER NOT NULL DEFAULT 0
        )
        """
    )

    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS produkt_barcodes (
            ean TEXT PRIMARY KEY,
            produkt_id INTEGER NOT NULL,
            menge INTEGER NOT NULL DEFAULT 1,
            aktion TEXT NOT NULL DEFAULT 'entnehmen',
            FOREIGN KEY (produkt_id)
                REFERENCES produkte(id)
                ON DELETE CASCADE
        )
        """
    )

    # Global application settings.
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS einstellungen (
            schluessel TEXT PRIMARY KEY,
            wert TEXT NOT NULL
        )
        """
    )

    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS ha_shopping_sync (
            produkt_id INTEGER PRIMARY KEY,
            item_name TEXT NOT NULL,
            FOREIGN KEY (produkt_id)
                REFERENCES produkte(id)
                ON DELETE CASCADE
        )
        """
    )

    conn.execute(
        """
        INSERT OR IGNORE INTO einstellungen (schluessel, wert)
        VALUES ('ha_einkaufsliste_aktiv', '0')
        """
    )

    conn.execute(
        """
        INSERT OR IGNORE INTO einstellungen (schluessel, wert)
        VALUES
            ('backup_enabled', '1'),
            ('backup_path', '/data/backups'),
            ('backup_frequency', 'daily'),
            ('backup_time', '03:00'),
            ('backup_weekday', '0'),
            ('backup_max_backups', '30'),
            ('backup_max_age_days', '90'),
            ('last_backup', ''),
            ('last_backup_status', ''),
            ('last_backup_error', ''),
            ('default_currency', 'EUR'),
            ('checkout_mode_enabled', '0'),
            ('host_control_enabled', '0'),
            ('display_show_user', '1'),
            ('display_show_booking', '1'),
            ('display_show_inventory', '0'),
            ('display_rotate_seconds', '10')
        """
    )
    # Migrate existing databases without deleting user data.
    columns = {
        row[1]
        for row in conn.execute("PRAGMA table_info(produkte)").fetchall()
    }

    if "mindestbestand" not in columns:
        conn.execute(
            "ALTER TABLE produkte "
            "ADD COLUMN mindestbestand INTEGER NOT NULL DEFAULT 0"
        )

    if "sollbestand" not in columns:
        conn.execute(
            "ALTER TABLE produkte "
            "ADD COLUMN sollbestand INTEGER NOT NULL DEFAULT 0"
        )

    conn.commit()

    run_migrations(conn, quiet=quiet)


if __name__ == "__main__":
    init_db()
    print(f"Datenbank initialisiert: {DB}")
