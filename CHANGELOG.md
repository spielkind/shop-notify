# Changelog

All notable changes to this project are documented in this file.
The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and the project follows [Semantic Versioning](https://semver.org/spec/v2.0.0.html).
Python package versions use the equivalent [PEP 440](https://peps.python.org/pep-0440/)
notation (e.g. `1.0.0rc1` for `1.0.0-rc.1`).

## [Unreleased]

## [2.0.2] - 2026-12-28

### Fixed
- One message per item: if a service rejected one of them, all items were sent again with
  every poll. Now only the rejected ones are retried
- A first run that was aborted (e.g. by a restart) before its items were recorded notified
  all of them with the next poll, or with the poll of another shop. It is now repeated as
  a first run
- With several shops, notifications queued before a restart with changed filters could be
  sent unfiltered by the poll of another shop
- A heartbeat file that can't be written (e.g. disk full) no longer ends the poller
- Polls that failed with an unexpected error are recorded as failed; those before the
  delivery were missing from the poll history

### Changed
- Failed deliveries are retried after 1 minute, then after twice as long each time, up to
  1 hour, instead of with every poll; new items for the same target don't wait. A poll
  with nothing to try because of this counts as successful, `/api/queue` still shows the
  failure, and its `next_due` includes the delay
- The automatic poll interval counts image and state lookups only as far as the last round
  needed them, instead of one per shop and poll: up to half as long with many small shops

### Internal
- Web UI: the `minimatch` override is gone, eslint and typescript-eslint need version 11
  themselves
- pre-commit: `typos` only reports, it no longer changes files

## [2.0.1] - 2026-12-18

### Security
- Web UI image with Node.js 26.15.1: a crafted JSON document could corrupt memory in
  `JSON.parse()` (CVE-2026-143945, critical)
- Both images with Debian's fixed glibc (`2.41-12+deb13u6`) and OpenSSL (`3.5.10`)
- Web UI build tools: `semver` 7.8.6 (GHSA-rfgr-cjwv-66j6)

### Internal
- Docker workflow: no `grep -q` at the end of a pipe (ShellCheck SC2337)

## [2.0.0] - 2026-11-30

Watch several shops in one instance (#7), with a reworked web UI. Existing single-shop
installations keep working without changes: `.env`, `notify.yml` and `filters.yml` stay
as they are.

### Upgrading from 1.x
- The database is upgraded to schema 6 at the first start (backup `<DB_PATH>.bak-v5`);
  1.x can't read it anymore – to go back, restore the backup (docs/backup.md)
- Update the poller, API and UI containers together (`docker compose pull && docker
  compose up -d`)

### Added
- Several shops in one instance: `ETSY_SHOP_NAME` and `ETSY_SHOP_ID` accept
  comma-separated lists; `SHOPS_CONFIG` points to a `shops.yml` (see
  `shops.example.yml`) with per-shop recipients (`notify`: Apprise tags) and filters that
  apply in addition to the global ones (docs/multiple-shops.md)
- Targets whose tags no shop names (or without tags) receive all shops; a target with a
  tag named in a shop's `notify` only the shops naming one of its tags. Digest-group tags
  can be named too (e.g. `family` gets a daily digest of one shop only); without
  `shops.yml`, digest groups work as before. Invalid shop settings and unknown tags stop
  the start; target tags ignored by the routing are warned about
- Notifications name the shop of each item; summaries of several shops are grouped by
  shop ("5 new items in 2 shops")
- The poll interval is lengthened automatically to keep the polls of all shops within
  80 % of the daily request limit Etsy reports for the API key; the polls are spread over
  the interval. The healthcheck allows for the longer interval
- `shop-notify check-filters --shop NAME_OR_ID`; `history` shows the shop of each line
  when there are several
- API: `/api/shops` (the shops with their last poll, listing counts and settings
  summary; `?all=1` includes those no longer watched) and `/api/queue` (queued, failed
  and held deliveries per delivery group, never the targets themselves)
- API: `shop=` for `/api/listings`, `/api/events` and `/api/polls`; every listing, event
  and poll has `shop_id` and `shop_name`, polls also the effective poll interval and
  Etsy's request quota
- API: `/api/health` adds `shops` (per watched shop its last (successful) poll, error,
  interval and whether it is `stale`), `interval` and `quota`; `/api/listings/{id}` adds
  the price history (`prices`)
- Web UI: with several shops, a shop selection ("All shops" or one shop, kept as
  `?shop=` across the pages); listings, events and polls name the shop of each item
- Web UI: the overview has a card per shop – last (successful) poll, a warning when the
  shop wasn't polled successfully for a while, last error, listings, new listings of the
  last 7 days, notifications waiting, effective poll interval, Etsy's requests left and
  the shop's own recipient tags and filters
- Web UI: a notifications page with the queue per delivery group (queued, failed, held,
  next digest and next due), never the recipients
- Web UI: a price history chart on the page of a listing (without scripts, also as a
  table for screen readers); the shop of the listing
- Web UI: events grouped by day (Today, Yesterday, date) and filtered by shop
- Web UI: German translation (`UI_LANGUAGE=de`)
- Web UI: on small screens the navigation folds into a menu and tables become cards
  (still without scripts); long titles wrap

### Changed
- Database schema 6 (backup `<DB_PATH>.bak-v5`; moving back to 1.x needs it): a `shops`
  table, and `shop_id` in `listings` and `polls`. Existing data is assigned to the shop
  the database belonged to. Polls record the effective interval and Etsy's request quota,
  queued deliveries their failed attempts
- API: listings, events and polls are those of the watched shops (and of 1.x data not
  assigned to a shop yet) unless `shop=` asks for a shop no longer watched; the counts of
  `/api/listings` follow the shop filter. Fields are only added: 1.x clients keep working
- A database no longer refuses another shop: a newly configured shop is added, and its
  first poll only records its items (as the first run of a new installation), so adding a
  shop never floods the targets. Shops no longer configured keep their data; notifications
  of them still queued are kept but only sent if the shop is configured again (warned
  about at startup). A shop that no notification target receives is warned about
- Missing, gone and sold-out tracking, image and state lookups, incomplete responses and
  the poll log work per shop; a listing is never marked missing because another shop was
  polled

## [1.10.0] - 2026-11-30

### Added
- `shop-notify run --once`: polls once and exits – exit code 0 on success, 1 if Etsy or
  a notification failed (e.g. for cron, a systemd timer or a quick test)

### Internal
- The poll cycle (`run_once`, delivery, filtering, state and image lookups) moved from
  `__main__.py` into the new module `poller.py` – preparation for multiple shops (#7)

## [1.9.1] - 2026-11-29

### Added
- Web UI: the footer shows the deployed version to signed-in users (and the poller's,
  if it differs)

### Fixed
- A delivery group that became a digest group (`NOTIFY_DIGEST`) now gets a digest slot
  instead of staying immediate; a changed cadence, `NOTIFY_DIGEST_TIME`,
  `NOTIFY_DIGEST_DAY` or time zone reschedules the next digest at startup (queued rows
  move along, also failed ones waiting for a retry), and a group that is no longer a
  digest group delivers its queued rows at once
- Plain-text summaries and digests list at most 10 items plus "… and N more" (German
  "… und N weitere"), so that Telegram and similar services don't reject them and the
  delivery isn't retried forever; e-mails still list all items
- Notifications queued while no target was configured are delivered once a target
  exists, also after the outbox was initialised (as are notifications whose targets
  were all removed before any delivery); removing a failing target never sends a
  notification again to the targets that already got it
- Queued notifications respect later changes: events no longer in `NOTIFY_EVENTS` are
  dropped (logged as "Not notified, event disabled"; nothing is sent once no target has
  an enabled notice left), and listings that no longer pass
  the filters are recorded as filtered
- A database upgrade runs in a single transaction: a failed upgrade leaves the database
  at its old version, and a retry keeps the first (original) `.bak-v<N>` backup
- A database is bound to its shop: starting with another shop ID stops with an error
  asking for a new `DB_PATH` (a renamed shop keeps its ID)
- A listing that was never notified and comes back after being gone is notified as new
  instead of "back in the shop" (still as "back" if `new` isn't in `NOTIFY_EVENTS`)

### Changed
- The error for a database of a newer version names the backup `<DB_PATH>.bak-v<N>` to
  restore for the older version

### Docs
- New [Updating, backup and restore](docs/backup.md): updates, consistent backups with
  `sqlite3 … ".backup …"`, restore, the `.bak-v<N>` files, what "unhealthy" can mean and
  how clock jumps shift quiet hours and digests
- Notifications: the summary limit and Apprise's `?overflow=split` / `?overflow=truncate`
  for services with lower limits (Discord)

### Internal
- `ListingStore.mark_as_notified` is now `record_initial` (first-run recording only);
  tests deliver through the outbox
- New tables `delivery_schedule` and `store_metadata`, created on start without a
  schema version bump (still version 5)

## [1.9.0] - 2026-11-29

### Changed
- The per-target outbox is the only notification queue: every notifier (console,
  Apprise, both) is delivered through it, also when `run_once` is called without a
  schedule
- Without any notification target, the log says how many notifications stay queued
  until a target is configured
- Listings that were never notified are tracked as missing/gone too; a queued `new`
  notification of a listing that is gone or sold out is discarded (as with targets
  since 1.8)

### Removed
- The legacy delivery path (notify all, then mark the queue as notified) and the
  optional outbox in `ListingStore`

### Internal
- `Notifier` includes `routes` and `deliver`; `ListingStore.outbox` always exists
  (without routes until `configure_delivery`)
- `listings.pending` stays as the filter stage and the API's `pending` field; no schema
  change (version 5)

## [1.8.2] - 2026-11-29

### Security
- Web UI: the sign-in no longer redirects to another site via a `redirectTo` with
  control characters (e.g. a tab: `/\t/evil.example`)
- Web UI: concurrent sign-in attempts can no longer get around the limit of failed
  sign-ins; without a client address (misconfigured proxy) the sign-in is refused
  instead of sharing one limit for all clients
- Web UI: security headers and `Cache-Control: no-store` also on the redirects and
  errors of the host and sign-in check; an expired session cookie is deleted

### Fixed
- A listing that Etsy returns twice while paginating no longer makes the poll fail
  (new listing) or records its events twice (known listing)
- Etsy server errors (500, 502, 503, 504) are retried like rate limits
- API: an unknown `before` cursor returns 400 instead of an empty page;
  `/api/listings/{id}` returns at most the 500 most recent events

### Changed
- `LOG_FILE` is rotated at 5 MB (3 old files are kept)
- Etsy error responses are shortened to 500 characters in the poll history and log
- Compose: the UI is restarted with the API; Caddy starts once the UI is healthy

## [1.8.1] - 2026-11-17

### Security
- `oauthlib` 4.0.1 (CVE-2026-49272)
- Docker images with a patched Debian `apt` (CVE-2026-109518)
- Web UI build tools: `minimatch` 11 (GHSA-g3hv-75wg-m249)

### Changed
- Updated dependencies, base images (Node 26.12, Caddy 2.11.8) and GitHub Actions

## [1.8.0] - 2026-10-28

### Added
- Optional global quiet hours (`NOTIFY_QUIET_HOURS`) and daily/weekly recipient
  digests using Apprise tags (`NOTIFY_DIGEST`, `NOTIFY_DIGEST_TIME`, `NOTIFY_DIGEST_DAY`)
- Durable per-target outbox, per-group price baselines and digest slots (SQLite
  schema v5), with automatic migration and backup; existing pending notices fan out
  to configured groups without backfilling previously notified listings

### Changed
- Partial delivery failures retry only failed targets, including after restarts
- Delayed notifications use current listing data; never-delivered new listings
  that are now gone/sold out and obsolete price-change notices are discarded
- Digests always use summary mode; untagged targets remain immediate outside quiet
  hours, and first-run suppression remains unchanged

### Fixed
- Upgrading a v4 database no longer attempts to add its image columns again
- Tagged Apprise services are explicitly selected for delivery

## [1.7.0] - 2026-10-28

### Added
- The listings in the web UI can be sorted by date (first seen or last changed),
  price, title or stock; all listings of a status are shown on one page (up to 500)
- The read-only API sorts the listings too (`/api/listings?sort=…`)

### Changed
- The pictures of the documentation are in `docs/images/`, the JSON schema of the
  API is `docs/schema/api.schema.json`
- Documentation brought up to date: what is stored locally, signed release tags,
  the `sort` parameter

## [1.6.0] - 2026-10-28

### Added
- The web UI shows the listings of the shop as cards with their pictures, by
  status (in the shop, missing, sold out, gone) and searchable; the overview
  shows how many listings are in the shop
- The read-only API serves the listings (`/api/listings`) and the main image of
  each listing

### Changed
- Shop Notify looks up and stores the main image of new and changed listings
  (up to 100 per poll, one request to Etsy) and uses it for the notifications;
  database schema version 4, upgraded automatically with a backup copy

## [1.5.0] - 2026-10-28

### Added
- Optional web UI of the history: the last poll, the events of all listings with
  filters, the polls and each listing with its state and history. Signing in is
  required; accounts are managed on the server with `shop-notify-ui`. Runs as its
  own image `ghcr.io/spielkind/shop-notify-ui` with HTTPS from Caddy and Let's
  Encrypt (`COMPOSE_PROFILES=caddy`) or behind your own nginx or Apache
  (`COMPOSE_PROFILES=ui`) – see `docs/web-ui.md`

### Changed
- In `compose.yaml`, the `api` service is only attached to an internal network
  without internet access, which the web UI shares; other containers have to join
  the `backend` network to reach it

## [1.4.0] - 2026-10-28

### Added
- Read-only JSON API of the history: `shop-notify api` serves the polls, the
  events of all listings (filtered and in pages) and the state of a single
  listing; disabled by default, and in Docker an optional second container
  (`docker compose --profile api up -d`) – see `docs/api.md`

### Changed
- The database uses SQLite's write-ahead log, so that the API can read while
  Shop Notify writes; while it runs, `shop-notify.db-wal` and `-shm` lie next to
  the database. Stop Shop Notify before copying the database

## [1.3.3] - 2026-10-25

### Fixed
- A listing that goes missing again after an earlier state was recorded is now
  looked up afresh, instead of being treated as already resolved

## [1.3.2] - 2026-10-25

### Fixed
- When the state lookup for a missing listing keeps failing, the warning is
  logged once instead of on every poll, and again if the error changes or after
  it recovers

## [1.3.1] - 2026-10-25

### Fixed
- A failed state lookup for a missing listing is retried on later polls
  instead of leaving the listing in an unknown state forever
- An Etsy listing that fails validation no longer counts as received, so the
  poll is correctly reported as incomplete and nothing is marked gone from it

## [1.3.0] - 2026-10-23

### Added
- More events, chosen with `NOTIFY_EVENTS` (default `new,back`): `restocked`
  (a sold-out item is available again – notified right away), `price_drop`,
  `price_rise` (`NOTIFY_PRICE_CHANGE_PERCENT`, default 5), `sold_out` and
  `low_stock` (`NOTIFY_LOW_STOCK`, default 1); documented in `docs/events.md`
- For items that disappear from the shop, Etsy is asked why: sold out,
  deactivated, expired or removed; recorded in the history
- Quantities are stored; messages mention when only a few are left
- Messages and subjects for every event, in English and German; template
  variables `item.kind`, `item.event` and new filters
- `history --polls` counts sold-out and restocked items

### Changed
- Database schema version 3 with a notification queue; upgraded automatically
  with a backup copy `<DB_PATH>.bak-v2`
- `NOTIFY_BACK` is superseded by `NOTIFY_EVENTS`; `NOTIFY_BACK=false` still
  works

## [1.2.0] - 2026-10-22

### Added
- Filters: exclude or include items by keyword or regular expression and limit
  the price, in `.env` (`NOTIFY_EXCLUDE`, `NOTIFY_INCLUDE`,
  `NOTIFY_EXCLUDE_REGEX`, `NOTIFY_INCLUDE_REGEX`, `NOTIFY_MIN_PRICE`,
  `NOTIFY_MAX_PRICE`) or in a YAML file (`FILTER_CONFIG`, see
  `filters.example.yml`); documented with many examples in `docs/filters.md`
- Filtered items are recorded in the history (`filtered` with the rule) and
  notified once they pass, e.g. after the title changed
- `shop-notify check-filters` tests a title or the items of a period against
  the filters

### Changed
- Database schema version 2 (column `filtered`); upgraded automatically with a
  backup copy `<DB_PATH>.bak-v1`

## [1.1.0] - 2026-10-22

### Added
- History of every listing: when it appeared, was notified, went missing, was
  gone or came back, and changes of price and title; plus a log of the polls
  (kept for `POLL_HISTORY_DAYS`, default 14)
- `shop-notify history` shows the events of a period or of one listing, and
  the polls (`--polls`)
- Items that come back after being gone are notified as *back in the shop*,
  with their previous price and when they were last seen; `NOTIFY_BACK=false`
  only records them
- Template variable `item.back` and filter `ago`

### Changed
- Listings are no longer deleted from the database when they are gone. The
  database is upgraded automatically on the first start; a backup copy
  `<DB_PATH>.bak-v0` is kept
- An incomplete answer from Etsy is logged as info; a warning follows if it
  lasts longer than an hour, and after `FORGET_AFTER_HOURS` it is processed
  anyway

## [1.0.2] - 2026-10-21

### Fixed
- An item that was briefly missing from Etsy's response (gaps in Etsy's
  listing index, or items moving between pages while paginating) was
  forgotten and notified again as new. Notified items are now only
  forgotten after they have been gone for `FORGET_AFTER_HOURS` (default 24),
  and never after an incomplete response.
- Notifications show when the item went online instead of when it was last
  modified

### Added
- `FORGET_AFTER_HOURS` setting; forgotten items are logged

## [1.0.1] - 2026-10-21

### Added
- Published on [PyPI](https://pypi.org/project/shop-notify/):
  `uv tool install shop-notify` or `pipx install shop-notify`, with trusted
  publishing and signed attestations
- Package metadata (project links, classifiers, keywords)

### Changed
- README links and images are absolute, so they also work on PyPI

## [1.0.0] - 2026-10-21

First stable release: verified against the real Etsy API – a new listing in a
live shop was notified exactly once.

### Added
- Releases include the signed build provenance as in-toto JSON lines
  (`*.intoto.jsonl`) for `slsa-verifier`
- Documentation of the architecture, the security model (threat model and
  assurance case), governance and the vulnerability handling process;
  Code of Conduct
- End-to-end test of the Docker image in CI

### Fixed
- The build provenance of releases no longer lists `dist/.gitignore` as subject

## [1.0.0-rc.4] - 2026-10-21

### Security
- Fixed vulnerabilities in the Docker image: pip, which is not needed at
  runtime, was removed together with its outdated vendored libraries –
  certifi (GHSA-6q48-6c7w-9gw2, critical), urllib3 (CVE-2026-97687,
  CVE-2026-97689, CVE-2026-97688), msgpack (GHSA-6v7p-g79w-8964) and
  setuptools (CVE-2025-47273, CVE-2026-59890). The application's own
  dependencies were not affected.
- The Docker image is scanned for vulnerabilities (Trivy) on every build and
  weekly; critical and high findings fail the build, medium ones are reported
- Base images are pinned by digest
- Secret scanning with gitleaks in pre-commit and CI, with rules for
  passwords and bot tokens in notification URLs
- Release tags can only be created by maintainers, must be signed and must
  point to a commit on `main`; published releases are immutable

### Added
- Releases include the wheel, the source archive, a CycloneDX SBOM and the
  Sigstore bundle of the signed build provenance
- Weekly maintenance run: rebuild of `main`, scan of the released image and
  cleanup of old commit images

### Changed
- The container runs as numeric user and group `1000:1000`
- `compose.yaml`: container is named `shop-notify` (was `shop-notify-shop-notify-1`)

## [1.0.0-rc.3] - 2026-10-21

First release verified against the real Etsy API (#6).

### Added
- Push and chat services (ntfy, Telegram, …) get one message per new item
  with its picture; e-mail stays one HTML message with all items.
  `NOTIFY_IMAGES`, `NOTIFY_IMAGES_MAX` (default 5, above that one summary
  message) and `NOTIFY_IMAGES_IN_SUMMARY` (attach pictures to the summary,
  e.g. as Telegram album); new templates `item_subject.txt.j2` and
  `item_body.txt.j2` (#10)

### Changed
- New items are notified newest first (in Etsy's order) instead of by listing ID
- HTTP requests are only logged with `LOG_LEVEL=DEBUG`

## [1.0.0-rc.2] - 2026-10-21

### Added
- `shop-notify test-notify` sends a sample notification to all configured
  targets and reports the result per target; works without Etsy credentials,
  `--url` tests a single Apprise URL (#9)
- German notification messages with `NOTIFY_LANGUAGE=de`; dates and prices
  are formatted per language, new template filter `money` (#11)

### Fixed
- A single malformed listing in an Etsy response no longer fails the whole
  poll: it is skipped with a warning; a malformed price is ignored
- Docker image: install time zone data so that `TZ` (e.g. `Europe/Berlin`)
  applies to dates in notifications and logs

### Changed
- English messages now use English date and price formats
  (`Oct 14, 2026, 19:46`, `€24.50`); built-in templates moved to
  `templates/<language>/`
- Notifications are sent to each target separately; the warning for partial
  failures names the failed targets

## [1.0.0-rc.1] - 2026-10-21

Complete rewrite of the original 2019 tool as **Shop Notify**. Release candidate
until it has been verified against the real Etsy API with an approved key.

### Added
- Etsy Open API v3 client: API key authentication, pagination, `retry-after`
  handling on `429`, daily quota tracking with a warning below 20 % left
- `ETSY_SHOP_NAME` as alternative to `ETSY_SHOP_ID`; the ID is looked up at startup
- Notifications via [Apprise](https://github.com/caronc/apprise): e-mail, ntfy,
  Telegram and 100+ other services, configured in `notify.yml` (`NOTIFY_CONFIG`)
  or `NOTIFY_URLS`; credentials are masked in the log
- HTML e-mails with item image, price and date; plain text for other services;
  customisable Jinja2 templates (`NOTIFY_TEMPLATE_DIR`)
- `NOTIFY_CONSOLE` to print notifications to stdout in addition to other targets
- First run: items already in the shop are only recorded and shown on the
  console (`NOTIFY_EXISTING_ON_FIRST_RUN` to send them anyway)
- Every notified item is logged with title and URL
- `shop-notify healthcheck` based on a heartbeat file, `shop-notify --version`
- Docker image for `linux/amd64` and `linux/arm64` on GHCR with SBOM and
  signed build provenance, `compose.yaml`
- systemd unit with sandboxing and `Type=notify` (readiness, status line, watchdog)
- Graceful shutdown on `SIGINT`/`SIGTERM`; Etsy and notification errors no
  longer stop the polling loop
- CI: ruff, mypy (strict), pytest with 100 % coverage, pip-audit, actionlint,
  Docker builds for both architectures; pre-commit hooks

### Changed
- Renamed from `etsy-notify` to `shop-notify` (package, command, image, service)
- Python 3.14+, dependency management with uv instead of Pipenv
- `POLL_INTERVAL` defaults to 300 seconds and is configurable
- All settings are read from `.env` or environment variables; nothing is
  hard-coded anymore
- SQLite storage keeps only listing ID, title, URL, price and modification time

### Removed
- Etsy API v2 and OAuth 1 (shut down by Etsy)
- Built-in Gmail sender (`GMAIL_*`, `MAIL_*` settings); use an Apprise
  `mailtos://` URL instead
- Travis CI and Rancher pipeline configuration

## 0.1.0 - 2019

Original version for the Etsy API v2 (never tagged).

[Unreleased]: https://github.com/spielkind/shop-notify/compare/v2.0.2...HEAD
[2.0.2]: https://github.com/spielkind/shop-notify/compare/v2.0.1...v2.0.2
[2.0.1]: https://github.com/spielkind/shop-notify/compare/v2.0.0...v2.0.1
[2.0.0]: https://github.com/spielkind/shop-notify/compare/v1.10.0...v2.0.0
[1.10.0]: https://github.com/spielkind/shop-notify/compare/v1.9.1...v1.10.0
[1.9.1]: https://github.com/spielkind/shop-notify/compare/v1.9.0...v1.9.1
[1.9.0]: https://github.com/spielkind/shop-notify/compare/v1.8.2...v1.9.0
[1.8.2]: https://github.com/spielkind/shop-notify/compare/v1.8.1...v1.8.2
[1.8.1]: https://github.com/spielkind/shop-notify/compare/v1.8.0...v1.8.1
[1.8.0]: https://github.com/spielkind/shop-notify/compare/v1.7.0...v1.8.0
[1.7.0]: https://github.com/spielkind/shop-notify/compare/v1.6.0...v1.7.0
[1.6.0]: https://github.com/spielkind/shop-notify/compare/v1.5.0...v1.6.0
[1.5.0]: https://github.com/spielkind/shop-notify/compare/v1.4.0...v1.5.0
[1.4.0]: https://github.com/spielkind/shop-notify/compare/v1.3.3...v1.4.0
[1.3.3]: https://github.com/spielkind/shop-notify/compare/v1.3.2...v1.3.3
[1.3.2]: https://github.com/spielkind/shop-notify/compare/v1.3.1...v1.3.2
[1.3.1]: https://github.com/spielkind/shop-notify/compare/v1.3.0...v1.3.1
[1.3.0]: https://github.com/spielkind/shop-notify/compare/v1.2.0...v1.3.0
[1.2.0]: https://github.com/spielkind/shop-notify/compare/v1.1.0...v1.2.0
[1.1.0]: https://github.com/spielkind/shop-notify/compare/v1.0.2...v1.1.0
[1.0.2]: https://github.com/spielkind/shop-notify/compare/v1.0.1...v1.0.2
[1.0.1]: https://github.com/spielkind/shop-notify/compare/v1.0.0...v1.0.1
[1.0.0]: https://github.com/spielkind/shop-notify/compare/v1.0.0-rc.4...v1.0.0
[1.0.0-rc.4]: https://github.com/spielkind/shop-notify/compare/v1.0.0-rc.3...v1.0.0-rc.4
[1.0.0-rc.3]: https://github.com/spielkind/shop-notify/compare/v1.0.0-rc.2...v1.0.0-rc.3
[1.0.0-rc.2]: https://github.com/spielkind/shop-notify/compare/v1.0.0-rc.1...v1.0.0-rc.2
[1.0.0-rc.1]: https://github.com/spielkind/shop-notify/releases/tag/v1.0.0-rc.1
