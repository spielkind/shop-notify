# Read-only API

`shop-notify api` serves the recorded history as JSON: the watched shops, the polls, the events of all listings, the listings with their state and images, a single listing with its history, and the state of the notification queue. It's meant for tools that show the history – like the [web UI](web-ui.md) – and works as an alternative to `shop-notify history`.

- **Read-only:** the API runs as its own process next to the poller and opens the database read-only for every request. It never changes the database, and only `GET` requests are answered.
- **No credentials:** it only needs the database – not the Etsy API key or the notification targets.
- **Disabled by default:** it only runs when started explicitly.

> [!IMPORTANT]
> The API has no authentication. Only make it reachable from the same machine or a private network – for example other containers – and put a reverse proxy with authentication in front of it if it has to be reached from elsewhere.

## Running

With Docker Compose, the `api` service of [`compose.yaml`](../compose.yaml) is started with the `api` profile – and with the [web UI](web-ui.md), which uses it. It uses the same image and `./data` directory as the poller, gets no `.env`, publishes no port and runs hardened like the poller. It is only attached to the internal network `backend`, without internet access, so only the web UI and other containers on that network reach it:

```sh
docker compose --profile api up -d
docker compose exec api python -c "import urllib.request as u; print(u.urlopen('http://127.0.0.1:8080/api/health').read().decode())"
```

Docker can't publish ports of a container that is only on an internal network; to use the API from the host, run `shop-notify api` locally (below) or add your container to the `backend` network.

Without Docker:

```sh
shop-notify api   # http://127.0.0.1:8080/api/
```

| Variable | Default | Meaning |
|---|---|---|
| `DB_PATH` | `shop-notify.db` | The poller's database |
| `API_HOST` | `127.0.0.1` | Address to listen on; `0.0.0.0` inside a container |
| `API_PORT` | `8080` | Port to listen on |
| `LOG_LEVEL` | `INFO` | `DEBUG` also logs every request |

