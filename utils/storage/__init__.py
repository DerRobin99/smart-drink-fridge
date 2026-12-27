"""Open the currently selected database, pinned for the lifetime of the connection."""

import sqlite3

from .selection import Unavailable, lock, selected


class _SQLite(sqlite3.Connection):
    lease = None

    def close(self):
        try:
            super().close()
        finally:
            if self.lease is not None:
                self.lease.close()
                self.lease = None


def finish_request(_error):
    """Release leases even if an exception kept a view's locals alive."""
    from contextlib import suppress

    from flask import request

    # Closing rolls back unfinished work. A server connection may then be
    # returned to the request's idle cache, so dispose of that cache last.
    for db in request.environ.pop("sdf.databases", ()):
        if db.lease is not None:
            with suppress(Exception):
                db.close()
    for raw in request.environ.pop("sdf.idle_databases", {}).values():
        with suppress(Exception):
            raw.close()


def open_profile(anchor, profile, *, initialize=False, reuse=False):
    if profile.engine != "sqlite":
        from .server import open_server

        cache = None
        if reuse:
            from flask import has_request_context, request

            if has_request_context():
                cache = request.environ.setdefault("sdf.idle_databases", {})
        return open_server(profile, cache=cache, initialize=initialize)

    path = profile.path(anchor)
    if initialize and not profile.generation:
        connection = sqlite3.connect(path, factory=_SQLite)
    else:
        if not path.is_file() or (profile.generation and (path.is_symlink() or path.stat().st_size == 0)):
            raise Unavailable()
        connection = sqlite3.connect(path.resolve().as_uri() + "?mode=rw", uri=True, factory=_SQLite)
    connection.row_factory = sqlite3.Row
    return connection


def connect(anchor, *, initialize=False):
    from flask import has_request_context, request

    # Startup is the only time an existing schema may be upgraded.
    handle = lock(anchor, exclusive=initialize)
    try:
        connection = open_profile(anchor, selected(anchor, handle), initialize=initialize, reuse=True)
        connection.lease = handle
        if has_request_context():
            request.environ.setdefault("sdf.databases", []).append(connection)
        return connection
    except BaseException:
        handle.close()
        raise
