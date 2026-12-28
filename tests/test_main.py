import email
import logging
import logging.handlers
import os
import signal
import time
from collections.abc import Sequence
from contextlib import AbstractContextManager
from pathlib import Path
from typing import Any, ClassVar
from unittest.mock import MagicMock, patch

import httpx
import pytest
import respx

from shop_notify import __main__ as cli
from shop_notify import __version__, poller
from shop_notify.config import NotifySettings, Settings
from shop_notify.db import EventSettings, ListingStore
from shop_notify.etsy import EtsyClient, EtsyError, Quota
from shop_notify.filters import Filters, Rule
from shop_notify.models import Listing, ListingImage, Money
from shop_notify.notifications import (
    AppriseNotifier,
    ConsoleNotifier,
    MultiNotifier,
    NotificationError,
)
from shop_notify.scheduling import Schedule
from shop_notify.shops import Shop
from shop_notify.systemd import SystemdNotifier
from tests.helpers import deliver, make_listing, sync

BASE = "https://openapi.etsy.com/v3/application/"


def _client(quota: Quota | None = None) -> MagicMock:
    client = MagicMock(spec=EtsyClient)
    client.quota = quota
    client.listings_reported = client.listings_received = 0
    client.listings_complete = True
    client.listing_images.return_value = {}
    return client


def test_check_quota_warns_when_low(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)

    poller.check_quota(_client())
    poller.check_quota(_client(Quota(remaining=4000, limit=5000)))
    assert "WARNING" not in caplog.text
    assert "4000 of 5000" in caplog.text

    poller.check_quota(_client(Quota(remaining=900, limit=5000)))
    assert "Only 900 of 5000 Etsy API requests left today" in caplog.text


def _settings(**overrides: object) -> Settings:
    values: dict[str, object] = {
        "etsy_api_key": "key",
        "etsy_shared_secret": "secret",
        "etsy_shop_id": 42,
        "log_file": None,
    }
    values.update(overrides)
    return Settings.model_validate(values)


class RecordingNotifier:
    targets: ClassVar[list[str]] = ["recording"]

    def __init__(self) -> None:
        self.calls: list[list[int]] = []
        self.images: list[list[str | None]] = []
        self.initial: list[bool] = []

    def notify(self, listings: Sequence[Listing], *, initial: bool = False) -> None:
        self.calls.append([item.listing_id for item in listings])
        self.initial.append(initial)
        self.images.append([item.image_url for item in listings])

    @property
    def routes(self) -> dict[str, str]:
        return {"recording": ""}

    @property
    def tags(self) -> dict[str, frozenset[str]]:
        return {"recording": frozenset()}

    def deliver(
        self, target: str, listings: Sequence[Listing], *, summary: bool = False
    ) -> frozenset[int]:
        self.notify(listings)
        return frozenset(item.listing_id for item in listings)


def test_build_notifier_console() -> None:
    assert isinstance(cli.build_notifier(_settings()), ConsoleNotifier)


@pytest.mark.parametrize(
    ("console", "urls", "expected"),
    [
        ("auto", None, ["console"]),
        ("auto", "shoptest://a", ["console (first run only)", "shoptest://"]),
        (True, "shoptest://a", ["console", "shoptest://"]),
        (True, None, ["console"]),
        (False, "shoptest://a", ["shoptest://"]),
        (False, None, []),
    ],
)
def test_build_notifier_console_modes(
    console: object, urls: str | None, expected: list[str], caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO)

    notifier = cli.build_notifier(_settings(notify_console=console, notify_urls=urls))

    assert notifier.targets == expected
    if not expected:
        assert "Notification targets: none (log only)" in caplog.text


def test_multi_notifier_forwards_to_all(
    sent: list[dict[str, object]], capsys: pytest.CaptureFixture[str]
) -> None:
    notifier = cli.build_notifier(_settings(notify_console=True, notify_urls="shoptest://a"))
    assert isinstance(notifier, MultiNotifier)

    notifier.notify([make_listing(1)])

    assert "Item 1" in capsys.readouterr().out
    assert len(sent) == 1


def test_build_notifier_apprise(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO)
    notifier = cli.build_notifier(
        _settings(notify_urls="mailtos://me:pw@gmail.com", notify_console=False)
    )

    assert isinstance(notifier, AppriseNotifier)
    assert "mailtos://me:****@gmail.com/" in caplog.text
    assert ":pw@" not in caplog.text


def test_build_notifier_invalid_config_exits(tmp_path: Path) -> None:
    with pytest.raises(SystemExit, match="Invalid notification configuration"):
        cli.build_notifier(_settings(notify_config=tmp_path / "missing.yml"))


def test_resolve_shops_prefers_configured_id(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO)
    client = _client()

    watched, routes = cli.resolve_shops(
        client, _settings(etsy_shop_id=7), RecordingNotifier(), Filters()
    )

    assert [shop.shop_id for shop in watched] == [7]
    assert routes == {"recording": None}
    client.find_shop_id.assert_not_called()
    assert "Watching shop shop 7 (ID 7)" in caplog.text


def test_resolve_shops_by_name() -> None:
    client = _client()
    client.find_shop_id.return_value = 99

    settings = _settings(etsy_shop_id=None, etsy_shop_name="someshop")
    watched, _ = cli.resolve_shops(client, settings, RecordingNotifier(), Filters())

    assert [(shop.shop_id, shop.name) for shop in watched] == [(99, "someshop")]


def test_resolve_shops_not_found_exits() -> None:
    client = _client()
    client.find_shop_id.side_effect = EtsyError("not found")

    with pytest.raises(SystemExit, match="someshop"):
        cli.resolve_shops(
            client,
            _settings(etsy_shop_id=None, etsy_shop_name="someshop"),
            RecordingNotifier(),
            Filters(),
        )


