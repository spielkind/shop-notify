"""One poll of a shop: fetch the listings, record the changes, send the notifications."""

import logging
import math
import time
from collections.abc import Mapping, Sequence

from shop_notify.db import ListingStore, SyncResult
from shop_notify.etsy import PAGE_SIZE, EtsyClient, EtsyError, Quota
from shop_notify.filters import Filters
from shop_notify.filters import split as split_listings
from shop_notify.models import Listing
from shop_notify.notifications import NotificationError, Notifier
from shop_notify.scheduling import Schedule

log = logging.getLogger("shop_notify")


# Images looked up per poll: one request to Etsy
IMAGES_PER_POLL = 100


def refresh_images(client: EtsyClient, store: ListingStore, shop_id: int | None = None) -> None:
    """Look up the main image of new and changed listings in the shop.

    Up to ``IMAGES_PER_POLL`` per poll, so that a shop seen for the first time is filled
    in over a few polls. A failure doesn't stop the poll; it is retried next time.
    """
    listing_ids = store.listings_needing_images(IMAGES_PER_POLL, shop_id)
    if not listing_ids:
        return
    try:
        images = client.listing_images(listing_ids)
    except EtsyError as e:
        message = str(e)
        level = logging.DEBUG if message == store.last_image_lookup_error else logging.WARNING
        log.log(level, "Could not look up listing images: %s", e)
        store.last_image_lookup_error = message
        return
    store.last_image_lookup_error = None
    store.record_images(listing_ids, images)


def add_images(store: ListingStore, listings: Sequence[Listing]) -> list[Listing]:
    """Attach the stored main images; listings without one are notified without."""
    images = store.image_urls([item.listing_id for item in listings])
    return [item.model_copy(update={"image_url": images.get(item.listing_id)}) for item in listings]


QUOTA_WARNING_THRESHOLD = 0.2
# Before Etsy reported the quota of the API key; it differs per key
DEFAULT_DAILY_LIMIT = 5000
# Share of the daily quota the polls may use, leaving room for retries and other tools
QUOTA_SHARE = 0.8


def requests_per_round(store: ListingStore, shop_ids: Sequence[int], last_round: int = 0) -> int:
    """Estimated Etsy requests to poll every shop once.

    The pages of their last listing counts, or the requests of the ``last_round`` if it
    needed more: image and state lookups are rare, but may go on for many rounds.
    """
    counts = store.last_listing_counts()
    pages = sum(max(1, math.ceil(counts.get(shop_id, 0) / PAGE_SIZE)) for shop_id in shop_ids)
    return max(pages, last_round)


def effective_interval(poll_interval: float, requests: int, quota: Quota | None) -> float:
    """Seconds per round of polls, so that the rounds stay within the daily Etsy quota.

    At least ``poll_interval``; longer if the requests of a day would exceed
    ``QUOTA_SHARE`` of the limit, and twice as long while the quota left is low.
    """
    limit = quota.limit if quota and quota.limit else DEFAULT_DAILY_LIMIT
    interval = max(poll_interval, requests * 86400 / (limit * QUOTA_SHARE))
    if quota is not None and quota.fraction_left < QUOTA_WARNING_THRESHOLD:
        interval *= 2
    return interval


def check_quota(client: EtsyClient) -> None:
    """Warn early when the daily Etsy request quota is running low."""
    quota = client.quota
    if quota is None:
        return
    if quota.fraction_left < QUOTA_WARNING_THRESHOLD:
        log.warning(
            "Only %d of %d Etsy API requests left today - consider a larger POLL_INTERVAL",
            quota.remaining,
            quota.limit,
        )
    else:
        log.debug("Etsy API requests left today: %d of %d", quota.remaining, quota.limit)


INCOMPLETE_WARNING_AFTER = 3600


def listings_complete(
    client: EtsyClient, store: ListingStore, forget_after: float, shop_id: int | None = None
) -> bool:
    """Whether to track missing listings, given how complete Etsy's response was.

    Etsy's count of active listings is sometimes ahead of the listings it returns. Such
    a response doesn't mark anything as missing; if it persists for longer than
    ``forget_after`` seconds, it is processed anyway so that nothing is blocked forever.
    """
    if client.listings_complete:
        return True
    since = store.incomplete_since(shop_id)
    duration = 0.0 if since is None else time.time() - since.timestamp()
    counts = (client.listings_received, client.listings_reported)
    if duration > forget_after:
        log.warning(
            "Etsy has returned %d of %d active listings for %.0f h - processing it anyway",
            *counts,
            duration / 3600,
        )
        return True
    if duration > INCOMPLETE_WARNING_AFTER:
        log.warning(
            "Etsy has returned %d of %d active listings for %.0f min - "
            "missing listings are not tracked meanwhile",
            *counts,
            duration / 60,
        )
    else:
        log.info(
            "Etsy returned %d of %d active listings - not tracking missing listings this time",
            *counts,
        )
    return False


