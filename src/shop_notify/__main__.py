import argparse
import logging
import logging.handlers
import signal
import sys
import threading
import time
from collections.abc import Sequence
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from types import FrameType
from typing import TypedDict

from shop_notify import __version__, api, poller, shops
from shop_notify.config import ApiSettings, NotifySettings, Settings
from shop_notify.db import ListingStore
from shop_notify.etsy import EtsyClient, EtsyError
from shop_notify.filters import FilterError, Filters
from shop_notify.models import Listing, Money
from shop_notify.notifications import (
    AppriseNotifier,
    ConsoleNotifier,
    Message,
    MessageRenderer,
    MultiNotifier,
    NotificationError,
    Notifier,
    Sender,
)
from shop_notify.systemd import SystemdNotifier

log = logging.getLogger("shop_notify")

LOG_MAX_BYTES = 5 * 1024 * 1024
LOG_BACKUPS = 3


class ImageOptions(TypedDict):
    images: bool
    images_max: int
    images_in_summary: bool


def setup_logging(settings: Settings) -> None:
    handlers: list[logging.Handler] = [logging.StreamHandler()]
    if settings.log_file:
        handlers.append(
            logging.handlers.RotatingFileHandler(
                settings.log_file, maxBytes=LOG_MAX_BYTES, backupCount=LOG_BACKUPS, encoding="utf-8"
            )
        )
    logging.basicConfig(
        level=settings.log_level.upper(),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        handlers=handlers,
        force=True,
    )
    # Apprise logs full target URLs (including credentials) at debug level
    logging.getLogger("apprise").setLevel(logging.WARNING)
    # httpx logs every request at INFO; only show that when debugging
    if logging.getLogger().getEffectiveLevel() > logging.DEBUG:
        logging.getLogger("httpx").setLevel(logging.WARNING)


def image_options(settings: NotifySettings) -> ImageOptions:
    return {
        "images": settings.notify_images,
        "images_max": settings.notify_images_max,
        "images_in_summary": settings.notify_images_in_summary,
    }


def build_notifier(settings: Settings) -> Notifier:
    notifiers: list[Notifier] = []
    try:
        renderer = MessageRenderer(
            settings.notify_template_dir,
            shop_name=settings.display_shop_name(),
            language=settings.notify_language,
        )
        if settings.notify_config is not None or settings.notify_urls is not None:
            urls = settings.notify_urls.get_secret_value() if settings.notify_urls else None
            notifiers.append(
                AppriseNotifier(
                    urls=urls,
                    config=settings.notify_config,
                    renderer=renderer,
                    digest_groups=tuple(settings.schedule().groups),
                    **image_options(settings),
                )
            )
    except ValueError as e:
        raise SystemExit(f"Invalid notification configuration: {e}") from e

    console = settings.notify_console
    if console is True or (console == "auto" and not notifiers):
        notifiers.insert(0, ConsoleNotifier(renderer))
    elif console == "auto" and not settings.notify_existing_on_first_run:
        notifiers.insert(0, ConsoleNotifier(renderer, first_run_only=True))

    notifier = notifiers[0] if len(notifiers) == 1 else MultiNotifier(notifiers)
    log.info("Notification targets: %s", ", ".join(notifier.targets) or "none (log only)")
    return notifier


def load_filters(settings: NotifySettings) -> Filters:
    try:
        filters = settings.filters()
    except FilterError as e:
        raise SystemExit(f"Invalid filter configuration: {e}") from e
    if filters.active:
        log.info("Filters: %s", "; ".join(filters.describe()))
    return filters


def load_shops(settings: NotifySettings) -> list[shops.ShopConfig]:
    try:
        return settings.shops()
    except shops.ShopConfigError as e:
        raise SystemExit(f"Invalid shop configuration: {e}") from e


def resolve_shops(
    client: EtsyClient, settings: Settings, notifier: Notifier, filters: Filters
) -> tuple[list[shops.Shop], dict[str, frozenset[int] | None]]:
    """The shops to watch, and the shops each notification target receives."""
    groups = settings.schedule().groups
    try:
        watched = shops.resolve(client, load_shops(settings), filters)
        warnings = shops.check_tags(watched, notifier.tags, groups)
    except shops.ShopConfigError as e:
        raise SystemExit(f"Invalid shop configuration: {e}") from e
    for warning in warnings:
        log.warning("%s", warning)
    if len(watched) == 1:
        log.info("Watching shop %s (ID %d)", watched[0].label, watched[0].shop_id)
    else:
        log.info(
            "Watching shops: %s",
            ", ".join(f"{shop.label} (ID {shop.shop_id})" for shop in watched),
        )
    for shop in watched:
        if shop.notify or shop.shop_filters.active:
            details = [f"notify {', '.join(sorted(shop.notify))}"] if shop.notify else []
            log.info("%s: %s", shop.label, "; ".join(details + shop.shop_filters.describe()))
    return watched, shops.target_shops(watched, notifier.tags)


