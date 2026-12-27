from __future__ import annotations

import os
from contextlib import closing
import re
import shutil
import sqlite3
import threading
import tempfile
import time
from datetime import datetime, timedelta
from pathlib import Path

from database import DB, get_setting, get_settings, set_setting
from migrations import MIGRATIONS, run_migrations
from utils.auth import invalidate_logins
from utils.storage import open_profile
from utils.storage.selection import lock, selected, sync
from utils.storage.switch import portable_copy
from utils.storage.transfer import check_copy, check_schema, load_server, sequences


ALLOWED_BACKUP_ROOTS = (
    Path("/data").resolve(),
    Path("/host-mnt").resolve(),
)
BACKUP_FREQUENCIES = {
    "6h": timedelta(hours=6),
    "12h": timedelta(hours=12),
    "daily": timedelta(days=1),
    "weekly": timedelta(days=7),
}
_scheduler_thread = None
_scheduler_lock = threading.Lock()
_backup_operation_lock = threading.Lock()


def configured_backup_dir(settings=None):
    # Older installations may still carry migration 1's pre-volume default.
    read = get_setting if settings is None else settings.get
    path = read("backup_path", "/data/backups")
    return "/data/backups" if path in ("", "/backups", "/backups/") else path


def validate_backup_path(backup_dir: str | Path, *, writable=True) -> Path:
    path = Path(backup_dir).expanduser().resolve()

    if not any(path == root or root in path.parents for root in ALLOWED_BACKUP_ROOTS):
        raise ValueError(
            "Backup-Pfad muss unter /data oder /host-mnt liegen."
        )

    if not writable:
        return path
    path.mkdir(parents=True, exist_ok=True)

    if not path.is_dir():
        raise ValueError("Backup-Pfad ist kein Verzeichnis.")

    try:
        with tempfile.TemporaryFile(dir=path):
            pass
    except OSError as exc:
        raise PermissionError(
            f"Backup-Pfad ist nicht beschreibbar: {exc}"
        ) from exc

    return path


def managed_backup_file(path, database_path=None):
    database = Path(database_path or DB).resolve()
    return (
        not path.is_symlink()
        and path.resolve() != database
        and re.fullmatch(r"smart-drink-fridge_\d{4}-\d{2}-\d{2}_\d{2}-\d{2}-\d{2}(?:-\d{6})?\.db", path.name)
        and path.is_file()
        and not (database.is_file() and path.samefile(database))
    )


def test_backup_path(backup_dir: str | Path) -> dict:
    path = validate_backup_path(backup_dir)
    usage = shutil.disk_usage(path)

    return {
        "path": str(path),
        "writable": True,
        "free_bytes": usage.free,
        "total_bytes": usage.total,
    }


def check_database(database_path: str | Path) -> tuple[bool, str]:
    anchor = Path(database_path).absolute()
    if not anchor.parent.is_dir():
        return False, "Datenbankdatei wurde nicht gefunden."
    with lock(anchor) as handle:
        profile = selected(anchor, handle)
        if profile.engine != "sqlite":
            with closing(open_profile(anchor, profile)) as db:
                check_schema(db)
            return True, "ok"
        database = profile.path(anchor)
        if not database.is_file():
            return False, "Datenbankdatei wurde nicht gefunden."
        with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True, timeout=30)) as db:
            result = db.execute("PRAGMA integrity_check").fetchone()
            message = result[0] if result else "Keine Antwort"
            return message == "ok", message


def create_backup(
    database_path: str | Path,
    backup_dir: str | Path = "/data/backups",
    comment: str | None = None,
) -> dict:
    anchor = Path(database_path).absolute()
    with lock(anchor) as handle:
        return _backup_selected(anchor, selected(anchor, handle), backup_dir, comment)


def _backup_selected(anchor, profile, backup_dir, comment):
    destination_dir = validate_backup_path(backup_dir)
    if profile.engine == "sqlite" and not profile.path(anchor).is_file():
        raise FileNotFoundError("Datenbank wurde nicht gefunden.")
    timestamp = datetime.now().strftime("%Y-%m-%d_%H-%M-%S-%f")
    destination = destination_dir / f"smart-drink-fridge_{timestamp}.db"
    partial = destination.with_suffix(".partial")
    with closing(open_profile(anchor, profile)) as source:
        if profile.engine != "sqlite":
            source.begin(write=False)
        portable_copy(source, partial)
    try:
        partial.replace(destination)
        sync(destination_dir)
    except Exception:
        partial.unlink(missing_ok=True)
        raise

    if not destination.is_file() or destination.stat().st_size == 0:
        destination.unlink(missing_ok=True)
        raise RuntimeError("Backup-Datei wurde nicht korrekt erstellt.")

    return {
        "filename": destination.name,
        "path": str(destination),
        "size_bytes": destination.stat().st_size,
        "created_at": datetime.now().isoformat(timespec="seconds"),
        "comment": comment or "",
        "integrity_ok": True,
        "integrity_message": "ok",
    }


