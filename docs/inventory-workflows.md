# Inventory workflows

These workflows require server 1.16.0 or later. The central server
owns the inventory. A Raspberry Pi running the edge Compose project only
needs its scanner credentials, a connection and its persistent data volume.

## Where to start

| Task | Web page | When accounts are enabled |
| --- | --- | --- |
| See the next date or choose a booking location | Dashboard or product | Signed-in users |
| Review and filter best-before dates | `/mhd` | Signed-in users, changes by administrators |
| Choose the location of an app login | Account → My app devices | Owner of that login |
| Receive purchases | `/einstellungen/einkauf` | Administrators |
| Restock locations | `/einstellungen/nachfuellen` | Administrators |
| Count a location | `/einstellungen/inventur` | Administrators |
| Resolve scanner events | `/einstellungen/scans` | Administrators |
| Review movements or losses | `/journal` or `/journal?view=losses` | Administrators |
| Collect drinks for one person | `/checkout?basket=1` | Signed-in users when checkout is enabled |

With accounts disabled, users with access to the server can use the stock
management tools. Personal baskets and app logins require accounts.
Open **Actions** on the dashboard or **Settings** for the management links.

## Best-before dates

Enter the optional date when creating a drink with starting stock, stocking
several units on a product page, receiving a shopping-list entry or confirming
a previously unbooked delivery. A quick +1 or a physical scanner receipt
creates undated units. You can label those later.

For example, the fridge contains twelve bottles of water. Eight have one
date and four have another.

1. Open **Best-before date** and filter by fridge and product.
2. Expand **Quantities and dates** under **No date**. Enter 8 and the first
   date, then save.
3. Give the remaining four their own date. To correct part of a dated
   quantity, select the affected units and enter the new date. Clearing
   the field removes that date from the selected units. Both operations
   leave the stock count unchanged. The page confirms the quantity saved and
   keeps your filters, including **No date** when labelling existing stock.

Quantities sharing a product, location and date are combined. Dates use the
server's local calendar. The dashboard covers all active locations. Its
badges link to quantities past their date, due today through day 7 and due
in 8–30 days. The full view also shows later and undated stock. A date
passing never removes stock. Use **Record loss** on the exact row if you
discard units, and select the reason.

Withdrawals, transfers and negative count corrections use the earliest
date first, then undated units. A transfer carries those dates to the new
location. Positive count differences are undated. Cancelling a scanner
withdrawal restores the original dates. Cancelling a scanner receipt requires
enough undated units at its original location. If you have dated them since,
check what is actually there before clearing the corresponding dates.

## Locations, receipts and restocking

Choose **Booking location on this device** on the dashboard, product or
checkout page. The choice belongs to the browser, including across sign-outs
on a shared terminal. Choose the default again to follow the server setting.
A page showing a different booking location must be reloaded before booking.
A physical scanner always uses its assigned location for normal bookings.

The minimum and target on the product page apply to total stock. The
default location follows changes when both values still match the old
product settings. Custom pairs are preserved. Set individual thresholds
in **Settings → Locations and scanners**. If someone edits a product or
barcode while your form is open, reload it before saving again.

**Receive purchases** uses the shared mobile shopping list. Enter or select
the item, then choose the actual drink even if the shop supplied a substitute.
Choose one destination for the batch. Enter a unit price if known. A new
price contributes to the weighted average across the product's locations.
For several lines of one product, the server rounds the result once at the
end. A line with no price uses the unit price from before this receipt.
Keep the existing currency while the product is in stock. The optional date
applies only to the units received. Split deliveries with different dates
into separate confirmations.

Receiving 8 of 12 adds 8 to stock and leaves 4 open. A blank or zero quantity
skips that row. Ticking a box in the app by itself leaves stock unchanged.
**Checked, not yet received** lets you receive those items separately. All
selected lines are applied together. A changed quantity or checkbox state
requires a fresh review.

**Restock locations** needs two active locations. Choose the source and
destination, then **Show**. Suggestions fill the gap to the destination's
target, limited by available source stock. Enter amounts, apply suggestions,
use a keyboard scanner in the barcode field or connect a Pi at either end.
Check the quantities before confirming. A shortage highlights the affected
rows and prevents the entire transfer. The combined stock, purchase total
and personal consumption stay unchanged.

## Scanner modes and conflicts

One scanner can serve one temporary task at a time. Wait for the mode to
appear on a connected display before scanning. A mode change during a scan
can send it to review. After release or timeout the scanner resumes ordinary
bookings. Never keep scanning into an expired session.

| Mode | What a scan does | How it ends |
| --- | --- | --- |
| Stocktake | Adds the pack size to the count for the selected location. Enter zero explicitly for an empty shelf. Undo restores even an uncounted entry. | Release the scanner, cancel or complete the stocktake, or wait 30 minutes. Drafts last up to 24 hours. |
| Restock locations | Adds units to a proposed transfer. The normal barcode direction is ignored. | Confirm or discard the batch. The connected draft expires after 30 minutes. |
| Basket | Adds units for the person signed in to both web checkout and the scanner by NFC or PIN. | Confirm, discard, change user or wait for the scanner login to expire. |

An ordinary checkout tile still books one drink type directly. A basket
records all selected drinks together. The server rechecks the user, scanner,
location, quantities and available stock on confirmation. When editing a
draft by hand, load any newly indicated scans before confirming. Switching
the browser's location or signing out ends its scanner connections.