def read_heartbeat_interval(path: Path) -> float | None:
    """The effective poll interval the poller wrote into the heartbeat file, if any."""
    try:
        return float(path.read_text(encoding="utf-8").strip())
    except OSError, ValueError:
        return None


def healthcheck(settings: Settings, now: float | None = None) -> int:
    """Return 0 if the last successful poll is recent enough, 1 otherwise."""
    path = settings.heartbeat_path
    try:
        age = (time.time() if now is None else now) - path.stat().st_mtime
    except FileNotFoundError:
        print(f"unhealthy: no heartbeat yet ({path})")
        return 1
    if age > settings.heartbeat_max_age(read_heartbeat_interval(path)):
        print(f"unhealthy: last successful poll {age / 60:.0f} min ago")
        return 1
    print(f"healthy: last successful poll {age:.0f} s ago")
    return 0


def _now() -> str:
    return f"{datetime.now().astimezone():%H:%M}"


def _quota_status(client: EtsyClient) -> str:
    quota = client.quota
    return f", {quota.remaining}/{quota.limit} API requests left today" if quota else ""


def wait_for_next_poll(stop: threading.Event, seconds: float, systemd: SystemdNotifier) -> None:
    """Sleep until the next poll or a stop request, pinging the systemd watchdog meanwhile."""
    remaining = float(seconds)
    while remaining > 0 and not stop.is_set():
        chunk = min(remaining, systemd.watchdog_interval or remaining)
        stop.wait(chunk)
        remaining -= chunk
        systemd.watchdog()


def run(settings: Settings, *, once: bool = False) -> int:
    """Poll until stopped; with ``once``, poll once and return 0 on success, 1 on failure."""
    setup_logging(settings)
    log.info(
        "Shop Notify %s starting (time zone %s)", __version__, datetime.now().astimezone().tzname()
    )
    notifier = build_notifier(settings)
    filters = load_filters(settings)
    systemd = SystemdNotifier()

    stop = threading.Event()

    def _handle_signal(signum: int, _frame: FrameType | None) -> None:
        log.info("Received %s, shutting down", signal.Signals(signum).name)
        stop.set()

    signal.signal(signal.SIGINT, _handle_signal)
    signal.signal(signal.SIGTERM, _handle_signal)

    store = ListingStore(
        settings.db_path,
        poll_history_days=settings.poll_history_days,
        events=settings.event_settings(),
    )
    with EtsyClient(
        api_key=settings.etsy_api_key.get_secret_value(),
        shared_secret=settings.etsy_shared_secret.get_secret_value(),
        base_url=settings.etsy_api_endpoint,
    ) as client:
        try:
            watched, target_shops = resolve_shops(client, settings, notifier, filters)
            store.register_shops(watched)
            if len(watched) == 1:
                systemd.ready(f"Watching shop {watched[0].name or watched[0].shop_id}")
            else:
                systemd.ready(f"Watching {len(watched)} shops")
            interval = 0.0
            made = client.requests
            while not stop.is_set():
                last_round, made = client.requests - made, client.requests
                previous, interval = (
                    interval,
                    poller.effective_interval(
                        settings.poll_interval,
                        poller.requests_per_round(
                            store, [shop.shop_id for shop in watched], last_round
                        ),
                        client.quota,
                    ),
                )
                if not previous or abs(interval - previous) > 0.1 * previous:
                    log.info(
                        "Polling %d shop(s) every %.0f s (POLL_INTERVAL %d s)",
                        len(watched),
                        interval,
                        settings.poll_interval,
                    )
                succeeded = 0
                for shop in watched:
                    if stop.is_set():
                        break
                    succeeded += poll_shop(
                        client,
                        store,
                        notifier,
                        shop,
                        settings=settings,
                        target_shops=target_shops,
                        shop_filters={other.shop_id: other.filters for other in watched},
                        systemd=systemd,
                        interval=interval,
                    )
                    if not once:
                        # Spread the polls of the shops over the interval
                        wait_for_next_poll(stop, interval / len(watched), systemd)
                if once:
                    return 0 if succeeded == len(watched) else 1
            # Stopped before the first poll: with --once, nothing was polled
            return 1 if once else 0
        finally:
            systemd.stopping()
            store.close()


