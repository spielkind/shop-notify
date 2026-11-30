# Watching several shops

Since 2.0 one Shop Notify instance can watch any number of Etsy shops – with one
database, one Etsy app and one set of notification targets. Each shop can have its own
recipients and filters in addition to the global ones.

## Configuration

The simplest form: list the shops, comma-separated, in `.env`:

```dotenv
ETSY_SHOP_NAME=mabgraves,another-shop
# or by numeric ID, also both mixed
ETSY_SHOP_ID=5746079,12345678
```

A single name together with a single ID is one shop, as in version 1.x: the ID is
watched and the name is shown in the notifications.

For per-shop recipients and filters, copy [`shops.example.yml`](../shops.example.yml) to
`shops.yml` and set `SHOPS_CONFIG=shops.yml` (Docker: mount it, e.g.
`./shops.yml:/config/shops.yml:ro`, and set `SHOPS_CONFIG=/config/shops.yml`):

```yaml
shops:
  - name: mabgraves          # as in etsy.com/shop/<name>
    notify: [family]         # Apprise tags: these targets get this shop as well
    filters:                 # same rules as filters.yml, in addition to the global ones
      exclude:
        - keyword: gift card
      price:
        max: 150
  - id: 12345678             # by ID; "name" is optional and shown in notifications
    name: another-shop
```

Shops from `.env` and `shops.yml` are merged: a shop listed in both (same name or ID) is
the same shop and gets its settings from `shops.yml`. A shop listed twice is an error.
Shops configured by ID only are shown as "shop 12345678" unless `shops.yml` gives them a
`name`.

Everything is checked at startup, which stops with a clear message for invalid filters,
duplicate shops, or a `notify` tag that no notification target has. A tag on a target
that no shop names and that isn't a digest group (`NOTIFY_DIGEST`) is logged as a warning:
a target with only such tags receives nothing.

## Who receives what

- **Targets without tags** (and the console) receive the notifications of **all** shops,
  as before.
- A shop's `notify` tags **add** the targets carrying them: a **tagged target** receives
  only the shops whose `notify` names one of its tags.
- [Digest groups](notifications.md#quiet-hours-and-recipient-digests) keep working: a
  digest-group tag sets the cadence of a target and doesn't restrict the shops it
  receives. A target can have several tags for shops, but at most one digest-group tag.
  A shop can't name a digest group in `notify` (those targets receive all shops anyway).

Example `notify.yml` for the `shops.yml` above:

```yaml
urls:
  - ntfys://ntfy.sh/my-topic             # no tag: all shops
  - mailtos://you:app-password@gmail.com:
      - to: family@example.com
        tag: family                       # only mabgraves
  - ntfys://ntfy.sh/oma-topic:
      tag: oma                            # NOTIFY_DIGEST=oma:weekly: all shops, weekly
```

Messages name the shop of each item. A summary with items of several shops groups them by
shop (subject e.g. "5 new items in 2 shops"); with a single shop it looks as before.

## Filters

The global filters (`NOTIFY_INCLUDE`, `NOTIFY_EXCLUDE`, …, `FILTER_CONFIG`) apply to all
shops. A shop's `filters` apply **in addition**: an item is notified only if it passes
both. For example, a global `exclude: reserved` and a shop's `price: max: 150` notify only
items of that shop that aren't reserved and cost at most 150.

Test them with the shop's filters included:

```sh
shop-notify check-filters --shop mabgraves "Gift card for 25 EUR"
shop-notify check-filters --shop mabgraves --since 30d
```

## Requests and the poll interval

Each round polls every shop once, spread evenly over the interval (with two shops and
`POLL_INTERVAL=300`, one shop every 150 seconds) rather than in a burst.

Etsy limits the requests **per API key** – the limit differs per app (5,000 per day for a
new one) and is a sliding 24-hour window, see
[Etsy's rate limits](https://developers.etsy.com/documentation/essentials/rate-limits).
Shop Notify reads the limit from Etsy's response headers (`x-limit-per-day`; 5,000 until
the first response) and estimates the requests of a round from the last poll of each shop:
one per 100 active listings plus one for image and state lookups. The interval is then

```text
interval = max(POLL_INTERVAL, requests per round × 86,400 s / (80 % of the daily limit))
```

so the polls use at most 80 % of the quota. While less than 20 % of the quota is left
(the warning in the log), the interval is doubled. The interval is logged at startup and
whenever it changes noticeably. Three shops of up to 100 listings need 6 requests per
round, e.g. 1,728 per day at the default of 5 minutes – well within 5,000.

The healthcheck allows for a longer interval: the poller writes the interval into the
heartbeat file, and `shop-notify healthcheck` counts as healthy up to twice that interval
plus a minute after the last successful poll of any shop.

`shop-notify run --once` polls each shop once and exits with 1 if any poll failed.

## Adding and removing shops

- **Adding a shop:** its first poll only records the items it has, like the
  [first run](../README.md#first-run) of a new installation (unless
  `NOTIFY_EXISTING_ON_FIRST_RUN=true`). Adding a shop never floods the targets with
  notifications.
- **Removing a shop:** it is no longer polled; its listings and history stay in the
  database (the `shops` table marks it inactive).
- **Adding it again:** its listings are known, so there is no first run; changes since
  the last poll are notified as usual (e.g. items that came back).

A database of version 1.x belongs to one shop; the upgrade assigns its listings and polls
to that shop. Etsy listing IDs are unique across shops, so a listing that moves to another
watched shop is simply moved (logged).

## History

`shop-notify history` and `shop-notify history --polls` show the shop of each line once
more than one shop is in the database; each poll of a shop is recorded separately.