def test_resolve_shops_with_shops_config(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO)
    config = tmp_path / "shops.yml"
    config.write_text(
        "shops:\n"
        "  - name: other\n"
        "    notify: [family]\n"
        "    filters:\n"
        "      exclude: [{keyword: gift card}]\n"
        "  - id: 8\n"
    )
    client = _client()
    client.find_shop_id.return_value = 99
    notify = tmp_path / "notify.yml"
    notify.write_text(
        "urls:\n  - shoptest://a\n  - shoptest://b:\n      tag: family\n"
        "  - shoptest://c:\n      tag: unused\n"
    )
    notifier = cli.build_notifier(_settings(notify_config=notify, notify_console=False))
    watched, routes = cli.resolve_shops(client, _settings(shops_config=config), notifier, Filters())

    assert [shop.label for shop in watched] == ["shop 42", "other", "shop 8"]
    assert sorted(routes.values(), key=str) == [None, None, frozenset({99})]
    assert "Watching shops: shop 42 (ID 42), other (ID 99), shop 8 (ID 8)" in caplog.text
    assert "other: notify family; exclude keyword 'gift card'" in caplog.text
    assert "Notification tag 'unused' is named by no shop's notify" in caplog.text

    config.write_text("shops:\n  - name: other\n    notify: [nope]\n")
    with pytest.raises(SystemExit, match="Invalid shop configuration: other: notify names"):
        cli.resolve_shops(client, _settings(shops_config=config), notifier, Filters())
    config.write_text("shops: 1\n")
    with pytest.raises(SystemExit, match="Invalid shop configuration"):
        cli.load_shops(_settings(shops_config=config))


def test_run_once_notifies_only_new_items(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO)
    client = _client()
    client.active_listings.return_value = [make_listing(1), make_listing(2)]
    client.listing_images.return_value = {2: ListingImage("https://img/2.jpg", None)}
    store = ListingStore(":memory:")
    notifier = RecordingNotifier()

    assert poller.run_once(client, store, notifier, 42, notify_existing=True) == 2
    assert poller.run_once(client, store, notifier, 42, notify_existing=True) == 0
    assert notifier.calls == [[1, 2]]
    assert notifier.images == [[None, "https://img/2.jpg"]]
    # looked up once, newest first; not again while the listings are unchanged
    client.listing_images.assert_called_once_with([2, 1])
    assert "New item: Item 1 (https://www.etsy.com/listing/1)" in caplog.text
    assert "New item: Item 2 (https://www.etsy.com/listing/2)" in caplog.text
    store.close()


def test_run_once_does_not_log_items_if_notification_fails(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.INFO)
    client = _client()
    client.active_listings.return_value = [make_listing(1)]
    client.listing_images.return_value = {}
    store = ListingStore(":memory:")
    notifier = MagicMock()
    notifier.routes = {"target": ""}
    notifier.deliver.return_value = frozenset()

    with pytest.raises(NotificationError):
        poller.run_once(client, store, notifier, 42, notify_existing=True)

    assert "New item:" not in caplog.text
    assert [i.listing_id for i in sync(store, [make_listing(1)]).pending] == [1]
    store.close()


def test_run_once_notifies_without_images_if_loading_fails(
    caplog: pytest.LogCaptureFixture,
) -> None:
    client = _client()
    client.active_listings.return_value = [make_listing(1)]
    client.listing_images.side_effect = EtsyError("boom")
    store = ListingStore(":memory:")
    notifier = RecordingNotifier()

    assert poller.run_once(client, store, notifier, 42, notify_existing=True) == 1
    assert notifier.images == [[None]]
    assert "Could not look up listing images: boom" in caplog.text
    store.close()


def _at(seconds: float) -> AbstractContextManager[Any]:
    """Freeze the clock of the database and the poll logic."""
    return patch("time.time", return_value=seconds)


def test_run_once_notifies_items_back_in_the_shop(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO)
    client = _client()
    client.listing_images.return_value = {}
    store = ListingStore(":memory:")
    notifier = RecordingNotifier()
    client.active_listings.return_value = [make_listing(1), make_listing(2)]
    with _at(0):
        poller.run_once(client, store, notifier, 42)

    client.active_listings.return_value = [make_listing(2)]
    with _at(3600):
        poller.run_once(client, store, notifier, 42, forget_after_hours=1)
    assert "No longer in the shop" not in caplog.text
    with _at(3601):
        poller.run_once(client, store, notifier, 42, forget_after_hours=1)
    assert "No longer in the shop: Item 1 (https://www.etsy.com/listing/1)" in caplog.text

    client.active_listings.return_value = [make_listing(1), make_listing(2)]
    with _at(7200):
        assert poller.run_once(client, store, notifier, 42, forget_after_hours=1) == 1
    assert notifier.calls[-1] == [1]
    assert "Back in the shop: Item 1 (https://www.etsy.com/listing/1), last seen" in caplog.text
    assert "Notified 1 item(s)" in caplog.text
    assert [p.back for p in store.polls()] == [0, 0, 0, 1]
    store.close()


def test_run_once_can_skip_items_back_in_the_shop(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO)
    client = _client()
    store = ListingStore(":memory:", events=EventSettings(enabled=frozenset({"new"})))
    notifier = RecordingNotifier()
    client.active_listings.return_value = [make_listing(1)]
    with _at(0):
        poller.run_once(client, store, notifier, 42)
    client.active_listings.return_value = []
    with _at(10):
        poller.run_once(client, store, notifier, 42, forget_after_hours=0)
    with _at(20):
        poller.run_once(client, store, notifier, 42, forget_after_hours=0)
    client.active_listings.return_value = [make_listing(1)]
    with _at(30):
        assert poller.run_once(client, store, notifier, 42) == 0

    assert len(notifier.calls) == 1  # only the silent first run
    assert "No new items this time" in caplog.text
    assert [e.event for e in store.events()][-2:] == ["gone", "back"]
    store.close()


def test_run_once_handles_incomplete_results(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO)
    client = _client()
    store = ListingStore(":memory:")
    notifier = RecordingNotifier()
    client.active_listings.return_value = [make_listing(1), make_listing(2)]
    client.listings_reported = client.listings_received = 2
    with _at(0):
        poller.run_once(client, store, notifier, 42)

    client.active_listings.return_value = [make_listing(2)]
    client.listings_complete, client.listings_reported, client.listings_received = False, 2, 1
    with _at(600):
        poller.run_once(client, store, notifier, 42, forget_after_hours=2)
    assert "INFO" in caplog.text
    assert "Etsy returned 1 of 2 active listings - not tracking missing" in caplog.text
    with _at(600 + 3601):
        poller.run_once(client, store, notifier, 42, forget_after_hours=2)
    assert "Etsy has returned 1 of 2 active listings for 60 min" in caplog.text
    assert store.polls()[-1].missing == 0
    with _at(600 + 7201):
        poller.run_once(client, store, notifier, 42, forget_after_hours=2)
    assert "for 2 h - processing it anyway" in caplog.text
    assert store.polls()[-1].missing == 1
    assert [p.complete for p in store.polls()] == [True, False, False, False]
    store.close()