def poll_shop(
    client: EtsyClient,
    store: ListingStore,
    notifier: Notifier,
    shop: shops.Shop,
    *,
    settings: Settings,
    target_shops: dict[str, frozenset[int] | None],
    shop_filters: dict[int, Filters],
    systemd: SystemdNotifier,
    interval: float,
) -> bool:
    """Poll one shop; True if it succeeded."""
    poll = f"Last poll {_now()}" + (f" of {shop.label}" if len(shop_filters) > 1 else "")
    try:
        new = poller.run_once(
            client,
            store,
            notifier,
            shop.shop_id,
            notify_existing=settings.notify_existing_on_first_run,
            forget_after_hours=settings.forget_after_hours,
            filters=shop.filters,
            schedule=settings.schedule(),
            target_shops=target_shops,
            shop_label=shop.label,
            interval=interval,
            shop_filters=shop_filters,
        )
    except (EtsyError, NotificationError) as e:
        log.error("%s", e)
        systemd.status(f"{poll} failed: {str(e)[:200]}")
        return False
    except Exception:
        log.exception("Unexpected error during poll")
        systemd.status(f"{poll} failed with an unexpected error")
        return False
    # The effective interval lets the healthcheck allow for a longer one
    try:
        settings.heartbeat_path.write_text(f"{interval:.0f}\n", encoding="utf-8")
    except OSError as e:
        log.error("Could not write the heartbeat file: %s", e)
    systemd.status(f"{poll}: {new} new item(s){_quota_status(client)}")
    return True


SAMPLE_IMAGE_URL = (
    "https://raw.githubusercontent.com/spielkind/shop-notify/main/docs/images/sample-item.png"
)
PROJECT_URL = "https://github.com/spielkind/shop-notify"


SAMPLE_TITLES = {
    "en": ('Sample: hand-thrown mug "Morning dew"', "Sample: small vase in sage green (no image)"),
    "de": (
        "Muster: handgedrehte Tasse „Morgentau“",
        "Muster: kleine Vase in Salbeigrün (ohne Bild)",
    ),
}


def sample_listings(language: str = "en") -> list[Listing]:
    now = int(time.time())
    first, second = SAMPLE_TITLES.get(language, SAMPLE_TITLES["en"])
    return [
        Listing(
            listing_id=1,
            title=first,
            url=PROJECT_URL,
            last_modified_timestamp=now,
            price=Money(amount=2450, divisor=100, currency_code="EUR"),
            image_url=SAMPLE_IMAGE_URL,
        ),
        Listing(
            listing_id=2,
            title=second,
            url=PROJECT_URL,
            last_modified_timestamp=now,
            price=Money(amount=1800, divisor=100, currency_code="EUR"),
        ),
    ]


def build_test_senders(settings: NotifySettings, url: str | None) -> tuple[list[Sender], Message]:
    """Targets of a test notification: ``url`` only, or all configured ones."""
    renderer = MessageRenderer(
        settings.notify_template_dir,
        shop_name=settings.display_shop_name(),
        language=settings.notify_language,
    )
    senders: list[Sender] = []
    if url:
        senders.append(AppriseNotifier(urls=url, renderer=renderer, **image_options(settings)))
    else:
        if settings.has_notify_targets:
            urls = settings.notify_urls.get_secret_value() if settings.notify_urls else None
            senders.append(
                AppriseNotifier(
                    urls=urls,
                    config=settings.notify_config,
                    renderer=renderer,
                    digest_groups=tuple(settings.schedule().groups),
                    **image_options(settings),
                )
            )
        console = settings.notify_console
        if console is True or (console == "auto" and not senders):
            senders.insert(0, ConsoleNotifier(renderer))
    if not senders:
        raise ValueError("no notification targets configured (NOTIFY_CONSOLE=false)")
    return senders, renderer.render(sample_listings(renderer.language), test=True)


def test_notify(settings: NotifySettings, url: str | None = None) -> int:
    """Send a sample notification; 0 = all targets ok, 1 = some failed, 2 = config error."""
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(name)s: %(message)s")
    logging.getLogger("apprise").setLevel(logging.WARNING)
    try:
        senders, message = build_test_senders(settings, url)
    except ValueError as e:
        print(f"Invalid notification configuration: {e}", file=sys.stderr)
        return 2

    print(f"Sending a test notification with {len(sample_listings())} sample items …\n")
    deliveries = [delivery for sender in senders for delivery in sender.send(message)]
    print()
    for delivery in deliveries:
        print(f"  {'✓' if delivery.ok else '✗'} {delivery.target}")
    succeeded = sum(delivery.ok for delivery in deliveries)
    print(f"\n{succeeded} of {len(deliveries)} target(s) succeeded.")
    return 0 if succeeded == len(deliveries) else 1


