"""Write a consistent, portable backup of the selected database to stdout."""

import shutil
import sqlite3
import sys
import tempfile
from contextlib import closing
from pathlib import Path

from database import DB, get_db_connection

from .switch import portable_copy


def export(stream):
    with tempfile.TemporaryDirectory(dir=Path(DB).parent) as temp:
        path = Path(temp) / "backup.db"
        with closing(get_db_connection()) as source:
            if not isinstance(source, sqlite3.Connection):
                source.begin(write=False)
            portable_copy(source, path)
        with path.open("rb") as copy:
            shutil.copyfileobj(copy, stream)


if __name__ == "__main__":
    if sys.stdout.isatty():
        raise SystemExit("Redirect stdout to a private file.")
    export(sys.stdout.buffer)
