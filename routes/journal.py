"""One history for stock movements. Transfers have zero net stock and consumption."""

import csv
import io
from contextlib import closing

from flask import Blueprint, Response, abort, request, url_for

from utils.auth import settings_admin_required
from utils.db import get_db
from utils.operations import LOSS_REASONS, REASONS, positive
from utils.render import render_page
from utils.stock_dates import parse_date

journal_bp = Blueprint("journal", __name__)
PAGE_SIZE = 50
BOOKINGS = """
    SELECT b.id AS id, b.zeitpunkt AS stamp, COALESCE(b.quelle,'') AS kind,
           b.aktion AS action, b.produkt_id AS product_id, b.produkt AS product,
           b.standort_id AS location_id, b.standort_name AS location,
           NULL AS destination_id, NULL AS destination,
           b.menge AS delta, 0 AS transferred,
           CASE WHEN b.menge<0 AND b.storniert=0 AND b.quelle NOT IN ('inventory-correction','storno')
                THEN -b.menge ELSE 0 END AS consumption,
           b.bestand_vorher AS stock_before, b.bestand_nachher AS stock_after,
           b.benutzer_name AS person, b.scanner_id AS scanner, b.ean, b.storniert AS cancelled,
           b.einzelpreis_cent AS unit_price_cent, b.waehrung AS currency, c.reason, c.note,
           (SELECT group_concat(best_before||' x '||quantity, ', ') FROM booking_dates
            WHERE booking_id=b.id) AS best_before
    FROM buchungen b LEFT JOIN correction_reasons c ON c.booking_id=b.id
"""
TRANSFERS = """
    SELECT id,zeitpunkt,'transfer','transfer',produkt_id,product_name,
           von_standort_id,source_name,zu_standort_id,destination_name,
           0,menge,0,NULL,NULL,benutzer_name,scanner_id,NULL,0,NULL,NULL,NULL,NULL,dated_units
    FROM bestands_umlagerungen
"""

KINDS = {
    "transfer": "transfer",
    "checkout": "checkout",
    "inventory-correction": "stock_correction",
    "scanner": "scanner_name",
    "scanner-review": "scan_reviews",
    "ios-app": "app_devices",
    "web": "Web",
    "storno": "undo",
    "cancelled": "cancelled",
    "shopping": "receive_stock",
}


def _query():
    raw = {
        k: request.args.get(k, "").strip()
        for k in (
            "from",
            "to",
            "location_id",
            "product_id",
            "person",
            "scanner",
            "kind",
            "booking",
            "view",
            "cause",
            "currency",
        )
    }
    kind = raw["kind"]
    if raw["view"] not in ("", "losses") or (kind and kind not in KINDS):
        abort(400)
    losses = raw["view"] == "losses"
    try:
        start, end = parse_date(raw["from"]), parse_date(raw["to"])
    except ValueError:
        abort(400)
    if start and end and start > end:
        abort(400)

    # Order the UNION directly. SQLite can merge two index walks and stop
    # after one page, without building every movement and its dated quantities.
    common = []
    params = {}
    if start:
        common.append("zeitpunkt>=:start")
        params["start"] = start
    if end:
        common.append("zeitpunkt<=:end")
        params["end"] = end + " 23:59:59.999999"
    if raw["product_id"]:
        common.append("produkt_id=:product")
        params["product"] = positive(raw["product_id"])
    if raw["person"]:
        common.append("benutzer_name=:person COLLATE NOCASE")
        params["person"] = raw["person"]
    bookings = common.copy()
    transfers = common.copy()
    if raw["location_id"]:
        bookings.append("standort_id=:location")
        transfers.append("(von_standort_id=:location OR zu_standort_id=:location)")
        params["location"] = positive(raw["location_id"])
    if raw["scanner"]:
        bookings.append("scanner_id=:scanner COLLATE NOCASE")
        transfers.append("scanner_id=:scanner COLLATE NOCASE")
        params["scanner"] = raw["scanner"]
    if raw["cause"]:
        if raw["cause"] not in (*REASONS, "unclassified"):
            abort(400)
        bookings.append("quelle='inventory-correction' AND menge<0 AND storniert=0")
        bookings.append("COALESCE(c.reason, 'unclassified')=:cause")
        params["cause"] = raw["cause"]
    if raw["currency"]:
        if len(raw["currency"]) != 3 or not raw["currency"].isascii() or not raw["currency"].isalpha():
            abort(400)
        bookings.append("waehrung=:currency")
        params["currency"] = raw["currency"].upper()
    if raw["booking"]:
        bookings.append("b.id=:booking")
        params["booking"] = positive(raw["booking"])
    if kind == "transfer":
        bookings.append("1=0")
    elif kind == "cancelled":
        bookings.append("storniert=1")
    elif kind == "scanner":
        bookings.append("quelle IN ('scanner','scanner-api')")
    elif kind:
        bookings.append("quelle=:kind")
        params["kind"] = kind
    if raw["booking"] or raw["currency"] or raw["cause"] or (kind and kind != "transfer"):
        transfers.append("1=0")
    if losses:
        bookings.append("quelle='inventory-correction' AND menge<0 AND storniert=0")
        reasons = {f"r{i}": code for i, code in enumerate(LOSS_REASONS)}
        params.update(reasons)
        bookings.append("(c.reason IS NULL OR c.reason IN (" + ",".join(":" + k for k in reasons) + "))")
        sql = (
            """
            SELECT standort_id AS location_id,standort_name AS location,produkt_id AS product_id,
                   produkt AS product,waehrung AS currency,COALESCE(c.reason,'unclassified') AS cause,
                   SUM(-menge) AS units,
                   SUM(CASE WHEN einzelpreis_cent>0 THEN -menge*einzelpreis_cent ELSE 0 END) AS known_value_cent,
                   SUM(CASE WHEN COALESCE(einzelpreis_cent,0)<=0 THEN -menge ELSE 0 END) AS unpriced
            FROM buchungen b LEFT JOIN correction_reasons c ON c.booking_id=b.id
        """
            + _where(bookings)
            + """
            GROUP BY standort_id,standort_name,produkt_id,produkt,waehrung,cause
            ORDER BY units DESC, location, product, cause, currency, location_id, product_id"""
        )
    else:
        sql = (
            BOOKINGS
            + _where(bookings)
            + " UNION ALL "
            + TRANSFERS
            + _where(transfers)
            + " ORDER BY stamp DESC,id DESC"
        )
    return sql, params, raw


