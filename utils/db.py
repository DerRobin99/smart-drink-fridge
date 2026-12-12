import sqlite3

from database import DB


def get_db():
    conn = sqlite3.connect(DB)
    conn.row_factory = sqlite3.Row
    return conn


def link_legacy_barcode_bookings(conn, ean, product_id):
    """Preserve historical links before changing the barcode's assignment."""
    conn.execute(
        "UPDATE buchungen SET produkt_id=? WHERE ean=? AND produkt_id IS NULL",
        (product_id, ean),
    )
