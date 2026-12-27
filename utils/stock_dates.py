"""Dated quantities are a subset of location stock, never a second total."""

from datetime import date, timedelta


def parse_date(value):
    if value in ("", None):
        return None
    if not isinstance(value, str) or date.fromisoformat(value).isoformat() != value:
        raise ValueError("invalid best-before date")
    return value


def add_dates(conn, product_id, location_id, quantities):
    conn.executemany(
        """INSERT INTO stock_dates(product_id,location_id,best_before,quantity)
           VALUES(?,?,?,?) ON CONFLICT(product_id,location_id,best_before)
           DO UPDATE SET quantity=stock_dates.quantity+excluded.quantity""",
        [(product_id, location_id, day, qty) for day, qty in quantities.items() if day and qty],
    )


def take_dates(conn, product_id, location_id, before, amount, selected=None):
    """Allocate earliest dated units first, then undated. '' selects only undated."""
    key = product_id, location_id
    available = dict(
        conn.execute(
            """SELECT best_before,quantity FROM stock_dates
           WHERE product_id=? AND location_id=? ORDER BY best_before""",
            key,
        )
    )
    available[""] = before - sum(available.values())
    if available[""] < 0 or amount > before or amount < 0:
        raise ValueError("inconsistent stock")
    if selected is not None and available.get(selected, 0) < amount:
        raise ValueError("lot no longer available")
    taken = {}
    for day, qty in available.items():
        if not amount or not day:
            break
        if selected is not None and day != selected:
            continue
        consumed = min(amount, qty)
        if consumed == qty:
            conn.execute(
                "DELETE FROM stock_dates WHERE product_id=? AND location_id=? AND best_before=?", (*key, day)
            )
        else:
            conn.execute(
                """UPDATE stock_dates SET quantity=quantity-?
                            WHERE product_id=? AND location_id=? AND best_before=?""",
                (consumed, *key, day),
            )
        taken[day] = consumed
        amount -= consumed
    return taken


def save_booking_dates(conn, booking_id, quantities):
    if quantities:
        conn.executemany(
            "INSERT INTO booking_dates VALUES(?,?,?)",
            [(booking_id, day, qty) for day, qty in quantities.items()],
        )


def _boundaries(today):
    return {
        "today": today.isoformat(),
        "week": (today + timedelta(days=7)).isoformat(),
        "month": (today + timedelta(days=30)).isoformat(),
    }


def _inventory(product_id, location_id):
    conditions = ["l.aktiv=1", "s.bestand>0"]
    params = {}
    if product_id is not None:
        conditions.append("s.produkt_id=:product")
        params["product"] = product_id
    if location_id is not None:
        conditions.append("s.standort_id=:location")
        params["location"] = location_id
    return (
        f"""
        WITH inventory AS (
            SELECT s.produkt_id AS product_id, s.standort_id AS location_id, s.bestand AS stock,
                   l.name AS location_name
            FROM standort_bestaende s JOIN standorte l ON l.id=s.standort_id
            WHERE {" AND ".join(conditions)}
        )
    """,
        params,
    )


def date_totals(conn, product_id, location_id, today):
    """Count units for the period links without materialising all dated rows."""
    inventory, params = _inventory(product_id, location_id)
    row = conn.execute(
        inventory
        + """
        SELECT COALESCE(SUM(CASE WHEN d.best_before<:today THEN d.quantity END),0) AS past_date,
               COALESCE(SUM(CASE WHEN d.best_before BETWEEN :today AND :week THEN d.quantity END),0) AS due_week,
               COALESCE(SUM(CASE WHEN d.best_before>:week AND d.best_before<=:month THEN d.quantity END),0) AS due_month,
               COALESCE(SUM(CASE WHEN d.best_before>:month THEN d.quantity END),0) AS later,
               COALESCE((SELECT SUM(stock) FROM inventory),0) - COALESCE(SUM(d.quantity),0) AS undated
        FROM inventory i JOIN stock_dates d USING(product_id,location_id)
    """,
        {**params, **_boundaries(today)},
    ).fetchone()
    return {period: count for period, count in dict(row).items() if count}


def date_rows(conn, product_id=None, location_id=None, *, period="", today=None, limit=2**63 - 1, offset=0):
    """A date belongs to some units at one location. The rest are undated."""
    inventory, params = _inventory(product_id, location_id)
    dated = """
        SELECT i.*, d.best_before, d.quantity
        FROM inventory i JOIN stock_dates d USING(product_id,location_id)
    """
    undated = """
        SELECT i.*, NULL AS best_before, i.stock - COALESCE((
            SELECT SUM(quantity) FROM stock_dates
            WHERE product_id=i.product_id AND location_id=i.location_id
        ), 0) AS quantity
        FROM inventory i
    """
    if not period:
        lots = dated + " UNION ALL " + undated
    elif period == "undated":
        lots = undated
    else:
        condition = {
            "past_date": "d.best_before<:today",
            "due_week": "d.best_before BETWEEN :today AND :week",
            "due_month": "d.best_before>:week AND d.best_before<=:month",
            "later": "d.best_before>:month",
        }[period]
        lots = dated + " WHERE " + condition
        params.update(_boundaries(today or date.today()))
    rows = conn.execute(
        inventory
        + f"""
        SELECT q.*, p.name, p.marke, p.verpackungsinfo
        FROM ({lots}) q JOIN produkte p ON p.id=q.product_id
        WHERE q.quantity>0
        ORDER BY q.best_before IS NULL, q.best_before, p.name COLLATE NOCASE,
                 q.location_name, q.product_id, q.location_id
        LIMIT :limit OFFSET :offset
    """,
        {**params, "limit": limit, "offset": offset},
    )
    return [dict(row) for row in rows]


def date_status(day, today=None):
    if not day:
        return "undated"
    days = (date.fromisoformat(day) - (today or date.today())).days
    return "past_date" if days < 0 else "due_week" if days <= 7 else "due_month" if days <= 30 else "later"


def due_summary(conn):
    today = date.today()
    return conn.execute(
        """
        SELECT COALESCE(SUM(CASE WHEN d.best_before<:today THEN d.quantity ELSE 0 END),0) AS past,
               COALESCE(SUM(CASE WHEN d.best_before BETWEEN :today AND :week THEN d.quantity END),0) AS soon,
               COALESCE(SUM(CASE WHEN d.best_before>:week THEN d.quantity END),0) AS month
        FROM stock_dates d JOIN standorte l ON l.id=d.location_id
        WHERE l.aktiv=1 AND d.best_before<=:month""",
        _boundaries(today),
    ).fetchone()