_SINCE_UNITS = {"m": 60, "h": 3600, "d": 86400, "w": 7 * 86400}
_TIME_DETAILS = (
    "since",
    "last_seen",
    "sold_out_since",
    "created",
    "renewed",
    "active_since",
    "modified",
)


def parse_since(value: str) -> float:
    """Parse a period like ``30m``, ``12h``, ``7d`` or ``2w`` into seconds."""
    number, unit = value[:-1], value[-1:]
    if unit not in _SINCE_UNITS or not number.isdigit():
        raise argparse.ArgumentTypeError(f"invalid period {value!r}, use e.g. 12h, 7d or 2w")
    return int(number) * _SINCE_UNITS[unit]


def _local(value: datetime) -> str:
    return f"{value.astimezone():%Y-%m-%d %H:%M}"


def _format_details(details: dict[str, object]) -> str:
    parts = []
    for key, value in details.items():
        text = str(value)
        if key in _TIME_DETAILS and isinstance(value, int):
            text = _local(datetime.fromtimestamp(value))
        elif key == "seconds" and isinstance(value, int):
            text = f"{value / 3600:.1f} h"
        parts.append(f"{key}: {text}")
    return ", ".join(parts)


def history(
    settings: NotifySettings,
    listing_id: int | None = None,
    since: float | None = None,
    *,
    polls: bool = False,
) -> int:
    """Print the recorded events (or polls) from the database."""
    if not settings.db_path.is_file():
        print(f"No database at {settings.db_path} - has Shop Notify run yet?")
        return 1
    store = ListingStore(settings.db_path)
    try:
        # With several shops, each line names its shop
        labels = {shop.shop_id: shop.label for shop in store.shops()}
        several = len(labels) > 1

        def shop_of(shop_id: int | None) -> str:
            return f"{labels.get(shop_id, '-') if shop_id else '-':<16}  " if several else ""

        if polls:
            start = time.time() - (since if since is not None else 86400)
            poll_shops = store.poll_shops(start)
            for poll in store.polls(since=start):
                if poll.error:
                    line = f"failed: {poll.error}"
                else:
                    counts = f"{poll.received}/{poll.reported} listings"
                    line = counts + ("" if poll.complete else " (incomplete)")
                    changes = {
                        "new": poll.new,
                        "back": poll.back,
                        "missing": poll.missing,
                        "gone": poll.gone,
                        "sold out": poll.sold_out,
                        "restocked": poll.restocked,
                        "filtered": poll.filtered,
                    }
                    line += "".join(f", {n} {k}" for k, n in changes.items() if n)
                print(f"{_local(poll.time)}  {shop_of(poll_shops.get(poll.id))}{line}")
            return 0
        default = 7 * 86400 if listing_id is None else None
        period = since if since is not None else default
        start = 0 if period is None else time.time() - period
        events = store.events(listing_id=listing_id, since=start)
        if listing_id is not None and not events:
            print(f"Listing {listing_id} is not in the database")
            return 1
        listing_shops = store.listing_shops({event.listing_id for event in events})
        for event in events:
            details = _format_details(event.details)
            shop = shop_of(listing_shops.get(event.listing_id))
            line = (
                f"{_local(event.time)}  {shop}{event.listing_id:>11}  {event.event:<13}  "
                f"{event.title}"
            )
            print(line + (f"  ({details})" if details else ""))
        return 0
    finally:
        store.close()


