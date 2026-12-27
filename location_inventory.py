import os

from utils.stock_dates import add_dates, save_booking_dates, take_dates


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
    *,
    best_before=None,
    selected_date=None,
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
    changed = conn.execute(
        """UPDATE standort_bestaende SET bestand=bestand+?
           WHERE produkt_id=? AND standort_id=? AND bestand+?>=0""",
        (delta, product_id, location["location_id"], delta),
    )
    if not changed.rowcount:
        raise ValueError("insufficient location stock")
    # Read under the same write transaction. MariaDB lacks UPDATE RETURNING.
    after = conn.execute(
        "SELECT bestand FROM standort_bestaende WHERE produkt_id=? AND standort_id=?",
        (product_id, location["location_id"]),
    ).fetchone()[0]
    before = after - delta
    if delta < 0:
        dates = take_dates(conn, product_id, location["location_id"], before, -delta, selected_date)
    else:
        dates = {best_before: delta} if best_before and delta else {}
        add_dates(conn, product_id, location["location_id"], dates)
    total = recalculate_product_stock(conn, product_id)
    return {**location, "before": before, "after": after, "total": total, "dates": dates}


def initialize_product_location(conn, product_id, stock=0, minimum=0, target=0, best_before=None, *, location_id=None):
    location_id = resolve_location(conn, scanner_id="", location_id=location_id)["location_id"]
    conn.execute(
        "INSERT OR REPLACE INTO standort_bestaende (produkt_id, standort_id, bestand, mindestbestand, sollbestand) VALUES (?, ?, ?, ?, ?)",
        (product_id, location_id, stock, minimum, target),
    )
    if best_before and stock:
        add_dates(conn, product_id, location_id, {best_before: stock})
    return location_id


def record_initial_stock(conn, product_id, location_id, ean, source):
    """Keep the original product and location even if the barcode later changes."""
    booking = conn.execute(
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
    if booking.rowcount:
        conn.execute("""INSERT INTO booking_dates
            SELECT ?,best_before,quantity FROM stock_dates WHERE product_id=? AND location_id=?""",
            (booking.lastrowid, product_id, location_id))


def record_inventory_correction(conn, product_id, location_id, before, after, user_id, user_name):
    if before == after:
        return
    return conn.execute(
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
    ).lastrowid


def record_movement(conn, product, change, action, source, user, *, price=None, ean=None):
    """Write a booking with its location snapshot and optional dated allocations."""
    product_id = product["id"]
    if not ean:
        row = conn.execute("SELECT ean FROM produkt_barcodes WHERE produkt_id=? ORDER BY ean LIMIT 1",
                           (product_id,)).fetchone()
        ean = row[0] if row else f"produkt:{product_id}"
    booking_id = conn.execute("""
        INSERT INTO buchungen(ean,produkt,aktion,zeitpunkt,menge,bestand_vorher,bestand_nachher,
            quelle,einzelpreis_cent,waehrung,benutzer_id,benutzer_name,produkt_id,standort_id,standort_name,scanner_id)
        VALUES(?,?,?,datetime('now','localtime'),?,?,?,?,?,?,?,?,?,?,?,?)""",
        (ean, product["name"], action, change["after"] - change["before"], change["before"], change["after"],
         source, product["preis_cent"] if price is None else price, product["waehrung"], *user,
         product_id, change["location_id"], change["location_name"], change["scanner_id"]),
    ).lastrowid
    save_booking_dates(conn, booking_id, change["dates"])
    return booking_id


def transfer(conn, product_id, source, target, amount, user_name, scanner_id=None):
    if source == target or amount <= 0:
        raise ValueError("invalid transfer")
    out = adjust_location_stock(conn, product_id, -amount, source, "")
    incoming = adjust_location_stock(conn, product_id, amount, target, "")
    add_dates(conn, product_id, target, out["dates"])
    conn.execute("""
        INSERT INTO bestands_umlagerungen(produkt_id,von_standort_id,zu_standort_id,menge,
            benutzer_name,zeitpunkt,product_name,source_name,destination_name,dated_units,scanner_id)
        SELECT id,?,?,?,?,datetime('now','localtime'),name,?,?,?,? FROM produkte WHERE id=?""",
        (source, target, amount, user_name, out["location_name"], incoming["location_name"],
         ", ".join(f"{day} x {qty}" for day, qty in out["dates"].items()), scanner_id, product_id))