def list_backups(
    backup_dir: str | Path = "/data/backups",
) -> list[dict]:
    path = validate_backup_path(backup_dir, writable=False)
    backups = []

    for file in path.glob("*.db"):
        try:
            if not managed_backup_file(file):
                continue
            stat = file.stat()
        except FileNotFoundError:
            # Retention can remove an old file while settings is open.
            continue
        backups.append(
            (stat.st_mtime_ns, {
                "filename": file.name,
                "path": str(file),
                "size_bytes": stat.st_size,
                "created_at": datetime.fromtimestamp(
                    stat.st_mtime
                ).isoformat(timespec="seconds"),
            })
        )

    backups.sort(key=lambda item: (item[0], item[1]["filename"]), reverse=True)
    return [entry for _, entry in backups]


def cleanup_backups(
    backup_dir: str | Path = "/data/backups",
    max_backups: int = 30,
    max_age_days: int = 90,
    protected_paths: set[str | Path] | None = None,
) -> list[str]:
    path = validate_backup_path(backup_dir)
    protected = {
        Path(protected_path).resolve()
        for protected_path in (protected_paths or set())
    }
    files = sorted(
        (file for file in path.glob("*.db") if managed_backup_file(file)),
        key=lambda file: (file.resolve() in protected, file.stat().st_mtime_ns, file.name),
        reverse=True,
    )

    delete_files: set[Path] = set()

    if max_backups > 0:
        delete_files.update(files[max_backups:])

    if max_age_days > 0:
        cutoff = datetime.now() - timedelta(days=max_age_days)

        for file in files:
            modified = datetime.fromtimestamp(file.stat().st_mtime)

            if modified < cutoff:
                delete_files.add(file)

    deleted = []

    for file in delete_files:
        if file.resolve() in protected or not managed_backup_file(file):
            continue
        file.unlink(missing_ok=True)
        deleted.append(file.name)

    return sorted(deleted)


def _bounded_int(raw_value: str, default: int, minimum: int, maximum: int) -> int:
    try:
        value = int(raw_value)
    except (TypeError, ValueError):
        value = default
    return min(maximum, max(minimum, value))


def _parse_time(value: str) -> tuple[int, int]:
    try:
        hour, minute = (int(part) for part in value.split(":", 1))
    except (AttributeError, TypeError, ValueError):
        return 3, 0
    if not 0 <= hour <= 23 or not 0 <= minute <= 59:
        return 3, 0
    return hour, minute


def _parse_datetime(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value)
        if parsed.tzinfo is not None:
            return parsed.astimezone().replace(tzinfo=None)
        return parsed
    except (TypeError, ValueError, OverflowError, OSError):
        return None


def backup_schedule(now: datetime | None = None) -> dict:
    """Return normalized automatic-backup settings and next execution."""
    now = now or datetime.now()
    if now.tzinfo is not None:
        now = now.astimezone().replace(tzinfo=None)
    settings = get_settings({
        "backup_enabled": "1",
        "backup_frequency": "daily",
        "backup_time": "03:00",
        "backup_weekday": "0",
        "backup_max_backups": "30",
        "backup_max_age_days": "90",
        "last_backup": "",
        "last_backup_status": "",
        "last_backup_error": "",
    })
    enabled = settings["backup_enabled"].lower() in {"1", "true", "yes", "on"}
    frequency = settings["backup_frequency"]
    if frequency not in BACKUP_FREQUENCIES:
        frequency = "daily"
    hour, minute = _parse_time(settings["backup_time"])
    weekday = _bounded_int(settings["backup_weekday"], 0, 0, 6)
    last_backup = _parse_datetime(settings["last_backup"])
    if last_backup and last_backup > now:
        # A corrected clock must not postpone backups until a future timestamp.
        last_backup = None

    if frequency in {"6h", "12h"}:
        next_backup = (
            last_backup + BACKUP_FREQUENCIES[frequency]
            if last_backup
            else now
        )
    elif frequency == "daily":
        scheduled_today = now.replace(
            hour=hour,
            minute=minute,
            second=0,
            microsecond=0,
        )
        next_backup = scheduled_today
        if last_backup and last_backup >= scheduled_today:
            next_backup += timedelta(days=1)
    else:
        days_ahead = (weekday - now.weekday()) % 7
        scheduled = (now + timedelta(days=days_ahead)).replace(
            hour=hour,
            minute=minute,
            second=0,
            microsecond=0,
        )
        if scheduled <= now and (not last_backup or last_backup < scheduled):
            next_backup = scheduled
        elif scheduled <= now:
            next_backup = scheduled + timedelta(days=7)
        else:
            next_backup = scheduled

    return {
        "enabled": enabled,
        "frequency": frequency,
        "time": f"{hour:02d}:{minute:02d}",
        "weekday": weekday,
        "max_backups": _bounded_int(settings["backup_max_backups"], 30, 1, 365),
        "max_age_days": _bounded_int(settings["backup_max_age_days"], 90, 0, 3650),
        "last_backup": last_backup,
        "last_status": settings["last_backup_status"],
        "last_error": settings["last_backup_error"],
        "next_backup": next_backup if enabled else None,
        "due": enabled and next_backup <= now,
    }