def test_run_once_records_failed_polls() -> None:
    client = _client()
    store = ListingStore(":memory:")
    client.active_listings.side_effect = EtsyError("Etsy is down")
    with pytest.raises(EtsyError):
        poller.run_once(client, store, RecordingNotifier(), 42, interval=299.6)

    client.active_listings.side_effect = None
    client.quota = Quota(remaining=4000, limit=5000)
    client.active_listings.return_value = [make_listing(1)]
    notifier = MagicMock()
    notifier.routes = {"target": ""}
    notifier.deliver.return_value = frozenset()
    with pytest.raises(NotificationError):
        poller.run_once(client, store, notifier, 42, notify_existing=True)

    assert [p.error for p in store.polls()] == [
        "Etsy is down",
        "Sending notifications failed for 1 target(s); queued for retry",
    ]
    assert [(p.interval, p.quota_limit, p.quota_remaining) for p in store.polls()] == [
        (300, None, None),
        (None, 5000, 4000),
    ]
    # the failed delivery is counted, for the API
    later = time.time() + 60
    with _at(later), pytest.raises(NotificationError):
        poller.run_once(client, store, notifier, 42)
    assert store._db.execute(
        "SELECT listing_id, attempts, failed FROM notification_outbox"
    ).fetchall() == [(1, 2, later)]
    store.close()


@respx.mock
def test_run_passes_settings_to_each_poll(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, restore_signals: None, restore_logging: None
) -> None:
    monkeypatch.chdir(tmp_path)
    for key, value in {
        "ETSY_API_KEY": "key",
        "ETSY_SHARED_SECRET": "secret",
        "ETSY_SHOP_ID": "42",
        "DB_PATH": str(tmp_path / "test.db"),
        "LOG_FILE": "",
        "NOTIFY_EXISTING_ON_FIRST_RUN": "true",
        "FORGET_AFTER_HOURS": "2.5",
        "NOTIFY_BACK": "false",
        "NOTIFY_EXCLUDE_REGEX": r"^reserved\b",
    }.items():
        monkeypatch.setenv(key, value)
    route = respx.get(f"{BASE}shops/42/listings/active").mock(
        return_value=httpx.Response(200, json={"count": 0, "results": []})
    )
    calls: list[dict[str, object]] = []

    def fake_run_once(
        client: EtsyClient, store: ListingStore, *args: object, **kwargs: object
    ) -> int:
        list(client.active_listings(42))
        calls.append(kwargs | {"events": store.events_settings.enabled})
        signal.raise_signal(signal.SIGTERM)
        return 0

    with patch.object(poller, "run_once", fake_run_once):
        cli.main([])

    [kwargs] = calls
    filters = kwargs.pop("filters")
    assert kwargs.pop("shop_filters") == {42: filters}
    assert kwargs.pop("schedule") == Schedule()
    assert kwargs == {
        "notify_existing": True,
        "forget_after_hours": 2.5,
        "events": frozenset({"new"}),
        "target_shops": {"console": None},
        "shop_label": "shop 42",
        "interval": 300,
    }
    assert isinstance(filters, Filters)
    assert filters.describe() == [r"exclude regex '^reserved\b'"]
    assert route.calls[0].request.headers["x-api-key"] == "key:secret"


def test_setup_logging_writes_file(tmp_path: Path, restore_logging: None) -> None:
    log_file = tmp_path / "shop-notify.log"
    cli.setup_logging(_settings(log_file=log_file, log_level="debug"))
    logging.getLogger("shop_notify").debug("hello")

    assert "hello" in log_file.read_text()
    handler = next(
        h
        for h in logging.getLogger().handlers
        if isinstance(h, logging.handlers.RotatingFileHandler)
    )
    assert (handler.maxBytes, handler.backupCount) == (5 * 1024 * 1024, 3)


