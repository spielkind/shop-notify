from collections.abc import Callable, Sequence
from typing import Any

from shop_notify.db import ListingStore
from shop_notify.models import Listing
from shop_notify.outbox import Outbox
from shop_notify.scheduling import Schedule


def make_listing(listing_id: int, title: str = "Item") -> Listing:
    return Listing(
        listing_id=listing_id,
        title=f"{title} {listing_id}",
        url=f"https://www.etsy.com/listing/{listing_id}",
        last_modified_timestamp=1_700_000_000,
    )


class Synced:
    """``SyncResult`` plus the queued listings, as returned by ``sync`` up to version 1.2."""

    def __init__(self, result: object, pending: list[Listing]) -> None:
        self.__dict__.update(vars(result))
        self.pending = pending


def sync(store: ListingStore, listings: Sequence[Listing], **kwargs: Any) -> Any:
    """Poll into ``store`` and return what changed together with the queued listings."""
    listings = list(listings)
    result = store.sync(listings, **kwargs)
    return Synced(result, store.pending(listings))


def deliver(store: ListingStore, listings: Sequence[Listing]) -> None:
    """Acknowledge the delivery of the queued ``listings`` to every target.

    A store without targets gets a temporary one, like a notifier configured later.
    """
    outbox = store.outbox
    if not outbox.routes:
        outbox = Outbox(
            store._db, {"test": ""}, Schedule(), store.events_settings.price_change_percent
        )
    store.queue_refiltered(listings)
    queued = {item.listing_id: item for item in store.pending()}
    items = [queued[item.listing_id] for item in listings if item.listing_id in queued]
    for target in outbox.routes:
        outbox.acknowledge(target, items)


def delivery(*results: bool) -> Callable[..., frozenset[int]]:
    """A ``Notifier.deliver`` with these results, the last one for all further calls."""
    remaining = list(results)

    def deliver(
        _target: str, listings: Sequence[Listing], *, summary: bool = False
    ) -> frozenset[int]:
        ok = remaining.pop(0) if len(remaining) > 1 else remaining[0]
        return frozenset(item.listing_id for item in listings if ok)

    return deliver
