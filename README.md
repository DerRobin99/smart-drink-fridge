# Smart Drink Fridge

[![Download on the App Store](https://img.shields.io/badge/Download_on_the-App_Store-0D96F6?logo=apple&logoColor=white)](https://apps.apple.com/app/smart-drink-fridge/id6799288886)
[![Latest Release](https://img.shields.io/github/v/release/DerRobin99/smart-drink-fridge?display_name=tag&sort=semver)](https://github.com/DerRobin99/smart-drink-fridge/releases/latest)
[![Docker Image](https://github.com/DerRobin99/smart-drink-fridge/actions/workflows/docker-publish.yml/badge.svg?branch=main)](https://github.com/DerRobin99/smart-drink-fridge/actions/workflows/docker-publish.yml)
[![App Tests](https://github.com/DerRobin99/smart-drink-fridge/actions/workflows/app-tests.yml/badge.svg?branch=main)](https://github.com/DerRobin99/smart-drink-fridge/actions/workflows/app-tests.yml)
[![Codecov](https://codecov.io/gh/DerRobin99/smart-drink-fridge/graph/badge.svg)](https://codecov.io/gh/DerRobin99/smart-drink-fridge)
[![License: MIT](https://img.shields.io/github/license/DerRobin99/smart-drink-fridge)](LICENSE)

Smart Drink Fridge is a self-hosted drink inventory system for Raspberry Pi and Docker. Scan a barcode when you take a bottle or can; stock, history, statistics and shopping lists update automatically.

## Try it in your browser

[**Open the live browser demo →**](https://fridge-demo.r-mueller.net/)

No installation or account required. Explore sample stock, book drinks and try a
guided stocktake. All visitors share synthetic data which resets hourly;
administration and external integrations are disabled. Do not enter personal data.

## Guided stocktake

Open **Settings → Stocktake**, choose a location, and enter the actual count for
each drink. The summary shows matches and differences; confirm to save all
corrections together. Other locations are unchanged. If products or stock change
while counting, the stocktake must be restarted to preserve concurrent bookings.

## Now on the App Store

The native **Smart Drink Fridge app for iPhone and Apple Watch is available now**.

[**Download Smart Drink Fridge on the App Store →**](https://apps.apple.com/app/smart-drink-fridge/id6799288886)

The app connects directly to your own Smart Drink Fridge server and includes inventory, quick bookings, camera barcode scanning, statistics, shopping lists, widgets, Live Activities, Dynamic Island and Apple Watch support. A built-in demo lets you explore it without a server.

## Android testers wanted

The Android app is available to participants in the Google Play closed test. See the test instructions for the current build and enrollment steps.

[**Android test signup, Play tester link and test instructions →**](docs/android-testing.md)

## Get started on your phone

1. Connect your phone to the same network as your Smart Drink Fridge server, or to your configured Tailscale network.
2. Open the **server address** in Safari or Chrome and sign in if accounts are enabled. You can start booking drinks in the browser right away.
3. Use your browser's **Add to Home Screen** or **Install app** option for quick access when offered. For the native iPhone app, enter that same server address. The built-in demo is useful if you do not have a server yet.

Use your server's HTTPS address for camera scanning in the browser and for access over Tailscale. If the phone cannot load the address, check that it is on a network that can reach the server.

## Correct a missed scan

Open the product, expand **Correct counted stock**, choose the fridge location and enter the actual number of drinks there. The correction creates its own history entry with the previous and new counts. Earlier bookings are preserved.

## What it does

- Tracks stock, transactions, prices and consumption statistics
- Supports multiple barcodes, package quantities and product lookup
- Scans with a Raspberry Pi camera or USB barcode scanner
- Manages multiple fridges, locations and remote scanner devices
- Offers optional users, PIN/password login and NFC identification
- Integrates with Home Assistant, Pushover and Tailscale
- Supports an optional Nextion status display
- Runs locally with Docker Compose and SQLite; no hosted account required
- Provides a responsive web app in 19 languages

## Screenshots

| Dashboard | Statistics | Mobile |
| --- | --- | --- |
| ![Dashboard](docs/images/dashboard.jpg) | ![Statistics](docs/images/statistics.jpg) | ![Mobile dashboard](docs/images/mobile-dashboard.jpg) |

## Quick start

Requirements: Docker with Docker Compose, a persistent host for the server, and a modern browser.

```bash
git clone https://github.com/DerRobin99/smart-drink-fridge.git
cd smart-drink-fridge
cp .env.example .env
```

Set strong values for `SECRET_KEY` and `STORNO_PASSWORT` in `.env`, then run `docker compose up -d`. Open `http://<server-ip>:5000` after the containers start.

Optional hardware services are enabled with Compose profiles:

```bash
# Camera or USB scanner
docker compose --profile scanner up -d

# Scanner, NFC reader and Nextion display
docker compose --profile scanner --profile nfc --profile display up -d
```

For USB-only setups, set `SCANNER_MODE=usb`. If the barcode reader is not recognized automatically, set `USB_SCANNER_DEVICE` to its stable Linux input path under `/dev/input/by-id`.

For upgrades, configuration, Raspberry Pi hardware, remote scanners, backups and troubleshooting, use the **[complete documentation in the Wiki](https://github.com/DerRobin99/smart-drink-fridge/wiki)**.

## Documentation

- **[Installation](https://github.com/DerRobin99/smart-drink-fridge/wiki/Installation)**
- **[Configuration](https://github.com/DerRobin99/smart-drink-fridge/wiki/Configuration)**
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

Contributions and translation corrections are welcome. See [CONTRIBUTING.md](CONTRIBUTING.md), open an [issue](https://github.com/DerRobin99/smart-drink-fridge/issues), or start a [discussion](https://github.com/DerRobin99/smart-drink-fridge/discussions).

## What's new in 1.14.0

- Guided location-specific stocktake with a review screen and atomic confirmation.
- Draft counts leave live stock unchanged; conflicts and duplicate submissions are protected.
- Isolated public browser demo with hourly sample-data resets.
- Android roadmap now reflects the ongoing Google Play closed test.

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

[MIT](LICENSE)

## Optional usage statistics

Usage reporting is off by default. Administrators may explicitly opt in under
Settings to share a weekly activity flag, server version and random installation
identifier with the maintainer. It never includes drinks or personal booking
details, and can be disabled at any time. See [the full data and retention
policy](docs/usage-statistics.md).

Additional interface translations may be machine-generated. Please report
incorrect or unnatural wording in the project's Issues or Discussions.
