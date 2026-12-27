#!/bin/sh
set -eu

CONTAINER=${SMART_FRIDGE_CONTAINER:-smart-drink-fridge-web}
SSH_KEY=${SMART_FRIDGE_BACKUP_KEY:-/home/robin/.ssh/smart-fridge-backup-to-pi}
REMOTE=${SMART_FRIDGE_BACKUP_REMOTE:-robin@192.168.178.155}
REMOTE_DIR=${SMART_FRIDGE_BACKUP_REMOTE_DIR:-/home/robin/smart-drink-fridge-offsite-backups}
KEEP=${SMART_FRIDGE_BACKUP_KEEP:-30}
STAMP=$(date +%Y-%m-%d_%H-%M-%S)
NAME=smart-drink-fridge_${STAMP}.db
TEMP=$(mktemp /tmp/smart-drink-fridge-backup.XXXXXX.db)

cleanup() {
    rm -f "$TEMP"
}
trap cleanup EXIT INT TERM

# Ask the application for a snapshot of the active database. An explicit
# legacy file override is valid only for a never-switched SQLite installation.
if [ -n "${SMART_FRIDGE_DATABASE:-}" ]; then
    test -f "$SMART_FRIDGE_DATABASE"
    (
        flock -s 9
        if [ -s "$SMART_FRIDGE_DATABASE.storage.lock" ] || [ -e "$SMART_FRIDGE_DATABASE.storage/selection" ]; then
            echo "Remove SMART_FRIDGE_DATABASE to back up the active database via Docker." >&2
            exit 1
        fi
        sqlite3 "$SMART_FRIDGE_DATABASE" ".backup '$TEMP'"
    ) 9>>"$SMART_FRIDGE_DATABASE.storage.lock"
else
    docker exec "$CONTAINER" python3 -m utils.storage.export > "$TEMP"
fi
test -s "$TEMP"
test "$(sqlite3 "$TEMP" 'PRAGMA integrity_check;')" = "ok"
CHECKSUM=$(sha256sum "$TEMP" | cut -d' ' -f1)

ssh -i "$SSH_KEY" -o BatchMode=yes "$REMOTE" "mkdir -p '$REMOTE_DIR'"
scp -i "$SSH_KEY" -o BatchMode=yes "$TEMP" "$REMOTE:$REMOTE_DIR/$NAME.partial"
ssh -i "$SSH_KEY" -o BatchMode=yes "$REMOTE" \
    "printf '%s  %s\n' '$CHECKSUM' '$REMOTE_DIR/$NAME.partial' | sha256sum -c - && \
     mv '$REMOTE_DIR/$NAME.partial' '$REMOTE_DIR/$NAME' && \
     find '$REMOTE_DIR' -maxdepth 1 -type f -name 'smart-drink-fridge_*.db' -printf '%T@ %p\n' | \
     sort -nr | tail -n +$((KEEP + 1)) | cut -d' ' -f2- | xargs -r rm --"

echo "Backup erfolgreich übertragen: $REMOTE:$REMOTE_DIR/$NAME"