def check_filters(
    settings: NotifySettings,
    title: str | None = None,
    price: Decimal | None = None,
    since: float | None = None,
    shop: str | None = None,
) -> int:
    """Show whether a title, or the titles seen in a period, pass the configured filters.

    With ``shop`` (a name or ID), the global filters combined with that shop's.
    """
    try:
        filters = settings.filters()
        configs = settings.shops() if shop is not None else []
    except (FilterError, shops.ShopConfigError) as e:
        print(f"Invalid filter configuration: {e}")
        return 1
    shop_id = None
    if shop is not None:
        config = next(
            (
                c
                for c in configs
                if (c.name and c.name.casefold() == shop.casefold()) or str(c.shop_id) == shop
            ),
            None,
        )
        if config is None:
            labels = ", ".join(c.label for c in configs)
            print(f"{shop!r} is not a configured shop (configured: {labels})")
            return 1
        filters = filters.combine(config.filters, config.label)
        shop_id = config.shop_id
    print("Filters: " + ("; ".join(filters.describe()) or "none - every item is notified"))
    if title is not None:
        checks = [(title, price, None if price is None else str(price))]
    else:
        if not settings.db_path.is_file():
            print(f"No database at {settings.db_path} - has Shop Notify run yet?")
            return 1
        store = ListingStore(settings.db_path)
        try:
            if shop is not None and shop_id is None:
                shop_id = next(
                    (
                        s.shop_id
                        for s in store.shops()
                        if (s.name or "").casefold() == shop.casefold()
                    ),
                    None,
                )
            listings = store.seen_since(time.time() - (since or 0), shop_id)
        finally:
            store.close()
        checks = [
            (item.title, item.price.value, str(item.price))
            if item.price
            else (item.title, None, None)
            for item in listings
        ]
    passed = 0
    for text, value, label in checks:
        decision = filters.check_title(text, value)
        passed += decision.passed
        shown = f"{text} ({label})" if label else text
        if decision.passed:
            print(f"  notify    {shown}")
        else:
            print(f"  filtered  {shown}  <- {decision.reason}")
    if title is None:
        print(f"{passed} of {len(checks)} item(s) would be notified")
    return 0


COMMANDS = {
    "run": "poll the shop (default)",
    "healthcheck": "exit 0 if the last poll was recent",
    "test-notify": "send a sample notification to all targets",
    "history": "show the recorded history of the listings",
    "check-filters": "show which titles the configured filters let through",
    "api": "serve the read-only JSON API of the history (see docs/api.md)",
}


def main(argv: Sequence[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        prog="shop-notify", description="Watch a shop for new listings and send notifications."
    )
    parser.add_argument(
        "command",
        nargs="?",
        choices=list(COMMANDS),
        default="run",
        help="; ".join(f"{name}: {text}" for name, text in COMMANDS.items()),
    )
    parser.add_argument(
        "argument",
        nargs="?",
        metavar="LISTING_ID | TITLE",
        help="history: show the history of this listing; check-filters: check this title",
    )
    parser.add_argument(
        "--since",
        type=parse_since,
        metavar="PERIOD",
        help=(
            "history: events of this period, e.g. 12h, 7d, 2w (default: 7d, polls: 1d); "
            "check-filters: check the titles of the listings seen in this period"
        ),
    )
    parser.add_argument(
        "--polls", action="store_true", help="history only: show the polls instead of events"
    )
    parser.add_argument(
        "--price", type=Decimal, help="check-filters only: price of the title to check"
    )
    parser.add_argument(
        "--shop",
        metavar="NAME_OR_ID",
        help="check-filters only: use the filters of this shop as well (see SHOPS_CONFIG)",
    )
    parser.add_argument(
        "--url", help="test-notify only: send to this Apprise URL instead of the configured targets"
    )
    parser.add_argument(
        "--once", action="store_true", help="run only: poll once, then exit (1 if the poll failed)"
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    args = parser.parse_args(argv)
    command = args.command
    only_for = {
        "url": "test-notify",
        "once": "run",
        "polls": "history",
        "price": "check-filters",
        "shop": "check-filters",
    }
    for option, allowed in only_for.items():
        value = getattr(args, option)
        if value and command != allowed:
            parser.error(f"--{option} can only be used with {allowed}")
    uses_argument = args.argument is not None or args.since is not None
    if uses_argument and command not in ("history", "check-filters"):
        parser.error(
            "a listing ID, a title or --since can only be used with history or check-filters"
        )

    if command == "test-notify":
        raise SystemExit(test_notify(NotifySettings(), args.url))
    if command == "history":
        if args.polls and args.argument is not None:
            parser.error("--polls can't be combined with a listing ID")
        if args.argument is not None and not args.argument.isdigit():
            parser.error(f"invalid listing ID {args.argument!r}")
        listing_id = int(args.argument) if args.argument is not None else None
        raise SystemExit(history(NotifySettings(), listing_id, args.since, polls=args.polls))
    if command == "check-filters":
        if (args.argument is None) == (args.since is None):
            parser.error("check-filters needs either a title or --since")
        raise SystemExit(
            check_filters(NotifySettings(), args.argument, args.price, args.since, args.shop)
        )
    if command == "api":
        raise SystemExit(api.serve(ApiSettings()))
    settings = Settings()
    if command == "healthcheck":
        raise SystemExit(healthcheck(settings))
    if args.once:
        raise SystemExit(run(settings, once=True))
    run(settings)


if __name__ == "__main__":
    main()