def _where(filters):
    return " WHERE " + " AND ".join(filters) if filters else ""


@journal_bp.get("/journal")
@settings_admin_required
def journal():
    sql, params, filters = _query()
    page = positive(request.args.get("page", 1), 1_000_000)
    with closing(get_db()) as conn:
        rows = conn.execute(
            sql + " LIMIT :limit OFFSET :offset",
            {**params, "limit": PAGE_SIZE + 1, "offset": (page - 1) * PAGE_SIZE},
        ).fetchall()
        products = conn.execute(
            "SELECT id,name,marke,verpackungsinfo FROM produkte ORDER BY name COLLATE NOCASE, id"
        ).fetchall()
        locations = conn.execute("SELECT id,name FROM standorte ORDER BY name COLLATE NOCASE").fetchall()
    args = {k: v for k, v in filters.items() if v}
    switch = {k: v for k, v in args.items() if k not in ("kind", "view", "booking", "scanner")}
    if not filters["view"]:
        switch["view"] = "losses"
        if switch.get("cause") in ("forgotten", "other_reason"):
            switch.pop("cause")

    def loss_details(row):
        return url_for(
            "journal.journal",
            **{
                **switch,
                "product_id": row["product_id"],
                "location_id": row["location_id"],
                "cause": row["cause"],
                "currency": row["currency"],
            },
        )

    return render_page(
        template_name="pages/journal.html",
        rows=rows[:PAGE_SIZE],
        filters=filters,
        products=products,
        locations=locations,
        kinds=KINDS,
        loss_details=loss_details,
        reasons=(*LOSS_REASONS, "unclassified") if filters["view"] else (*REASONS, "unclassified"),
        switch=url_for("journal.journal", **switch),
        previous=url_for("journal.journal", page=page - 1, **args) if page > 1 else None,
        following=url_for("journal.journal", page=page + 1, **args) if len(rows) > PAGE_SIZE else None,
        export=url_for("journal.export", **args),
    )


def _safe_cell(value):
    # Keep numeric cells numeric. Prevent user-controlled text becoming a spreadsheet formula.
    if isinstance(value, str) and (
        value.startswith(("\r", "\t", "\n")) or value.lstrip().startswith(("=", "+", "-", "@"))
    ):
        return "'" + value
    return value


def _csv_rows(sql, params):
    with closing(get_db()) as conn:
        cursor = conn.execute(sql, params)
        output = io.StringIO(newline="")
        writer = csv.writer(output, delimiter=";")
        writer.writerow([c[0] for c in cursor.description])
        yield "\ufeff" + output.getvalue()
        while rows := cursor.fetchmany(250):
            output.seek(0)
            output.truncate()
            writer.writerows([_safe_cell(value) for value in row] for row in rows)
            yield output.getvalue()


@journal_bp.get("/journal.csv")
@settings_admin_required
def export():
    sql, params, filters = _query()
    filename = "losses" if filters["view"] else "journal"
    return Response(
        _csv_rows(sql, params),
        mimetype="text/csv",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}.csv"',
            "Cache-Control": "private, no-store",
        },
    )
