# Roadmap

## Available

- Native iPhone and Apple Watch companion app.
- A separate Google Play closed-test track for the Android companion app. See
  the [Android test guide](docs/android-testing.md) for documented enrollment.
- Separate stock counts per location, manual counted-stock corrections and
  explicit transfers for moving drinks between reserve storage and a fridge.
- Optional weekly installation reports, disabled by default.

## Included in server 1.14.0

- Guided stocktake with a review screen, corrections saved together and
  conflict detection for bookings, manual corrections and stock transfers.
- A public browser demo with isolated sample data and hourly resets.
- Clearer location stock on the dashboard and more reliable booking history
  when a barcode is moved or removed.
- Home Assistant list reconciliation, browser request protection, faster
  statistics and improved setup and mobile input validation.

## Next release gates

- Public Android distribution is a separate release. It depends on completing
  the required Google Play closed test and obtaining Google's approval. See the
  [Android test guide](docs/android-testing.md) for the documented status.

## Under consideration

- Refill suggestions for each fridge based on its target stock and the drinks
  actually available in reserve. Buying drinks for reserve and moving them to
  the fridge remain separate steps.

Priorities may change with feedback. Published versions are listed under
[Releases](https://github.com/DerRobin99/smart-drink-fridge/releases).
