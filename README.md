# Smart Drink Fridge

**English** · [Deutsch](README.de.md) · [Help translate](translations/README.md) · [Contributors](CONTRIBUTORS.md)

[![Download on the App Store](https://img.shields.io/badge/Download_on_the-App_Store-0D96F6?logo=apple&logoColor=white)](https://apps.apple.com/app/smart-drink-fridge/id6799288886)
[![Latest Release](https://img.shields.io/github/v/release/DerRobin99/smart-drink-fridge?display_name=tag&sort=semver)](https://github.com/DerRobin99/smart-drink-fridge/releases/latest)
[![Docker Image](https://github.com/DerRobin99/smart-drink-fridge/actions/workflows/docker-publish.yml/badge.svg?branch=main)](https://github.com/DerRobin99/smart-drink-fridge/actions/workflows/docker-publish.yml)
[![App Tests](https://github.com/DerRobin99/smart-drink-fridge/actions/workflows/app-tests.yml/badge.svg?branch=main)](https://github.com/DerRobin99/smart-drink-fridge/actions/workflows/app-tests.yml)
[![Codecov](https://codecov.io/gh/DerRobin99/smart-drink-fridge/graph/badge.svg)](https://codecov.io/gh/DerRobin99/smart-drink-fridge)
[![License: MIT](https://img.shields.io/github/license/DerRobin99/smart-drink-fridge)](LICENSE)

Smart Drink Fridge is a self-hosted drink inventory system for Raspberry Pi and Docker. Scan a barcode when you take a bottle or can. Stock, history, statistics and shopping lists update automatically.

[**Version 1.17.0**](https://github.com/DerRobin99/smart-drink-fridge/releases/tag/v1.17.0) · [Demo](https://fridge-demo.r-mueller.net/) · [Quick start](#quick-start) · [Screenshots](#screenshots) · [Upgrade guide](https://github.com/DerRobin99/smart-drink-fridge/wiki/Updates) · [Wiki](https://github.com/DerRobin99/smart-drink-fridge/wiki)

[![Dashboard with stock levels for the kitchen, best-before dates and quick bookings](docs/images/dashboard.jpg)](docs/images/dashboard.jpg)

## Try it in your browser

[**Open the live browser demo →**](https://fridge-demo.r-mueller.net/)

No installation or account required. Explore sample stock, book drinks and try a
guided stocktake. All visitors share synthetic data which resets hourly.
Administration and external integrations are disabled. Do not enter personal data.

## First pull request? Fix one phrase

Many translations started as AI drafts. If one of the 19 languages is your
native language, we'd love your help making the app sound natural.
[Choose your language](translations/README.md), try the demo and edit one
label on GitHub. You can open a pull request directly from your browser.
We [credit contributors](CONTRIBUTORS.md) with a link to each merged PR.

## Guided stocktake

Open **Settings → Stocktake**, choose a location and count each drink. Enter
zero for an empty shelf. Review the differences and confirm to save all
corrections together. Until then the counts stay in a draft.

You can connect a Raspberry Pi scanner to the count for 30 minutes.
A pack of six adds six to the draft, regardless of its usual booking direction.
You can undo the last scan. If another booking or transfer changes the count,
recount the highlighted products. A changed product list or location may
require a new draft.

Completed stocktakes are archived under Settings → Stocktake. Administrators can download a PDF with the location, completion time, user, previous and counted stock, and differences, or delete an archived report without deleting stock corrections. The PDF export requires the DejaVu Sans font (`fonts-dejavu-core` on Debian); it is included in the Docker image.

## Best-before dates and daily stock tasks

Open **Actions** on the dashboard or go to **Settings**. The
[inventory guide](docs/inventory-workflows.md) includes worked examples and API details.

- **Best-before dates** can be entered at receipt or assigned to existing
  stock. Track several dates for each drink at each location. Dashboard
  links show quantities past their date, due today through day 7, and due
  in 8–30 days. Passing a date never removes a drink.
- **Receive purchases** from the app shopping list with a destination,
  actual product, quantity, optional unit price and date. A partial receipt
  leaves the rest on the list.
- **Restock locations** moves several drinks from reserve in one confirmation.
  Choose quantities, use target-based suggestions or scan each pack.
- **Basket** collects several drinks for one checkout. Optionally connect
  the scanner after signing in there with the same account by NFC or PIN.
- **Review scans** shows unresolved barcodes and delayed scans with their
  original event, location when known and reason. Check the physical count
  before recording a missing booking.
- **Movement history** combines bookings, cancellations, corrections and
  transfers. Filter, export CSV or inspect loss quantities and costs by
  product, location, reason and currency.

## Database selection and migration

SQLite is the default. To change it, sign in over HTTPS as an administrator and open
**Settings → Database → Switch database**. Prepare an empty PostgreSQL or
MariaDB database, check the destination and confirm the transfer. The server
creates a private safety copy, checks every application table and activates
the new connection only after a successful read-back. Switching back to
SQLite creates a fresh file with the latest records.

Allow a maintenance pause. Keep the data volume and `SECRET_KEY`, including
when using a server database. The Raspberry Pi keeps its scanner connection.
Changing engines preserves logins. Restoring a backup ends browser and app
sessions, pauses push delivery and clears temporary scanner logins and modes.
See the [migration and recovery guide](docs/database-migration.md) before the
first switch.

## Now on the App Store

The native **Smart Drink Fridge app for iPhone and Apple Watch is available now**.

[**Download Smart Drink Fridge on the App Store →**](https://apps.apple.com/app/smart-drink-fridge/id6799288886)

The app connects directly to your own Smart Drink Fridge server and includes inventory, quick bookings, camera barcode scanning, statistics, shopping lists, widgets, Live Activities, Dynamic Island and Apple Watch support. A built-in demo lets you explore it without a server.

## Android testers wanted

Android distribution is documented separately through the Google Play closed test.
See the test guide for enrollment and build details. Server versioning is
independent of the Android app version.

[**Android test signup, Play tester link and test instructions →**](docs/android-testing.md)

## Get started on your phone

1. Connect your phone to the same network as your Smart Drink Fridge server, or to your configured Tailscale network.
2. Open the **server address** in Safari or Chrome and sign in if accounts are enabled. You can start booking drinks in the browser right away.
3. Use your browser's **Add to Home Screen** or **Install app** option for quick access when offered. For the native iPhone app, enter that same server address. The built-in demo is useful if you do not have a server yet.

Use your server's HTTPS address for camera scanning in the browser and for access over Tailscale. If the phone cannot load the address, check that it is on a network that can reach the server.

## Correct a missed scan

Open the product, expand **Correct counted stock**, choose the fridge location and enter the actual number of drinks there. The correction creates its own history entry with the previous and new counts. Earlier bookings are preserved.

## Keep fridge and reserve stock separate

The dashboard shows the total across locations and the count affected by
quick add and remove. Choose a booking location for each browser or app
login. Physical scanners keep their assigned locations.
When you move drinks from reserve stock to a fridge, record the move under
**Settings → Locations and scanners → Transfer stock**. A transfer changes both
location counts and keeps the overall total.

## What it does

- Tracks stock, transactions, prices and consumption statistics
- Estimates days of stock remaining and a run-out date for each drink
- Supports multiple barcodes, package quantities and product lookup
- Scans with a Raspberry Pi camera or USB barcode scanner
- Manages multiple fridges, locations and remote scanner devices
- Offers optional users, PIN/password login and NFC identification
- Integrates with Home Assistant, Pushover and Tailscale
- Supports an optional Nextion status display
- Runs with Docker Compose and a choice of SQLite, PostgreSQL or MariaDB
- Provides a responsive web app in 19 languages

## Screenshots

These screenshots show version 1.17.0 with sample inventory. Select any image to open it at full size.

**Best-before dates and database settings**

<p align="center">
  <a href="docs/images/best-before.jpg"><img width="49%" alt="Quantities and best-before dates by location" src="docs/images/best-before.jpg"></a>
  <a href="docs/images/database.jpg"><img width="49%" alt="Switching from SQLite to a database server with TLS" src="docs/images/database.jpg"></a>
</p>

**Consumption and restocking**

<p align="center">
  <a href="docs/images/statistics.jpg"><img width="49%" alt="Daily consumption over the last two weeks" src="docs/images/statistics.jpg"></a>
  <a href="docs/images/restock.jpg"><img width="49%" alt="Suggested quantities for restocking the kitchen" src="docs/images/restock.jpg"></a>
</p>

**Mobile dashboard, best-before dates and checkout**

<p align="center">
  <a href="docs/images/mobile-dashboard.jpg"><img width="32%" alt="Stock and dates on a phone" src="docs/images/mobile-dashboard.jpg"></a>
  <a href="docs/images/mobile-best-before.jpg"><img width="32%" alt="Filter dated stock on a phone" src="docs/images/mobile-best-before.jpg"></a>
  <a href="docs/images/mobile-checkout.jpg"><img width="32%" alt="Selecting two drinks for checkout" src="docs/images/mobile-checkout.jpg"></a>
</p>

[Product details](docs/images/product-details.jpg) · [Add a barcode](docs/images/add-barcode.jpg) · [Settings](docs/images/settings.jpg)

## Quick start

Use a host with persistent storage, Git, Docker with Docker Compose, and a modern browser.

```bash
git clone https://github.com/DerRobin99/smart-drink-fridge.git
cd smart-drink-fridge
cp .env.example .env
```

Set strong values for `SECRET_KEY` and `STORNO_PASSWORT` in `.env`, then run `docker compose up -d`. Open `http://<server-ip>:5000` after the containers start.

For hardware attached directly to the server, start the matching Compose profiles.

```bash
# Camera or USB scanner
docker compose --profile scanner up -d

# Scanner, NFC reader and Nextion display
docker compose --profile scanner --profile nfc --profile display up -d
```

For USB-only setups, set `SCANNER_MODE=usb`. If the barcode reader is not recognized automatically, set `USB_SCANNER_DEVICE` to its stable Linux input path under `/dev/input/by-id`.

### Server and scanner on separate hosts

Run the web service on the central host. On the Pi, use a separate checkout
and `.env`. Under **Settings → Locations and scanners**, create a scanner and
assign its location. On the Pi set `SCANNER_SERVER_URL` to the final server
URL, `SCANNER_ID` to the assigned ID and `SCANNER_TOKEN` to the one-time token.
Keep the same `EDGE_DATA_VOLUME` across updates. To start the scanner alone, run the following command on the Pi.

```bash
docker compose -f docker-compose.edge.yml up -d scanner
```

Add `nfc` and `display` to that command only if the corresponding hardware is
connected. The [scanner guide](https://github.com/DerRobin99/smart-drink-fridge/wiki/Multiple-fridges-and-remote-scanners)
also covers automatic pairing and offline operation.

### Upgrade an existing installation

Back up and verify the database, finish drafts and let pending scans reach the
server. Update the server first, then the Pi. Keep both data volumes, the
original `SECRET_KEY` and the pairing details. Update the Compose files and
translations alongside the images. Before switching databases, update every
service that opens the database directly. See the
[upgrade guide](https://github.com/DerRobin99/smart-drink-fridge/wiki/Updates).

## Documentation

- **[Installation](https://github.com/DerRobin99/smart-drink-fridge/wiki/Installation)**
- **[Configuration](https://github.com/DerRobin99/smart-drink-fridge/wiki/Configuration)**
- **[Database migration and recovery](docs/database-migration.md)**
- **[Inventory workflows and API examples](docs/inventory-workflows.md)**
- **[Best-before dates and stock movements](https://github.com/DerRobin99/smart-drink-fridge/wiki/Best-before-dates-and-stock-movements)**
- **[Scanner modes and review](https://github.com/DerRobin99/smart-drink-fridge/wiki/Scanner-modes-and-review)**
- **[Using the application](https://github.com/DerRobin99/smart-drink-fridge/wiki/Using-the-application)**
- **[iPhone and Apple Watch app](https://github.com/DerRobin99/smart-drink-fridge/wiki/iPhone-and-Apple-Watch-app)**
- **[Multiple fridges and remote scanners](https://github.com/DerRobin99/smart-drink-fridge/wiki/Multiple-fridges-and-remote-scanners)**
- **[Hardware and barcode scanners](https://github.com/DerRobin99/smart-drink-fridge/wiki/Hardware-and-barcode-scanners)**
- **[User accounts and NFC](https://github.com/DerRobin99/smart-drink-fridge/wiki/User-accounts-and-NFC)**
- **[Nextion display](https://github.com/DerRobin99/smart-drink-fridge/wiki/Nextion-display)**
- **[Integrations](https://github.com/DerRobin99/smart-drink-fridge/wiki/Integrations)**
- **[Backups and data](https://github.com/DerRobin99/smart-drink-fridge/wiki/Backups-and-data)**
- **[Security](https://github.com/DerRobin99/smart-drink-fridge/wiki/Security)**
- **[Troubleshooting](https://github.com/DerRobin99/smart-drink-fridge/wiki/Troubleshooting)**

## Project status

Smart Drink Fridge is actively maintained. Stable versions and release notes are published under [Releases](https://github.com/DerRobin99/smart-drink-fridge/releases); planned work is tracked in the [Roadmap](ROADMAP.md).

Please submit community changes through a [pull request](CONTRIBUTING.md).
Use [issues](https://github.com/DerRobin99/smart-drink-fridge/issues) for bug reports and [discussions](https://github.com/DerRobin99/smart-drink-fridge/discussions) for ideas.

## Highlights from 1.17.0

- **Settings → Language** now keeps the language selector in view and links
  directly to the selected translation on GitHub. All 19 languages have a
  [demo and an edit link](translations/README.md).
- The web interface serves Fira Sans locally. Stock counts and dates use
  equal-width digits. Long labels, barcode forms and tables fit smaller screens.
- Spanish stock and movement labels now use inventory terminology.
  Translation checks point to missing entries, duplicate keys and empty values.
- No database migration is needed from 1.16.0. If you mount a translations
  directory, merge the updated files with your local wording and reload the app.

## Highlights from 1.16.0

- Added an administrator-guided switch between SQLite, PostgreSQL and
  MariaDB with a safety copy, a verified transfer and portable backups.
- A backup restore ends old browser, app and scanner logins. A database
  switch preserves logins. Push registrations now follow the app login.
- Fixed a rounding error that could add a day to the existing consumption forecast.
- Added best-before tracking by quantity and location, including existing
  stock, partial receipts, transfers and scanner reversals.
- Added per-device booking locations, multi-product checkout, restocking
  rounds and shopping-list receipts. The mobile dashboard reports the
  selected location's units and separate totals across all locations.
- Added movement history, loss reasons and filtered CSV exports.
- Added a scanner-assisted stocktake, selective recounts and temporary
  scanner modes for restocking and checkout.
- Added web review of unresolved events, short Nextion messages and separate
  sound patterns for accepted, queued and rejected scans.
- Remote scanners retain the event ID across retries and check for relevant
  changes since the last confirmed server state. Slow retries let new scans
  join the queue. Damaged lines stay on the Pi for inspection.
- Reduced database writes during stocktake and indexed movement history.
- Kept custom location thresholds when editing products. Barcode forms
  support special characters and reject invalid pack sizes and stale edits.
- Matched the Home Assistant list API to the selected location scope.
  Settings keep the saved token out of the browser and encrypt it on save.
- Fixed duplicate list updates, receipt rounding and conflicting booking
  retries. Remote scanners preserve the order of pending scans after an outage.
- Separated backup actions from saving settings. Restore checks include
  location totals, scanner triggers and the dates needed for reversals.

The server applies migrations 19–22 on first startup when upgrading from
1.15.2. Existing stock starts without dates. Review the
[upgrade notes](docs/inventory-workflows.md#upgrade-and-recovery) before updating.

## Highlights from 1.15.x

- Archived stocktakes with downloadable PDF reports.
- Fixed product redirects, Docker updater compatibility and log decoding.

## Highlights from 1.14.0

- **Guided stocktake** walks through the drinks at one location, compares counted
  and recorded stock, and saves corrections together. Conflicting bookings,
  corrections and transfers prompt a recount.
- **Browser demo** uses shared sample data with hourly resets. Try bookings and
  stocktake without installing a server.
- **Stock and history** clearly show the dashboard's booking location, log manual
  location corrections, and keep earlier bookings linked when barcodes move.
- **Home Assistant** refreshes the shopping list after location changes and
  cleans up old managed entries when the list switches between shared and
  location-specific mode.
- **Web and mobile fixes** include session-bound protection for browser writes,
  first-run form validation, stricter mobile shopping-list input and more robust
  personal statistics for imported timestamps.
- **Performance** improves on larger booking histories through grouped
  statistics queries and a booking-time index. Page rendering opens fewer
  database connections, and remote scanners can reuse HTTP connections.

Save a database backup before upgrading. Finish or discard any open stocktake
drafts before the upgrade and reload open browser tabs afterwards. See the
[update guide](https://github.com/DerRobin99/smart-drink-fridge/wiki/Updates).

## Highlights from 1.12.0

- Adds location-specific counted-stock corrections with a separate history entry and a smartphone quick start.
- Makes database migrations transactional, verifies backup snapshots, and excludes live and unrelated databases from backup rotation.
- Uses location records as the stock source and records pre-upgrade discrepancies in `inventory_migration_discrepancies` for review.
- Improves scanner session isolation, offline booking review, Nextion PIN entry and scanner recovery.
- Supports idempotent mobile bookings when a client supplies a stable event ID or `Idempotency-Key`.
- Improves Home Assistant sensor polling, HTTPS setup, Docker build isolation and updater project scoping.

See the [update guide](https://github.com/DerRobin99/smart-drink-fridge/wiki/Updates) for pinned installations and [releases](https://github.com/DerRobin99/smart-drink-fridge/releases) for the full history.

## Support

Smart Drink Fridge is free and open source. If the project is useful to you,
you can voluntarily support its continued development through PayPal or one of
the cryptocurrencies below. Contributions do not create an entitlement to
support, features or preferential treatment.

### PayPal

[paypal.me/DerRobin99](https://paypal.me/DerRobin99)

### Bitcoin (BTC)

`bc1qvmjpzz2h4wvl3z567d38p9jf2wuw3l5jegnyd9`

### Ethereum (ETH)

`0xa65cCd30AD34c2CD312de2f34409474b82b60Aab`

### Solana (SOL)

`81cWeiuwBcqSX33m83ELqxdqDbeBcke6o2MNCxeSND8p`

Code contributions, bug reports and feature suggestions are equally welcome.

## Security

Run the service on a trusted private network or behind authenticated private access such as Tailscale. Do not expose the Flask service directly to the public internet. See [SECURITY.md](SECURITY.md) and the [Wiki security guide](https://github.com/DerRobin99/smart-drink-fridge/wiki/Security).

## License

The application uses the [MIT license](LICENSE). The bundled Fira Sans fonts
use the [SIL Open Font License 1.1](static/fonts/fira-sans/OFL.txt).

## Optional usage statistics

Usage reporting is off by default. Administrators may explicitly opt in under
Settings to share a weekly activity flag, server version and random installation
identifier with the maintainer. It never includes drinks or personal booking
details, and can be disabled at any time. See [the full data and retention
policy](docs/usage-statistics.md).