LOG_LABELS = {
    "new": "New item",
    "back": "Back in the shop",
    "restocked": "Back in stock",
    "price_drop": "Price drop",
    "price_rise": "Price increase",
    "sold_out": "Sold out",
    "low_stock": "Almost sold out",
}


def describe_notice(item: Listing) -> str:
    """Log line for a notified listing, e.g. "Price drop: Mug (https://…), was 24.99 EUR"."""
    line = f"{LOG_LABELS[item.kind]}: {item.title} ({item.url})"
    notice = item.event
    if notice is None:
        return line
    extra = []
    if notice.last_seen:
        extra.append(f"last seen {notice.last_seen.astimezone():%Y-%m-%d %H:%M}")
    if notice.sold_out_since:
        extra.append(f"sold out since {notice.sold_out_since.astimezone():%Y-%m-%d %H:%M}")
    if notice.previous_price:
        extra.append(f"was {notice.previous_price}")
    if notice.quantity is not None:
        extra.append(f"{notice.quantity} left")
    return ", ".join([line, *extra])


def look_up_states(
    client: EtsyClient, store: ListingStore, result: SyncResult, shop_id: int | None = None
) -> None:
    """Ask Etsy why listings went missing: sold out, deactivated, expired or removed.

    Covers listings missing for the first time this poll and those whose state hasn't
    been looked up yet (e.g. because an earlier lookup failed), so a transient Etsy
    error doesn't leave a listing in an unknown state forever.
    """
    pending = sorted({*result.newly_missing, *store.missing_without_state(shop_id)})
    if not pending:
        return
    try:
        states = client.listing_states(pending)
    except EtsyError as e:
        # The lookup is retried every poll, so don't repeat the same warning each time;
        # log a recurring error once at WARNING, then at DEBUG until it changes or clears.
        message = str(e)
        level = logging.DEBUG if message == store.last_state_lookup_error else logging.WARNING
        log.log(level, "Could not look up the state of missing listings: %s", e)
        store.last_state_lookup_error = message
        return
    store.last_state_lookup_error = None
    store.record_states(states, result)
    for listing_id, state in sorted(states.items()):
        if state != "active":  # otherwise a gap in Etsy's listing index
            log.info("Listing %d is no longer listed: %s", listing_id, state.replace("_", " "))


def select_to_notify(
    store: ListingStore,
    result: SyncResult,
    order: Sequence[Listing],
    filters: Filters | None,
    shop_id: int | None = None,
) -> list[Listing]:
    """The queued listings (of the shop) that pass its filters; the others are recorded
    as filtered."""
    filters = filters or Filters()
    for item in store.drop_disabled():
        log.info("Not notified, event disabled: %s (%s)", item.title, item.url)
    pending, filtered = split_listings(filters, store.pending(order, shop_id))
    store.mark_as_filtered(filtered)
    result.filtered = len(filtered)
    for item, reason in filtered:
        log.info("Filtered (%s): %s (%s)", reason, item.title, item.url)
    passing = [item for item in result.refilter if filters.check(item).passed]
    for item in passing:
        log.info("Now passes the filters: %s (%s)", item.title, item.url)
    return pending + passing


def filter_other_shops(
    store: ListingStore, shop_filters: Mapping[int, Filters], shop_id: int
) -> None:
    """Filter the waiting listings of the shops not polled now, as they are delivered too.

    They were filtered in the poll that queued them, unless it was aborted or the
    filters were changed since.
    """
    for other, filters in shop_filters.items():
        if other == shop_id:
            continue
        _, filtered = split_listings(filters, store.pending(shop_id=other))
        store.mark_as_filtered(filtered)
        for item, reason in filtered:
            log.info("Filtered (%s): %s (%s)", reason, item.title, item.url)