The API can be started before the poller: until the database exists (or while it's being upgraded to a new schema version), it answers with `503`.

## Endpoints

All responses are JSON. Times are UTC in ISO 8601 (`2026-10-26T11:54:15Z`); a `since` parameter needs a time zone, e.g. `Z` (write `+01:00` as `%2B01:00` in a URL).

### `GET /api/health`

Whether the database can be read, the last poll of the watched shops and the state of each of them:

```json
{"status": "ok", "version": "2.0.2", "schema_version": 6,
 "last_poll": {"id": 4711, "time": "2026-10-26T11:54:15Z", "reported": 124, "received": 124,
               "complete": true, "new": 0, "back": 0, "missing": 0, "gone": 0, "filtered": 0,
               "restocked": 0, "sold_out": 0, "error": null,
               "shop_id": 5746079, "shop_name": "mabgraves",
               "interval": 300, "quota_limit": 5000, "quota_remaining": 4211},
 "interval": 300,
 "quota": {"limit": 5000, "remaining": 4211, "time": "2026-10-26T11:54:15Z"},
 "shops": [{"shop_id": 5746079, "name": "mabgraves", "last_poll": "2026-10-26T11:54:15Z",
            "last_success": "2026-10-26T11:54:15Z", "error": null, "interval": 300,
            "stale": false}],
 "error": null}
```

- `interval` is the effective poll interval in seconds (at least `POLL_INTERVAL`, longer to stay within Etsy's request limit, see [several shops](multiple-shops.md#requests-and-the-poll-interval)) and `quota` Etsy's daily request limit and what was left of it – both as recorded with the last poll, `null` for polls of versions before 2.0 (or if Etsy didn't report the quota).
- `shops` has the watched shops: the time of their last poll, of their last successful one (Etsy returned the listings and they were stored; a failure after that, e.g. of a notification, doesn't count here), the `error` of the last poll if it failed, and the interval recorded with it. `stale` is `true` if there was no successful poll for more than twice that interval plus a minute – the same allowance as the poller's healthcheck – and `null` if it can't be told yet (the shop wasn't polled since 2.0). The API computes it from the polls in the database, as it can't rely on seeing the poller's heartbeat file.

`503` with `"status": "unavailable"` (`last_poll`, `interval` and `quota` `null`, `shops` empty) and the reason in `error` if the database doesn't exist yet or has a schema version this version can't read.

### `GET /api/shops`

The watched shops, by ID:

```json
{"shops": [{"shop_id": 5746079, "name": "mabgraves", "active": true,
            "config": {"notify": ["family"], "filters": ["exclude keyword 'gift card'", "price <= 150"]},
            "last_poll": {"id": 4711, "time": "2026-10-26T11:54:15Z", …},
            "last_success": "2026-10-26T11:54:15Z",
            "counts": {"listed": 125, "missing": 0, "sold_out": 3, "gone": 2},
            "pending": 0}]}
```

`name` is `null` for a shop configured by ID only. `config` summarizes the shop's own settings from `shops.yml` – the Apprise tags in `notify` and its filters, which apply in addition to the global ones – never URLs or credentials. `last_poll` is like an item of `/api/polls` (`null` if not polled yet), `last_success` as in `/api/health`. `pending` is the number of its listings with a notification waiting.

| Parameter | Meaning |
|---|---|
| `all` | `1` (or `true`): also the shops watched before (`"active": false`, after the watched ones); their data is kept, and their notifications are held until they are watched again |

### `GET /api/queue`

The notifications waiting to be delivered, per delivery group – without the targets, whose identities are never exposed:

```json
{"groups": [{"name": "immediate", "cadence": "immediate", "next_digest": null,
             "queued": 2, "listings": 2, "failed": 1, "last_failure": "2026-10-26T11:54:16Z",
             "held": 0, "next_due": "2026-10-26T11:54:15Z"},
            {"name": "family", "cadence": "daily", "next_digest": "2026-10-27T07:00:00Z",
             "queued": 3, "listings": 3, "failed": 0, "last_failure": null,
             "held": 1, "next_due": "2026-10-27T07:00:00Z"}],
 "waiting": 0}
```

- `name` is the [digest group](notifications.md#quiet-hours-and-recipient-digests) (`immediate` for targets without one), `cadence` `immediate`, `daily` or `weekly`, `next_digest` its next digest slot.
- `queued` counts the queued deliveries – one per listing and target – and `listings` the listings among them.
- `failed`: deliveries that failed at least once and are retried, 1 minute after the first failure and then after twice as long each time, up to 1 hour; `last_failure` is the time of the latest failure. A newer notice for the same listing and target keeps the count and the delay; it ends with a successful delivery.
- `held`: deliveries that wait for their shop – of a shop no longer watched or whose first run was aborted and isn't repeated yet, or (with several shops) of a listing of 1.x data not assigned to a shop yet; they aren't counted in `next_due`.
- `next_due`: from when the earliest of the other deliveries is due, including the delay of a retry – it is sent with the next poll from then on (a time in the past: waiting for the next poll, or during quiet hours for their end); `null` if there is none.
- `waiting` counts listings with a notification waiting but not queued for any target: no target configured (yet), or queued by the next poll.

### `GET /api/polls`

The polls of the last `POLL_HISTORY_DAYS`, newest first: `{"polls": [...], "next": 4690}`. Each poll is like `last_poll` of `/api/health`.

| Parameter | Meaning |
|---|---|
| `shop` | Only polls of this shop (ID), also of a shop no longer watched – see [Shops](#shops) |
| `since` | Only polls from this time on |
| `limit` | Polls per page, 1–500 (default 100) |
| `before` | Continue after this poll ID – the `next` of the previous page; `400` (`unknown cursor`) if there is no such poll (anymore) |

### `GET /api/events`

The [events](events.md) of all listings, newest first: `{"events": [...], "next": 812}`. Each event has its `id`, `listing_id`, `time`, `event`, `details`, the current `title` of the listing, and its `shop_id` and `shop_name`.

| Parameter | Meaning |
|---|---|
| `event` | Only these events, comma-separated, e.g. `sold_out,restocked` |
| `q` | Only listings whose title contains this text (ignoring the case of ASCII letters) |
| `listing_id` | Only this listing |
| `shop`, `since`, `limit`, `before` | As for `/api/polls`; `before` is an event ID |

### `GET /api/listings`

The listings, in the order `sort`, with the number of listings per status: `{"listings": [...], "counts": {"listed": 125, "missing": 0, "sold_out": 3, "gone": 2}, "next": 1550875589}`. Each listing is like `listing` below. The `counts` are those of the selected shops (`shop`), whatever the other filters.

| Parameter | Meaning |
|---|---|
| `status` | `listed` (in the shop, the default), `missing`, `sold_out`, `gone` or `all` |
| `q` | Only listings whose title contains this text (ignoring the case of ASCII letters) |
| `sort` | `newest` (first seen, the default), `oldest`, `price_asc`, `price_desc`, `title`, `changed` (last changed on Etsy) or `stock` (most in stock); ties are broken by the listing ID, listings without a price or quantity come last |
| `shop` | As for `/api/polls` |
| `limit`, `before` | As for `/api/polls`; `before` is a listing ID and only works with `sort=newest` (`400` otherwise, or if the listing is unknown) – for the other orders, ask for up to 500 at once |

### `GET /api/listings/{id}`

A listing with its latest state and its events, newest first – the most recent 500 (like the largest page of `/api/events`; use `/api/events?listing_id=…` to page through more):

```json
{"listing": {"listing": {"listing_id": 1550875589, "title": "…", "url": "…", "price": {"amount": 2500, "divisor": 100, "currency_code": "EUR"}, …},
             "status": "sold_out", "first_seen": "…", "last_seen": "…",
             "missing_since": "…", "gone_since": null, "sold_out_since": "…",
             "notified": "…", "filtered": false, "pending": null,
             "image_url": "https://i.etsystatic.com/…/il_570xN….jpg",
             "thumbnail_url": "https://i.etsystatic.com/…/il_170x135….jpg",
             "shop_id": 5746079, "shop_name": "mabgraves"},
 "events": [...],
 "prices": [{"time": "2026-10-01T09:00:00Z", "price": {"amount": 2999, "divisor": 100, "currency_code": "EUR"}},
            {"time": "2026-10-20T10:00:00Z", "price": {"amount": 2500, "divisor": 100, "currency_code": "EUR"}}]}
```

`status` is `listed`, `missing`, `sold_out` or `gone`. `image_url` (570 pixels wide) and `thumbnail_url` (170 × 135) are the main image on Etsy's servers – `null` until the poller has looked it up, or if the listing has none. `notified` is when the listing was last notified – or filtered out, if `filtered` is set. `pending` is the event of a notification waiting to be sent. `shop_id` and `shop_name` are `null` for a listing of 1.x data not assigned to a shop yet (`shop_name` also for a shop configured by ID only).

`prices` is the price history, oldest first, for a chart: the price when the listing was first seen, then one entry per change (from the `price_changed` events, all of them – not only the most recent 500 events), each valid until the next; the last one is the current price. `price` is `null` while the listing had none. `404` if the listing is unknown.

### Shops

Listings, events and polls are by default those of the **watched** shops – plus those of 1.x data not assigned to a shop yet (with a single shop, all data is assigned to it at start; with several, a listing is assigned once a poll finds it in one of them). Data of shops watched before is kept but left out; `shop=ID` returns the data of any one shop, also of one no longer watched. An unknown shop ID gives empty results; a `shop` that isn't a positive integer is a `400`.

### Paging

`next` is `null` on the last page. To get the following page, repeat the request with `before` set to `next` and the same filters (for `/api/listings` only in the order `newest`):

```sh
curl 'http://127.0.0.1:8080/api/events?event=sold_out&limit=50'
curl 'http://127.0.0.1:8080/api/events?event=sold_out&limit=50&before=812'
```

### Errors

| Status | When |
|---|---|
| `400` | Invalid, unknown or repeated parameter |
| `404` | Unknown endpoint or listing |
| `405` | Any method but `GET` |
| `503` | Database missing, being upgraded or of another schema version |
| `500` | Unexpected error – the details are logged, not returned |

The body is always `{"error": "…"}`, except for `/api/health`.

## Compatibility

Version 2.0 only adds fields and endpoints: clients of 1.x keep working. Their `/api/listings`, `/api/events` and `/api/polls` only no longer include shops no longer watched.

## Response schema

[`api.schema.json`](schema/api.schema.json) is the JSON schema of all responses, e.g. to generate types for a client. A test makes sure it matches the code; after changing a response, update it with:

```sh
uv run python -m shop_notify.api > docs/schema/api.schema.json
```
