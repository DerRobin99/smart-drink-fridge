import os


def resolve_location(conn, scanner_id=None, location_id=None):
    if scanner_id is None:
        scanner_id = os.environ.get("SCANNER_ID", "").strip()
    if location_id is not None:
        location = conn.execute(
            "SELECT id AS location_id, name AS location_name FROM standorte WHERE id=? AND aktiv=1",
            (location_id,),
        ).fetchone()
        if not location:
            raise ValueError("unknown or inactive location")
        return {"scanner_id": scanner_id or None, "scanner_name": None, **dict(location)}
    if scanner_id:
        scanner = conn.execute(
            """
            SELECT sg.scanner_id, sg.name AS scanner_name, s.id AS location_id,
                   s.name AS location_name
            FROM scanner_geraete sg JOIN standorte s ON s.id=sg.standort_id
            WHERE sg.scanner_id=? COLLATE NOCASE AND sg.aktiv=1 AND s.aktiv=1
            """,
            (scanner_id,),
        ).fetchone()
        if scanner:
            return dict(scanner)
    row = conn.execute(
        "SELECT CAST(wert AS INTEGER) FROM einstellungen WHERE schluessel='default_location_id'"
    ).fetchone()
    default_id = row[0] if row else 1
    location = conn.execute(
        "SELECT id AS location_id, name AS location_name FROM standorte WHERE id=? AND aktiv=1",
        (default_id,),
    ).fetchone()
    if not location:
        location = conn.execute(
            "SELECT id AS location_id, name AS location_name FROM standorte WHERE aktiv=1 ORDER BY id LIMIT 1"
        ).fetchone()
    if location is None:
        raise ValueError("no active location")
    return {"scanner_id": scanner_id or None, "scanner_name": None, **dict(location)}


def location_stock(conn, product, location_id):
    row = conn.execute(
        "SELECT * FROM standort_bestaende WHERE produkt_id=? AND standort_id=?",
        (product["produkt_id"], location_id),
    ).fetchone()
    return row if row is not None else {
        "bestand": 0, "mindestbestand": product["mindestbestand"], "sollbestand": product["sollbestand"],
    }


def recalculate_product_stock(conn, product_id):
    total = conn.execute(
        "SELECT COALESCE(SUM(bestand),0) FROM standort_bestaende WHERE produkt_id=?",
        (product_id,),
    ).fetchone()[0]
    conn.execute("UPDATE produkte SET bestand=? WHERE id=?", (total, product_id))
    return total


def adjust_location_stock(
    conn,
    product_id,
    delta,
    location_id=None,
    scanner_id=None,
):
    location = resolve_location(
        conn,
        scanner_id=scanner_id,
        location_id=location_id,
    )
    product = conn.execute(
        "SELECT id AS produkt_id, bestand, mindestbestand, sollbestand FROM produkte WHERE id=?",
        (product_id,),
    ).fetchone()
    if not product:
        raise ValueError("unknown product")
    conn.execute(
        """INSERT OR IGNORE INTO standort_bestaende
           (produkt_id, standort_id, bestand, mindestbestand, sollbestand) VALUES (?, ?, 0, ?, ?)""",
        (product_id, location["location_id"], product["mindestbestand"], product["sollbestand"]),
    )
    row = conn.execute(
        """UPDATE standort_bestaende SET bestand=bestand+?
           WHERE produkt_id=? AND standort_id=? AND bestand+?>=0
           RETURNING bestand""",
        (delta, product_id, location["location_id"], delta),
    ).fetchone()
    if row is None:
        raise ValueError("insufficient location stock")
    after = row[0]
    before = after - delta
    total = recalculate_product_stock(conn, product_id)
    return {**location, "before": before, "after": after, "total": total}


def initialize_product_location(conn, product_id, stock=0, minimum=0, target=0):
    location_id = resolve_location(conn, scanner_id="")["location_id"]
    conn.execute(
        "INSERT OR REPLACE INTO standort_bestaende (produkt_id, standort_id, bestand, mindestbestand, sollbestand) VALUES (?, ?, ?, ?, ?)",
        (product_id, location_id, stock, minimum, target),
    )
    return location_id


def record_initial_stock(conn, product_id, location_id, ean, source):
    """Keep the original product and location even if the barcode later changes."""
    conn.execute(
        """
        INSERT INTO buchungen (
            ean, produkt, aktion, zeitpunkt, menge, bestand_vorher, bestand_nachher,
            quelle, einzelpreis_cent, waehrung, produkt_id, standort_id, standort_name
        )
        SELECT ?, p.name, 'Anfangsbestand', datetime('now', 'localtime'), p.bestand, 0,
               p.bestand, ?, p.preis_cent, p.waehrung, p.id, s.id, s.name
        FROM produkte p
        JOIN standorte s ON s.id = ?
        WHERE p.id = ? AND p.bestand > 0
        """,
        (ean, source, location_id, product_id),
    )


def record_inventory_correction(conn, product_id, location_id, before, after, user_id, user_name):
    if before == after:
        return
    conn.execute(
        """
        INSERT INTO buchungen (
            ean, produkt, aktion, zeitpunkt, menge, bestand_vorher, bestand_nachher,
            quelle, einzelpreis_cent, waehrung, benutzer_id, benutzer_name, produkt_id, standort_id, standort_name
        )
        SELECT ?, p.name, 'Bestandskorrektur', datetime('now', 'localtime'), ?, ?, ?,
               'inventory-correction', p.preis_cent, p.waehrung, ?, ?, p.id, s.id, s.name
        FROM produkte p
        JOIN standorte s ON s.id = ?
        WHERE p.id = ?
        """,
        (f"produkt:{product_id}", after - before, before, after, user_id, user_name, location_id, product_id),
    )