def run_once(
    client: EtsyClient,
    store: ListingStore,
    notifier: Notifier,
    shop_id: int,
    *,
    notify_existing: bool = False,
    forget_after_hours: float = 24,
    filters: Filters | None = None,
    schedule: Schedule | None = None,
    target_shops: Mapping[str, frozenset[int] | None] | None = None,
    shop_label: str | None = None,
    interval: float | None = None,
    shop_filters: Mapping[int, Filters] | None = None,
) -> int:
    """Poll the shop ``shop_id`` once and send the queued notifications.

    Returns the number of notified items. Which events are notified is set in the
    ``store`` (``EventSettings``). On the shop's first run (none of its listings known)
    the existing items are only recorded unless ``notify_existing`` is set; notifiers
    still receive them flagged as ``initial``. Items that don't pass the ``filters`` (of
    this shop) are recorded as filtered; new ones are checked again in every poll while
    they are in the shop, so they are notified once they pass (e.g. after a title
    change). Every poll is recorded, including failed ones. ``target_shops`` limits the
    shops a delivery target receives (see ``Outbox``). ``interval``, the effective poll
    interval, is recorded with the poll (for the API). ``shop_filters`` are the filters
    of all watched shops, for the queued items of the others.
    """
    store.configure_delivery(notifier.routes, schedule or Schedule(), target_shops)
    label = shop_label or f"shop {shop_id}"
    forget_after = forget_after_hours * 3600
    result: SyncResult | None = None

    def record(error: str | None = None) -> None:
        # Etsy's counts only if the listings were stored: a poll with them is successful
        store.record_poll(
            reported=client.listings_reported if result else None,
            received=client.listings_received if result else None,
            complete=client.listings_complete if result else None,
            result=result,
            error=error,
            shop_id=shop_id,
            interval=interval,
            quota=_quota(client),
        )
        if result:
            store.forget_unassigned(forget_after)

    try:
        listings = list(client.active_listings(shop_id))
        log.debug("Fetched %d active listings from %s", len(listings), label)
        check_quota(client)

        # Listings of an earlier version without a shop are known: not a first run then
        first_run = store.first_run_unfinished(shop_id) or (
            store.is_empty(shop_id) and not store.unassigned([item.listing_id for item in listings])
        )
        result = store.sync(
            listings,
            shop_id=shop_id,
            complete=listings_complete(client, store, forget_after, shop_id),
            forget_after=forget_after,
            first_run=first_run,
        )
        look_up_states(client, store, result, shop_id)
        refresh_images(client, store, shop_id)
        for item in result.gone:
            log.info("No longer in the shop: %s (%s), %s", item.title, item.url, label)
        pending = select_to_notify(store, result, listings, filters, shop_id)
        filter_other_shops(store, shop_filters or {}, shop_id)

        if pending and first_run and not notify_existing:
            if not store.outbox.schedule.quiet(time.time()):
                notifier.notify(pending, initial=True)
            store.record_initial(pending)
            log.info(
                "First run: %d existing item(s) recorded for %s, "
                "notifications start with the next new item",
                len(pending),
                label,
            )
            store.finish_first_run(shop_id)
            sent = 0
        else:
            store.finish_first_run(shop_id)
            sent = deliver_outbox(store, notifier, pending)
    except Exception as e:
        # The message of an unexpected error may contain a notification URL
        expected = isinstance(e, (EtsyError, NotificationError))
        try:
            record(str(e) if expected else f"Unexpected error ({type(e).__name__}), see the log")
        except Exception:
            log.exception("Could not record the failed poll of %s", label)
        raise
    record()
    return sent


def _quota(client: EtsyClient) -> tuple[int, int] | None:
    quota = client.quota
    return (quota.limit, quota.remaining) if quota else None


def deliver_outbox(
    store: ListingStore,
    notifier: Notifier,
    pending: Sequence[Listing],
) -> int:
    """Queue ``pending`` per target and send what is due; failed deliveries stay queued."""
    outbox = store.outbox
    store.queue_refiltered(pending)
    now = time.time()
    sent: set[int] = set()
    failed = 0
    batches = outbox.ready(now)
    outbox.advance_slots(now)
    for target, items in batches.items():
        summary = outbox.routes[target] in outbox.schedule.groups or outbox.quiet_deferred(
            target, items
        )
        try:
            delivered = notifier.deliver(target, add_images(store, items), summary=summary)
        except Exception:
            outbox.failed(target, items)
            raise
        done = [item for item in items if item.listing_id in delivered]
        outbox.acknowledge(target, done)
        for item in done:
            if item.listing_id not in sent:
                log.info("%s", describe_notice(item))
            sent.add(item.listing_id)
        if len(done) < len(items):
            outbox.failed(target, [item for item in items if item.listing_id not in delivered])
            failed += 1
    if not pending and not batches:
        log.info("No new items this time")
    elif not outbox.routes:
        log.info(
            "No notification targets: %d item(s) stay queued until one is configured",
            len(pending),
        )
    elif failed:
        log.info("Notified %d item(s); failed deliveries stay queued", len(sent))
    elif not sent:
        log.info("%d item(s) queued for a later delivery", len(pending))
    else:
        log.info("Notified %d item(s)", len(sent))
    if failed:
        raise NotificationError(
            f"Sending notifications failed for {failed} target(s); queued for retry"
        )
    return len(sent)
