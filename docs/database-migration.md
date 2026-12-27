# Changing the application database

SQLite is the default. In server 1.16.0 and later, signed-in administrators
can use **Settings → Database → Switch database** to move the live inventory
to PostgreSQL, MariaDB or a new local SQLite file. The Raspberry Pi keeps
using the same server URL, scanner ID and token. It needs no database login.

## Before the first switch

1. Update all services that open the database directly. This includes local
   scanner, USB, NFC and Nextion processes. Use the same image, persistent
   `/data` mount, `DATABASE_PATH` and strong, stable `SECRET_KEY` in each.
   Leave the Pi's separate edge volume in place. Never run an older image
   against a switched installation.
2. Keep the central services on one host with a local filesystem that supports
   Linux file locks. Use one application installation per database. Stop
   external writers, imports and direct database edits. The switch coordinates
   the applications sharing this data directory.
3. Save a separate verified backup under **Settings → Backup**. Keep the
   original `.env` and volume safe. The volume is required for server databases
   too. Allow local free space for a complete SQLite snapshot, temporary files
   and, when returning to SQLite, a second copy for the active database.
4. Sign in with an active administrator account over HTTPS. If accounts are
   off, enable them under **Settings → User accounts**. The public demo does
   not allow a switch.
5. Pick a quiet time. Let pending scans reach the server, finish open forms
   and avoid scanning until you see the result. Large histories can take
   longer than a reverse proxy's request timeout.

## Choose a destination

| Destination | Preparation |
| --- | --- |
| SQLite | Select SQLite while a server is active. The app creates a fresh file under the persistent data directory. |
| PostgreSQL | Use a dedicated, empty UTF-8 database with the public schema, ICU and PL/pgSQL. The application role needs to be able to create and use tables, sequences, indexes, functions, collations and triggers there. Tested with PostgreSQL 16. Default port 5432. |
| MariaDB | Use a dedicated, empty database on MariaDB 11.4 or newer with InnoDB and utf8mb4. Grant table, index, trigger and data access for this database only, including ALTER for identity counters. Tested with MariaDB 11.4. Default port 3306. |

Provision the server and database first. Use a dedicated application user.
Do not enter a database administrator's login or a connection URL. The
database name may contain letters, numbers, underscores and internal hyphens.
Use a hostname reachable from every local app container. In Docker,
`localhost` usually points to the app container itself.

### Connection security

- The browser connection to the app and the app connection to the database are
  separate. Use HTTPS for the browser. The app defaults to TLS with certificate
  and hostname verification for the database connection.
- For an internal CA, mount its public CA bundle read-only in each local app
  container and set `DATABASE_CA_FILE` to the **container** path. Otherwise
  the system CA store is used. Enter a hostname or IP covered by the certificate.
- The optional `DATABASE_TRUSTED_HOSTS` setting accepts comma-separated, exact
  `host:port` pairs. An entry such as `fridge-db:5432` enables an explicit
  unencrypted choice only for that address. Use this only on an isolated
  network you control. Anyone able to observe that traffic could read the
  data. Leave it empty for TLS-only connections. Certificate failures never
  trigger an automatic downgrade.
- When adding a mount or environment setting, recreate the affected
  containers with the same data volume. Keep the key and network settings
  stable after a successful switch.

## Perform and verify a switch

1. Choose the destination. For a database server enter the host, optional
   port, database name, user and database password. Enter **your own
   administrator password** separately. Select **Check target**.
2. Check the addresses and preview counts. The preview expires after five
   minutes and is bound to the current session, account and source. A newer
   check replaces the previous one. No destination tables are created yet.
3. Tick the confirmation and select **Transfer data and switch** once.
   Existing connections are allowed to finish. New access waits or receives
   HTTP 503 with a retry hint. The final snapshot includes changes recorded
   between the preview and the start of the switch.
4. The app writes a private SQLite safety copy. It checks the schema, migration
   history, SQLite integrity, scanner trigger definitions, location totals
   and dated quantities, including dates needed for reversals. The native tables,
   indexes and triggers come from the app's own schema. Import does not
   replay scanner events or generate duplicate inventory changes.
