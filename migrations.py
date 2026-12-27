import sqlite3


def _revision_trigger(name, operation, table, key, condition="1"):
    # Keep only the latest change per key, including removed and re-added barcodes.
    return f"""CREATE TRIGGER scan_{name} AFTER {operation} ON {table} WHEN {condition}
               BEGIN
                 DELETE FROM scan_changes WHERE scope={key};
                 INSERT INTO scan_changes(scope) VALUES ({key});
               END"""


MIGRATIONS = [
    (
        1,
        "1.2.4 Grundeinstellungen",
        [
            """
            INSERT OR IGNORE INTO einstellungen (schluessel, wert)
            VALUES ('language', 'auto')
            """,
            """
            INSERT OR IGNORE INTO einstellungen (schluessel, wert)
            VALUES ('backup_enabled', '0')
            """,
            """
            INSERT OR IGNORE INTO einstellungen (schluessel, wert)
            VALUES ('backup_path', '/backups')
            """,
            """
            INSERT OR IGNORE INTO einstellungen (schluessel, wert)
            VALUES ('backup_interval', 'daily')
            """,
            """
            INSERT OR IGNORE INTO einstellungen (schluessel, wert)
            VALUES ('backup_time', '03:00')
            """,
            """
            INSERT OR IGNORE INTO einstellungen (schluessel, wert)
            VALUES ('backup_retention', '14')
            """,
            """
            INSERT OR IGNORE INTO einstellungen (schluessel, wert)
            VALUES ('last_backup', '')
            """,
            """
            INSERT OR IGNORE INTO einstellungen (schluessel, wert)
            VALUES ('last_backup_status', '')
            """,
        ],
    ),
    (
        2,
        "Preise und Währungen",
        [
            """
            ALTER TABLE produkte
            ADD COLUMN preis_cent INTEGER NOT NULL DEFAULT 0
            """,
            """
            ALTER TABLE produkte
            ADD COLUMN waehrung TEXT NOT NULL DEFAULT 'EUR'
            """,
            """
            ALTER TABLE buchungen
            ADD COLUMN einzelpreis_cent INTEGER
            """,
            """
            ALTER TABLE buchungen
            ADD COLUMN waehrung TEXT
            """,
        ],
    ),
    (
        3,
        "Optionale Benutzerkonten",
        [
            """
            CREATE TABLE IF NOT EXISTS benutzer (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                login_name TEXT NOT NULL UNIQUE COLLATE NOCASE,
                password_hash TEXT NOT NULL,
                rfid_hash TEXT UNIQUE,
                rolle TEXT NOT NULL DEFAULT 'user',
                aktiv INTEGER NOT NULL DEFAULT 1,
                erstellt_am DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP
            )
            """,
            """
            ALTER TABLE buchungen
            ADD COLUMN benutzer_id INTEGER
            """,
            """
            ALTER TABLE buchungen
            ADD COLUMN benutzer_name TEXT
            """,
            """
            INSERT OR IGNORE INTO einstellungen (schluessel, wert)
            VALUES ('benutzerkonten_aktiv', '0')
            """,
            """
            INSERT OR IGNORE INTO einstellungen (schluessel, wert)
            VALUES ('aktiver_scanner_benutzer', '')
            """,
            """
            INSERT OR IGNORE INTO einstellungen (schluessel, wert)
            VALUES ('aktiver_scanner_benutzer_bis', '')
            """,
            """
            INSERT OR IGNORE INTO einstellungen (schluessel, wert)
            VALUES ('scanner_benutzer_erforderlich', '0')
            """,
        ],
    ),
    (
        4,
        "Konfigurierbare Pushover-Benachrichtigungen",
        [
            """
            INSERT OR IGNORE INTO einstellungen (schluessel, wert)
            VALUES ('pushover_enabled', '0')
            """,
            """
            INSERT OR IGNORE INTO einstellungen (schluessel, wert)
            VALUES ('pushover_user_encrypted', '')
            """,
            """
            INSERT OR IGNORE INTO einstellungen (schluessel, wert)
            VALUES ('pushover_token_encrypted', '')
            """,
            """
            INSERT OR IGNORE INTO einstellungen (schluessel, wert)
            VALUES ('pushover_env_fallback_disabled', '0')
            """,
            """
            INSERT OR IGNORE INTO einstellungen (schluessel, wert)
            VALUES ('pushover_event_low_stock', '1')
            """,
            """
            INSERT OR IGNORE INTO einstellungen (schluessel, wert)
            VALUES ('pushover_event_out_of_stock', '1')
            """,
            """
            INSERT OR IGNORE INTO einstellungen (schluessel, wert)
            VALUES ('pushover_event_removed', '0')
            """,
            """
            INSERT OR IGNORE INTO einstellungen (schluessel, wert)
            VALUES ('pushover_event_restocked', '0')
            """,
            """
            INSERT OR IGNORE INTO einstellungen (schluessel, wert)
            VALUES ('pushover_event_unknown_barcode', '0')
            """,
            """
            INSERT OR IGNORE INTO einstellungen (schluessel, wert)
            VALUES ('pushover_event_scan_blocked', '0')
            """,
        ],
    ),
    (
        5,
        "Konfigurierbare automatische Backups und Update-Status",
        [
            """
            INSERT OR IGNORE INTO einstellungen (schluessel, wert)
            VALUES ('backup_frequency', 'daily')
            """,
            """
            INSERT OR IGNORE INTO einstellungen (schluessel, wert)
            VALUES ('backup_weekday', '0')
            """,
            """
            INSERT OR IGNORE INTO einstellungen (schluessel, wert)
            VALUES ('backup_max_backups', '30')
            """,
            """
            INSERT OR IGNORE INTO einstellungen (schluessel, wert)
            VALUES ('backup_max_age_days', '90')
            """,
            """
            INSERT OR IGNORE INTO einstellungen (schluessel, wert)
            VALUES ('last_backup_error', '')
            """,
            """
            INSERT OR IGNORE INTO einstellungen (schluessel, wert)
            VALUES ('update_install_status', 'idle')
            """,
            """
            INSERT OR IGNORE INTO einstellungen (schluessel, wert)
            VALUES ('update_install_target', '')
            """,
            """
            INSERT OR IGNORE INTO einstellungen (schluessel, wert)
            VALUES ('update_install_started_at', '')
            """,
            """
            INSERT OR IGNORE INTO einstellungen (schluessel, wert)
            VALUES ('update_install_error', '')
            """,
        ],
    ),
    (
        6,
        "Checkout, Standardwährung und Gerätesteuerung",
        [
            """
            INSERT OR IGNORE INTO einstellungen (schluessel, wert)
            VALUES ('default_currency', 'EUR')
            """,
            """
            INSERT OR IGNORE INTO einstellungen (schluessel, wert)
            VALUES ('checkout_mode_enabled', '0')
            """,
            """
            INSERT OR IGNORE INTO einstellungen (schluessel, wert)
            VALUES ('host_control_enabled', '0')
            """,
            """
            INSERT OR IGNORE INTO einstellungen (schluessel, wert)
            VALUES ('display_show_user', '1')
            """,
            """
            INSERT OR IGNORE INTO einstellungen (schluessel, wert)
            VALUES ('display_show_booking', '1')
            """,
            """
            INSERT OR IGNORE INTO einstellungen (schluessel, wert)
            VALUES ('display_show_inventory', '0')
            """,
            """
            INSERT OR IGNORE INTO einstellungen (schluessel, wert)
            VALUES ('display_rotate_seconds', '10')
            """,
        ],
    ),
    (
        7,
        "Einrichtungsassistent",
        [
            """
            INSERT OR IGNORE INTO einstellungen (schluessel, wert)
            SELECT 'setup_completed',
                   CASE WHEN EXISTS (SELECT 1 FROM produkte)
                             OR EXISTS (SELECT 1 FROM benutzer)
                        THEN '1' ELSE '0' END
            """,
        ],
    ),
    (
        8,
        "Zentralserver, Scanner und Standortbestände",
        [
            """
            CREATE TABLE IF NOT EXISTS standorte (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL UNIQUE COLLATE NOCASE,
                aktiv INTEGER NOT NULL DEFAULT 1,
                erstellt_am DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP
            )
            """,
            "INSERT OR IGNORE INTO standorte (id, name) VALUES (1, 'Standard')",
            """
            CREATE TABLE IF NOT EXISTS scanner_geraete (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                scanner_id TEXT NOT NULL UNIQUE COLLATE NOCASE,
                name TEXT NOT NULL,
                standort_id INTEGER NOT NULL,
                api_token_hash TEXT NOT NULL,
                aktiv INTEGER NOT NULL DEFAULT 1,
                letzter_kontakt DATETIME,
                FOREIGN KEY (standort_id) REFERENCES standorte(id)
            )
            """,
            """
            CREATE TABLE IF NOT EXISTS standort_bestaende (
                produkt_id INTEGER NOT NULL,
                standort_id INTEGER NOT NULL,
                bestand INTEGER NOT NULL DEFAULT 0,
                mindestbestand INTEGER NOT NULL DEFAULT 0,
                sollbestand INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY (produkt_id, standort_id),
                FOREIGN KEY (produkt_id) REFERENCES produkte(id) ON DELETE CASCADE,
                FOREIGN KEY (standort_id) REFERENCES standorte(id) ON DELETE CASCADE
            )
            """,
            """
            INSERT OR IGNORE INTO standort_bestaende
                (produkt_id, standort_id, bestand, mindestbestand, sollbestand)
            SELECT id, 1, bestand, mindestbestand, sollbestand FROM produkte
            """,
            "ALTER TABLE buchungen ADD COLUMN scanner_id TEXT",
            "ALTER TABLE buchungen ADD COLUMN standort_id INTEGER",
            "ALTER TABLE buchungen ADD COLUMN standort_name TEXT",
            """
            CREATE TABLE IF NOT EXISTS scanner_events (
                event_id TEXT PRIMARY KEY,
                scanner_id TEXT NOT NULL,
                empfangen_am DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
                result_json TEXT NOT NULL
            )
            """,
            """
            CREATE TABLE IF NOT EXISTS bestands_umlagerungen (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                produkt_id INTEGER NOT NULL,
                von_standort_id INTEGER NOT NULL,
                zu_standort_id INTEGER NOT NULL,
                menge INTEGER NOT NULL,
                zeitpunkt DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
                benutzer_name TEXT,
                FOREIGN KEY (produkt_id) REFERENCES produkte(id),
                FOREIGN KEY (von_standort_id) REFERENCES standorte(id),
                FOREIGN KEY (zu_standort_id) REFERENCES standorte(id)
            )
            """,
            """
            CREATE TABLE IF NOT EXISTS ha_location_sync (
                sync_key TEXT PRIMARY KEY,
                item_name TEXT NOT NULL
            )
            """,
            "INSERT OR IGNORE INTO einstellungen VALUES ('default_location_id', '1')",
            "INSERT OR IGNORE INTO einstellungen VALUES ('shopping_list_scope', 'shared')",
        ],
    ),
    (
        9,
        "Lokale Scanner-Erkennung",
        [
            "ALTER TABLE scanner_geraete ADD COLUMN lokal_erkannt INTEGER NOT NULL DEFAULT 0",
            "ALTER TABLE scanner_geraete ADD COLUMN letzte_lokale_erkennung DATETIME",
        ],
    ),
    (
        10,
        "Sichere Scanner-Netzwerkkopplung",
        [
            """
            CREATE TABLE IF NOT EXISTS scanner_kopplungsanfragen (
                scanner_id TEXT PRIMARY KEY COLLATE NOCASE,
                name TEXT NOT NULL,
                secret_hash TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending',
                angefragt_am DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
                bestaetigt_am DATETIME
            )
            """,
        ],
    ),
    (
        11,
        "Sichere Mobile-App-Zugaenge und Einkaufsliste",
        [
            """
            CREATE TABLE IF NOT EXISTS mobile_api_tokens (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                benutzer_id INTEGER NOT NULL,
                token_hash TEXT NOT NULL UNIQUE,
                erstellt_am DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
                zuletzt_verwendet DATETIME,
                widerrufen_am DATETIME,
                FOREIGN KEY (benutzer_id) REFERENCES benutzer(id) ON DELETE CASCADE
            )
            """,
            """
            CREATE TABLE IF NOT EXISTS mobile_push_devices (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                benutzer_id INTEGER NOT NULL,
                device_token_hash TEXT NOT NULL UNIQUE,
                device_token TEXT NOT NULL,
                environment TEXT NOT NULL DEFAULT 'development',
                aktiviert INTEGER NOT NULL DEFAULT 1,
                aktualisiert_am DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (benutzer_id) REFERENCES benutzer(id) ON DELETE CASCADE
            )
            """,
            """
            CREATE TABLE IF NOT EXISTS mobile_einkaufsliste (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                titel TEXT NOT NULL,
                menge INTEGER NOT NULL DEFAULT 1,
                erledigt INTEGER NOT NULL DEFAULT 0,
                erstellt_von INTEGER,
                erstellt_am DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
                aktualisiert_am DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (erstellt_von) REFERENCES benutzer(id) ON DELETE SET NULL
            )
            """,
            "CREATE INDEX IF NOT EXISTS idx_mobile_tokens_user ON mobile_api_tokens(benutzer_id)",
            "CREATE INDEX IF NOT EXISTS idx_mobile_shopping_open ON mobile_einkaufsliste(erledigt, id)",
        ],
    ),
    (
        12,
        "Konfigurierbare Benachrichtigungen fuer mobile Geraete",
        [
            "ALTER TABLE mobile_push_devices ADD COLUMN benachrichtigungen_aktiv INTEGER NOT NULL DEFAULT 1",
            "ALTER TABLE mobile_push_devices ADD COLUMN niedriger_bestand INTEGER NOT NULL DEFAULT 1",
            "ALTER TABLE mobile_push_devices ADD COLUMN server_offline INTEGER NOT NULL DEFAULT 1",
            "ALTER TABLE mobile_push_devices ADD COLUMN backup_fehler INTEGER NOT NULL DEFAULT 1",
            "ALTER TABLE mobile_push_devices ADD COLUMN updates INTEGER NOT NULL DEFAULT 1",
        ],
    ),
    (
        13,
        "Anmeldungen je Scanner",
        ["""CREATE TABLE scanner_sessions (
            scanner_id TEXT PRIMARY KEY, user_id INTEGER NOT NULL, expires_at INTEGER NOT NULL
        )"""],
    ),
    (
        14,
        "Produktreferenz fuer Scanner-Stornos",
        ["ALTER TABLE buchungen ADD COLUMN produkt_id INTEGER"],
    ),
    (
        15,
        "Standortbestand als Quelle mit dokumentierten Alt-Differenzen",
        [
            """CREATE TABLE inventory_migration_discrepancies (
                product_id INTEGER PRIMARY KEY, previous_total INTEGER NOT NULL,
                location_total INTEGER NOT NULL, recorded_at TEXT DEFAULT CURRENT_TIMESTAMP
            )""",
            """INSERT INTO inventory_migration_discrepancies (product_id, previous_total, location_total)
               SELECT p.id, p.bestand, SUM(s.bestand) FROM produkte p
               JOIN standort_bestaende s ON s.produkt_id=p.id
               GROUP BY p.id HAVING p.bestand != SUM(s.bestand)""",
            """INSERT INTO standort_bestaende (produkt_id, standort_id, bestand, mindestbestand, sollbestand)
               SELECT p.id, COALESCE(
                   (SELECT s.id FROM einstellungen e JOIN standorte s ON s.id=CAST(e.wert AS INTEGER)
                    WHERE e.schluessel='default_location_id' AND s.aktiv=1),
                   (SELECT MIN(id) FROM standorte WHERE aktiv=1)
               ), p.bestand, p.mindestbestand, p.sollbestand
               FROM produkte p WHERE NOT EXISTS (
                   SELECT 1 FROM standort_bestaende WHERE produkt_id=p.id
               )""",
            """UPDATE produkte SET bestand=(SELECT SUM(bestand) FROM standort_bestaende WHERE produkt_id=produkte.id)
               WHERE id IN (SELECT product_id FROM inventory_migration_discrepancies)""",
        ],
    ),
    (16, "Guided stocktake drafts", [
        """CREATE TABLE stocktake_drafts (
            owner TEXT PRIMARY KEY, user_id INTEGER, created_at REAL NOT NULL, payload TEXT NOT NULL
        )""",
    ]),
    (17, "Zeitindex fuer Buchungen", [
        "CREATE INDEX IF NOT EXISTS idx_buchungen_zeitpunkt ON buchungen(zeitpunkt)",
    ]),
    (18, "Abgeschlossene Inventuren", [
        """CREATE TABLE stocktake_reports (
            id INTEGER PRIMARY KEY AUTOINCREMENT, completed_at TEXT NOT NULL,
            location_name TEXT NOT NULL, user_name TEXT NOT NULL, payload TEXT NOT NULL
        )""",
    ]),
    (19, "Standort- und Produktindex für Inventuren", [
        "CREATE INDEX IF NOT EXISTS idx_buchungen_standort_produkt ON buchungen(standort_id, produkt_id)",
    ]),
    (20, "Mindesthaltbarkeit und Bestandsbewegungen", [
        """CREATE TABLE stock_dates (
            product_id INTEGER NOT NULL, location_id INTEGER NOT NULL,
            best_before TEXT NOT NULL, quantity INTEGER NOT NULL CHECK(quantity>0),
            PRIMARY KEY(product_id,location_id,best_before)
        )""",
        "CREATE INDEX stock_dates_due ON stock_dates(best_before)",
        """CREATE TRIGGER clear_stock_dates AFTER DELETE ON standort_bestaende BEGIN
            DELETE FROM stock_dates WHERE product_id=OLD.produkt_id AND location_id=OLD.standort_id;
        END""",
        """CREATE TABLE booking_dates (
            booking_id INTEGER NOT NULL, best_before TEXT NOT NULL, quantity INTEGER NOT NULL CHECK(quantity>0),
            PRIMARY KEY(booking_id,best_before)
        )""",
        """CREATE TABLE correction_reasons (
            booking_id INTEGER PRIMARY KEY, reason TEXT NOT NULL, note TEXT NOT NULL
        )""",
        """CREATE TABLE completed_operations (
            request_id TEXT PRIMARY KEY, owner TEXT NOT NULL, kind TEXT NOT NULL,
            completed_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP
        )""",
        "ALTER TABLE mobile_api_tokens ADD COLUMN location_id INTEGER",
        "ALTER TABLE mobile_api_tokens ADD COLUMN device_label TEXT",
        "ALTER TABLE mobile_einkaufsliste ADD COLUMN received_at DATETIME",
        "ALTER TABLE bestands_umlagerungen ADD COLUMN product_name TEXT",
        "ALTER TABLE bestands_umlagerungen ADD COLUMN source_name TEXT",
        "ALTER TABLE bestands_umlagerungen ADD COLUMN destination_name TEXT",
        "ALTER TABLE bestands_umlagerungen ADD COLUMN dated_units TEXT",
        "ALTER TABLE bestands_umlagerungen ADD COLUMN scanner_id TEXT",
        """UPDATE bestands_umlagerungen SET
            product_name=(SELECT name FROM produkte WHERE id=produkt_id),
            source_name=(SELECT name FROM standorte WHERE id=von_standort_id),
            destination_name=(SELECT name FROM standorte WHERE id=zu_standort_id)""",
        "CREATE INDEX transfers_time ON bestands_umlagerungen(zeitpunkt)",
        "CREATE INDEX bookings_location_time ON buchungen(standort_id,zeitpunkt)",
        """CREATE INDEX recorded_losses ON buchungen(zeitpunkt)
            WHERE quelle='inventory-correction' AND menge<0 AND storniert=0""",
    ]),
    (21, "Offline-Abgleich, Scanprüfung und temporäre Scannermodi", [
        """CREATE TABLE scan_changes (
            revision INTEGER PRIMARY KEY AUTOINCREMENT, scope TEXT NOT NULL UNIQUE
        )""",
        "CREATE TABLE scan_instance (instance TEXT NOT NULL)",
        "INSERT INTO scan_instance VALUES (lower(hex(randomblob(16))))",
        """CREATE TABLE scan_modes (
            scanner_id TEXT PRIMARY KEY COLLATE NOCASE, mode TEXT NOT NULL, token TEXT UNIQUE NOT NULL,
            owner TEXT NOT NULL, location_id INTEGER NOT NULL, user_id INTEGER,
            expires_at INTEGER NOT NULL, payload TEXT NOT NULL
        )""",
        """CREATE TABLE scan_reviews (
            id INTEGER PRIMARY KEY, event_id TEXT NOT NULL UNIQUE, scanner_id TEXT NOT NULL,
            ean TEXT NOT NULL, reason TEXT NOT NULL, scanned_at INTEGER, location_id INTEGER,
            received_at INTEGER NOT NULL, resolved_at INTEGER, outcome TEXT,
            resolved_by TEXT, booking_id INTEGER, detail TEXT
        )""",
        "CREATE INDEX review_queue ON scan_reviews(resolved_at,id)",
        """CREATE TRIGGER scanner_reassigned AFTER UPDATE OF standort_id,aktiv ON scanner_geraete
            WHEN OLD.standort_id<>NEW.standort_id OR OLD.aktiv<>NEW.aktiv BEGIN
            DELETE FROM scan_modes WHERE scanner_id=OLD.scanner_id;
            DELETE FROM scanner_sessions WHERE scanner_id=OLD.scanner_id;
        END""",
        """CREATE TRIGGER scan_accounts_reset AFTER UPDATE OF wert ON einstellungen
            WHEN NEW.schluessel='benutzerkonten_aktiv' AND OLD.wert<>NEW.wert BEGIN
            DELETE FROM scan_modes;
            DELETE FROM scanner_sessions;
        END""",
        """CREATE TRIGGER scan_account_updated AFTER UPDATE OF aktiv,rolle ON benutzer
            WHEN NEW.aktiv=0 OR OLD.rolle<>NEW.rolle BEGIN
            DELETE FROM scan_modes WHERE user_id=OLD.id;
            DELETE FROM scanner_sessions WHERE user_id=OLD.id;
            UPDATE einstellungen SET wert='' WHERE schluessel IN
              ('aktiver_scanner_benutzer','aktiver_scanner_benutzer_bis','aktiver_scanner_benutzer_quelle')
              AND (SELECT CAST(wert AS INTEGER) FROM einstellungen
                   WHERE schluessel='aktiver_scanner_benutzer')=OLD.id;
        END""",
        _revision_trigger("barcode_added", "INSERT", "produkt_barcodes", "'ean:'||NEW.ean"),
        _revision_trigger("barcode_edited", "UPDATE", "produkt_barcodes", "'ean:'||NEW.ean",
                          "OLD.produkt_id<>NEW.produkt_id OR OLD.menge<>NEW.menge OR OLD.aktion<>NEW.aktion"),
        _revision_trigger("barcode_removed", "DELETE", "produkt_barcodes", "'ean:'||OLD.ean"),
        _revision_trigger("device", "UPDATE", "scanner_geraete", "'pi:'||lower(NEW.scanner_id)",
                          "OLD.standort_id<>NEW.standort_id OR OLD.aktiv<>NEW.aktiv"),
        _revision_trigger("mode_start", "INSERT", "scan_modes", "'mode:'||lower(NEW.scanner_id)"),
        _revision_trigger("mode_end", "DELETE", "scan_modes", "'mode:'||lower(OLD.scanner_id)"),
        _revision_trigger("correction", "INSERT", "buchungen",
                          "'count:'||NEW.standort_id||':'||NEW.produkt_id",
                          "NEW.quelle='inventory-correction' AND NEW.produkt_id IS NOT NULL AND NEW.standort_id IS NOT NULL"),
        _revision_trigger("accounts", "UPDATE", "einstellungen", "'accounts'",
                          "NEW.schluessel='benutzerkonten_aktiv' AND OLD.wert<>NEW.wert"),
    ]),
    (22, "Push-Geräte an die App-Anmeldung binden", [
        "ALTER TABLE mobile_push_devices ADD COLUMN api_token_id INTEGER",
    ]),
]


def run_migrations(conn: sqlite3.Connection, *, quiet=False) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS schema_migrations (
            version INTEGER PRIMARY KEY,
            name TEXT NOT NULL,
            applied_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
        """
    )

    for version, name, statements in MIGRATIONS:
        try:
            conn.execute("BEGIN IMMEDIATE")
            with conn:
                if conn.execute(
                    "SELECT 1 FROM schema_migrations WHERE version=?", (version,)
                ).fetchone():
                    continue
                for statement in statements:
                    conn.execute(statement)

                conn.execute(
                    """
                    INSERT INTO schema_migrations (version, name)
                    VALUES (?, ?)
                    """,
                    (version, name),
                )

            if not quiet:
                print(f"Migration {version} abgeschlossen: {name}")

        except sqlite3.Error as exc:
            raise RuntimeError(
                f"Migration {version} fehlgeschlagen: {name}"
            ) from exc
