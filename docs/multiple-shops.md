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
duplicate shops, or a `notify` tag that no notification target has. Once a shop names
tags in `notify`, a tag on a target that no shop names and that isn't a digest group
(`NOTIFY_DIGEST`) is logged as a warning – it is probably a typo, and it is ignored. A shop
that no target receives (every target has tags selecting other shops) is warned about as
well.

## Who receives what

A target's **routing tags** are those of its Apprise tags that some shop names in
`notify` – digest-group tags included.

- A target **without routing tags** receives the notifications of **all** shops: untagged
  targets, the console, and targets whose tags no shop names (e.g. a 1.8/1.9 digest group
  `family:daily` without `shops.yml` keeps working unchanged).
- A target **with routing tags** receives only the shops whose `notify` names one of them.
- [Digest groups](notifications.md#quiet-hours-and-recipient-digests) still set the
  cadence: a digest-group tag that a shop names in `notify` both selects the shop and
  makes the target a digest. A target can carry several tags, but at most one digest-group
  tag.

Example: the phone gets everything immediately, `family` a daily digest of `mabgraves`
only, `oma` a weekly digest of `another-shop` only.

```dotenv
NOTIFY_DIGEST=family:daily,oma:weekly
```

```yaml
# shops.yml
shops:
  - name: mabgraves
    notify: [family]
  - name: another-shop
    notify: [oma]
```

```yaml
# notify.yml
urls:
  - ntfys://ntfy.sh/my-phone-topic          # no tag: all shops, immediately
  - mailtos://you:app-password@gmail.com:
      - to: family@example.com
        tag: family                          # mabgraves only, daily digest
  - mailtos://you:app-password@gmail.com:
      - to: oma@example.com
        tag: oma                             # another-shop only, weekly digest
```

Messages name the shop of each item. A summary with items of several shops groups them by
shop (subject e.g. "5 new items in 2 shops"); with a single shop it looks as before. A shop
configured by ID only is called "the shop" when it is alone in a message and
"shop 12345678" next to others. `shop-notify test-notify` uses the shop's name only if
exactly one shop is configured, otherwise "the shop".

## Filters

The global filters (`NOTIFY_INCLUDE`, `NOTIFY_EXCLUDE`, …, `FILTER_CONFIG`) apply to all
shops. A shop's `filters` apply **in addition**: an item is notified only if it passes
both. They use exactly the syntax of [`filters.yml`](filters.md#setting-filters-in-filtersyml).
For example, with `NOTIFY_EXCLUDE=reserved` in `.env` and

```yaml
shops:
  - name: mabgraves
    filters:
      exclude:
        - keyword: gift card
        - regex: '\bcustom order\b'
      price:
        max: 150
```

only items of `mabgraves` that are neither reserved, gift cards nor custom orders and cost
at most 150 are notified; other shops only need to pass the global filter.

Every poll sends what is due for all shops (so that digests and summaries can combine
them), and first checks the waiting notifications of each shop against that shop's current
filters. Filters changed before a restart therefore also apply to notifications queued
earlier, whichever shop is polled first. The `filtered` count of a poll has only the items
of the polled shop; the others are logged and recorded as `filtered` events.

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
the first response) and estimates the requests of a round: one per 100 active listings of
each shop (at least one), as of its last poll. Looking up images and the state of missing
listings needs further requests, but only when something changed; if the last round made
more requests than estimated, their number is used instead. The interval is then

```text
interval = max(POLL_INTERVAL, requests per round × 86,400 s / (80 % of the daily limit))
```

so the polls use about 80 % of the quota at most; the rest is left for retries, lookups in
a single round and other tools. While less than 20 % of the quota is left
(the warning in the log), the interval is doubled. The interval is logged at startup and
whenever it changes noticeably. Three shops of up to 100 listings need 3 requests per
round, i.e. 864 per day at the default of 5 minutes, plus the lookups – well within 5,000.

The healthcheck allows for a longer interval: the poller writes the interval into the
heartbeat file, and `shop-notify healthcheck` counts as healthy up to twice that interval
plus a minute after the last successful poll of any shop.

`shop-notify run --once` polls each shop once and exits with 1 if any poll failed.

## Adding and removing shops

- **Adding a shop:** its first poll only records the items it has, like the
  [first run](../README.md#first-run) of a new installation (unless
  `NOTIFY_EXISTING_ON_FIRST_RUN=true`). Adding a shop never floods the targets with
  notifications – also if that poll is aborted, e.g. by a restart: the shop's next poll is
  its first run again, and polls of other shops don't send its items until then.
- **Removing a shop:** it is no longer polled; its listings and history stay in the
  database (the `shops` table marks it inactive). Notifications of it that were still
  queued stay queued but aren't sent while it isn't configured – a warning at startup
  says how many; they are sent if it is added again, to the targets that receive it
  then. The same applies to the shop of a
  1.x database when another shop is configured instead.
- **Adding it again:** its listings are known, so there is no first run; changes since
  the last poll are notified as usual (e.g. items that came back).

A database of version 1.x belongs to one shop; the upgrade assigns its listings and polls
to that shop. If it doesn't know its shop (it never ran 1.9.1 or later), its listings
belong to the only configured shop; with several shops, each listing is assigned when a
shop returns it, and its waiting notifications are held until then and then go through
that shop's filters and targets (that poll isn't a first run). A listing that none of the shops
returns – once each of them has had a complete poll since the listing was last seen, and
`FORGET_AFTER_HOURS` have passed – counts as gone, and its waiting notification is dropped.

Etsy listing IDs are unique across shops, so a listing that moves to another watched shop
is simply moved (logged); a notification still waiting for it goes to the targets of its
new shop (groups that got it already don't get it again).

## History

`shop-notify history` and `shop-notify history --polls` show the shop of each line once
more than one shop is in the database; each poll of a shop is recorded separately.
