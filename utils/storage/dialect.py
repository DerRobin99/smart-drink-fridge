"""Small DB-API adapter for the SQL constructs used by the fridge.

SQL comes from the application only. Values, including date modifiers, stay
bound to driver parameters. This is deliberately not a general SQL parser.
"""

import re
import sqlite3
from contextlib import closing
from functools import lru_cache

from .schema import reference

# Consume quoted strings as a unit so '?', ':name' and '%' remain literal.
_VALUES = re.compile(
    r"'(?:''|[^'])*'|\b(?:datetime|date)\(\s*(?:'now'\s*,\s*'localtime'"
    r"(?:\s*,\s*(?:'[-+0-9 a-z]+'|\?))?|\?\s*,\s*'unixepoch')\s*\)"
    r"|\bCURRENT_TIMESTAMP\b|\?|(?<!:):[a-z_]\w*",
    re.I,
)


def bind(sql, params):
    values = []
    positional = iter(params)

    def convert(match):
        fragment = match.group()
        if fragment.startswith("'"):
            return fragment.replace("%", "%%")
        if fragment == "?":
            value = next(positional)
        elif fragment.startswith(":"):
            value = params[fragment[1:]]
        else:
            # Resolve relative calendar dates on the application host, preserving
            # its timezone and SQLite month-end behaviour even on a UTC server.
            args = (next(positional),) if "?" in fragment else ()
            with closing(sqlite3.connect(":memory:")) as clock:
                value = clock.execute("SELECT " + fragment, args).fetchone()[0]
        values.append(int(value) if isinstance(value, bool) else value)
        return "%s"

    return _VALUES.sub(convert, sql), tuple(values)


@lru_cache(maxsize=256)
def compile_sql(sql, postgres):
    sql = sql.strip().rstrip(";")
    identity = None
    insert = re.match(r"INSERT(?: OR (IGNORE|REPLACE))? INTO (\w+)", sql, re.I)
    if insert:
        mode, name = insert.groups()
        table = reference()[0][name]
        identity = table.identity
        sql = "INSERT INTO " + sql[insert.start(2) :]
        if mode == "IGNORE":
            if postgres:
                sql += " ON CONFLICT DO NOTHING"
            else:
                key = table.primary[0]
                sql += f" ON DUPLICATE KEY UPDATE {key}={name}.{key}"
        elif mode == "REPLACE":
            updates = {
                "einstellungen": ("wert",),
                "standort_bestaende": ("bestand", "mindestbestand", "sollbestand"),
            }[name]
            sql += f" ON CONFLICT({','.join(table.primary)}) DO UPDATE SET "
            sql += ",".join(f"{key}=excluded.{key}" for key in updates)
        if postgres and identity:
            sql += " RETURNING " + identity
        if not postgres:
            sql = re.sub(
                r"ON CONFLICT\s*\([^)]+\)\s*DO UPDATE SET", "ON DUPLICATE KEY UPDATE", sql, flags=re.I
            )
            sql = re.sub(r"\bexcluded\.(\w+)", r"VALUES(\1)", sql, flags=re.I)
        sql = sql.replace("MAX(standort_bestaende.", "GREATEST(standort_bestaende.")

    sql = re.sub(r"\bIS \?", "IS NOT DISTINCT FROM ?" if postgres else "<=> ?", sql)
    if postgres:
        sql = re.sub(r"\bCOLLATE NOCASE\b", "COLLATE sdf_nocase", sql)
        sql = re.sub(
            r"CAST\(((?:\w+\.)?wert) AS INTEGER\)",
            r"(CASE WHEN \1 ~ '^[0-9]{1,18}$' THEN CAST(\1 AS BIGINT) ELSE 0 END)",
            sql,
            flags=re.I,
        )
        sql = sql.replace("date(zeitpunkt)", "CAST(CAST(sdf_timestamp(zeitpunkt) AS DATE) AS TEXT)")
        sql = sql.replace("strftime('%w', zeitpunkt)", "EXTRACT(DOW FROM sdf_timestamp(zeitpunkt))")
        sql = sql.replace("strftime('%H', zeitpunkt)", "EXTRACT(HOUR FROM sdf_timestamp(zeitpunkt))")
        sql = sql.replace("GROUP_CONCAT(pb.ean)", "string_agg(pb.ean, ',')")
        sql = sql.replace("group_concat(best_before||", "string_agg(best_before||")
    else:
        sql = re.sub(r"\bCOLLATE NOCASE\b", "COLLATE utf8mb4_uca1400_nopad_as_ci", sql)
        sql = sql.replace(" AS TEXT)", " AS CHAR)")
        sql = sql.replace("strftime('%w', zeitpunkt)", "(DAYOFWEEK(zeitpunkt)-1)")
        sql = sql.replace("strftime('%H', zeitpunkt)", "HOUR(zeitpunkt)")
        sql = sql.replace(
            "group_concat(best_before||' x '||quantity, ', ')",
            "group_concat(best_before||' x '||quantity SEPARATOR ', ')",
        )
    return sql, identity
