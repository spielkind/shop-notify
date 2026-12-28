"""SQLite storage of listings, their history and the polls.

Schema version 6 (see ``docs/architecture.md`` for a diagram):

- ``shops``: the shops watched now (``active``) or before, with a JSON summary of their
  settings (notification tags and filters, never URLs or credentials).
- ``listings``: one row per listing ever seen, with its latest state and its shop
  (``shop_id``; Etsy listing IDs are unique across shops); rows are kept
  when a listing leaves the shop (``gone_since``). ``pending`` holds the most important
  notice waiting for a listing: the filter stage before it is delivered, and what the
  API reports as pending; ``image_url`` and
  ``thumbnail_url`` its main image, looked up again when the listing changes.
- ``listing_events``: append-only history per listing.
- ``polls``: one row per poll of a shop, kept for ``poll_history_days``, with the
  effective poll interval and the Etsy request quota at the time.
- ``notification_outbox``: the delivery queue, one row per listing and target, with
  its failed delivery ``attempts`` and the time of the last one (``failed``);
  ``recipient_prices`` holds each group's baseline and
  ``delivery_groups`` its next digest slot, ``delivery_schedule`` the schedule it was
  computed from.
- ``store_metadata``: key/value settings of the database; up to schema 5 the ``shop_id``
  it belonged to, which the upgrade to schema 6 assigns to the existing rows. Since
  2.0.2 ``first_run:<shop_id>`` while the first run of a shop isn't finished.

``delivery_schedule`` and ``store_metadata`` were added in 1.9.1 without a version bump;
they are created on start.
"""

import json
import logging
import sqlite3
import time
from collections.abc import Collection, Iterable, Mapping, Sequence
from contextlib import closing, suppress
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from types import TracebackType
from typing import Any, Self

from shop_notify.models import DEFAULT_EVENTS, EVENTS, Listing, ListingImage, Money, Notice
from shop_notify.outbox import FIRST_RUN, Outbox
from shop_notify.outbox import SCHEMA as OUTBOX_SCHEMA
from shop_notify.scheduling import Schedule
from shop_notify.shops import Shop

log = logging.getLogger(__name__)

SCHEMA_VERSION = 6

_SCHEMA = (
    """
CREATE TABLE IF NOT EXISTS listings (
    listing_id     INTEGER PRIMARY KEY,
    first_seen     INTEGER NOT NULL,
    last_seen      INTEGER NOT NULL,
    missing_since  INTEGER,
    gone_since     INTEGER,
    sold_out_since INTEGER,
    notified_date  INTEGER,
    notified_price TEXT,
    filtered       INTEGER NOT NULL DEFAULT 0,
    pending        TEXT,
    result         TEXT NOT NULL,
    image_url      TEXT,
    thumbnail_url  TEXT,
    image_checked  INTEGER,
    shop_id        INTEGER
);
CREATE INDEX IF NOT EXISTS listings_shop ON listings (shop_id);
CREATE TABLE IF NOT EXISTS shops (
    shop_id   INTEGER PRIMARY KEY,
    name      TEXT,
    active    INTEGER NOT NULL,
    config    TEXT,
    last_poll INTEGER
);
CREATE TABLE IF NOT EXISTS listing_events (
    id         INTEGER PRIMARY KEY,
    listing_id INTEGER NOT NULL REFERENCES listings (listing_id),
    time       INTEGER NOT NULL,
    event      TEXT NOT NULL,
    details    TEXT
);
CREATE INDEX IF NOT EXISTS listing_events_listing ON listing_events (listing_id, time);
CREATE INDEX IF NOT EXISTS listing_events_time ON listing_events (time);
CREATE TABLE IF NOT EXISTS polls (
    id        INTEGER PRIMARY KEY,
    time      INTEGER NOT NULL,
    reported  INTEGER,
    received  INTEGER,
    complete  INTEGER,
    new       INTEGER NOT NULL DEFAULT 0,
    back      INTEGER NOT NULL DEFAULT 0,
    missing   INTEGER NOT NULL DEFAULT 0,
    gone      INTEGER NOT NULL DEFAULT 0,
    filtered  INTEGER NOT NULL DEFAULT 0,
    restocked INTEGER NOT NULL DEFAULT 0,
    sold_out  INTEGER NOT NULL DEFAULT 0,
    error     TEXT,
    shop_id   INTEGER,
    interval  INTEGER,
    quota_limit     INTEGER,
    quota_remaining INTEGER
);
CREATE INDEX IF NOT EXISTS polls_time ON polls (time);
CREATE TABLE IF NOT EXISTS store_metadata (key TEXT PRIMARY KEY, value TEXT NOT NULL);
"""
    + OUTBOX_SCHEMA
)

# Columns added during the development of schema 6 (unreleased); a database of an
# earlier version gets them when upgraded, one created by a 2.0 pre-release when opened
_ADDED_COLUMNS = {
    "polls": ("interval INTEGER", "quota_limit INTEGER", "quota_remaining INTEGER"),
    "notification_outbox": ("attempts INTEGER NOT NULL DEFAULT 0", "failed REAL"),
}

# Schema of versions up to 1.0.x (user_version 0)
_LEGACY_COLUMNS = {"listing_id", "request_date", "notified_date", "result"}

# Notices for a listing that (re)appears; a filtered one is checked again later
_APPEARANCES = ("new", "back", "restocked")

# Etsy states recorded for a listing that went missing; once one is known, the
# state has been looked up and doesn't need to be requested again
_MISSING_STATES = ("sold_out", "inactive", "expired", "removed")


class UnknownCursorError(ValueError):
    """The ``before`` cursor names a row that doesn't exist (anymore)."""

    def __init__(self, cursor: int) -> None:
        super().__init__(f"before: unknown cursor {cursor}")
        self.cursor = cursor


@dataclass(frozen=True)
class EventSettings:
    """Which events are notified, and their thresholds."""

    enabled: frozenset[str] = DEFAULT_EVENTS
    price_change_percent: Decimal = Decimal(5)
    """Minimum price change for price_drop and price_rise."""
    low_stock: int = 1
    """low_stock is notified when the quantity drops to this value or below."""


@dataclass
class SyncResult:
    """What changed in the shop since the previous poll."""

    new: int = 0
    back: int = 0
    restocked: int = 0
    missing: int = 0
    sold_out: int = 0
    gone: list[Listing] = field(default_factory=list)
    newly_missing: list[int] = field(default_factory=list)
    """Listings missing for the first time; their state is looked up at Etsy."""
    refilter: list[Listing] = field(default_factory=list)
    """Listings in the shop that were filtered out before; checked again every poll."""
    filtered: int = 0


class DatabaseUnavailableError(Exception):
    """The database can't be read: it doesn't exist yet or has another schema version."""


@dataclass(frozen=True)
class ShopRow:
    """A shop as recorded in the database."""

    shop_id: int
    name: str | None
    active: bool
    config: dict[str, Any]
    """Summary of its settings: ``notify`` tags and ``filters``."""
    last_poll: datetime | None

    @property
    def label(self) -> str:
        return self.name or f"shop {self.shop_id}"


