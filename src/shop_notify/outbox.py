"""Durable, coalescing delivery queue; network I/O never runs in a transaction."""

import json
import sqlite3
import time
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal

from shop_notify.models import EVENTS, Listing, Money, Notice
from shop_notify.scheduling import Schedule

SCHEMA = """
CREATE TABLE IF NOT EXISTS delivery_groups (
    name TEXT PRIMARY KEY,
    digest_slot REAL
);
CREATE TABLE IF NOT EXISTS recipient_prices (
    listing_id INTEGER NOT NULL REFERENCES listings(listing_id),
    group_name TEXT NOT NULL,
    price TEXT,
    known INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (listing_id, group_name)
);
CREATE TABLE IF NOT EXISTS notification_outbox (
    listing_id INTEGER NOT NULL REFERENCES listings(listing_id),
    target TEXT NOT NULL,
    group_name TEXT NOT NULL,
    notice TEXT NOT NULL,
    queued REAL NOT NULL,
    digest_slot REAL,
    quiet_deferred INTEGER NOT NULL DEFAULT 0,
    attempts INTEGER NOT NULL DEFAULT 0,
    failed REAL,
    PRIMARY KEY (listing_id, target)
);
CREATE TABLE IF NOT EXISTS delivery_metadata (key TEXT PRIMARY KEY);
CREATE TABLE IF NOT EXISTS delivery_schedule (
    group_name TEXT PRIMARY KEY,
    signature TEXT NOT NULL
);
"""

# Listings whose notifications are held, i.e. kept but neither delivered, re-routed nor
# finished: those of a shop that is no longer configured, and with several configured
# shops those without a shop yet (from before schema 6), until a poll assigns one.
# A shop not registered at all (no row in ``shops``) isn't held.
HELD = """(
    ({alias}.shop_id IS NULL AND (SELECT COUNT(*) FROM shops WHERE active = 1) > 1)
    OR EXISTS (SELECT 1 FROM shops h WHERE h.shop_id = {alias}.shop_id AND h.active = 0)
)"""

# Key in ``store_metadata`` while the first run of a shop (its ID is appended) isn't
# finished: its listings are queued, but it isn't settled yet that they are notified
FIRST_RUN = "first_run:"
FIRST_RUN_UNFINISHED = f"""EXISTS (
    SELECT 1 FROM store_metadata m WHERE m.key = '{FIRST_RUN}' || l.shop_id
)"""

# A failed delivery is retried after a minute, then after twice as long each time
RETRY_DELAY = 60
MAX_RETRY_DELAY = 3600
# When a row ``o`` of the outbox may be tried again; 0 if it hasn't failed
RETRY_AT = f"""COALESCE(
    o.failed + MIN({RETRY_DELAY} << MIN(o.attempts - 1, 10), {MAX_RETRY_DELAY}), 0
)"""

# The listing events a notice of each kind arises from
_SOURCE_EVENTS = {
    "new": ("new", "back"),
    "price_drop": ("price_changed",),
    "price_rise": ("price_changed",),
}


@dataclass(frozen=True)
class GroupQueue:
    """The queued deliveries of a delivery group; target identities are never exposed."""

    name: str
    """The digest group (an Apprise tag), or ``immediate`` for the targets without one."""
    cadence: str
    """``immediate``, ``daily`` or ``weekly``."""
    next_digest: datetime | None
    """The next digest slot; None for immediate delivery."""
    queued: int
    """Queued deliveries, one per listing and target."""
    listings: int
    """Listings with a queued delivery."""
    failed: int
    """Queued deliveries that failed at least once and are retried."""
    last_failure: datetime | None
    held: int
    """Queued deliveries held: of shops no longer watched or whose first run isn't
    finished, or of listings without a shop."""
    next_due: datetime | None
    """When the earliest of the other queued deliveries is due (sent with the next poll
    from then on); None if there is none."""