def create_managed_backup(
    comment: str | None = None,
    protected_paths: set[str | Path] | None = None,
) -> dict:
    """Create a backup, apply retention, and persist its result."""
    schedule = backup_schedule()
    backup_path = configured_backup_dir()
    try:
        with _backup_operation_lock:
            result = create_backup(DB, backup_path, comment)
            deleted = cleanup_backups(
                backup_path,
                max_backups=schedule["max_backups"],
                max_age_days=schedule["max_age_days"],
                protected_paths={*(protected_paths or ()), Path(backup_path) / result["filename"]},
            )
    except Exception as exc:
        set_setting("last_backup_status", "failed")
        set_setting("last_backup_error", str(exc)[:500])
        try:
            from utils.apns import send_mobile_push

            send_mobile_push(
                "backup_failed",
                "Backup failed",
                "Smart Drink Fridge could not create its scheduled backup.",
            )
        except Exception:
            # A notification failure must never hide the original backup error.
            pass
        raise

    completed_at = datetime.now().isoformat(timespec="seconds")
    set_setting("last_backup", completed_at)
    set_setting("last_backup_status", "success")
    set_setting("last_backup_error", "")
    return {**result, "deleted": deleted}


def restore_backup(
    backup_file: str | Path,
    database_path: str | Path = DB,
) -> dict:
    source_path = Path(backup_file).resolve()
    destination_path = Path(database_path).absolute()

    if not source_path.is_file():
        raise FileNotFoundError(f"Backup wurde nicht gefunden: {source_path}")

    with _backup_operation_lock:
        # Prepare a private SQLite temporary file. No change to either the
        # selected backup or the running database until migration and checks pass.
        source = sqlite3.connect("", timeout=30)
        try:
            original = sqlite3.connect(source_path.as_uri() + "?mode=ro", uri=True, timeout=30)
            try:
                integrity = original.execute("PRAGMA integrity_check").fetchone()
                if not integrity or integrity[0] != "ok":
                    raise ValueError("Backup-Datenbank ist beschädigt.")
                original.backup(source)
            finally:
                original.close()
            try:
                versions = [r[0] for r in source.execute("SELECT version FROM schema_migrations ORDER BY version")]
                if not versions or versions != [m[0] for m in MIGRATIONS][:len(versions)]:
                    raise ValueError("Backup-Schema ist nicht kompatibel.")
                run_migrations(source)
            except (sqlite3.Error, RuntimeError) as exc:
                raise ValueError("Backup-Schema ist nicht kompatibel.") from exc

            check_copy(source)

            # Login IDs and revoked device tokens in a saved copy may be stale.
            with source:
                invalidate_logins(source)
                source.execute("DELETE FROM scan_instance")
                source.execute("INSERT INTO scan_instance VALUES(lower(hex(randomblob(16))))")
            backup_path = configured_backup_dir()
            schedule = backup_schedule()
            with lock(destination_path, exclusive=True, wait=15) as handle:
                profile = selected(destination_path, handle)
                pre_restore = _backup_selected(destination_path, profile, backup_path, "pre_restore")
                pre_restore["deleted"] = cleanup_backups(
                    backup_path,
                    max_backups=schedule["max_backups"],
                    max_age_days=schedule["max_age_days"],
                    protected_paths={source_path, Path(pre_restore["path"])},
                )
                with closing(open_profile(destination_path, profile)) as destination:
                    if profile.engine == "sqlite":
                        source.backup(destination)
                    else:
                        load_server(source, destination, sequences(source), restore=True)
        finally:
            source.close()

    return pre_restore


def run_scheduled_backup(now: datetime | None = None) -> dict | None:
    schedule = backup_schedule(now)
    if not schedule["due"]:
        return None
    return create_managed_backup("automatic")


def _backup_scheduler_loop(poll_seconds: int = 30) -> None:
    delay = poll_seconds
    while True:
        try:
            run_scheduled_backup()
            delay = poll_seconds
        except Exception:
            # The detailed error is persisted by create_managed_backup and is
            # visible in settings. The loop must survive transient failures.
            delay = min(max(delay * 2, 60), 3600)
        time.sleep(delay)


def start_backup_scheduler() -> bool:
    """Start the single background scheduler used by the web container."""
    global _scheduler_thread
    if os.getenv("BACKUP_SCHEDULER_ENABLED", "true").lower() not in {
        "1", "true", "yes", "on"
    }:
        return False

    with _scheduler_lock:
        if _scheduler_thread and _scheduler_thread.is_alive():
            return False
        _scheduler_thread = threading.Thread(
            target=_backup_scheduler_loop,
            name="backup-scheduler",
            daemon=True,
        )
        _scheduler_thread.start()
    return True
