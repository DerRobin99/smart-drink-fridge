# Roadmap

## Available

- Native iPhone and Apple Watch companion app.
- A separate Google Play closed-test track for the Android companion app. See
  the [Android test guide](docs/android-testing.md) for documented enrollment.
- Separate stock counts per location, manual counted-stock corrections and
  explicit transfers for moving drinks between reserve storage and a fridge.
- Optional weekly installation reports, disabled by default.

## Included in [server 1.17.0](https://github.com/DerRobin99/smart-drink-fridge/releases/tag/v1.17.0)

- Open the current language file on GitHub from Settings. The
  [translation guide](translations/README.md) pairs every language with a
  live demo and an edit link. Check translation files before building Docker.
- Use locally served Fira Sans, align stock and date digits and adapt long
  labels, barcode fields and wide tables to phone and tablet screens.
- Correct Spanish inventory terms and [credit community contributors](CONTRIBUTORS.md)
  with links to their merged pull requests.

## Included in [server 1.16.0](https://github.com/DerRobin99/smart-drink-fridge/releases/tag/v1.16.0)

- Switch between SQLite, PostgreSQL and MariaDB from the admin settings.
  Create a safety copy, verify all application data and retain the prior
  database. Use portable SQLite backups with every backend.
  See [database migration and recovery](docs/database-migration.md).
- Track best-before dates for individual quantities per location, including
  stock already on the shelf. Highlight upcoming dates and keep dated
  quantities consistent through transfers, corrections and cancellations.
- Check delayed scans against confirmed scanner, barcode and count changes.
  Review unresolved events in the browser. Show the latest scan outcome on
  Nextion and distinguish success, queueing and rejection by sound.
- Use one scanner for a stocktake draft, undo the last scan and recount
  only the affected products after a concurrent stock change.
- Choose a booking location per browser or app login. Receive partial
  purchases and substitutions from the shared app shopping list.
- Refill several products together, with target-based suggestions and
  optional scanner input. Collect a mixed checkout basket after NFC or PIN.
- Filter and export movement history, including transfers. Record reasons
  for negative corrections and report loss quantities, costs and missing
  prices separately by location, product and currency.
- Correct rounding of whole days in the existing consumption forecast,
  reduce stocktake database writes and speed up history queries.
- Protect custom stock thresholds, reject stale product and barcode forms,
  and round each product's purchase price once per receipt.
- Keep the Home Assistant list API in sync with location settings, serialize
  concurrent updates and keep stored credentials out of the settings form.
- Preserve queued scan order, detect conflicting retries and end old logins
  after a restore. Bind push registrations to the corresponding app login.

The [inventory guide](docs/inventory-workflows.md) covers the stock and scanner changes.
Native app releases are managed separately.

## Included in server 1.15.x

- Stocktake report archive with PDF downloads and independent report deletion.
- Product redirect fixes and improved Docker updater compatibility and logging.

## Included in server 1.14.0

- Guided stocktake with a review screen, corrections saved together and
  conflict detection for bookings, manual corrections and stock transfers.
- A public browser demo with isolated sample data and hourly resets.
- Clearer location stock on the dashboard and more reliable booking history
  when a barcode is moved or removed.
- Home Assistant list reconciliation, browser request protection, faster
  statistics and improved setup and mobile input validation.

## Community review

Native speakers can [review one label in their language](translations/README.md)
or translate missing explanations of optional usage statistics. Even one
correction is welcome as a pull request.

## Planned work

- Public Android distribution depends on completing
  the required Google Play closed test and obtaining Google's approval. See the
  [Android test guide](docs/android-testing.md) for the documented status.

Priorities may change with feedback. Published versions are listed under
[Releases](https://github.com/DerRobin99/smart-drink-fridge/releases).