def queue_summary(db: sqlite3.Connection) -> list[GroupQueue]:
    """The queued deliveries per delivery group, the immediate one first."""
    groups = dict.fromkeys(
        row[0]
        for row in db.execute(
            "SELECT name FROM delivery_groups UNION SELECT group_name FROM notification_outbox "
            "ORDER BY 1"
        )
    )
    result = []
    for group in groups:
        slot, signature = db.execute(
            """SELECT (SELECT digest_slot FROM delivery_groups WHERE name = ?),
                      (SELECT signature FROM delivery_schedule WHERE group_name = ?)""",
            (group, group),
        ).fetchone()
        queued, listings, failed, last_failure, held, due = db.execute(
            f"""SELECT COUNT(*), COUNT(DISTINCT o.listing_id), COALESCE(SUM(o.attempts > 0), 0),
                      MAX(o.failed), COALESCE(SUM(h.held), 0),
                      MIN(CASE WHEN NOT h.held
                          THEN MAX(o.queued, COALESCE(o.digest_slot, 0), {RETRY_AT}) END)
               FROM notification_outbox o JOIN (
                   SELECT listing_id, ({HELD.format(alias="l")} OR {FIRST_RUN_UNFINISHED}) AS held
                   FROM listings l
               ) h USING (listing_id)
               WHERE o.group_name = ?""",  # constant expressions
            (group,),
        ).fetchone()
        result.append(
            GroupQueue(
                name=group or "immediate",
                cadence=json.loads(signature)[0] if signature else "immediate",
                next_digest=_time(slot),
                queued=queued,
                listings=listings,
                failed=failed,
                last_failure=_time(last_failure),
                held=held,
                next_due=_time(due),
            )
        )
    return result


def _time(value: float | None) -> datetime | None:
    return None if value is None else datetime.fromtimestamp(value, tz=UTC)