During a stocktake, other scanners and browser bookings can still change
stock. Confirmation rechecks every product, including transfers that were
later reversed. Only conflicting items lose their counts. Recount them
and review the updated draft. Start again if the product list or the
location itself has changed. A failed confirmation applies no corrections.

## Offline events and review

The Pi stores an event ID, capture time and the most recent server context
with a queued scan. New scans wait behind earlier pending events. An exact
retry returns its original result. Reusing an event ID for a different code
creates a review case and leaves stock unchanged. The clock on the Pi alone
cannot authorize an old booking. Previously
unprocessed events need review if the original person cannot be established,
the context is missing or stale, the scanner moved, its mode changed, the
barcode changed, the location was counted or the product was corrected.
With accounts off, unambiguous events still replay automatically.

Check **Review scans** against stock and movement history. An unknown EAN
links to the barcode form. Assigning the code leaves the original event
unbooked. Choose **Already accounted for** or **Discard**, or explicitly
confirm the product, location, direction, quantity and person for a missing
booking. Counts and temporary scanner inputs cannot be converted into
ordinary withdrawals here. Resolved cases retain the outcome and a link
to any resulting booking.

The Pi keeps damaged lines locally in `offline-<id>.review.jsonl`. Eligible
older rejections are forwarded one at a time and archived locally in
`offline-<id>.review.sent.jsonl` after acknowledgement. An unresolved local
count can therefore differ from the server's review count. Preserve both
the queue and the review files during troubleshooting.

One beep means the scan was accepted, including draft input. Two indicate
local queueing. Three indicate rejection. The optional Nextion shows a
short local result for four seconds, then returns to the current status.

## Movement history and losses

Filter by location, drink, person, scanner ID, type and inclusive calendar
dates. Both ends of a transfer match the location filter. The CSV export
uses the current filters across all pages, UTF-8 with a byte-order mark and
semicolon delimiters. A transfer has zero net change and zero consumption.
A cancelled removal and its reversal contribute no consumption.

Record a reason and an optional note on a negative correction. Losses group
breakage, spoilage, spills, damage and unexplained shortages by product,
location and currency. Older entries without a reason are labelled separately.
Missed bookings and other corrections remain in movement history. Values
include only units with a positive recorded price. Missing prices are counted
separately. Select **Booking history** next to a loss category to see the
individual corrections, including their notes. A loss leaves personal costs and the forecast's daily consumption
rate unchanged. Having fewer units left can bring the run-out date forward.

## Mobile API

Use the existing bearer token. Each token has its own optional location.
The web account page can label each active login and choose its location
even if a native client has no location selector. Native app interfaces
have separate release schedules.

| Method and path under `/api/mobile/v1` | Behaviour |
| --- | --- |
| `GET /location` | Returns the effective `location` and available `locations`. |
| `PUT /location` | Send `{"location_id":2}` to choose an active location, or `{"location_id":null}` to reset. |
| `GET /dashboard` | Product `bestand`, `location_stock`, minimum, target, next `best_before`, summary `units` and `low_stock` use the selected location. Product `total_stock` and summary `total_units` cover all locations. |
| `GET /best-before` | Returns the selected location's lots with date, quantity, stock and date status. Undated units have a null date. |
| `POST /book` | Send an `ean`. Optional `location_id` applies to this booking only. An incoming barcode may also include `best_before` in YYYY-MM-DD format. Reuse an `Idempotency-Key` on retries. |
| `POST /shopping-list/receive` | Admin only. Send an `Idempotency-Key` of 1–64 characters and up to 100 lines. Reuse the key only to retry the same confirmation. |

Example partial receipt for shopping-list item 17, using product 4 as the
actual purchase and an optional unit price in major currency units.

```json
{
  "location_id": 2,
  "lines": [
    {
      "item_id": 17,
      "product_id": 4,
      "expected": 12,
      "quantity": 8,
      "checked": false,
      "unit_price": "1.20",
      "currency": "EUR",
      "best_before": "2028-07-14"
    }
  ]
}
```

Use the current list quantity for `expected` and the checkbox state for
`checked` (defaults to false). A successful retry returns `duplicate: true`.
Reload the list after HTTP 409. Correct invalid values after HTTP 400.
Reuse a booking or receipt key only with the same input. A different barcode,
date, location or receipt under an already used key returns HTTP 409.
New shopping-list quantities must be whole numbers from 1 to 999.

Push preferences use JSON booleans. Signing out stops push delivery for
that app login. Registrations made before the server tracked the login are
paused on sign-out until the app registers them again.

## Upgrade and recovery

1. Save and verify a database backup. Finish or discard drafts. Let the
   scanner send pending events where possible. Retain the Pi data volume.
2. Upgrade the central server first. Database migrations 19–22 add indexes,
   date allocations, correction details, device preferences, scan state and
   the link between push registrations and app logins.
   Existing quantities stay undated until entered. Allow extra startup time
   for a long history.
3. Update scanner, NFC and display containers together on the Pi. Keep
   the server URL, scanner ID, credentials and volume. The Pi verifies the
   scanner ID once when loading an older automatic pairing. Configure the
   final URL directly, including HTTPS if used. Reopen browser pages. Check
   ordinary booking, a draft scan and the review queue with test stock.
4. After a restore, check stock and pending reviews again. The restore tool
   upgrades a working copy of a compatible backup, checks its migration
   history, columns, scan triggers, location totals and dated quantities (including the
   original dates for reversals), clears temporary scanner logins and modes,
   and renews the server context. The source backup stays intact. Sign back
   in on browsers and mobile devices and let the app register for push again.
   Earlier unconfirmed events require review against the restored inventory.
