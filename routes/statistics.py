from flask import Blueprint, request
from datetime import date, datetime, timedelta
from math import ceil

from utils.db import get_db
from utils.render import render_page

statistics_bp = Blueprint("statistics", __name__)


@statistics_bp.route("/statistik")
def statistik():
    zeitraum = request.args.get("zeitraum", "30")

    conn = get_db()

    # All overview periods share the same consumption filter and table scan.
    stats = dict(conn.execute(
        """SELECT
            COALESCE(SUM(CASE WHEN date(zeitpunkt)=date('now','localtime') THEN -menge ELSE 0 END),0) AS heute,
            COALESCE(SUM(CASE WHEN zeitpunkt>=datetime('now','localtime','-7 days') THEN -menge ELSE 0 END),0) AS tage7,
            COALESCE(SUM(CASE WHEN zeitpunkt>=datetime('now','localtime','-30 days') THEN -menge ELSE 0 END),0) AS tage30,
            COALESCE(SUM(CASE WHEN zeitpunkt>=datetime('now','localtime','-3 months') THEN -menge ELSE 0 END),0) AS monate3,
            COALESCE(SUM(CASE WHEN zeitpunkt>=datetime('now','localtime','-1 year') THEN -menge ELSE 0 END),0) AS jahr,
            COALESCE(SUM(-menge),0) AS gesamt
           FROM buchungen WHERE menge<0 AND storniert=0
             AND quelle NOT IN ('storno','inventory-correction')"""
    ).fetchone())

    modifier = {
        "7": "-7 days",
        "30": "-30 days",
        "3m": "-3 months",
        "6m": "-6 months",
        "1j": "-1 year"
    }.get(zeitraum)

    if zeitraum != "alle" and modifier is None:
        zeitraum = "30"
        modifier = "-30 days"

    period_clause = ""
    period_params = ()

    if zeitraum != "alle":
        period_clause = """
          AND zeitpunkt >= datetime(
              'now',
              'localtime',
              ?
          )
        """
        period_params = (modifier,)

    money_totals = [dict(row) for row in conn.execute(
        f"""
        WITH totals AS (
            SELECT COALESCE(NULLIF(waehrung, ''), 'EUR') AS waehrung, SUM(bestand * preis_cent) AS lagerwert_cent,
                   0 AS einkauf_cent, 0 AS verbrauch_cent
            FROM produkte
            WHERE bestand > 0 AND preis_cent > 0
            GROUP BY COALESCE(NULLIF(waehrung, ''), 'EUR')
            UNION ALL
            SELECT COALESCE(NULLIF(waehrung, ''), 'EUR'), 0,
                   SUM(CASE WHEN menge > 0 THEN menge * COALESCE(einzelpreis_cent, 0) ELSE 0 END),
                   SUM(CASE WHEN menge < 0 THEN -menge * COALESCE(einzelpreis_cent, 0) ELSE 0 END)
            FROM buchungen
            WHERE menge != 0 AND storniert = 0
              AND quelle NOT IN ('storno', 'inventory-correction')
              {period_clause}
            GROUP BY COALESCE(NULLIF(waehrung, ''), 'EUR')
        )
        SELECT waehrung, SUM(lagerwert_cent) AS lagerwert_cent,
               SUM(einkauf_cent) AS einkauf_cent, SUM(verbrauch_cent) AS verbrauch_cent
        FROM totals
        GROUP BY waehrung
        HAVING SUM(lagerwert_cent) != 0 OR SUM(einkauf_cent) != 0 OR SUM(verbrauch_cent) != 0
        ORDER BY waehrung
        """,
        period_params,
    )]

    forecast_rows = conn.execute(
        """
        WITH per_product AS (
            SELECT COALESCE(b.produkt_id, pb.produkt_id) AS product_id,
                   MIN(b.zeitpunkt) AS first_booking,
                   -SUM(CASE
                       WHEN b.menge < 0 AND b.storniert = 0
                        AND b.quelle NOT IN ('storno', 'inventory-correction')
                        AND b.zeitpunkt >= datetime('now', 'localtime', '-30 days')
                       THEN b.menge ELSE 0
                   END) AS consumed_30_days
            FROM buchungen b
            LEFT JOIN produkt_barcodes pb ON b.produkt_id IS NULL AND pb.ean = b.ean
            GROUP BY COALESCE(b.produkt_id, pb.produkt_id)
        )
        SELECT p.id AS produkt_id, p.name, p.marke, p.bestand,
               per_product.first_booking,
               COALESCE(per_product.consumed_30_days, 0) AS consumed_30_days
        FROM produkte p
        LEFT JOIN per_product ON per_product.product_id = p.id
        ORDER BY p.bestand ASC, p.name
        """
    ).fetchall()

    now = datetime.now()
    forecasts = []
    for row in forecast_rows:
        forecast = dict(row)
        forecast.update(
            daily_rate=None,
            days_left=None,
            run_out_date=None,
            status="insufficient_data",
        )

        if row["bestand"] <= 0:
            forecast["status"] = "empty"
        elif row["first_booking"]:
            try:
                first_booking = datetime.fromisoformat(row["first_booking"])
            except (TypeError, ValueError):
                forecasts.append(forecast)
                continue
            if first_booking.tzinfo is not None:
                first_booking = first_booking.astimezone().replace(tzinfo=None)
            observation_days = min(
                30,
                max(1, (now - first_booking).days + 1),
            )
            consumed = row["consumed_30_days"]

            if observation_days >= 7 and consumed > 0:
                daily_rate = consumed / observation_days
                days_left = max(1, ceil(row["bestand"] / daily_rate))
                # Even valid large stocks can exceed Python's date range.
                if days_left > (date.max - now.date()).days:
                    forecasts.append(forecast)
                    continue
                forecast.update(
                    daily_rate=daily_rate,
                    days_left=days_left,
                    run_out_date=(
                        now.date() + timedelta(days=days_left)
                    ).strftime("%d.%m.%Y"),
                    status="forecast",
                )
            elif observation_days >= 7:
                forecast["status"] = "no_consumption"

        forecasts.append(forecast)

    ranking = conn.execute(
        f"""SELECT p.id AS produkt_id, p.name, p.marke, p.verpackungsinfo,
            -SUM(b.menge) AS verbrauch,
            SUM(-b.menge * COALESCE(b.einzelpreis_cent,0)) AS kosten_cent,
            COALESCE(b.waehrung,'EUR') AS waehrung
        FROM buchungen b
        LEFT JOIN produkt_barcodes pb ON b.produkt_id IS NULL AND pb.ean = b.ean
        JOIN produkte p ON p.id = COALESCE(b.produkt_id, pb.produkt_id)
        WHERE b.menge<0 AND b.storniert=0 AND b.quelle NOT IN ('storno','inventory-correction')
          {period_clause}
        GROUP BY p.id,p.name,p.marke,p.verpackungsinfo,COALESCE(b.waehrung,'EUR')
        ORDER BY verbrauch DESC, p.name""", period_params,
    ).fetchall()
    day_limit = "LIMIT 365" if zeitraum == "alle" else ""
    tage = conn.execute(
        f"""SELECT date(zeitpunkt) AS datum,-SUM(menge) AS verbrauch,
            SUM(-menge * COALESCE(einzelpreis_cent,0)) AS kosten_cent,
            COALESCE(waehrung,'EUR') AS waehrung
        FROM buchungen WHERE menge<0 AND storniert=0
          AND quelle NOT IN ('storno','inventory-correction') {period_clause}
        GROUP BY date(zeitpunkt),COALESCE(waehrung,'EUR')
        ORDER BY datum DESC {day_limit}""", period_params,
    ).fetchall()

    chart_days = conn.execute(
        """
        WITH RECURSIVE dates(day) AS (
            SELECT date('now', 'localtime', '-13 days')
            UNION ALL
            SELECT date(day, '+1 day')
            FROM dates
            WHERE day < date('now', 'localtime')
        ), daily_consumption AS (
            SELECT date(zeitpunkt) AS day, -SUM(menge) AS consumed
            FROM buchungen
            WHERE menge < 0 AND storniert = 0
              AND quelle NOT IN ('storno', 'inventory-correction')
              AND date(zeitpunkt) BETWEEN date('now', 'localtime', '-13 days')
                                     AND date('now', 'localtime')
            GROUP BY date(zeitpunkt)
        )
        SELECT dates.day AS datum, COALESCE(daily_consumption.consumed, 0) AS verbrauch
        FROM dates
        LEFT JOIN daily_consumption ON daily_consumption.day = dates.day
        ORDER BY dates.day
        """
    ).fetchall()
    chart_max = max(
        (day["verbrauch"] for day in chart_days),
        default=0,
    ) or 1

    conn.close()

    return render_page(
        template_name="pages/statistics.html",
        stats=stats,
        ranking=ranking,
        tage=tage,
        money_totals=money_totals,
        forecasts=forecasts,
        chart_days=chart_days,
        chart_max=chart_max,
        zeitraum=zeitraum
    )