@dataclass(frozen=True)
class Event:
    id: int
    listing_id: int
    time: datetime
    event: str
    details: dict[str, Any]
    title: str
    shop_id: int | None
    shop_name: str | None


@dataclass(frozen=True)
class Poll:
    id: int
    time: datetime
    reported: int | None
    received: int | None
    complete: bool | None
    new: int
    back: int
    missing: int
    gone: int
    filtered: int
    restocked: int
    sold_out: int
    error: str | None
    shop_id: int | None
    shop_name: str | None
    interval: int | None
    """The effective poll interval in seconds (since 2.0)."""
    quota_limit: int | None
    """Etsy's daily request limit for the API key, as reported in this poll."""
    quota_remaining: int | None
    """Requests left of it."""


@dataclass(frozen=True)
class StoredListing:
    """The latest state of a listing as recorded in the database."""

    listing: Listing
    status: str
    """``listed``, ``missing``, ``sold_out`` or ``gone``."""
    first_seen: datetime
    last_seen: datetime
    missing_since: datetime | None
    gone_since: datetime | None
    sold_out_since: datetime | None
    notified: datetime | None
    """When it was last notified, or filtered out if ``filtered`` is set."""
    filtered: bool
    pending: str | None
    """The event of a notification waiting to be sent."""
    image_url: str | None
    """The main image, 570 pixels wide; None until looked up, or if there is none."""
    thumbnail_url: str | None
    """The main image, 170 x 135 pixels."""
    shop_id: int | None
    """None for a listing of 1.x data not assigned to a shop yet."""
    shop_name: str | None


# Conditions for the status of a listing, see StoredListing.status
STATUSES = {
    "listed": "missing_since IS NULL AND gone_since IS NULL",
    "missing": "missing_since IS NOT NULL AND gone_since IS NULL AND sold_out_since IS NULL",
    "sold_out": "sold_out_since IS NOT NULL AND gone_since IS NULL",
    "gone": "gone_since IS NOT NULL",
}

_PRICE = "json_extract(result, '$.price.amount') * 1.0 / json_extract(result, '$.price.divisor')"
#: The orders of ``ListingStore.listings``; ties are broken by the listing ID.
SORTS = {
    "newest": "first_seen DESC, listing_id DESC",
    "oldest": "first_seen, listing_id",
    "price_asc": f"{_PRICE} IS NULL, {_PRICE}, listing_id",
    "price_desc": f"{_PRICE} IS NULL, {_PRICE} DESC, listing_id",
    "title": "json_extract(result, '$.title') COLLATE NOCASE, listing_id",
    "changed": "json_extract(result, '$.last_modified_timestamp') IS NULL,"
    " json_extract(result, '$.last_modified_timestamp') DESC, listing_id DESC",
    "stock": "json_extract(result, '$.quantity') IS NULL,"
    " json_extract(result, '$.quantity') DESC, listing_id",
}

_STORED_COLUMNS = """
    result, first_seen, last_seen, missing_since, gone_since, sold_out_since,
    notified_date, filtered, pending, image_url, thumbnail_url, shop_id,
    (SELECT name FROM shops s WHERE s.shop_id = listings.shop_id)
"""


def _stored(row: Sequence[Any]) -> StoredListing:
    result, first_seen, last_seen, missing, gone, sold_out, notified, filtered, pending = row[:9]
    if gone is not None:
        status = "gone"
    elif sold_out is not None:
        status = "sold_out"
    elif missing is not None:
        status = "missing"
    else:
        status = "listed"
    return StoredListing(
        listing=Listing.model_validate_json(result),
        status=status,
        first_seen=_ts(first_seen),
        last_seen=_ts(last_seen),
        missing_since=_optional_ts(missing),
        gone_since=_optional_ts(gone),
        sold_out_since=_optional_ts(sold_out),
        notified=_optional_ts(notified),
        filtered=bool(filtered),
        pending=Notice.model_validate_json(pending).kind if pending else None,
        image_url=row[9],
        thumbnail_url=row[10],
        shop_id=row[11],
        shop_name=row[12],
    )


def _statements(script: str) -> list[str]:
    """The statements of a schema script (it has no semicolons in literals)."""
    return [statement for statement in script.split(";") if statement.strip()]


def _ts(value: int) -> datetime:
    return datetime.fromtimestamp(value, tz=UTC)


def _optional_ts(value: int | None) -> datetime | None:
    return None if value is None else _ts(value)


def _open_readonly(path: Path | str) -> sqlite3.Connection:
    path = Path(path)
    if not path.is_file():
        raise DatabaseUnavailableError(f"No database at {path} - has Shop Notify run yet?")
    db = sqlite3.connect(f"{path.absolute().as_uri()}?mode=ro", uri=True)
    try:
        version = db.execute("PRAGMA user_version").fetchone()[0]
    except sqlite3.DatabaseError as e:
        db.close()
        raise DatabaseUnavailableError(f"Can't read {path}: {e}") from e
    if version != SCHEMA_VERSION:
        db.close()
        raise DatabaseUnavailableError(
            f"Database {path} has schema version {version}, but this version of Shop Notify "
            f"reads version {SCHEMA_VERSION}"
        )
    for table, added in _ADDED_COLUMNS.items():
        # only the constant table names are interpolated
        columns = {row[1] for row in db.execute(f"PRAGMA table_info({table})")}
        if any(column.split()[0] not in columns for column in added):
            db.close()
            raise DatabaseUnavailableError(
                f"Database {path} was created by a pre-release of schema version "
                f"{SCHEMA_VERSION} - start the poller once to upgrade it"
            )
    return db


def _money(value: str | None) -> Money | None:
    return Money.model_validate_json(value) if value else None


def _percent(new: Money, old: Money) -> Decimal | None:
    if new.currency_code != old.currency_code or not old.value:
        return None
    return (new.value - old.value) / old.value * 100