5. The app compares every column in every application table using counts
   and SHA-256 digests of the ordered, typed rows. It checks ID counters
   and opens a new connection to the committed target. It tests writing,
   updating and deleting a temporary setting in a rolled-back transaction
   and verifies the data again. Only then does it publish the new selection
   atomically.
6. Reload **Settings → Database** to verify the active engine and the last
   successful transfer. The receipt shows the time in UTC, table count and
   row count. Download the pre-switch snapshot using your administrator
   password. Check recent bookings, location totals, best-before quantities
   and scanner reviews. Test one scan, then make a new ordinary backup.

A switch preserves accounts and password hashes, dates and reversals,
shopping lists, device tokens, saved drafts, reports, scanner IDs, pending
reviews, active sessions and event deduplication. Pairing files and scans still queued on
the Pi remain on the Pi. Its offline queue retries by event ID. Check
**Review scans** for events requiring a decision.

## Data, backups and recovery

- `DATABASE_PATH` remains the common anchor. With the default path,
  `/data/getraenke.db.storage/selection` contains the authenticated,
  encrypted selection. The separate `.storage.lock` file coordinates access
  and records that a selection is required. Keep these files together.
  Losing the key or the selection stops access to avoid reopening old data.
- The first SQLite file and retired server databases are left in place.
  They receive no subsequent bookings. Returning to a backend is a **new
  migration from the current database**. For a server, provide another
  empty database. Reconnecting to an old copy would lose later bookings.
- Protected `before-*.db` files in the private storage directory are independent
  of scheduled backup retention. The newest successful switch exposes its
  safety copy in the UI. Older safety copies and retired SQLite files consume
  disk space. Archive them securely after verifying current backups.
  Never delete the active file, selection or lock.
- Scheduled backups, manual backups and off-site exports use the active
  backend. These portable SQLite files contain sensitive application data,
  including password hashes and device secrets. They exclude the server
  connection profile. Restrict access and encrypt off-site storage.
  A **restore** replaces active data with a point-in-time copy after a
  pre-restore backup. It keeps the selected engine, ends browser and app
  logins, clears temporary scanner logins and modes, and renews the scanner
  context. Sign in with an account from the restored backup. The app must
  register for push again. This prevents a saved login from granting access
  to another person with the same numeric user ID.

For a separate export from the standard running web container, use a
private destination on the host. A successful export contains a SQLite
database even when the active server uses a different engine.

```bash
umask 077
file=$(mktemp ./fridge-backup.XXXXXXXX.db)
docker compose exec -T web python3 -m utils.storage.export > "$file" &&
  sqlite3 "$file" 'PRAGMA integrity_check'
```

Check for a successful exit and an `ok` result. The host command needs
the SQLite CLI. The optional `scripts/backup-to-pi.sh` uses that export from
`SMART_FRIDGE_CONTAINER` (default `smart-drink-fridge-web`). The legacy
`SMART_FRIDGE_DATABASE` file override is valid only before the first switch.

## If something goes wrong

- **Target occupied** – use a different empty database. The app never drops
  or merges an existing server database. An interrupted attempt can leave
  schema objects or copied rows in the unused destination. Keep it private.
- **Verification failed** – check storage, permissions, source schema,
  dates, text length, collation conflicts and the database logs. Unsupported
  values or a changed record stop activation. Resolve the cause and start a
  fresh check.
- **Connection failed** – check service DNS, port, credentials, permissions,
  certificate name and CA mounts from the local app containers. If a browser
  times out, reopen the page and check the active selection before retrying.
- **Active database unreachable** – restore connectivity, the correct key and
  the original selection. If the server is irrecoverable, stop all clients and
  preserve the original volume. Start the same application image with a new
  isolated data volume, the original secret and the latest verified portable
  backup at the configured SQLite path. Reconcile changes after the backup,
  review pending Pi events and verify inventory before reconnecting clients.
  A snapshot from before the switch cannot include later changes.