class Outbox:
    def __init__(
        self,
        db: sqlite3.Connection,
        routes: dict[str, str],
        schedule: Schedule,
        price_change_percent: Decimal = Decimal(5),
        *,
        target_shops: Mapping[str, frozenset[int] | None] | None = None,
    ) -> None:
        self.price_change_percent = price_change_percent
        self.db = db
        self.routes = routes
        self.schedule = schedule
        # The shops each target receives; None (or a target not listed) = all shops
        self.target_shops = dict(target_shops or {})
        # Without delivery routes (including a first-run-only console) the notices
        # stay in ``listings.pending``; they are queued once a route exists.
        if not routes:
            return
        now = time.time()
        with db:
            for group in set(routes.values()):
                self._schedule_group(group, now)
                self._baselines(group)
            # Removed/reassigned targets must not hold the queue open forever. A change
            # of credentials changes the hashed identity; it never exposes a URL in SQLite.
            removed: dict[int, float] = {}
            # The shops of held listings are unknown or not watched: they are re-routed
            # once they are watched again.
            for listing_id, target, group, queued, shop_id, held in db.execute(
                f"""SELECT o.listing_id, o.target, o.group_name, o.queued, l.shop_id,
                       {HELD.format(alias="l")}
                   FROM notification_outbox o JOIN listings l USING (listing_id)"""
            ).fetchall():
                routed = held or self.receives(target, shop_id)
                if routes.get(target) != group or not routed:
                    removed[listing_id] = min(queued, removed.get(listing_id, queued))
                    db.execute(
                        "DELETE FROM notification_outbox WHERE listing_id = ? AND target = ?",
                        (listing_id, target),
                    )
            # A notice already delivered to another target since it was queued is
            # finished once its remaining targets are removed; it is never queued again.
            delivered = {
                listing_id
                for listing_id, queued in removed.items()
                if db.execute(
                    """SELECT 1 FROM listing_events WHERE listing_id = ?
                       AND event = 'notified' AND time >= ?""",
                    (listing_id, int(queued)),
                ).fetchone()
            }
            # Notices waiting without any queued delivery: from before the outbox
            # existed, polled while no target was configured, or whose targets were all
            # removed before any delivery - these are queued for the current targets.
            # Held listings wait until they are watched again.
            for listing_id, notice in db.execute(
                f"""SELECT listing_id, pending FROM listings WHERE pending IS NOT NULL
                   AND NOT EXISTS (SELECT 1 FROM notification_outbox o
                                   WHERE o.listing_id = listings.listing_id)
                   AND NOT {HELD.format(alias="listings")}"""
            ).fetchall():
                if listing_id not in delivered:
                    self.requeue(listing_id, Notice.model_validate_json(notice))
            self.clear_finished()
            db.execute("INSERT OR IGNORE INTO delivery_metadata VALUES ('initialized')")

    def requeue(self, listing_id: int, notice: Notice) -> None:
        """Queue a waiting notice that lost its queued rows, e.g. while it was held.

        Groups that were notified of it since it arose (its latest event of that kind)
        don't get it again; a notification recorded without its group (before 1.9)
        counts for all groups.
        """
        events = _SOURCE_EVENTS.get(notice.kind, (notice.kind,))
        placeholders = ",".join("?" * len(events))
        groups = {
            row[0]
            for row in self.db.execute(
                f"""SELECT DISTINCT json_extract(details, '$.group') FROM listing_events
                    WHERE listing_id = ? AND event = 'notified'
                      AND json_extract(details, '$.kind') = ?
                      AND time >= COALESCE((SELECT MAX(time) FROM listing_events
                          WHERE listing_id = ? AND event IN ({placeholders})), 0)
                """,  # only placeholders are interpolated
                (listing_id, notice.kind, listing_id, *events),
            )
        }
        if None in groups:
            return
        per_group = {
            group: [] if group in groups else [notice] for group in set(self.routes.values())
        }
        self.queue(listing_id, [notice], per_group=per_group)

    def receives(self, target: str, shop_id: int | None) -> bool:
        """Whether ``target`` receives the notifications of the shop ``shop_id``."""
        shops = self.target_shops.get(target)
        return shops is None or shop_id in shops

    def _schedule_group(self, group: str, now: float) -> None:
        """Bring the group's digest slot in line with the current schedule."""
        signature = self.schedule.signature(group)
        stored = self.db.execute(
            """SELECT g.digest_slot, s.signature FROM delivery_groups g
               LEFT JOIN delivery_schedule s ON s.group_name = g.name WHERE g.name = ?""",
            (group,),
        ).fetchone()
        old_slot, old_signature = stored if stored else (None, None)
        if signature is None:
            slot = None
            # Queued digest rows of a group that became immediate are due now
            self.db.execute(
                "UPDATE notification_outbox SET digest_slot = NULL WHERE group_name = ?", (group,)
            )
            self.db.execute("DELETE FROM delivery_schedule WHERE group_name = ?", (group,))
        else:
            slot = self.schedule.next_slot(group, now)
            # Keep a slot of an unchanged schedule (also a due one); databases of 1.9.0
            # have no signature yet: then only a slot later than the next one moves.
            unchanged = old_signature == signature or bool(stored and old_signature is None)
            if unchanged and old_slot is not None and old_slot <= slot:
                slot = old_slot
            self.db.execute(
                "UPDATE notification_outbox SET digest_slot = ? "
                "WHERE group_name = ? AND digest_slot IS ?",
                (slot, group, old_slot),
            )
            self.db.execute(
                "INSERT OR REPLACE INTO delivery_schedule VALUES (?, ?)", (group, signature)
            )
        self.db.execute("INSERT OR REPLACE INTO delivery_groups VALUES (?, ?)", (group, slot))

    def _baselines(self, group: str, listing_id: int | None = None) -> None:
        # Only the one-time migration inherits legacy lowest prices. Later groups
        # start at the current price; INSERT OR IGNORE preserves existing baselines.
        self.db.execute(
            """INSERT OR IGNORE INTO recipient_prices
               SELECT listing_id, ?, CASE WHEN EXISTS (
                           SELECT 1 FROM delivery_metadata WHERE key = 'initialized'
                       ) THEN json_extract(result, '$.price')
                       ELSE COALESCE(notified_price, json_extract(result, '$.price')) END,
                      notified_date IS NOT NULL AND (filtered = 0 OR EXISTS (
                          SELECT 1 FROM listing_events e WHERE e.listing_id = listings.listing_id
                              AND e.event IN ('notified', 'recorded')
                      )) FROM listings
               WHERE ? IS NULL OR listing_id = ?""",
            (group, listing_id, listing_id),
        )

    def prices(self, listing_id: int) -> dict[str, Money | None]:
        return {
            group: Money.model_validate_json(price) if price else None
            for group, price in self.db.execute(
                "SELECT group_name, price FROM recipient_prices WHERE listing_id = ?",
                (listing_id,),
            )
            if group in self.routes.values()
        }

    def queue(
        self,
        listing_id: int,
        candidates: Iterable[Notice],
        *,
        per_group: dict[str, list[Notice]] | None = None,
    ) -> None:
        candidates = list(candidates)
        shop_id = self.db.execute(
            "SELECT (SELECT shop_id FROM listings WHERE listing_id = ?)", (listing_id,)
        ).fetchone()[0]
        for group in set(self.routes.values()):
            self._baselines(group, listing_id)
            notices = per_group[group] if per_group is not None else candidates
            if not notices:
                continue
            notice = notices[0]
            for target, target_group in self.routes.items():
                if group != target_group or not self.receives(target, shop_id):
                    continue
                row = self.db.execute(
                    "SELECT notice, digest_slot, quiet_deferred FROM notification_outbox "
                    "WHERE listing_id = ? AND target = ?",
                    (listing_id, target),
                ).fetchone()
                if row:
                    waiting = Notice.model_validate_json(row[0]).kind
                    if not (notice.kind == "sold_out" and waiting != "new") and (
                        EVENTS.index(waiting) <= EVENTS.index(notice.kind)
                    ):
                        continue
                slot = (
                    row[1]
                    if row
                    else self.db.execute(
                        "SELECT digest_slot FROM delivery_groups WHERE name = ?", (group,)
                    ).fetchone()[0]
                )
                quiet_deferred = bool(row and row[2]) or self.schedule.quiet(time.time())
                self.db.execute(
                    # A coalesced notice keeps the failed attempts of the one it replaces
                    """INSERT INTO notification_outbox
                       (listing_id, target, group_name, notice, queued, digest_slot, quiet_deferred)
                       VALUES (?, ?, ?, ?, ?, ?, ?)
                       ON CONFLICT (listing_id, target) DO UPDATE SET
                           group_name = excluded.group_name, notice = excluded.notice,
                           queued = excluded.queued, digest_slot = excluded.digest_slot,
                           quiet_deferred = excluded.quiet_deferred""",
                    (
                        listing_id,
                        target,
                        group,
                        notice.model_dump_json(),
                        time.time(),
                        slot,
                        quiet_deferred,
                    ),
                )

    def discard(self, listing_id: int) -> None:
        self.db.execute("DELETE FROM notification_outbox WHERE listing_id = ?", (listing_id,))

    def record(self, listing_id: int) -> None:
        """First-run suppression is a baseline, not a future delivery."""
        self.discard(listing_id)
        self.db.execute(
            """UPDATE recipient_prices SET known = 1,
                price = (SELECT json_extract(result, '$.price') FROM listings WHERE listing_id = ?)
               WHERE listing_id = ?""",
            (listing_id, listing_id),
        )

    def ready(self, now: float) -> dict[str, list[Listing]]:
        """The deliveries due now per target, without those waiting for their retry."""
        if not self.routes:
            return {}
        with self.db:
            self.db.execute(
                """DELETE FROM notification_outbox AS o
                   WHERE json_extract(notice, '$.kind') = 'new'
                     AND EXISTS (SELECT 1 FROM listings l
                         WHERE l.listing_id = o.listing_id
                           AND (l.gone_since IS NOT NULL OR l.sold_out_since IS NOT NULL))"""
            )
            self.clear_finished()
        if self.schedule.quiet(now):
            with self.db:
                self.db.execute("UPDATE notification_outbox SET quiet_deferred = 1")
            return {}
        batches: dict[str, list[Listing]] = {}
        for target, data, notice, shop_id, shop_name in self.db.execute(
            f"""SELECT o.target, l.result, o.notice, l.shop_id, s.name
               FROM notification_outbox o JOIN listings l USING(listing_id)
               LEFT JOIN shops s ON s.shop_id = l.shop_id
               WHERE (o.digest_slot IS NULL OR o.digest_slot <= ?) AND {RETRY_AT} <= ?
                 AND NOT {HELD.format(alias="l")}
                 AND NOT {FIRST_RUN_UNFINISHED}
               ORDER BY o.queued, o.listing_id""",  # constant conditions
            (now, now),
        ).fetchall():
            item = Listing.model_validate_json(data)
            item.event = Notice.model_validate_json(notice)
            item.shop_id, item.shop_name = shop_id, shop_name
            # A target that no longer receives the shop (e.g. the listing's shop was
            # assigned or watched again since the row was queued) drops the row
            if not self.receives(target, shop_id) or self._obsolete_price(
                item, self.price_change_percent
            ):
                with self.db:
                    self.db.execute(
                        "DELETE FROM notification_outbox WHERE listing_id = ? AND target = ?",
                        (item.listing_id, target),
                    )
                    self.clear_finished()
                continue
            # Quantity and listing data are current, not a snapshot of the enqueue poll.
            if item.event.quantity is not None:
                item.event = item.event.model_copy(update={"quantity": item.quantity})
            batches.setdefault(target, []).append(item)
        return batches

    def quiet_deferred(self, target: str, items: Iterable[Listing]) -> bool:
        listing_ids = [item.listing_id for item in items]
        if not listing_ids:
            return False
        placeholders = ",".join("?" for _ in listing_ids)
        return (
            self.db.execute(
                f"""SELECT 1 FROM notification_outbox
                    WHERE target = ? AND quiet_deferred = 1
                      AND listing_id IN ({placeholders}) LIMIT 1""",
                (target, *listing_ids),
            ).fetchone()
            is not None
        )

    @staticmethod
    def _obsolete_price(item: Listing, threshold: Decimal = Decimal(5)) -> bool:
        notice = item.event
        if notice is None or item.kind not in ("price_drop", "price_rise"):
            return False
        old = notice.previous_price
        if item.price is None or old is None or item.price.currency_code != old.currency_code:
            return True
        if not old.value or abs((item.price.value - old.value) / old.value * 100) < threshold:
            return True
        if item.kind == "price_drop":
            return item.price.value >= old.value
        return item.price.value <= old.value

    def failed(self, target: str, items: Iterable[Listing]) -> None:
        """Count a failed delivery of the queued ``items`` to ``target``."""
        now = time.time()  # the same for all, so that they are retried together
        with self.db:
            for item in items:
                self.db.execute(
                    "UPDATE notification_outbox SET attempts = attempts + 1, failed = ? "
                    "WHERE target = ? AND listing_id = ?",
                    (now, target, item.listing_id),
                )

    def acknowledge(self, target: str, items: Iterable[Listing]) -> None:
        group = self.routes[target]
        with self.db:
            for item in items:
                self.db.execute(
                    "DELETE FROM notification_outbox WHERE target = ? AND listing_id = ?",
                    (target, item.listing_id),
                )
                self._acknowledge_price(group, item)
                self.db.execute(
                    """UPDATE listings SET notified_date = ?, notified_price = CASE
                        WHEN ? IS NULL THEN notified_price
                        WHEN ? IN ('price_rise', 'sold_out') AND notified_price IS NOT NULL
                            THEN notified_price ELSE ? END WHERE listing_id = ?""",
                    (
                        int(time.time()),
                        item.price.model_dump_json() if item.price else None,
                        item.kind,
                        item.price.model_dump_json() if item.price else None,
                        item.listing_id,
                    ),
                )
                self.db.execute(
                    """INSERT INTO listing_events(listing_id, time, event, details)
                       VALUES (?, ?, 'notified', json_object('kind', ?, 'group', ?))""",
                    (item.listing_id, int(time.time()), item.kind, group),
                )
            self.clear_finished()

    def _acknowledge_price(self, group: str, item: Listing) -> None:
        price, known = self.db.execute(
            "SELECT price, known FROM recipient_prices WHERE listing_id = ? AND group_name = ?",
            (item.listing_id, group),
        ).fetchone()
        baseline = Money.model_validate_json(price) if price else None
        keep = baseline is not None and (
            item.kind in ("price_rise", "sold_out")
            or (
                known
                and item.kind in ("new", "price_drop")
                and item.price is not None
                and item.price.currency_code == baseline.currency_code
                and item.price.value >= baseline.value
            )
        )
        if item.price is not None and not keep:
            price = item.price.model_dump_json()
        # Update on *each* success, not only after the whole group succeeds: a
        # retry at a rebounded price mustn't notify successful targets again.
        # Keep the lowest price across partial deliveries of the same drop/new.
        self.db.execute(
            "UPDATE recipient_prices SET price = ?, known = 1 "
            "WHERE listing_id = ? AND group_name = ?",
            (price, item.listing_id, group),
        )

    def advance_slots(self, now: float) -> None:
        if self.schedule.quiet(now):
            return
        # Failed rows keep their own due slot. New arrivals belong to the next
        # slot, rather than producing extra digests for already-successful targets.
        # Held rows (see HELD) aren't delivered, so they wait for the next slot too
        # instead of making an extra digest once they are released.
        with self.db:
            for group in set(self.routes.values()) & self.schedule.groups.keys():
                slot = self.schedule.next_slot(group, now)
                self.db.execute(
                    "UPDATE delivery_groups SET digest_slot = ? "
                    "WHERE name = ? AND digest_slot <= ?",
                    (slot, group, now),
                )
                self.db.execute(
                    f"""UPDATE notification_outbox SET digest_slot = ?
                        WHERE group_name = ? AND digest_slot <= ? AND listing_id IN (
                            SELECT listing_id FROM listings l WHERE {HELD.format(alias="l")})
                    """,  # constant condition
                    (slot, group, now),
                )

    def clear_finished(self) -> None:
        self.db.execute(
            f"""UPDATE listings SET pending = NULL, filtered = 0
               WHERE pending IS NOT NULL AND NOT EXISTS
               (SELECT 1 FROM notification_outbox o WHERE o.listing_id = listings.listing_id)
               AND NOT {HELD.format(alias="listings")}"""  # constant condition
        )