class ListingStore:
    """Persists the listings of a shop, their history and the polls.

    With ``readonly=True`` the database is only read (for the API): it must exist and have
    the current schema version, and is never migrated or changed.
    """

    def __init__(
        self,
        path: Path | str,
        *,
        poll_history_days: float = 14,
        events: EventSettings | None = None,
        readonly: bool = False,
    ) -> None:
        self._poll_history = poll_history_days * 86400
        self.events_settings = events or EventSettings()
        self.last_state_lookup_error: str | None = None
        """The last Etsy state-lookup error, to avoid repeating the warning every poll."""
        self.last_image_lookup_error: str | None = None
        """The last Etsy image-lookup error, likewise."""
        self._readonly = readonly
        if readonly:
            self._db = _open_readonly(path)
        else:
            self._db = sqlite3.connect(path)
            self._db.execute("PRAGMA foreign_keys = ON")
            try:
                self._migrate(path)
                # Readers (the API) and the poller don't block each other
                self._db.execute("PRAGMA journal_mode = WAL")
            except BaseException:
                self._db.close()
                raise
        # Without routes nothing is delivered: ``pending`` keeps the notices until
        # ``configure_delivery`` sets the targets
        self.outbox = Outbox(self._db, {}, Schedule(), self.events_settings.price_change_percent)
        self._outbox_configured = False

    def close(self) -> None:
        if not self._readonly:
            # Write the log into the database file, so that the file alone is complete
            # once the poller has stopped - SQLite skips this while a reader is open
            with suppress(sqlite3.Error):
                self._db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        self._db.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self.close()

    # -- schema ---------------------------------------------------------------

    def _migrate(self, path: Path | str) -> None:
        version = self._db.execute("PRAGMA user_version").fetchone()[0]
        if version > SCHEMA_VERSION:
            raise RuntimeError(
                f"Database {path} has schema version {version}, which is newer than this "
                f"version of Shop Notify supports ({SCHEMA_VERSION}) - please update, or "
                f"restore the backup {path}.bak-v{SCHEMA_VERSION} that the newer version "
                "made when it upgraded the database"
            )
        columns = {row[1] for row in self._db.execute("PRAGMA table_info(listings)")}
        if version < SCHEMA_VERSION and columns and str(path) != ":memory:":
            backup = Path(f"{path}.bak-v{version}")
            # A failed upgrade is rolled back; its retry keeps the first, original backup
            if backup.exists():
                log.info(
                    "Upgrading database schema to version %d, keeping backup %s",
                    SCHEMA_VERSION,
                    backup,
                )
            else:
                log.info(
                    "Upgrading database schema to version %d, backup: %s", SCHEMA_VERSION, backup
                )
                # SQLite's backup also copies changes that are still in the write-ahead log
                with closing(sqlite3.connect(backup)) as copy:
                    self._db.backup(copy)
        # One transaction: an upgrade is complete or not at all (executescript would
        # commit in between). Tables added without a version bump are created as well.
        self._db.execute("BEGIN IMMEDIATE")
        try:
            if version < SCHEMA_VERSION:
                self._upgrade_schema(version, columns)
            else:
                for statement in _statements(_SCHEMA):
                    self._db.execute(statement)
            self._add_columns()
            self._db.execute("COMMIT")
        except BaseException:
            self._db.execute("ROLLBACK")
            raise

    def _upgrade_schema(self, version: int, columns: set[str]) -> None:
        legacy = columns == _LEGACY_COLUMNS
        if legacy:
            self._db.execute("ALTER TABLE listings RENAME TO listings_v0")
        elif columns:
            self._upgrade(version)
        for statement in _statements(_SCHEMA):
            self._db.execute(statement)
        if legacy:
            self._db.execute(
                """
                INSERT INTO listings (listing_id, first_seen, last_seen, notified_date, result)
                SELECT listing_id, MIN(request_date, COALESCE(notified_date, request_date)),
                       request_date, notified_date, result
                FROM listings_v0
                """
            )
            self._db.execute(
                """
                INSERT INTO listing_events (listing_id, time, event)
                SELECT listing_id, first_seen, 'imported' FROM listings
                """
            )
            self._db.execute(
                'UPDATE listings SET pending = \'{"kind": "new"}\' WHERE notified_date IS NULL'
            )
            self._db.execute("DROP TABLE listings_v0")
        # 6: the shop the database belonged to up to schema 5 (recorded since 1.9.1)
        for table in ("listings", "polls"):
            self._db.execute(
                f"""UPDATE {table} SET shop_id = (
                    SELECT CAST(value AS INTEGER) FROM store_metadata WHERE key = 'shop_id')
                """  # only the constant table names are interpolated
            )
        self._db.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")

    def _add_columns(self) -> None:
        for table, added in _ADDED_COLUMNS.items():
            # only the constant table and column names are interpolated
            columns = {row[1] for row in self._db.execute(f"PRAGMA table_info({table})")}
            for column in added:
                if column.split()[0] not in columns:
                    self._db.execute(f"ALTER TABLE {table} ADD COLUMN {column}")

    def _upgrade(self, version: int) -> None:
        """Upgrade older listing columns; outbox tables are created by the schema."""
        alter = self._db.execute
        if version < 3:
            self._upgrade_to_3(version)
        # 4: the main image of each listing, and when it was looked up
        if version < 4:
            for column in ("image_url TEXT", "thumbnail_url TEXT", "image_checked INTEGER"):
                alter(f"ALTER TABLE listings ADD COLUMN {column}")
        # 6: several shops (the upgrade is the last one, version is below 6)
        for table in ("listings", "polls"):
            # only the constant table names are interpolated
            columns = {row[1] for row in alter(f"PRAGMA table_info({table})")}
            if "shop_id" not in columns:
                alter(f"ALTER TABLE {table} ADD COLUMN shop_id INTEGER")

    def _upgrade_to_3(self, version: int) -> None:
        alter = self._db.execute
        if version < 2:
            for table in ("listings", "polls"):
                alter(f"ALTER TABLE {table} ADD COLUMN filtered INTEGER NOT NULL DEFAULT 0")
        for column in ("sold_out_since INTEGER", "notified_price TEXT", "pending TEXT"):
            alter(f"ALTER TABLE listings ADD COLUMN {column}")
        for column in ("restocked", "sold_out"):
            alter(f"ALTER TABLE polls ADD COLUMN {column} INTEGER NOT NULL DEFAULT 0")
        alter(
            """
            UPDATE listings SET pending = CASE
                WHEN back IS NOT NULL THEN json_set(back, '$.kind', 'back')
                ELSE '{"kind": "new"}' END
            WHERE notified_date IS NULL
            """
        )
        alter(
            """
            UPDATE listings SET notified_price = json_extract(result, '$.price')
            WHERE notified_date IS NOT NULL AND json_extract(result, '$.price') IS NOT NULL
            """
        )
        alter("ALTER TABLE listings DROP COLUMN back")

    # -- polling --------------------------------------------------------------

    def configure_delivery(
        self,
        routes: dict[str, str],
        schedule: Schedule,
        target_shops: Mapping[str, frozenset[int] | None] | None = None,
    ) -> Outbox:
        """Set the delivery targets, the shops they receive and the schedule, once per store."""
        if not self._outbox_configured:
            self._outbox_configured = True
            self.outbox = Outbox(
                self._db,
                routes,
                schedule,
                self.events_settings.price_change_percent,
                target_shops=target_shops,
            )
        return self.outbox

    def queue_refiltered(self, items: Iterable[Listing]) -> None:
        with self._db:
            for item in items:
                stored = self.listing(item.listing_id)
                if stored is not None and stored.filtered and stored.pending is None:
                    self._queue(item.listing_id, None, [Notice(kind="new")])

    def is_empty(self, shop_id: int | None = None) -> bool:
        """Whether no listing (of the shop ``shop_id``, if given) is known yet."""
        scope, params = _scope(shop_id)
        query = f"SELECT 1 FROM listings WHERE {scope} LIMIT 1"  # constant condition
        return self._db.execute(query, params).fetchone() is None

    def first_run_unfinished(self, shop_id: int) -> bool:
        """Whether the first run of the shop stored its listings, but was aborted then."""
        query = "SELECT 1 FROM store_metadata WHERE key = ?"
        return self._db.execute(query, (f"{FIRST_RUN}{shop_id}",)).fetchone() is not None

    def finish_first_run(self, shop_id: int) -> None:
        with self._db:
            self._db.execute("DELETE FROM store_metadata WHERE key = ?", (f"{FIRST_RUN}{shop_id}",))

    def unassigned(self, listing_ids: Collection[int]) -> bool:
        """Whether any of these listings is known without a shop (from before schema 6)."""
        placeholders = ",".join("?" * len(listing_ids))
        query = (
            "SELECT 1 FROM listings WHERE shop_id IS NULL "
            f"AND listing_id IN ({placeholders}) LIMIT 1"  # only placeholders
        )
        return self._db.execute(query, tuple(listing_ids)).fetchone() is not None

    def sync(
        self,
        listings: Iterable[Listing],
        *,
        shop_id: int | None = None,
        complete: bool = True,
        forget_after: float = 86400,
        first_run: bool = False,
    ) -> SyncResult:
        """Store the current listings of a shop, record what changed and queue notifications.

        Listings missing from a ``complete`` result are marked as missing; once they have
        not been seen for more than ``forget_after`` seconds, they count as gone and are
        notified as back if they come back. A listing known to be sold out is notified as
        restocked as soon as it is back. An incomplete result never marks anything as
        missing or gone. The notifications are read with ``pending``.

        With ``shop_id``, only listings of that shop are marked as missing (those of other
        shops are left alone), and the listings are recorded as the shop's. With
        ``first_run`` its notifications wait until ``finish_first_run``.
        """
        now = int(time.time())
        # Listings can shift between pages while paginating; keep the first occurrence
        listings = list({item.listing_id: item for item in reversed(list(listings))}.values())
        listings.reverse()
        result = SyncResult()
        rows = {
            row[0]: row
            for row in self._db.execute(
                """
                SELECT listing_id, last_seen, missing_since, gone_since, sold_out_since,
                       notified_price, pending, result, notified_date, shop_id
                FROM listings
                """
            )
        }
        with self._db:
            if first_run:
                self._db.execute(
                    "INSERT OR IGNORE INTO store_metadata VALUES (?, '1')",
                    (f"{FIRST_RUN}{shop_id}",),
                )
            for item in listings:
                row = rows.get(item.listing_id)
                if row is None:
                    self._insert(item, now, shop_id)
                    result.new += 1
                else:
                    if shop_id is not None and row[9] != shop_id:
                        if row[9] is not None:
                            log.info(
                                "Listing %d moved from shop %d to shop %d",
                                item.listing_id,
                                row[9],
                                shop_id,
                            )
                        self._db.execute(
                            "UPDATE listings SET shop_id = ? WHERE listing_id = ?",
                            (shop_id, item.listing_id),
                        )
                        self._release(item.listing_id, shop_id)
                    kind = self._update(item, row, now)
                    if kind == "back":
                        result.back += 1
                    elif kind == "restocked":
                        result.restocked += 1
            if complete:
                self._mark_missing(listings, now, forget_after, result, shop_id)

        position = {item.listing_id: index for index, item in enumerate(listings)}
        present = {item.listing_id for item in listings}
        result.refilter = [
            Listing.model_validate_json(row[0])
            for row in self._db.execute(
                """
                SELECT result FROM listings
                WHERE filtered = 1 AND pending IS NULL AND last_seen = ?
                ORDER BY listing_id
                """,
                (now,),
            )
        ]
        # Another shop may have been polled in the same second
        result.refilter = [item for item in result.refilter if item.listing_id in present]
        result.refilter.sort(key=lambda item: position[item.listing_id])
        return result

    def _release(self, listing_id: int, shop_id: int) -> None:
        """Route the waiting notice of a listing that just got its shop (or another one).

        Targets that don't receive the new shop lose their rows; groups that miss the
        notice get it, unless they were notified of it already (see ``Outbox.requeue``).
        """
        for (target,) in self._db.execute(
            "SELECT target FROM notification_outbox WHERE listing_id = ?", (listing_id,)
        ).fetchall():
            if not self.outbox.receives(target, shop_id):
                self._db.execute(
                    "DELETE FROM notification_outbox WHERE listing_id = ? AND target = ?",
                    (listing_id, target),
                )
        row = self._db.execute(
            "SELECT pending FROM listings WHERE listing_id = ? AND pending IS NOT NULL",
            (listing_id,),
        ).fetchone()
        if row is not None:
            self.outbox.requeue(listing_id, Notice.model_validate_json(row[0]))

    def forget_unassigned(self, forget_after: float) -> None:
        """Count listings without a shop (from before schema 6) as gone once absent.

        Such a listing is in none of the shops once every active shop has had a complete
        poll since it was last seen, and ``forget_after`` seconds have passed: it is
        marked as gone and its waiting notice is dropped, as no shop will release it.
        """
        now = int(time.time())
        with self._db:
            rows = self._db.execute(
                """
                UPDATE listings SET missing_since = COALESCE(missing_since, ?),
                    gone_since = ?, pending = NULL, filtered = 0
                WHERE shop_id IS NULL AND gone_since IS NULL AND last_seen < ?
                    AND last_seen < (
                        SELECT CASE WHEN COUNT(polled) = COUNT(*) THEN MIN(polled) END
                        FROM (SELECT (SELECT MAX(time) FROM polls p
                                      WHERE p.shop_id = s.shop_id AND p.complete = 1) polled
                              FROM shops s WHERE s.active = 1))
                RETURNING listing_id
                """,
                (now, now, now - forget_after),
            ).fetchall()
            for (listing_id,) in rows:
                self.outbox.discard(listing_id)
                self._event(listing_id, now, "gone")
        if rows:
            log.info("%d listing(s) without a shop are in none of the shops: gone", len(rows))

    def pending(self, order: Sequence[Listing] = (), shop_id: int | None = None) -> list[Listing]:
        """The listings with a queued notification, in the given order, others last.

        With ``shop_id`` only those of that shop.
        """
        position = {item.listing_id: index for index, item in enumerate(order)}
        scope, params = _scope(shop_id, "l.shop_id")
        items = []
        for data, pending, listing_shop, name in self._db.execute(
            f"""
            SELECT l.result, l.pending, l.shop_id, s.name
            FROM listings l LEFT JOIN shops s USING (shop_id)
            WHERE l.pending IS NOT NULL AND {scope} ORDER BY l.listing_id
            """,  # only the constant condition is interpolated
            params,
        ):
            item = Listing.model_validate_json(data)
            item.event = Notice.model_validate_json(pending)
            item.shop_id, item.shop_name = listing_shop, name
            items.append(item)
        return sorted(items, key=lambda item: position.get(item.listing_id, len(position)))

    def _event(self, listing_id: int, now: int, event: str, **details: Any) -> None:
        self._db.execute(
            "INSERT INTO listing_events (listing_id, time, event, details) VALUES (?, ?, ?, ?)",
            (listing_id, now, event, json.dumps(details) if details else None),
        )

    def _queue(
        self,
        listing_id: int,
        current: str | None,
        candidates: Iterable[Notice],
        *,
        per_group: dict[str, list[Notice]] | None = None,
    ) -> None:
        """Queue the first enabled notice, unless a more important one is waiting."""
        enabled = self.events_settings.enabled
        candidates = [n for n in candidates if n.kind in enabled]
        if per_group is not None:
            per_group = {
                group: [n for n in notices if n.kind in enabled]
                for group, notices in per_group.items()
            }
            candidates += [n for notices in per_group.values() for n in notices]
        self.outbox.queue(listing_id, candidates, per_group=per_group)
        notice = next(iter(candidates), None)
        if notice is None:
            return
        if current is not None:
            waiting = Notice.model_validate_json(current).kind
            # A new sale replaces anything but "new"; otherwise the more important one wins
            if notice.kind == "sold_out" and waiting != "new":
                pass
            elif EVENTS.index(waiting) <= EVENTS.index(notice.kind):
                return
        self._db.execute(
            "UPDATE listings SET pending = ? WHERE listing_id = ?",
            (notice.model_dump_json(exclude_none=True), listing_id),
        )

    def _low_quantity(self, item: Listing) -> int | None:
        low = self.events_settings.low_stock
        return item.quantity if item.quantity is not None and item.quantity <= low else None

    def _insert(self, item: Listing, now: int, shop_id: int | None) -> None:
        self._db.execute(
            "INSERT INTO listings (listing_id, first_seen, last_seen, result, shop_id) "
            "VALUES (?, ?, ?, ?, ?)",
            (item.listing_id, now, now, item.model_dump_json(), shop_id),
        )
        etsy = {
            "price": str(item.price) if item.price else None,
            "quantity": item.quantity,
            "created": item.original_creation_timestamp,
            "renewed": item.created_timestamp,
            "active_since": item.state_timestamp,
            "modified": item.last_modified_timestamp,
        }
        self._event(item.listing_id, now, "new", **{k: v for k, v in etsy.items() if v})
        self._queue(item.listing_id, None, [Notice(kind="new", quantity=self._low_quantity(item))])

    def _update(self, item: Listing, row: tuple[Any, ...], now: int) -> str | None:
        """Update a known listing; returns "back" or "restocked" if it (re)appeared."""
        _, last_seen, missing_since, gone_since, sold_out_since, notified, pending, data = row[:8]
        never_notified = row[8] is None
        old = Listing.model_validate_json(data)
        if old.title != item.title:
            self._event(item.listing_id, now, "title_changed", old=old.title, new=item.title)
        if old.price != item.price:
            self._event(
                item.listing_id,
                now,
                "price_changed",
                old=str(old.price) if old.price else None,
                new=str(item.price) if item.price else None,
                old_price=old.price.model_dump() if old.price else None,
                new_price=item.price.model_dump() if item.price else None,
            )
        previous = old.price if old.price != item.price else None
        low = self._low_quantity(item)
        candidates: list[Notice] = []
        appeared = None
        if sold_out_since is not None:
            appeared = "restocked"
            self._event(item.listing_id, now, "restocked", sold_out_since=sold_out_since)
            candidates.append(
                Notice(
                    kind="restocked",
                    sold_out_since=_ts(sold_out_since),
                    previous_price=previous,
                    quantity=low,
                )
            )
        if gone_since is not None:
            appeared = appeared or "back"
            self._event(item.listing_id, now, "back", last_seen=last_seen)
            # A listing that was never notified (nor recorded) is still new to everyone;
            # "back" is the fallback if "new" isn't enabled
            if never_notified:
                candidates.append(Notice(kind="new", quantity=low))
            candidates.append(
                Notice(kind="back", last_seen=_ts(last_seen), previous_price=previous, quantity=low)
            )
        elif missing_since is not None and sold_out_since is None:
            self._event(item.listing_id, now, "missing", since=last_seen, seconds=now - last_seen)
        appearances = candidates.copy()
        candidates += self._price_notices(item, old, _money(notified))
        threshold = self.events_settings.low_stock
        if low is not None and (old.quantity is None or old.quantity > threshold):
            self._event(item.listing_id, now, "low_stock", quantity=low)
            candidates.append(Notice(kind="low_stock", quantity=low))
        self._db.execute(
            """
            UPDATE listings SET last_seen = ?, missing_since = NULL, gone_since = NULL,
                sold_out_since = NULL, result = ?
            WHERE listing_id = ?
            """,
            (now, item.model_dump_json(), item.listing_id),
        )
        low_notices = [n for n in candidates if n.kind == "low_stock"]
        per_group = {
            group: appearances + self._price_notices(item, old, baseline) + low_notices
            for group, baseline in self.outbox.prices(item.listing_id).items()
        }
        self._queue(item.listing_id, pending, candidates, per_group=per_group)
        return appeared

    def _price_notices(self, item: Listing, old: Listing, notified: Money | None) -> list[Notice]:
        if item.price is None or old.price is None or item.price == old.price:
            return []
        threshold = self.events_settings.price_change_percent
        # A drop counts from the lowest notified price, so that flipping prices don't
        # cause a notification every time; a rise from the previous price
        reference = notified or old.price
        drop = _percent(item.price, reference)
        if drop is not None and drop < 0 and -drop >= threshold:
            return [Notice(kind="price_drop", previous_price=reference)]
        rise = _percent(item.price, old.price)
        if rise is not None and rise >= threshold:
            return [Notice(kind="price_rise", previous_price=old.price)]
        return []

    def _mark_missing(
        self,
        listings: Sequence[Listing],
        now: int,
        forget_after: float,
        result: SyncResult,
        shop_id: int | None,
    ) -> None:
        present = [item.listing_id for item in listings]
        placeholders = ",".join("?" * len(present))
        scope, shop = _scope(shop_id)
        absent = f"listing_id NOT IN ({placeholders})" if present else "1"
        absent += f" AND {scope}"
        # Never-notified listings are tracked too, so that stale new notices are discarded
        result.newly_missing = [
            row[0]
            for row in self._db.execute(
                f"""
                UPDATE listings SET missing_since = ?
                WHERE {absent} AND missing_since IS NULL AND gone_since IS NULL
                RETURNING listing_id
                """,  # only placeholders and constant conditions are interpolated
                (now, *present, *shop),
            ).fetchall()
        ]
        result.missing = len(result.newly_missing)
        cutoff = int(now - forget_after)
        result.gone = [
            Listing.model_validate_json(row[0])
            for row in self._db.execute(
                f"""
                UPDATE listings SET gone_since = ?
                WHERE missing_since IS NOT NULL AND gone_since IS NULL AND last_seen < ?
                    AND {scope}
                RETURNING result
                """,  # only the constant condition is interpolated
                (now, cutoff, *shop),
            ).fetchall()
        ]
        for item in result.gone:
            self._event(item.listing_id, now, "gone")

    def missing_without_state(self, shop_id: int | None = None) -> list[int]:
        """Missing listings whose Etsy state hasn't been looked up yet.

        Covers listings whose state lookup failed before, so that it is retried on a
        later poll instead of leaving them in an unknown state forever. Only a state
        recorded since the current ``missing_since`` counts: a listing that went
        missing again after an earlier state is still looked up afresh.
        """
        placeholders = ",".join("?" * len(_MISSING_STATES))
        scope, shop = _scope(shop_id)
        return [
            row[0]
            for row in self._db.execute(
                f"""
                SELECT listing_id FROM listings
                WHERE missing_since IS NOT NULL AND gone_since IS NULL
                    AND sold_out_since IS NULL AND {scope}
                    AND NOT EXISTS (
                        SELECT 1 FROM listing_events e
                        WHERE e.listing_id = listings.listing_id
                            AND e.event IN ({placeholders})
                            AND e.time >= listings.missing_since
                    )
                ORDER BY listing_id
                """,  # only placeholders and constant conditions are interpolated
                (*shop, *_MISSING_STATES),
            )
        ]

    def record_states(self, states: dict[int, str], result: SyncResult) -> None:
        """Record the Etsy state of listings that went missing (sold_out, inactive, …)."""
        now = int(time.time())
        with self._db:
            for listing_id, state in states.items():
                known = self._db.execute(
                    "SELECT 1 FROM listings WHERE listing_id = ?", (listing_id,)
                ).fetchone()
                if state == "active" or known is None:
                    continue  # a gap in Etsy's listing index, or not ours
                self._event(listing_id, now, state)
                if state != "sold_out":
                    continue
                first_seen, pending = self._db.execute(
                    "UPDATE listings SET sold_out_since = ? WHERE listing_id = ? "
                    "RETURNING first_seen, pending",
                    (now, listing_id),
                ).fetchone()
                result.sold_out += 1
                self._queue(
                    listing_id, pending, [Notice(kind="sold_out", first_seen=_ts(first_seen))]
                )

    def record_initial(self, listings: Iterable[Listing]) -> None:
        """Record the listings found on the first run, without notifying them."""
        now = int(time.time())
        with self._db:
            for item in listings:
                self.outbox.record(item.listing_id)
                updated = self._db.execute(
                    """
                    UPDATE listings SET notified_date = ?, filtered = 0, pending = NULL,
                        notified_price = COALESCE(json_extract(result, '$.price'), notified_price)
                    WHERE listing_id = ? AND (pending IS NOT NULL OR filtered = 1)
                    """,
                    (now, item.listing_id),
                ).rowcount
                if updated:
                    self._event(item.listing_id, now, "recorded")

    def drop_disabled(self) -> list[Listing]:
        """Drop queued notices of events that are no longer enabled (``NOTIFY_EVENTS``).

        Returns the listings left without any notice, for logging.
        """
        enabled = sorted(self.events_settings.enabled)
        placeholders = ",".join("?" * len(enabled))
        with self._db:
            dropped = {
                row[0]
                for row in self._db.execute(
                    f"""DELETE FROM notification_outbox
                        WHERE json_extract(notice, '$.kind') NOT IN ({placeholders})
                        RETURNING listing_id""",
                    enabled,
                ).fetchall()
            }
            # Another enabled notice still queued for a target becomes the pending one
            rows = self._db.execute(
                f"""
                UPDATE listings SET pending = (
                    SELECT o.notice FROM notification_outbox o
                    WHERE o.listing_id = listings.listing_id ORDER BY o.queued LIMIT 1)
                WHERE pending IS NOT NULL
                    AND json_extract(pending, '$.kind') NOT IN ({placeholders})
                RETURNING result, pending
                """,  # only placeholders are interpolated
                enabled,
            ).fetchall()
            gone = {
                Listing.model_validate_json(result).listing_id: result
                for result, pending in rows
                if pending is None
            }
            # With targets, a listing without queued rows has nothing left to send, even
            # if its pending notice is enabled (rows hold the notices per group)
            if self.outbox.routes:
                self.outbox.clear_finished()
                for listing_id in sorted(dropped - gone.keys()):
                    result, pending = self._db.execute(
                        "SELECT result, pending FROM listings WHERE listing_id = ?", (listing_id,)
                    ).fetchone()
                    if pending is None:
                        gone[listing_id] = result
        return [Listing.model_validate_json(result) for result in gone.values()]

    def register_shops(self, shops: Sequence[Shop]) -> None:
        """Record the configured shops as active, all others as inactive (their data is kept).

        Listings and polls recorded without a shop (before schema 6, if the shop wasn't
        known) belong to the only configured shop; with several shops, a listing is
        assigned once it is seen in one.
        """
        with self._db:
            self._db.execute("UPDATE shops SET active = 0")
            for shop in shops:
                self._db.execute(
                    """
                    INSERT INTO shops (shop_id, name, active, config) VALUES (?, ?, 1, ?)
                    ON CONFLICT (shop_id) DO UPDATE SET
                        name = COALESCE(excluded.name, name), active = 1, config = excluded.config
                    """,
                    (shop.shop_id, shop.name, shop.summary()),
                )
            if len(shops) == 1:
                for table in ("listings", "polls"):
                    self._db.execute(
                        f"UPDATE {table} SET shop_id = ? WHERE shop_id IS NULL",  # constant
                        (shops[0].shop_id,),
                    )
            # Shops of earlier data that are no longer configured (e.g. the shop of a
            # database of version 1.x when another one is configured now)
            for table in ("listings", "polls"):
                self._db.execute(
                    f"""INSERT OR IGNORE INTO shops (shop_id, active)
                        SELECT DISTINCT shop_id, 0 FROM {table} WHERE shop_id IS NOT NULL
                    """  # only the constant table names are interpolated
                )
        for shop_id, name, count in self._db.execute(
            """
            SELECT s.shop_id, s.name, COUNT(*) FROM listings l JOIN shops s USING (shop_id)
            WHERE s.active = 0 AND l.pending IS NOT NULL GROUP BY s.shop_id ORDER BY s.shop_id
            """
        ).fetchall():
            log.warning(
                "%s is no longer configured: %d notification(s) of it stay queued and are "
                "sent if it is configured again",
                name or f"shop {shop_id}",
                count,
            )
        unassigned = self._db.execute(
            "SELECT COUNT(*) FROM listings WHERE shop_id IS NULL AND gone_since IS NULL"
        ).fetchone()[0]
        if unassigned:
            log.warning(
                "%d listing(s) of an earlier version don't belong to a shop yet - they are "
                "assigned once seen in one of the shops; their notifications wait until then",
                unassigned,
            )

    def shops(self) -> list[ShopRow]:
        """All shops ever watched, the active ones first."""
        return [
            ShopRow(
                shop_id=row[0],
                name=row[1],
                active=bool(row[2]),
                config=json.loads(row[3]) if row[3] else {},
                last_poll=_optional_ts(row[4]),
            )
            for row in self._db.execute(
                "SELECT shop_id, name, active, config, last_poll FROM shops "
                "ORDER BY active DESC, shop_id"
            )
        ]

    def listing_shops(self, listing_ids: Collection[int]) -> dict[int, int]:
        """The shop of each of these listings that has one."""
        placeholders = ",".join("?" * len(listing_ids))
        return dict(
            self._db.execute(
                f"SELECT listing_id, shop_id FROM listings WHERE listing_id IN ({placeholders}) "
                "AND shop_id IS NOT NULL",  # only placeholders are interpolated
                tuple(listing_ids),
            ).fetchall()
        )

    def poll_shops(self, since: float = 0) -> dict[int, int]:
        """The shop of each poll since ``since`` that has one, by poll ID."""
        return dict(
            self._db.execute(
                "SELECT id, shop_id FROM polls WHERE time >= ? AND shop_id IS NOT NULL", (since,)
            ).fetchall()
        )

    def last_listing_counts(self) -> dict[int, int]:
        """Per shop, the active listings Etsy reported in its last successful poll."""
        return dict(
            self._db.execute(
                """
                SELECT shop_id, reported FROM polls p
                WHERE shop_id IS NOT NULL AND reported IS NOT NULL AND id = (
                    SELECT MAX(id) FROM polls q
                    WHERE q.shop_id = p.shop_id AND q.reported IS NOT NULL)
                """
            ).fetchall()
        )

    def mark_as_filtered(self, listings: Iterable[tuple[Listing, str]]) -> None:
        """Mark pending listings as filtered out, so they are not notified.

        Filtered new listings (and those back in the shop or restocked) are checked again
        on every poll while they are in the shop; other notices are just dropped.
        """
        now = int(time.time())
        with self._db:
            for item, reason in listings:
                self.outbox.discard(item.listing_id)
                updated = self._db.execute(
                    """
                    UPDATE listings SET notified_date = ?, pending = NULL,
                        filtered = CASE WHEN ? THEN 1 ELSE filtered END
                    WHERE listing_id = ? AND pending IS NOT NULL
                    """,
                    (now, item.kind in _APPEARANCES, item.listing_id),
                ).rowcount
                if updated:
                    self._event(item.listing_id, now, "filtered", reason=reason)

    def record_poll(
        self,
        *,
        reported: int | None = None,
        received: int | None = None,
        complete: bool | None = None,
        result: SyncResult | None = None,
        error: str | None = None,
        shop_id: int | None = None,
        interval: float | None = None,
        quota: tuple[int, int] | None = None,
    ) -> None:
        """Record a poll (of ``shop_id``) and delete polls older than the retention.

        ``interval`` is the effective poll interval, ``quota`` Etsy's daily request limit
        and the requests left of it.
        """
        now = int(time.time())
        result = result or SyncResult()
        with self._db:
            self._db.execute(
                """
                INSERT INTO polls (time, reported, received, complete, new, back, missing,
                                   gone, filtered, restocked, sold_out, error, shop_id,
                                   interval, quota_limit, quota_remaining)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    now,
                    reported,
                    received,
                    complete,
                    result.new,
                    result.back,
                    result.missing,
                    len(result.gone),
                    result.filtered,
                    result.restocked,
                    result.sold_out,
                    error,
                    shop_id,
                    None if interval is None else round(interval),
                    *(quota or (None, None)),
                ),
            )
            if shop_id is not None:
                self._db.execute("UPDATE shops SET last_poll = ? WHERE shop_id = ?", (now, shop_id))
            self._db.execute("DELETE FROM polls WHERE time < ?", (now - self._poll_history,))

    def incomplete_since(self, shop_id: int | None = None) -> datetime | None:
        """Start of the current series of incomplete polls, if the last one was incomplete."""
        scope, shop = _scope(shop_id)
        row = self._db.execute(
            f"""
            SELECT MIN(time) FROM polls
            WHERE complete = 0 AND {scope}
                AND time > COALESCE((SELECT MAX(time) FROM polls WHERE complete = 1
                                     AND {scope}), 0)
            """,  # only the constant condition is interpolated
            (*shop, *shop),
        ).fetchone()
        return _ts(row[0]) if row[0] is not None else None

    # -- history --------------------------------------------------------------

    def events(
        self,
        *,
        listing_id: int | None = None,
        since: float = 0,
        kinds: Collection[str] = (),
        text: str | None = None,
        before: int | None = None,
        limit: int | None = None,
        newest_first: bool = False,
        shop_id: int | None = None,
        active_only: bool = False,
    ) -> list[Event]:
        """The recorded events, oldest first unless ``newest_first``.

        ``kinds`` keeps only these events, ``text`` those of listings whose title contains
        it (ignoring the case of ASCII letters). ``before`` keeps the events older than the
        event with this ID, to page through them ``limit`` at a time. ``shop_id`` and
        ``active_only`` select the shops, see ``_shops``.
        """
        shops, params = _shops(shop_id, active_only, "l.shop_id")
        query = f"""
            SELECT e.id, e.listing_id, e.time, e.event, e.details, l.result, l.shop_id, s.name
            FROM listing_events e JOIN listings l USING (listing_id)
            LEFT JOIN shops s ON s.shop_id = l.shop_id
            WHERE {shops} AND e.time >= ?
        """  # only the constant condition is interpolated
        params.append(since)
        if listing_id is not None:
            query += " AND e.listing_id = ?"
            params.append(listing_id)
        if kinds:
            # only placeholders are interpolated, here and for the sort order below
            query += f" AND e.event IN ({','.join('?' * len(kinds))})"
            params += kinds
        if text:
            query += r" AND json_extract(l.result, '$.title') LIKE ? ESCAPE '\'"
            params.append(f"%{_escape_like(text)}%")
        if before is not None:
            self._check_cursor("listing_events", "id", before)
            query += " AND (e.time, e.id) < (SELECT time, id FROM listing_events WHERE id = ?)"
            params.append(before)
        order = "DESC" if newest_first else "ASC"
        query += f" ORDER BY e.time {order}, e.id {order}"
        if limit is not None:
            query += " LIMIT ?"
            params.append(limit)
        return [
            Event(
                id=row[0],
                listing_id=row[1],
                time=_ts(row[2]),
                event=row[3],
                details=json.loads(row[4]) if row[4] else {},
                title=Listing.model_validate_json(row[5]).title,
                shop_id=row[6],
                shop_name=row[7],
            )
            for row in self._db.execute(query, params)
        ]

    def _check_cursor(self, table: str, column: str, value: int) -> None:
        # only called with the constant table and column names above
        query = f"SELECT 1 FROM {table} WHERE {column} = ?"
        if self._db.execute(query, (value,)).fetchone() is None:
            raise UnknownCursorError(value)

    def listing(self, listing_id: int) -> StoredListing | None:
        """The latest recorded state of a listing, or None if it isn't known."""
        row = self._db.execute(
            f"SELECT {_STORED_COLUMNS} FROM listings WHERE listing_id = ?",  # constant
            (listing_id,),
        ).fetchone()
        return None if row is None else _stored(row)

    def listings(
        self,
        *,
        status: str | None = None,
        text: str | None = None,
        sort: str = "newest",
        before: int | None = None,
        limit: int | None = None,
        shop_id: int | None = None,
        active_only: bool = False,
    ) -> list[StoredListing]:
        """The listings in the order ``sort`` (a key of ``SORTS``), the newest by default.

        ``status`` (a key of ``STATUSES``) and ``text`` (in the title, ignoring the case of
        ASCII letters) filter them; ``before`` keeps those after the listing with this ID
        in the order ``newest``, to page through them ``limit`` at a time. ``shop_id`` and
        ``active_only`` select the shops, see ``_shops``.
        """
        if before is not None and sort != "newest":
            raise ValueError("before only works with the order newest")
        shops, params = _shops(shop_id, active_only)
        query = f"SELECT {_STORED_COLUMNS} FROM listings WHERE {shops}"  # constant
        if status is not None:
            query += f" AND {STATUSES[status]}"  # only the constant conditions above
        if text:
            query += r" AND json_extract(result, '$.title') LIKE ? ESCAPE '\'"
            params.append(f"%{_escape_like(text)}%")
        if before is not None:
            self._check_cursor("listings", "listing_id", before)
            query += (
                " AND (first_seen, listing_id) <"
                " (SELECT first_seen, listing_id FROM listings WHERE listing_id = ?)"
            )
            params.append(before)
        query += f" ORDER BY {SORTS[sort]}"  # only the constant orders above
        if limit is not None:
            query += " LIMIT ?"
            params.append(limit)
        return [_stored(row) for row in self._db.execute(query, params)]

    def listing_counts(
        self, *, shop_id: int | None = None, active_only: bool = False
    ) -> dict[str, int]:
        """How many listings (of the shops, see ``_shops``) have each status."""
        sums = ", ".join(f"COALESCE(SUM({condition}), 0)" for condition in STATUSES.values())
        shops, params = _shops(shop_id, active_only)
        row = self._db.execute(
            f"SELECT {sums} FROM listings WHERE {shops}",  # constant conditions
            params,
        ).fetchone()
        return dict(zip(STATUSES, row, strict=True))

    def pending_count(self, shop_id: int) -> int:
        """How many listings of the shop have a notification waiting."""
        return int(
            self._db.execute(
                "SELECT COUNT(*) FROM listings WHERE shop_id = ? AND pending IS NOT NULL",
                (shop_id,),
            ).fetchone()[0]
        )

    # -- images ---------------------------------------------------------------

    def listings_needing_images(self, limit: int, shop_id: int | None = None) -> list[int]:
        """Listings in the shop whose image wasn't looked up since they last changed."""
        scope, shop = _scope(shop_id)
        return [
            row[0]
            for row in self._db.execute(
                f"""
                SELECT listing_id FROM listings
                WHERE {STATUSES["listed"]} AND {scope}
                    AND (image_checked IS NULL
                        OR image_checked != json_extract(result, '$.last_modified_timestamp'))
                ORDER BY first_seen DESC, listing_id DESC LIMIT ?
                """,  # only the constant conditions are interpolated
                (*shop, limit),
            )
        ]

    def record_images(self, listing_ids: Iterable[int], images: dict[int, ListingImage]) -> None:
        """Store the images looked up for ``listing_ids``; those without one have none."""
        with self._db:
            for listing_id in listing_ids:
                image = images.get(listing_id)
                self._db.execute(
                    """
                    UPDATE listings SET image_url = ?, thumbnail_url = ?,
                        image_checked = json_extract(result, '$.last_modified_timestamp')
                    WHERE listing_id = ?
                    """,
                    (
                        image.url if image else None,
                        image.thumbnail_url if image else None,
                        listing_id,
                    ),
                )

    def image_urls(self, listing_ids: Sequence[int]) -> dict[int, str]:
        """The stored main images (570 pixels wide) of these listings, if any."""
        if not listing_ids:
            return {}
        placeholders = ",".join("?" * len(listing_ids))
        return dict(
            self._db.execute(
                f"""
                SELECT listing_id, image_url FROM listings
                WHERE listing_id IN ({placeholders}) AND image_url IS NOT NULL
                """,  # only placeholders are interpolated
                listing_ids,
            ).fetchall()
        )

    def seen_since(self, since: float, shop_id: int | None = None) -> list[Listing]:
        """The latest state of the listings seen (in the shop) since ``since``, newest first."""
        scope, shop = _scope(shop_id)
        return [
            Listing.model_validate_json(row[0])
            for row in self._db.execute(
                f"SELECT result FROM listings WHERE last_seen >= ? AND {scope} "
                "ORDER BY first_seen DESC, listing_id DESC",  # constant condition
                (since, *shop),
            )
        ]

    def polls(
        self,
        *,
        since: float = 0,
        before: int | None = None,
        limit: int | None = None,
        newest_first: bool = False,
        shop_id: int | None = None,
        active_only: bool = False,
        succeeded: bool = False,
    ) -> list[Poll]:
        """The recorded polls, oldest first unless ``newest_first``.

        ``before`` keeps the polls older than the poll with this ID, to page through them
        ``limit`` at a time. ``shop_id`` and ``active_only`` select the shops, see
        ``_shops``; ``succeeded`` keeps the polls that got the listings from Etsy.
        """
        shops, params = _shops(shop_id, active_only, "p.shop_id")
        query = f"""
            SELECT p.id, p.time, p.reported, p.received, p.complete, p.new, p.back, p.missing,
                   p.gone, p.filtered, p.restocked, p.sold_out, p.error, p.shop_id, s.name,
                   p.interval, p.quota_limit, p.quota_remaining
            FROM polls p LEFT JOIN shops s ON s.shop_id = p.shop_id
            WHERE {shops} AND p.time >= ?
        """  # only the constant condition is interpolated
        params.append(since)
        if succeeded:
            query += " AND p.reported IS NOT NULL"
        if before is not None:
            self._check_cursor("polls", "id", before)
            query += " AND (p.time, p.id) < (SELECT time, id FROM polls WHERE id = ?)"
            params.append(before)
        order = "DESC" if newest_first else "ASC"
        query += f" ORDER BY p.time {order}, p.id {order}"
        if limit is not None:
            query += " LIMIT ?"
            params.append(limit)
        return [
            Poll(
                id=row[0],
                time=_ts(row[1]),
                reported=row[2],
                received=row[3],
                complete=None if row[4] is None else bool(row[4]),
                new=row[5],
                back=row[6],
                missing=row[7],
                gone=row[8],
                filtered=row[9],
                restocked=row[10],
                sold_out=row[11],
                error=row[12],
                shop_id=row[13],
                shop_name=row[14],
                interval=row[15],
                quota_limit=row[16],
                quota_remaining=row[17],
            )
            for row in self._db.execute(query, params)
        ]


def _scope(shop_id: int | None, column: str = "shop_id") -> tuple[str, tuple[int, ...]]:
    """SQL condition (with its parameters) for the rows of a shop; all rows without one."""
    return ("1", ()) if shop_id is None else (f"{column} = ?", (shop_id,))


def _shops(
    shop_id: int | None, active_only: bool, column: str = "shop_id"
) -> tuple[str, list[Any]]:
    """SQL condition (with its parameters) for the rows of the shop ``shop_id``.

    Without one, all rows; with ``active_only`` all but those of shops no longer watched -
    rows without a shop (1.x data not assigned yet) are kept.
    """
    if shop_id is not None:
        return f"{column} = ?", [shop_id]
    if active_only:
        return (
            f"({column} IS NULL OR {column} NOT IN (SELECT shop_id FROM shops WHERE active = 0))",
            [],
        )
    return "1", []


def _escape_like(text: str) -> str:
    """Make ``text`` match literally in a LIKE pattern with ``ESCAPE '\\'``."""
    return text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
