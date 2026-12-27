from database import get_db_connection as get_db

__all__ = ["get_db", "link_legacy_barcode_bookings"]


def link_legacy_barcode_bookings(conn, ean, product_id):
    """Preserve historical links before changing the barcode's assignment."""
    conn.execute(
        "UPDATE buchungen SET produkt_id=? WHERE ean=? AND produkt_id IS NULL",
        (product_id, ean),
    )