@respx.mock
def test_main_polls_until_signal(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    restore_signals: None,
    restore_logging: None,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.chdir(tmp_path)
    for key, value in {
        "ETSY_API_KEY": "key",
        "ETSY_SHARED_SECRET": "secret",
        "ETSY_SHOP_NAME": "someshop",
        "DB_PATH": str(tmp_path / "test.db"),
        "LOG_FILE": "",
    }.items():
        monkeypatch.setenv(key, value)
    respx.get(f"{BASE}shops").mock(
        return_value=httpx.Response(
            200, json={"count": 1, "results": [{"shop_id": 42, "shop_name": "someshop"}]}
        )
    )
    listings = respx.get(f"{BASE}shops/42/listings/active").mock(
        side_effect=[
            httpx.Response(500),
            httpx.Response(
                200, json={"count": 1, "results": [make_listing(1).model_dump(mode="json")]}
            ),
        ]
    )
    respx.get(f"{BASE}listings/batch").mock(
        return_value=httpx.Response(200, json={"count": 1, "results": [{"listing_id": 1}]})
    )

    waits = 0

    def fake_wait(_self: object, _timeout: float) -> bool:
        nonlocal waits
        waits += 1
        if waits == 2:
            signal.raise_signal(signal.SIGTERM)
        return False

    with patch("threading.Event.wait", fake_wait):
        cli.main([])

    assert listings.call_count == 2
    assert "First run: 1 item currently in someshop (recorded, not notified)\n\nItem 1\n" in (
        capsys.readouterr().out
    )
    assert (tmp_path / "test.heartbeat").exists()


def test_main_logs_unexpected_errors(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    restore_signals: None,
    restore_logging: None,
) -> None:
    monkeypatch.chdir(tmp_path)
    log_file = tmp_path / "shop-notify.log"
    for key, value in {
        "ETSY_API_KEY": "key",
        "ETSY_SHARED_SECRET": "secret",
        "ETSY_SHOP_ID": "42",
        "DB_PATH": ":memory:",
        "LOG_FILE": str(log_file),
    }.items():
        monkeypatch.setenv(key, value)

    def boom(*_args: object, **_kwargs: object) -> int:
        signal.raise_signal(signal.SIGINT)
        raise RuntimeError("boom")

    with (
        patch.object(poller, "run_once", boom),
        patch("threading.Event.wait", return_value=False),
    ):
        cli.main([])

    log_text = log_file.read_text()
    assert f"Shop Notify {__version__} starting" in log_text
    assert "Unexpected error during poll" in log_text


def test_heartbeat_defaults_next_to_db(tmp_path: Path) -> None:
    settings = _settings(db_path=tmp_path / "shop.db")
    assert settings.heartbeat_path == tmp_path / "shop.heartbeat"
    assert _settings(heartbeat_file=tmp_path / "hb").heartbeat_path == tmp_path / "hb"


def test_healthcheck_without_heartbeat(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.healthcheck(_settings(heartbeat_file=tmp_path / "hb")) == 1
    assert "no heartbeat yet" in capsys.readouterr().out


def test_healthcheck_fresh_and_stale(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    heartbeat = tmp_path / "hb"
    heartbeat.touch()
    mtime = heartbeat.stat().st_mtime
    settings = _settings(heartbeat_file=heartbeat, poll_interval=60)

    assert cli.healthcheck(settings, now=mtime + 10) == 0
    assert "healthy" in capsys.readouterr().out
    assert cli.healthcheck(settings, now=mtime + 181) == 1
    assert "3 min ago" in capsys.readouterr().out


def test_main_healthcheck_command(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.chdir(tmp_path)
    for key, value in {
        "ETSY_API_KEY": "key",
        "ETSY_SHARED_SECRET": "secret",
        "ETSY_SHOP_ID": "42",
        "HEARTBEAT_FILE": str(tmp_path / "hb"),
    }.items():
        monkeypatch.setenv(key, value)

    with pytest.raises(SystemExit) as exc:
        cli.main(["healthcheck"])
    assert exc.value.code == 1

    (tmp_path / "hb").touch()
    with pytest.raises(SystemExit) as exc:
        cli.main(["healthcheck"])
    assert exc.value.code == 0


class FakeSystemd:
    def __init__(self, watchdog_interval: float | None) -> None:
        self.watchdog_interval = watchdog_interval
        self.pings = 0

    def watchdog(self) -> None:
        self.pings += 1


def test_wait_for_next_poll_pings_watchdog_in_chunks() -> None:
    stop = MagicMock()
    stop.is_set.return_value = False
    systemd = FakeSystemd(watchdog_interval=100)

    cli.wait_for_next_poll(stop, 250, systemd)  # type: ignore[arg-type]

    assert [c.args[0] for c in stop.wait.call_args_list] == [100, 100, 50]
    assert systemd.pings == 3


def test_wait_for_next_poll_without_watchdog_and_stop() -> None:
    stop = MagicMock()
    stop.is_set.side_effect = [False, True]
    systemd = FakeSystemd(watchdog_interval=None)

    cli.wait_for_next_poll(stop, 300, systemd)  # type: ignore[arg-type]

    stop.wait.assert_called_once_with(300)


def test_main_reports_to_systemd(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    restore_signals: None,
    restore_logging: None,
) -> None:
    for key, value in {
        "ETSY_API_KEY": "key",
        "ETSY_SHARED_SECRET": "secret",
        "ETSY_SHOP_ID": "42",
        "DB_PATH": ":memory:",
        "HEARTBEAT_FILE": str(tmp_path / "hb"),
        "LOG_FILE": "",
    }.items():
        monkeypatch.setenv(key, value)
    messages: list[str] = []
    monkeypatch.setattr(SystemdNotifier, "_send", lambda _self, msg: messages.append(msg))

    results: list[int | Exception] = [2, EtsyError("403 not active"), RuntimeError("boom")]

    def fake_run_once(client: EtsyClient, *_args: object, **_kwargs: object) -> int:
        client.quota = Quota(remaining=4711, limit=5000)
        result = results.pop(0)
        if not results:
            signal.raise_signal(signal.SIGTERM)
        if isinstance(result, Exception):
            raise result
        return result

    with (
        patch.object(poller, "run_once", fake_run_once),
        patch("threading.Event.wait", return_value=False),
    ):
        cli.main([])

    assert messages[0] == "READY=1\nSTATUS=Watching shop 42"
    assert messages[1].startswith("STATUS=Last poll ")
    assert messages[1].endswith(": 2 new item(s), 4711/5000 API requests left today")
    assert messages[2].endswith("failed: 403 not active")
    assert messages[3].endswith("failed with an unexpected error")
    assert messages[-1] == "STOPPING=1"


def test_first_run_records_existing_items_silently(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO)
    client = _client()
    client.active_listings.return_value = [make_listing(1), make_listing(2)]
    store = ListingStore(":memory:")
    notifier = RecordingNotifier()

    assert poller.run_once(client, store, notifier, 42) == 0
    client.active_listings.return_value = [make_listing(1), make_listing(2), make_listing(3)]
    client.listing_images.return_value = {}
    assert poller.run_once(client, store, notifier, 42) == 1

    assert notifier.calls == [[1, 2], [3]]
    assert notifier.initial == [True, False]
    # the images of the existing items are looked up on the first run already
    assert [c.args for c in client.listing_images.call_args_list] == [([2, 1],), ([3],)]
    assert "First run: 2 existing item(s) recorded" in caplog.text
    assert "New item: Item 1" not in caplog.text
    assert "New item: Item 3" in caplog.text
    store.close()


def test_first_run_with_notify_existing_sends_everything() -> None:
    client = _client()
    client.active_listings.return_value = [make_listing(1)]
    client.listing_images.return_value = {}
    store = ListingStore(":memory:")
    notifier = RecordingNotifier()

    assert poller.run_once(client, store, notifier, 42, notify_existing=True) == 1
    assert notifier.initial == [False]
    store.close()


def test_first_run_console_and_apprise(
    sent: list[dict[str, object]], capsys: pytest.CaptureFixture[str]
) -> None:
    notifier = cli.build_notifier(_settings(notify_urls="shoptest://a"))
    assert notifier.targets == ["console (first run only)", "shoptest://"]

    notifier.notify([make_listing(1)], initial=True)
    out = capsys.readouterr().out
    assert out.startswith("First run: 1 item currently in the shop (recorded, not notified)")
    assert sent == []

    notifier.notify([make_listing(2)])
    assert capsys.readouterr().out == ""
    assert len(sent) == 1


def test_first_run_console_respects_settings() -> None:
    assert cli.build_notifier(
        _settings(notify_urls="shoptest://a", notify_console=False)
    ).targets == ["shoptest://"]
    assert cli.build_notifier(
        _settings(notify_urls="shoptest://a", notify_existing_on_first_run=True)
    ).targets == ["shoptest://"]


def test_version(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exc:
        cli.main(["--version"])

    assert exc.value.code == 0
    assert capsys.readouterr().out.strip() == f"shop-notify {__version__}"


def test_test_notify_console_without_etsy_settings(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    with pytest.raises(SystemExit) as exc:
        cli.main(["test-notify"])

    assert exc.value.code == 0
    out = capsys.readouterr().out
    assert "[Test] 2 new items in the shop" in out
    assert "✓ console" in out
    assert "1 of 1 target(s) succeeded." in out
    assert list(tmp_path.iterdir()) == []  # no database, heartbeat or log file


def test_test_notify_reports_failed_targets(
    monkeypatch: pytest.MonkeyPatch,
    sent: list[dict[str, object]],
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("NOTIFY_URLS", "shoptest://ok, shoptest://fail")
    monkeypatch.setenv("ETSY_SHOP_NAME", "someshop")

    assert cli.test_notify(NotifySettings()) == 1

    out = capsys.readouterr().out
    assert out.count("✓ shoptest://") == 1
    assert out.count("✗ shoptest://") == 1
    assert "1 of 2 target(s) succeeded." in out
    assert "✓ console" not in out
    assert {str(s["title"]) for s in sent} == {
        '[Test] New in someshop: Sample: hand-thrown mug "Morning dew"',
        "[Test] New in someshop: Sample: small vase in sage green (no image)",
    }
    assert sorted(len(s["attach"]) for s in sent) == [0, 0, 1, 1]  # type: ignore[arg-type]


def test_test_notify_html_mail_contains_sample_image() -> None:
    settings = NotifySettings(_env_file=None)
    with patch("smtplib.SMTP") as smtp:
        smtp.return_value.sendmail.return_value = {}
        assert cli.test_notify(settings, url="mailtos://me:pw@gmail.com") == 0

    (_, _, raw), _ = smtp.return_value.sendmail.call_args
    mail = email.message_from_string(raw)
    assert mail["Subject"] == "[Test] 2 new items in the shop"
    html = next(p for p in mail.walk() if p.get_content_type() == "text/html")
    payload = html.get_payload(decode=True)
    assert isinstance(payload, bytes)
    assert cli.SAMPLE_IMAGE_URL in payload.decode()


def test_test_notify_with_url_ignores_configured_targets(
    monkeypatch: pytest.MonkeyPatch,
    sent: list[dict[str, object]],
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("NOTIFY_URLS", "shoptest://configured")
    monkeypatch.setenv("NOTIFY_CONSOLE", "true")

    with pytest.raises(SystemExit) as exc:
        cli.main(["test-notify", "--url", "shoptest://adhoc"])

    assert exc.value.code == 0
    assert {s["meta"]["host"] for s in sent} == {"adhoc"}  # type: ignore[index]
    assert "console" not in capsys.readouterr().out


def test_test_notify_console_true_adds_console(
    monkeypatch: pytest.MonkeyPatch,
    sent: list[dict[str, object]],
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("NOTIFY_URLS", "shoptest://ok")
    monkeypatch.setenv("NOTIFY_CONSOLE", "true")

    assert cli.test_notify(NotifySettings()) == 0
    assert "✓ console" in capsys.readouterr().out


@pytest.mark.parametrize(
    "env",
    [
        {"NOTIFY_CONSOLE": "false"},
        {"NOTIFY_URLS": "nonsense://foo"},
    ],
)
def test_test_notify_config_errors(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], env: dict[str, str]
) -> None:
    for key, value in env.items():
        monkeypatch.setenv(key, value)

    assert cli.test_notify(NotifySettings()) == 2
    assert "Invalid notification configuration" in capsys.readouterr().err


def test_url_only_with_test_notify(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exc:
        cli.main(["healthcheck", "--url", "shoptest://x"])
    assert exc.value.code == 2
    assert "--url can only be used with test-notify" in capsys.readouterr().err


def test_test_notify_in_german(
    monkeypatch: pytest.MonkeyPatch,
    sent: list[dict[str, object]],
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("NOTIFY_URLS", "shoptest://ok")
    monkeypatch.setenv("NOTIFY_LANGUAGE", "de")

    assert cli.test_notify(NotifySettings()) == 0
    assert sent[0]["title"] == "[Test] Neu in dem Shop: Muster: handgedrehte Tasse „Morgentau“"
    assert "24,50 €" in str(sent[0]["body"])


def test_invalid_language_setting(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NOTIFY_LANGUAGE", "fr")
    with pytest.raises(ValueError, match="notify_language"):
        NotifySettings()


@pytest.mark.parametrize(
    ("level", "httpx_level"), [("INFO", logging.WARNING), ("DEBUG", logging.NOTSET)]
)
def test_setup_logging_quiets_httpx(level: str, httpx_level: int, restore_logging: None) -> None:
    logging.getLogger("httpx").setLevel(logging.NOTSET)

    cli.setup_logging(_settings(log_level=level))

    assert logging.getLogger("httpx").level == httpx_level
    logging.getLogger("httpx").setLevel(logging.NOTSET)


# --- history -------------------------------------------------------------------


@pytest.fixture
def history_db(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    path = tmp_path / "history.db"
    monkeypatch.setenv("DB_PATH", str(path))
    store = ListingStore(path)
    item = make_listing(1).model_copy(
        update={
            "state_timestamp": 1_700_000_000,
            "price": Money(amount=500, divisor=100, currency_code="EUR"),
        }
    )
    now = time.time()
    with patch("time.time", return_value=now - 3600):
        deliver(store, sync(store, [item]).pending)
        store.record_poll(reported=1, received=1, complete=True)
    with patch("time.time", return_value=now - 600):
        store.sync([], complete=True)
        store.record_poll(reported=1, received=0, complete=False)
    with patch("time.time", return_value=now - 300):
        store.sync([item])
        store.record_poll(error="Etsy is down")
    store.close()
    return path


def test_history_of_recent_events(history_db: Path, capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exit_info:
        cli.main(["history"])
    assert exit_info.value.code == 0
    lines = capsys.readouterr().out.splitlines()
    assert [line.split()[3] for line in lines] == ["new", "notified", "missing"]
    assert "Item 1" in lines[0]
    assert "price: 5.00 EUR, active_since: 2023-11-" in lines[0]
    assert "seconds: 0.9 h" in lines[2]


def test_history_of_one_listing(history_db: Path, capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exit_info:
        cli.main(["history", "1", "--since", "30m"])
    assert exit_info.value.code == 0
    assert [line.split()[3] for line in capsys.readouterr().out.splitlines()] == ["missing"]

    with pytest.raises(SystemExit) as exit_info:
        cli.main(["history", "2"])
    assert exit_info.value.code == 1
    assert "Listing 2 is not in the database" in capsys.readouterr().out


def test_history_of_polls(history_db: Path, capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit):
        cli.main(["history", "--polls"])
    lines = capsys.readouterr().out.splitlines()
    assert [line[18:] for line in lines] == [
        "1/1 listings",
        "0/1 listings (incomplete)",
        "failed: Etsy is down",
    ]

    with pytest.raises(SystemExit):
        cli.main(["history", "--polls", "--since", "8m"])
    assert len(capsys.readouterr().out.splitlines()) == 1


def test_history_without_database(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exit_info:
        cli.main(["history"])
    assert exit_info.value.code == 1
    assert "No database at shop-notify.db" in capsys.readouterr().out


@pytest.mark.parametrize(
    ("argv", "error"),
    [
        (["history", "--since", "7x"], "invalid period '7x'"),
        (["history", "--since", "d"], "invalid period 'd'"),
        (["run", "--polls"], "can only be used with history"),
        (["healthcheck", "1"], "can only be used with history"),
        (["history", "1", "--polls"], "--polls can't be combined"),
    ],
)
def test_history_argument_errors(
    argv: list[str], error: str, capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit):
        cli.main(argv)
    assert error in capsys.readouterr().err


def test_parse_since() -> None:
    assert cli.parse_since("30m") == 1800
    assert cli.parse_since("12h") == 12 * 3600
    assert cli.parse_since("2w") == 14 * 86400


# --- filters -------------------------------------------------------------------


def test_run_once_filters_items_and_rechecks_them(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO)
    client = _client()
    client.listing_images.return_value = {}
    store = ListingStore(":memory:")
    notifier = RecordingNotifier()
    filters = Filters(exclude=(Rule.regex(r"^reserved\b"),))
    client.active_listings.return_value = [make_listing(1)]
    poller.run_once(client, store, notifier, 42, filters=filters)  # first run

    reserved = make_listing(2).model_copy(update={"title": "Reserved listing for Martin"})
    client.active_listings.return_value = [reserved, make_listing(3), make_listing(1)]
    assert poller.run_once(client, store, notifier, 42, filters=filters) == 1
    assert notifier.calls[-1] == [3]
    assert (
        "Filtered (exclude regex '^reserved\\b'): Reserved listing for Martin "
        "(https://www.etsy.com/listing/2)" in caplog.text
    )
    assert store.polls()[-1].filtered == 1

    # still reserved: nothing happens
    assert poller.run_once(client, store, notifier, 42, filters=filters) == 0
    # the title changes, so it passes now
    client.active_listings.return_value = [make_listing(2), make_listing(3), make_listing(1)]
    assert poller.run_once(client, store, notifier, 42, filters=filters) == 1
    assert notifier.calls[-1] == [2]
    assert "Now passes the filters: Item 2" in caplog.text
    assert poller.run_once(client, store, notifier, 42, filters=filters) == 0
    store.close()


def test_run_once_without_filters_notifies_previously_filtered_items() -> None:
    client = _client()
    client.listing_images.return_value = {}
    store = ListingStore(":memory:")
    notifier = RecordingNotifier()
    client.active_listings.return_value = [make_listing(1)]
    poller.run_once(client, store, notifier, 42)
    client.active_listings.return_value = [make_listing(2), make_listing(1)]
    poller.run_once(client, store, notifier, 42, filters=Filters(exclude=(Rule.keyword("2"),)))
    assert len(notifier.calls) == 1

    assert poller.run_once(client, store, notifier, 42) == 1
    assert notifier.calls[-1] == [2]
    store.close()


def test_load_filters(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO)
    assert not cli.load_filters(NotifySettings()).active
    assert "Filters:" not in caplog.text

    monkeypatch.setenv("NOTIFY_EXCLUDE", "reserved")
    monkeypatch.setenv("NOTIFY_MAX_PRICE", "50")
    assert cli.load_filters(NotifySettings()).active
    assert "Filters: exclude keyword 'reserved'; price <= 50" in caplog.text

    monkeypatch.setenv("NOTIFY_EXCLUDE_REGEX", "(")
    with pytest.raises(SystemExit, match="Invalid filter configuration: environment: invalid"):
        cli.load_filters(NotifySettings())


def test_check_filters_title(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("NOTIFY_EXCLUDE_REGEX", r"^reserved\b")
    monkeypatch.setenv("NOTIFY_MAX_PRICE", "50")
    for argv, line in [
        (["Reserved listing for Martin"], "filtered  Reserved listing for Martin  <- exclude"),
        (["Mug", "--price", "60"], "filtered  Mug (60)  <- price 60 above maximum 50"),
        (["Mug", "--price", "20"], "notify    Mug (20)"),
    ]:
        with pytest.raises(SystemExit) as exit_info:
            cli.main(["check-filters", *argv])
        assert exit_info.value.code == 0
        out = capsys.readouterr().out
        assert out.startswith("Filters: exclude regex '^reserved\\b'; price <= 50\n")
        assert line in out


def test_check_filters_without_filters(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit):
        cli.main(["check-filters", "Mug"])
    assert "Filters: none - every item is notified" in capsys.readouterr().out


def test_check_filters_history(
    history_db: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("NOTIFY_MAX_PRICE", "1")
    with pytest.raises(SystemExit) as exit_info:
        cli.main(["check-filters", "--since", "2h"])
    assert exit_info.value.code == 0
    out = capsys.readouterr().out
    assert "filtered  Item 1 (5.00 EUR)  <- price 5 above maximum 1" in out
    assert out.endswith("0 of 1 item(s) would be notified\n")

    monkeypatch.setenv("NOTIFY_MAX_PRICE", "")
    with pytest.raises(SystemExit):
        cli.main(["check-filters", "--since", "1m"])
    assert capsys.readouterr().out.endswith("0 of 0 item(s) would be notified\n")


def test_check_filters_errors(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit) as exit_info:
        cli.main(["check-filters", "--since", "1d"])
    assert exit_info.value.code == 1
    assert "No database at shop-notify.db" in capsys.readouterr().out

    monkeypatch.setenv("NOTIFY_INCLUDE_REGEX", "[")
    with pytest.raises(SystemExit) as exit_info:
        cli.main(["check-filters", "Mug"])
    assert exit_info.value.code == 1
    assert "Invalid filter configuration: environment:" in capsys.readouterr().out


@pytest.mark.parametrize(
    ("argv", "error"),
    [
        (["check-filters"], "check-filters needs either a title or --since"),
        (["check-filters", "Mug", "--since", "1d"], "needs either a title or --since"),
        (["history", "--price", "3"], "--price can only be used with check-filters"),
        (["history", "abc"], "invalid listing ID 'abc'"),
        (["run", "Mug"], "can only be used with history or check-filters"),
    ],
)
def test_check_filters_argument_errors(
    argv: list[str], error: str, capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit):
        cli.main(argv)
    assert error in capsys.readouterr().err


# --- images --------------------------------------------------------------------------


def test_refresh_images_up_to_a_limit_per_poll(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(poller, "IMAGES_PER_POLL", 2)
    client = _client()
    store = ListingStore(":memory:")
    sync(store, [make_listing(1), make_listing(2), make_listing(3)])
    client.listing_images.return_value = {3: ListingImage("https://img/3.jpg", None)}

    poller.refresh_images(client, store)
    poller.refresh_images(client, store)
    poller.refresh_images(client, store)
    # newest first, two per poll, and nothing once all were looked up
    assert [c.args for c in client.listing_images.call_args_list] == [([3, 2],), ([1],)]
    assert store.image_urls([1, 2, 3]) == {3: "https://img/3.jpg"}
    store.close()


def test_recurring_image_lookup_error_is_warned_once(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    client = _client()
    store = ListingStore(":memory:")
    sync(store, [make_listing(1)])

    def warnings() -> list[str]:
        return [r.message for r in caplog.records if r.levelno == logging.WARNING]

    client.listing_images.side_effect = EtsyError("down")
    poller.refresh_images(client, store)
    poller.refresh_images(client, store)
    assert warnings() == ["Could not look up listing images: down"]

    # once it works, a later failure is warned about again
    client.listing_images.side_effect = None
    client.listing_images.return_value = {}
    poller.refresh_images(client, store)
    assert store.last_image_lookup_error is None
    sync(store, [make_listing(2)])
    client.listing_images.side_effect = EtsyError("down")
    poller.refresh_images(client, store)
    assert len(warnings()) == 2
    store.close()


@pytest.mark.usefixtures("restore_signals", "restore_logging")
def test_run_polls_every_shop_spread_over_the_interval(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    for key, value in {
        "ETSY_API_KEY": "key",
        "ETSY_SHARED_SECRET": "secret",
        "ETSY_SHOP_ID": "42,43",
        "DB_PATH": str(tmp_path / "test.db"),
        "LOG_FILE": str(tmp_path / "log"),
        "POLL_INTERVAL": "100",
        "HEARTBEAT_FILE": str(tmp_path / "hb"),
    }.items():
        monkeypatch.setenv(key, value)
    messages: list[str] = []
    monkeypatch.setattr(SystemdNotifier, "_send", lambda _self, msg: messages.append(msg))
    polled: list[int] = []
    waits: list[float] = []
    rounds = iter([Quota(remaining=4900, limit=5000), Quota(remaining=100, limit=1000), None])

    def fake_run_once(
        client: EtsyClient, _store: object, _n: object, shop_id: int, **_: object
    ) -> int:
        polled.append(shop_id)
        client.requests += 2  # the listings and the images
        if shop_id == 43:
            client.quota = next(rounds)
        return 0

    def fake_wait(_stop: object, seconds: float, _systemd: object) -> None:
        waits.append(seconds)
        if len(waits) == 5:
            signal.raise_signal(signal.SIGTERM)

    with (
        patch.object(poller, "run_once", fake_run_once),
        patch.object(cli, "wait_for_next_poll", fake_wait),
    ):
        cli.main([])

    assert polled == [42, 43, 42, 43, 42]  # stopped before polling 43 again
    # 2 shops * 2 requests fit 80% of 5000 a day every 100 s; with a limit of 1000 every
    # 432 s, twice as long with little left
    assert waits == [50, 50, 50, 50, 432]
    log_text = (tmp_path / "log").read_text()
    assert log_text.count("Polling 2 shop(s) every") == 2
    assert "Polling 2 shop(s) every 864 s (POLL_INTERVAL 100 s)" in log_text
    assert messages[0] == "READY=1\nSTATUS=Watching 2 shops"
    assert "of shop 43: 0 new item(s)" in messages[2]
    assert (tmp_path / "hb").read_text() == "864\n"
    with ListingStore(tmp_path / "test.db") as store:
        assert [(shop.shop_id, shop.active) for shop in store.shops()] == [(42, True), (43, True)]


def test_run_exits_on_invalid_shop_configuration(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, restore_logging: None
) -> None:
    for key, value in {
        "ETSY_API_KEY": "key",
        "ETSY_SHARED_SECRET": "secret",
        "ETSY_SHOP_ID": "42,42",
        "DB_PATH": str(tmp_path / "test.db"),
        "LOG_FILE": "",
    }.items():
        monkeypatch.setenv(key, value)
    with pytest.raises(SystemExit, match="shop 42 is listed more than once"):
        cli.main([])


@pytest.mark.parametrize(
    ("error", "code"),
    [
        (None, 0),
        (EtsyError("Etsy is down"), 1),
        (NotificationError("Sending notifications failed"), 1),
        (RuntimeError("boom"), 1),
    ],
)
@pytest.mark.usefixtures("restore_signals", "restore_logging")
def test_run_once_flag_polls_once_and_exits(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    error: Exception | None,
    code: int,
) -> None:
    for key, value in {
        "ETSY_API_KEY": "key",
        "ETSY_SHARED_SECRET": "secret",
        "ETSY_SHOP_ID": "42",
        "DB_PATH": str(tmp_path / "test.db"),
        "LOG_FILE": "",
    }.items():
        monkeypatch.setenv(key, value)
    calls: list[int] = []

    def fake_run_once(*_args: object, **_kwargs: object) -> int:
        calls.append(1)
        if error:
            raise error
        return 0

    with (
        patch.object(poller, "run_once", fake_run_once),
        patch.object(cli, "wait_for_next_poll") as wait,
        pytest.raises(SystemExit) as exit_info,
    ):
        cli.main(["run", "--once"])

    assert exit_info.value.code == code
    assert calls == [1]
    wait.assert_not_called()
    assert (tmp_path / "test.heartbeat").exists() == (error is None)


@pytest.mark.usefixtures("restore_signals", "restore_logging")
def test_run_once_flag_fails_if_stopped_before_polling(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    for key, value in {
        "ETSY_API_KEY": "key",
        "ETSY_SHARED_SECRET": "secret",
        "ETSY_SHOP_ID": "42",
        "DB_PATH": str(tmp_path / "test.db"),
        "LOG_FILE": "",
    }.items():
        monkeypatch.setenv(key, value)

    def stopped(*_args: object) -> tuple[list[Shop], dict[str, None]]:
        os.kill(os.getpid(), signal.SIGTERM)
        return [Shop(shop_id=42)], {}

    with (
        patch.object(cli, "resolve_shops", stopped),
        patch.object(poller, "run_once") as run_once,
        pytest.raises(SystemExit) as exit_info,
    ):
        cli.main(["run", "--once"])

    assert exit_info.value.code == 1
    run_once.assert_not_called()
    assert not (tmp_path / "test.heartbeat").exists()


def test_once_only_with_run(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit):
        cli.main(["healthcheck", "--once"])
    assert "--once can only be used with run" in capsys.readouterr().err


# --- errors during a poll --------------------------------------------------------------


def _boom(*_args: object, **_kwargs: object) -> Any:
    raise RuntimeError("tgram://secret-token")


@pytest.mark.parametrize(
    ("where", "name", "stored"),
    [
        ("store", "sync", False),
        ("client", "listing_images", True),
        ("store", "pending", True),
        ("notifier", "deliver", True),
    ],
)
def test_unexpected_errors_are_recorded_and_raised(where: str, name: str, stored: bool) -> None:
    client = _client()
    client.active_listings.return_value = [make_listing(1)]
    client.listings_reported = client.listings_received = 1
    store = ListingStore(":memory:")
    notifier = RecordingNotifier()
    broken = {"store": store, "client": client, "notifier": notifier}[where]

    with patch.object(broken, name, _boom), pytest.raises(RuntimeError):
        poller.run_once(client, store, notifier, 42, notify_existing=True)

    [poll] = store.polls()
    assert poll.error == "Unexpected error (RuntimeError), see the log"  # no credentials
    # Etsy's counts only if the listings were stored: missing ones may be forgotten then
    assert (poll.reported, poll.complete) == ((1, True) if stored else (None, None))
    assert poll.new == int(stored)
    store.close()


@pytest.mark.parametrize("error", [EtsyError("Etsy is down"), RuntimeError("boom")])
def test_a_failure_to_record_doesnt_hide_the_error(
    error: Exception, caplog: pytest.LogCaptureFixture
) -> None:
    client = _client()
    client.active_listings.side_effect = error
    store = ListingStore(":memory:")

    with patch.object(store, "record_poll", _boom), pytest.raises(type(error), match=str(error)):
        poller.run_once(client, store, RecordingNotifier(), 42)

    assert "Could not record the failed poll of shop 42" in caplog.text
    store.close()


def test_an_unexpected_error_in_a_delivery_delays_its_retry() -> None:
    client = _client()
    client.active_listings.return_value = [make_listing(1)]
    store = ListingStore(":memory:")
    notifier = RecordingNotifier()
    with patch.object(notifier, "deliver", _boom), pytest.raises(RuntimeError):
        poller.run_once(client, store, notifier, 42, notify_existing=True)

    assert poller.run_once(client, store, notifier, 42) == 0
    with _at(time.time() + 60):
        assert poller.run_once(client, store, notifier, 42) == 1
    store.close()


@pytest.mark.usefixtures("restore_signals", "restore_logging")
def test_a_failing_heartbeat_doesnt_end_the_poller(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    for key, value in {
        "ETSY_API_KEY": "key",
        "ETSY_SHARED_SECRET": "secret",
        "ETSY_SHOP_ID": "42",
        "DB_PATH": str(tmp_path / "test.db"),
        "LOG_FILE": str(tmp_path / "log"),
        "HEARTBEAT_FILE": str(tmp_path / "missing" / "hb"),
    }.items():
        monkeypatch.setenv(key, value)
    polls: list[int] = []

    def fake_run_once(*_args: object, **_kwargs: object) -> int:
        polls.append(1)
        if len(polls) == 2:
            signal.raise_signal(signal.SIGTERM)
        return 0

    with (
        patch.object(poller, "run_once", fake_run_once),
        patch.object(cli, "wait_for_next_poll"),
    ):
        cli.main([])

    assert len(polls) == 2
    assert (tmp_path / "log").read_text().count("Could not write the heartbeat file") == 2
