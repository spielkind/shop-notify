"""Watching several shops in one instance (release 2.0)."""

import json
import logging
import sqlite3
import time
from contextlib import closing
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from shop_notify import __main__ as cli
from shop_notify import poller
from shop_notify.config import NotifySettings, Settings
from shop_notify.db import ListingStore
from shop_notify.etsy import EtsyClient, EtsyError, Quota
from shop_notify.filters import Filters, Rule
from shop_notify.models import Listing, Money, Notice
from shop_notify.notifications import (
    AppriseNotifier,
    ConsoleNotifier,
    MessageRenderer,
    MultiNotifier,
)
from shop_notify.outbox import queue_summary
from shop_notify.scheduling import Schedule
from shop_notify.shops import (
    Shop,
    ShopConfig,
    ShopConfigError,
    check_tags,
    configured,
    from_env,
    load_file,
    resolve,
    target_shops,
)
from tests.helpers import make_listing


def _client(listings: dict[int, list[Listing]] | None = None) -> MagicMock:
    client = MagicMock(spec=EtsyClient)
    client.quota = None
    client.listings_reported = client.listings_received = 0
    client.listings_complete = True
    client.listing_images.return_value = {}
    client.active_listings.side_effect = lambda shop_id: (listings or {}).get(shop_id, [])
    return client


class Recorder:
    """A notifier with one untagged target and one for the shop 2 only."""

    def __init__(self) -> None:
        self.sent: dict[str, list[list[int]]] = {"all": [], "two": []}
        self.initial: list[list[int]] = []

    @property
    def targets(self) -> list[str]:
        return list(self.sent)

    @property
    def routes(self) -> dict[str, str]:
        return dict.fromkeys(self.sent, "")

    @property
    def tags(self) -> dict[str, frozenset[str]]:
        return {"all": frozenset(), "two": frozenset({"two"})}

    def notify(self, listings: Any, *, initial: bool = False) -> None:
        self.initial.append([item.listing_id for item in listings])

    def deliver(self, target: str, listings: Any, *, summary: bool = False) -> frozenset[int]:
        self.sent[target].append([item.listing_id for item in listings])
        return frozenset(item.listing_id for item in listings)


# -- configuration --------------------------------------------------------------


def test_shops_from_the_environment() -> None:
    assert from_env("a", "7") == [ShopConfig(name="a", shop_id=7)]
    assert from_env("a, b", "7") == [
        ShopConfig(shop_id=7),
        ShopConfig(name="a"),
        ShopConfig(name="b"),
    ]
    assert from_env(None, None) == []
    with pytest.raises(ShopConfigError, match="invalid shop ID 'x'"):
        from_env(None, "7,x")
    with pytest.raises(ShopConfigError, match="A is listed more than once"):
        from_env("a,A", None)


def test_shops_file(tmp_path: Path) -> None:
    path = tmp_path / "shops.yml"
    path.write_text(
        """
shops:
  - name: " mabgraves "
    notify: [me, family, me]
    filters:
      exclude: [{keyword: gift card}]
      price: {max: 150}
  - id: 5
"""
    )
    first, second = load_file(path)
    assert (first.name, first.shop_id, first.notify) == ("mabgraves", None, ("me", "family"))
    assert first.filters.describe() == ["exclude keyword 'gift card'", "price <= 150"]
    assert (second.label, second.filters) == ("shop 5", Filters())

    path.write_text("")
    assert load_file(path) == []


@pytest.mark.parametrize(
    ("content", "error"),
    [
        ("shops: [", "invalid YAML"),
        ("shops: [{notify: [a]}]", "needs a 'name' or an 'id'"),
        ("shops: [{name: ' '}]", "empty name"),
        ("shops: [{name: a, notify: [' ']}]", "empty tag"),
        ("shops: [{name: a, colour: red}]", "shops.0.colour: Extra inputs"),
        (
            "shops: [{name: a, filters: {exclude: [{regex: '('}]}}]",
            r"shops.0.filters: exclude\[0\]",
        ),
        ("shops: [{id: 1}, {id: 1}]", "shop 1 is listed more than once"),
    ],
)
def test_invalid_shops_file(tmp_path: Path, content: str, error: str) -> None:
    path = tmp_path / "shops.yml"
    path.write_text(content)
    with pytest.raises(ShopConfigError, match=error):
        load_file(path)


def test_missing_shops_file(tmp_path: Path) -> None:
    with pytest.raises(ShopConfigError, match="No such file"):
        load_file(tmp_path / "missing.yml")


def test_file_settings_are_merged_into_the_shops_of_the_environment(tmp_path: Path) -> None:
    path = tmp_path / "shops.yml"
    path.write_text("shops: [{name: B, notify: [x]}, {id: 7, name: seven}, {name: c}]")

    shops = configured("a,b", "7", path)

    assert [(s.name, s.shop_id, s.notify) for s in shops] == [
        ("seven", 7, ()),
        ("a", None, ()),
        ("b", None, ("x",)),
        ("c", None, ()),
    ]
    by_id = configured(None, "7", path)
    assert [(s.name, s.shop_id) for s in by_id] == [("seven", 7), ("B", None), ("c", None)]
    with pytest.raises(ShopConfigError, match="no shop configured"):
        configured(None, None, None)


def test_resolving_shops() -> None:
    client = _client()
    client.find_shop_id.side_effect = lambda name: {"a": 1, "b": 2, "again": 1}[name]
    global_filters = Filters(exclude=(Rule.keyword("reserved"),))
    own = Filters(max_price=Decimal(10))

    shops = resolve(
        client, [ShopConfig(name="a", filters=own), ShopConfig(shop_id=3)], global_filters
    )

    assert [shop.shop_id for shop in shops] == [1, 3]
    assert shops[0].filters.describe() == ["exclude keyword 'reserved'", "a: price <= 10"]
    assert shops[1].filters is global_filters
    assert json.loads(shops[0].summary()) == {"notify": [], "filters": ["price <= 10"]}
    with pytest.raises(ShopConfigError, match="again and a are the same shop"):
        resolve(client, [ShopConfig(name="a"), ShopConfig(name="again")], Filters())
    client.find_shop_id.side_effect = EtsyError("not found")
    with pytest.raises(ShopConfigError, match="Could not resolve shop 'x'"):
        resolve(client, [ShopConfig(name="x")], Filters())


def test_routing_by_tags() -> None:
    shops = [
        Shop(1, notify=frozenset({"me", "family"})),
        Shop(2, notify=frozenset({"oma", "me"})),
    ]
    tags = {
        "untagged": frozenset(),
        "digest": frozenset({"daily"}),
        "family": frozenset({"family", "daily"}),
        "oma": frozenset({"oma", "weekly"}),
        "me": frozenset({"me", "spare"}),
        "spare": frozenset({"spare"}),
    }

    assert target_shops(shops, tags) == {
        "untagged": None,
        "digest": None,
        "family": frozenset({1}),
        "oma": frozenset({2}),
        "me": frozenset({1, 2}),
        "spare": None,
    }
    assert check_tags(shops, tags, ["daily", "weekly"]) == [
        "Notification tag 'spare' is named by no shop's notify and is no digest group - "
        "it is ignored (a target without other such tags receives all shops)"
    ]
    # Without routing by tags, tags are left alone (as in 1.x)
    assert check_tags([Shop(1)], tags, []) == []
    assert target_shops([Shop(1)], tags) == dict.fromkeys(tags)
    with pytest.raises(ShopConfigError, match=r"shop 1: notify names tag.s. me that no"):
        check_tags([Shop(1, notify=frozenset({"me"}))], {}, [])


def test_a_digest_group_can_select_shops() -> None:
    shops = [Shop(1, notify=frozenset({"family"})), Shop(2, notify=frozenset({"oma"}))]
    tags = {"phone": frozenset(), "family": frozenset({"family"}), "oma": frozenset({"oma"})}
    assert check_tags(shops, tags, ["family", "oma"]) == []
    assert target_shops(shops, tags) == {
        "phone": None,
        "family": frozenset({1}),
        "oma": frozenset({2}),
    }


def test_combined_filters() -> None:
    global_filters = Filters(exclude=(Rule.keyword("reserved"),))
    assert global_filters.combine(Filters(), "a") is global_filters
    combined = Filters().combine(Filters(include=(Rule.keyword("mug"),)), "a")
    assert combined.active
    assert combined.check_title("vase").reason == "no include filter matched"
    assert combined.check_title("mug").passed
    both = global_filters.combine(Filters(include=(Rule.keyword("mug"),)), "a")
    assert both.check_title("reserved mug").reason == "exclude keyword 'reserved'"


# -- database --------------------------------------------------------------------


def test_upgrade_from_schema_5_assigns_the_shop(tmp_path: Path) -> None:
    path = tmp_path / "test.db"
    with ListingStore(path) as store:
        store.sync([make_listing(1)])
        store.record_poll(reported=1)
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("DROP INDEX listings_shop")
        db.execute("DROP TABLE shops")
        for table in ("listings", "polls"):
            db.execute(f"ALTER TABLE {table} DROP COLUMN shop_id")
        db.execute("INSERT INTO store_metadata VALUES ('shop_id', '42')")
        db.execute("PRAGMA user_version = 5")

    with ListingStore(path) as store:
        assert store.listing_shops([1]) == {1: 42}
        assert store.last_listing_counts() == {42: 1}
        assert store.shops() == []
    assert Path(f"{path}.bak-v5").exists()


def test_registering_shops(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    with ListingStore(tmp_path / "test.db") as store:
        store.sync([make_listing(1)])
        store.register_shops([Shop(1, name="a"), Shop(2, notify=frozenset({"x"}))])
        assert "1 listing(s) of an earlier version don't belong to a shop yet" in caplog.text
        assert store.listing_shops([1]) == {}

        store.register_shops([Shop(2), Shop(3, name="c")])
        shops = store.shops()
        assert [(s.label, s.active) for s in shops] == [("shop 2", True), ("c", True), ("a", False)]
        assert shops[0].config == {"notify": [], "filters": []}
        assert shops[0].last_poll is None

        store.register_shops([Shop(1)])
        assert store.listing_shops([1]) == {1: 1}
        assert next((s.label, s.active) for s in store.shops()) == ("a", True)  # name kept


def test_sync_only_touches_the_listings_of_its_shop(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO)
    with ListingStore(tmp_path / "test.db") as store:
        store.sync([make_listing(1), make_listing(2)], shop_id=1)
        store.sync([make_listing(3)], shop_id=2)
        result = store.sync([], shop_id=2, forget_after=0)
        assert result.newly_missing == [3]
        assert [item.listing_id for item in result.gone] == []
        assert store.missing_without_state(1) == []
        assert store.missing_without_state(2) == [3]
        assert store.listings_needing_images(10, 1) == [2, 1]
        assert [item.listing_id for item in store.seen_since(0, 2)] == [3]

        result = store.sync([make_listing(2)], shop_id=2)
        assert "Listing 2 moved from shop 1 to shop 2" in caplog.text
        assert store.listing_shops([1, 2, 3]) == {1: 1, 2: 2, 3: 2}
        assert not store.is_empty(2)
        assert store.is_empty(4)


def test_polls_per_shop(tmp_path: Path) -> None:
    with ListingStore(tmp_path / "test.db") as store:
        store.register_shops([Shop(1), Shop(2)])
        with patch("time.time", return_value=time.time() - 60):
            store.record_poll(reported=250, complete=False, shop_id=1)
            store.record_poll(reported=3, complete=True, shop_id=2)
        store.record_poll(error="down", shop_id=1)
        assert store.last_listing_counts() == {1: 250, 2: 3}
        assert store.incomplete_since(1) is not None
        assert store.incomplete_since(2) is None
        assert set(store.poll_shops().values()) == {1, 2}
        assert store.shops()[0].last_poll is not None
        assert poller.requests_per_round(store, [1, 2, 3]) == 3 + 1 + 1
        # Lookups count as far as the last round needed them
        assert poller.requests_per_round(store, [1, 2, 3], last_round=4) == 5
        assert poller.requests_per_round(store, [1, 2, 3], last_round=7) == 7


def test_effective_interval() -> None:
    assert poller.effective_interval(300, 2, None) == 300
    assert poller.effective_interval(10, 100, None) == 2160
    assert poller.effective_interval(10, 100, Quota(remaining=900, limit=10000)) == 2160
    assert poller.effective_interval(10, 100, Quota(remaining=0, limit=0)) == 2160


# -- polling and routing --------------------------------------------------------


def test_each_shop_has_its_own_first_run_filters_and_targets(tmp_path: Path) -> None:
    listings = {1: [make_listing(1)], 2: [make_listing(2, "Mug")]}
    client = _client(listings)
    notifier = Recorder()
    routes = {"all": None, "two": frozenset({2})}
    only_mugs = Filters(include=(Rule.keyword("mug"),))
    with ListingStore(tmp_path / "test.db") as store:
        store.register_shops([Shop(1, name="one"), Shop(2, name="two")])

        def poll(shop_id: int, filters: Filters | None = None) -> int:
            return poller.run_once(
                client, store, notifier, shop_id, filters=filters, target_shops=routes
            )

        assert poll(1) == 0  # first run of shop 1
        listings[1].append(make_listing(3))
        assert poll(1) == 1
        assert notifier.sent == {"all": [[3]], "two": []}

        assert poll(2, only_mugs) == 0  # first run of shop 2: only recorded
        assert notifier.initial == [[1], [2]]
        listings[2] += [make_listing(4, "Mug"), make_listing(5, "Vase")]
        assert poll(2, only_mugs) == 1
        assert notifier.sent == {"all": [[3], [4]], "two": [[4]]}
        assert store.listing(5).filtered  # type: ignore[union-attr]
        assert not store.listing(1).missing_since  # type: ignore[union-attr]


def test_targets_no_longer_routed_lose_their_queue(tmp_path: Path) -> None:
    with ListingStore(tmp_path / "test.db") as store:
        outbox = store.configure_delivery({"a": "", "b": ""}, Schedule())
        store.sync([make_listing(1)], shop_id=1)
        assert set(outbox.ready(time.time())) == {"a", "b"}
    with ListingStore(tmp_path / "test.db") as store:
        outbox = store.configure_delivery({"a": "", "b": ""}, Schedule(), {"b": frozenset({2})})
        assert set(outbox.ready(time.time())) == {"a"}
        [item] = outbox.ready(time.time())["a"]
        assert (item.shop_id, item.shop_name) == (1, None)


# -- notifications ---------------------------------------------------------------


def _item(listing_id: int, shop_id: int | None, name: str | None, kind: str = "new") -> Listing:
    item = make_listing(listing_id).model_copy(
        update={
            "shop_id": shop_id,
            "shop_name": name,
            "price": Money(amount=1000, divisor=100, currency_code="EUR"),
        }
    )
    item.event = Notice(kind=kind)
    return item


def test_a_single_shop_looks_as_before() -> None:
    message = MessageRenderer(shop_name="configured").render([_item(1, 1, "named")])
    assert message.subject == "1 new item in named"
    assert "──" not in message.text
    assert message.items[0].subject == "New in named: Item 1"
    # Listings without a shop (samples) get the name of the only configured shop
    message = MessageRenderer(shop_name="configured").render([_item(1, None, None)])
    assert message.subject == "1 new item in configured"
    assert message.items[0].subject == "New in configured: Item 1"
    # A shop without a known name is not given the configured one (it may be another)
    message = MessageRenderer(shop_name="configured").render([_item(1, 1, None)])
    assert message.subject == "1 new item in the shop"
    assert message.items[0].subject == "New in the shop: Item 1"
    assert MessageRenderer().render([_item(1, 1, None)]).subject == "1 new item in the shop"
    assert MessageRenderer(shop_name="x").render([]).subject.endswith(" in x")


@pytest.mark.parametrize(
    ("language", "subject", "more"),
    [
        ("en", "12 new items in 3 shops", "… and 2 more"),
        ("de", "12 neue Artikel in 3 Shops", "… und 2 weitere"),
    ],
)
def test_several_shops_are_grouped(language: str, subject: str, more: str) -> None:
    items = [_item(i, 1, "one") for i in range(1, 4)]
    items += [_item(i, 2, None) for i in range(4, 12)] + [_item(12, None, None)]
    message = MessageRenderer(shop_name="fallback", language=language).render(items)

    assert message.subject == subject
    text = message.text
    assert text.startswith("── one ──\n\nItem 1\n")
    assert "\n\n── shop 2 ──\n\nItem 4\n" in text
    assert "Item 10" in text
    assert "Item 11" not in text
    assert "fallback" not in text
    assert text.endswith(more)
    assert ">one</td></tr>" in message.html
    assert ">fallback</td></tr>" in message.html
    assert message.items[0].subject.endswith("one: Item 1")
    assert message.items[4].subject.endswith("shop 2: Item 5")
    assert MessageRenderer().render(items).html.count(">?</td></tr>") == 1


def test_an_empty_message() -> None:
    assert MessageRenderer().render([]).text == ""


def test_notifier_tags(tmp_path: Path) -> None:
    config = tmp_path / "notify.yml"
    config.write_text("urls:\n  - shoptest://a:\n      tag: me, daily\n  - shoptest://b\n")
    apprise = AppriseNotifier(config=config, digest_groups=("daily",))
    assert sorted(apprise.tags.values(), key=len) == [frozenset(), frozenset({"me", "daily"})]
    assert ConsoleNotifier().tags == {"console": frozenset()}
    assert ConsoleNotifier(first_run_only=True).tags == {}
    multi = MultiNotifier([ConsoleNotifier(), apprise])
    assert len(multi.tags) == 3


# -- command line ----------------------------------------------------------------


@pytest.fixture
def two_shops_db(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    path = tmp_path / "shops.db"
    monkeypatch.setenv("DB_PATH", str(path))
    with ListingStore(path) as store:
        store.register_shops([Shop(1, name="one"), Shop(2)])
        store.sync([make_listing(1, "Mug")], shop_id=1)
        store.record_poll(reported=1, shop_id=1)
        store.sync([make_listing(2, "Gift card")], shop_id=2)
        store.record_poll(error="down")
    return path


def test_history_names_the_shops(two_shops_db: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.history(NotifySettings()) == 0
    out = capsys.readouterr().out
    assert f"  {'one':<16}  {1:>11}  new" in out
    assert f"  {'shop 2':<16}  {2:>11}  new" in out

    assert cli.history(NotifySettings(), polls=True) == 0
    lines = capsys.readouterr().out.splitlines()
    assert f"  {'one':<16}  None/1 listings" in lines[0]
    assert f"  {'-':<16}  failed: down" in lines[1]


def test_check_filters_of_a_shop(
    two_shops_db: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    config = tmp_path / "shops.yml"
    config.write_text(
        "shops:\n  - name: one\n    filters: {exclude: [{keyword: mug}]}\n"
        "  - id: 2\n    filters: {exclude: [{keyword: gift}]}\n"
    )
    monkeypatch.setenv("SHOPS_CONFIG", str(config))
    monkeypatch.setenv("NOTIFY_EXCLUDE", "reserved")

    assert cli.check_filters(NotifySettings(), "A mug", shop="ONE") == 0
    out = capsys.readouterr().out
    assert "Filters: exclude keyword 'reserved'; one: exclude keyword 'mug'" in out
    assert "filtered  A mug  <- exclude keyword 'mug'" in out

    assert cli.check_filters(NotifySettings(), since=86400, shop="one") == 0
    assert "0 of 1 item(s) would be notified" in capsys.readouterr().out
    assert cli.check_filters(NotifySettings(), since=86400, shop="2") == 0
    assert "filtered  Gift card 2" in capsys.readouterr().out
    assert cli.check_filters(NotifySettings(), "x", shop="three") == 1
    assert "'three' is not a configured shop (configured: one, shop 2)" in capsys.readouterr().out

    config.write_text("shops: [{name: one}]\n")
    assert cli.check_filters(NotifySettings(), since=86400, shop="one") == 0
    assert "1 of 1 item(s) would be notified" in capsys.readouterr().out
    config.write_text("shops: [{name: unknown}]\n")
    assert cli.check_filters(NotifySettings(), since=86400, shop="unknown") == 0
    assert "of 2 item(s)" in capsys.readouterr().out

    config.write_text("shops: 1\n")
    assert cli.check_filters(NotifySettings(), "x", shop="one") == 1
    assert "Invalid filter configuration" in capsys.readouterr().out


def test_check_filters_shop_option(two_shops_db: Path, capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit):
        cli.main(["history", "--shop", "one"])
    assert "--shop can only be used with check-filters" in capsys.readouterr().err
    with pytest.raises(SystemExit) as exit_info:
        cli.main(["check-filters", "x", "--shop", "one"])
    assert exit_info.value.code == 1  # no shops configured


def test_healthcheck_allows_for_the_effective_interval(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    heartbeat = tmp_path / "hb"
    heartbeat.write_text("600\n")
    mtime = heartbeat.stat().st_mtime
    settings = Settings.model_validate(
        {
            "etsy_api_key": "k",
            "etsy_shared_secret": "s",
            "etsy_shop_id": 1,
            "heartbeat_file": heartbeat,
            "poll_interval": 60,
        }
    )
    assert cli.healthcheck(settings, now=mtime + 1000) == 0
    heartbeat.write_text("garbage")
    mtime = heartbeat.stat().st_mtime
    assert cli.healthcheck(settings, now=mtime + 1000) == 1
    capsys.readouterr()


def test_the_example_file_is_valid() -> None:
    shops = load_file(Path(__file__).parent.parent / "shops.example.yml")
    assert [shop.label for shop in shops] == ["mabgraves", "another-shop"]


@pytest.mark.parametrize(
    ("names", "ids", "shown"),
    [
        ("mabgraves", None, "mabgraves"),
        ("b", "1", "b"),  # one name and one ID: the same shop, as in 1.x
        ("a,b", None, None),
        (None, "1", None),
        ("b", "1,2", None),
    ],
)
def test_test_notify_names_only_a_single_shop(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    names: str | None,
    ids: str | None,
    shown: str | None,
) -> None:
    for key, value in (("ETSY_SHOP_NAME", names), ("ETSY_SHOP_ID", ids)):
        if value is not None:
            monkeypatch.setenv(key, value)
    assert NotifySettings().display_shop_name() == shown
    with pytest.raises(SystemExit):
        cli.main(["test-notify"])
    assert f"[Test] 2 new items in {shown or 'the shop'}\n" in capsys.readouterr().out


def test_invalid_shops_leave_test_notify_generic(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ETSY_SHOP_NAME", "a,a")
    assert NotifySettings().display_shop_name() is None


def test_a_shop_no_target_receives_is_warned_about() -> None:
    shops = [Shop(1, notify=frozenset({"family"})), Shop(2, name="two")]
    tags = {"family": frozenset({"family"})}
    assert check_tags(shops, tags, []) == [
        "two: no notification target receives it - every target has tags that "
        "select other shops; add one of them to its notify"
    ]
    assert check_tags(shops, {**tags, "phone": frozenset()}, []) == []


def test_a_shop_no_longer_configured_keeps_its_queue(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    path = tmp_path / "test.db"
    with ListingStore(path) as store:
        store.configure_delivery({"t": ""}, Schedule())
        store.sync([make_listing(1)])
        store.record_poll(reported=1)
    # A database of version 1.x for shop 42
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("DROP INDEX listings_shop")
        db.execute("DROP TABLE shops")
        for table in ("listings", "polls"):
            db.execute(f"ALTER TABLE {table} DROP COLUMN shop_id")
        db.execute("INSERT INTO store_metadata VALUES ('shop_id', '42')")
        db.execute("PRAGMA user_version = 5")

    with ListingStore(path) as store:
        store.register_shops([Shop(7, name="seven")])
        assert [(s.label, s.active) for s in store.shops()] == [("seven", True), ("shop 42", False)]
        assert "shop 42 is no longer configured: 1 notification(s) of it stay queued" in caplog.text
        outbox = store.configure_delivery({"t": ""}, Schedule())
        assert outbox.ready(time.time()) == {}  # not sent while it isn't watched
        assert [item.listing_id for item in store.pending()] == [1]

    with ListingStore(path) as store:
        store.register_shops([Shop(7), Shop(42)])
        outbox = store.configure_delivery({"t": ""}, Schedule())
        assert [item.listing_id for item in outbox.ready(time.time())["t"]] == [1]


def _as_version_5(path: Path, shop_id: int | None) -> None:
    """Turn the database into one of version 1.x for ``shop_id`` (None: not recorded)."""
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("DROP INDEX listings_shop")
        db.execute("DROP TABLE shops")
        for table in ("listings", "polls"):
            db.execute(f"ALTER TABLE {table} DROP COLUMN shop_id")
        if shop_id is not None:
            db.execute("INSERT INTO store_metadata VALUES ('shop_id', ?)", (str(shop_id),))
        db.execute("PRAGMA user_version = 5")


def _ready(store: ListingStore) -> dict[str, list[int]]:
    batches = store.outbox.ready(time.time())
    return {target: [item.listing_id for item in items] for target, items in batches.items()}


def test_notices_of_a_removed_shop_are_held_until_it_is_watched_again(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    path = tmp_path / "test.db"
    routes = {"a": "", "b": ""}
    with ListingStore(path) as store:
        store.register_shops([Shop(1), Shop(2)])
        store.configure_delivery(routes, Schedule(), {"a": frozenset({1}), "b": frozenset({2})})
        store.sync([make_listing(10)], shop_id=2)
    # Shop 2 is removed: every target has tags, none of them selects shop 2 any more
    for _ in range(2):
        with ListingStore(path) as store:
            store.register_shops([Shop(1)])
            store.configure_delivery(routes, Schedule(), {"a": frozenset({1}), "b": frozenset({1})})
            assert _ready(store) == {}
            assert [item.listing_id for item in store.pending()] == [10]
    assert "shop 2 is no longer configured: 1 notification(s) of it stay queued" in caplog.text
    # Watched again, now by "a" only
    with ListingStore(path) as store:
        store.register_shops([Shop(1), Shop(2)])
        store.configure_delivery(routes, Schedule(), {"a": frozenset({1, 2}), "b": frozenset({1})})
        assert _ready(store) == {"a": [10]}


def test_a_held_row_for_a_target_that_no_longer_receives_the_shop_is_dropped(
    tmp_path: Path,
) -> None:
    path = tmp_path / "test.db"
    with ListingStore(path) as store:
        store.register_shops([Shop(1)])
        outbox = store.configure_delivery({"a": "", "b": ""}, Schedule())
        store.sync([make_listing(10)], shop_id=1)
        outbox.target_shops = {"b": frozenset({2})}
        assert _ready(store) == {"a": [10]}


def test_listings_without_a_shop_are_held_until_a_poll_assigns_one(tmp_path: Path) -> None:
    path = tmp_path / "test.db"
    with ListingStore(path) as store:
        store.configure_delivery({"t": ""}, Schedule())
        store.sync([make_listing(1, "Mug"), make_listing(2, "Vase")])
    _as_version_5(path, None)
    notifier = Recorder()
    routes = {"all": None, "two": frozenset({2})}
    with ListingStore(path) as store:
        store.register_shops([Shop(1), Shop(2)])
        store.configure_delivery(notifier.routes, Schedule(), routes)
        assert _ready(store) == {}
        assert len(store.pending()) == 2

        client = _client({2: [make_listing(1, "Mug"), make_listing(2, "Vase")]})
        only_mugs = Filters(include=(Rule.keyword("mug"),))
        sent = poller.run_once(client, store, notifier, 2, filters=only_mugs, target_shops=routes)
        assert sent == 1  # not a first run: the listings were known
        assert notifier.sent == {"all": [[1]], "two": [[1]]}
        assert store.listing(2).filtered  # type: ignore[union-attr]


def test_with_one_shop_listings_without_a_shop_are_its_own(tmp_path: Path) -> None:
    path = tmp_path / "test.db"
    with ListingStore(path) as store:
        store.configure_delivery({"t": ""}, Schedule())
        store.sync([make_listing(1)])
    _as_version_5(path, None)
    with ListingStore(path) as store:
        store.register_shops([Shop(5)])
        store.configure_delivery({"t": ""}, Schedule())
        assert _ready(store) == {"t": [1]}
        assert store.listing_shops([1]) == {1: 5}


def test_a_shop_watched_again_doesnt_notify_a_group_twice(tmp_path: Path) -> None:
    path = tmp_path / "test.db"
    both = {"a": "", "b": "d"}
    with ListingStore(path) as store:
        store.register_shops([Shop(1), Shop(2)])
        outbox = store.configure_delivery(both, Schedule())
        store.sync([make_listing(10)], shop_id=2)
        [item] = outbox.ready(time.time())["a"]
        outbox.acknowledge("a", [item])  # "b" failed
    # Shop 2 removed, and target "b" too: its row goes, the notice is held
    with ListingStore(path) as store:
        store.register_shops([Shop(1)])
        store.configure_delivery({"a": ""}, Schedule())
        assert _ready(store) == {}
    # Both back: only "b" (group "d") still needs it
    with ListingStore(path) as store:
        store.register_shops([Shop(1), Shop(2)])
        store.configure_delivery(both, Schedule())
        assert _ready(store) == {"b": [10]}


def test_a_notification_without_its_group_counts_for_all_groups(tmp_path: Path) -> None:
    path = tmp_path / "test.db"
    with ListingStore(path) as store:
        store.register_shops([Shop(2)])
        store.sync([make_listing(10)], shop_id=2)
        store._db.execute(
            "INSERT INTO listing_events (listing_id, time, event, details) "
            """VALUES (10, ?, 'notified', '{"kind": "new"}')""",
            (int(time.time()) + 1,),
        )
        store._db.commit()
    with ListingStore(path) as store:
        store.register_shops([Shop(2)])
        store.configure_delivery({"a": ""}, Schedule())
        assert _ready(store) == {}
        assert store.pending() == []


def test_a_held_digest_waits_for_the_next_slot(tmp_path: Path) -> None:
    path = tmp_path / "test.db"
    schedule = Schedule(groups={"d": "daily"})
    start = time.time()
    first = schedule.next_slot("d", start)
    second = schedule.next_slot("d", first + 60)
    with patch("time.time", return_value=start), ListingStore(path) as store:
        store.register_shops([Shop(1), Shop(2)])
        store.configure_delivery({"t": "d"}, schedule)
        store.sync([make_listing(10)], shop_id=2)
    # Shop 2 isn't watched while its digest is due
    with patch("time.time", return_value=first + 60), ListingStore(path) as store:
        store.register_shops([Shop(1)])
        outbox = store.configure_delivery({"t": "d"}, schedule)
        assert outbox.ready(first + 60) == {}
        outbox.advance_slots(first + 60)
    with patch("time.time", return_value=first + 120), ListingStore(path) as store:
        store.register_shops([Shop(1), Shop(2)])
        outbox = store.configure_delivery({"t": "d"}, schedule)
        assert outbox.ready(first + 120) == {}  # no extra digest
        assert [item.listing_id for item in outbox.ready(second)["t"]] == [10]


def test_a_listing_moving_to_another_shop_keeps_its_notice(tmp_path: Path) -> None:
    with ListingStore(tmp_path / "test.db") as store:
        store.register_shops([Shop(1), Shop(2)])
        store.configure_delivery(
            {"a": "", "b": "", "all": ""}, Schedule(), {"a": frozenset({1}), "b": frozenset({2})}
        )
        store.sync([make_listing(10)], shop_id=1)
        store.sync([make_listing(10)], shop_id=2)
        assert _ready(store) == {"all": [10], "b": [10]}


def test_listings_without_a_shop_in_none_of_the_shops_are_gone(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO)
    path = tmp_path / "test.db"
    with ListingStore(path) as store:
        store.configure_delivery({"t": ""}, Schedule())
        store.sync([make_listing(1)])
    _as_version_5(path, None)
    notifier = Recorder()
    client = _client({})
    later = time.time() + 10
    with ListingStore(path) as store, patch("time.time", return_value=later):
        store.register_shops([Shop(1), Shop(2)])
        poller.run_once(client, store, notifier, 1, forget_after_hours=0)
        assert len(store.pending()) == 1  # shop 2 wasn't polled yet
        poller.run_once(client, store, notifier, 2, forget_after_hours=0)
        assert store.pending() == []
        assert store.listing(1).status == "gone"  # type: ignore[union-attr]
        assert "1 listing(s) without a shop are in none of the shops: gone" in caplog.text
    caplog.clear()
    with ListingStore(path) as store:
        store.register_shops([Shop(1), Shop(2)])
    assert "don't belong to a shop yet" not in caplog.text


# -- aborted first runs and changed filters ----------------------------------------


def _abort(*_args: object, **_kwargs: object) -> None:
    raise RuntimeError("aborted")


@pytest.mark.parametrize("restart", [False, True])
def test_an_aborted_first_run_is_repeated(tmp_path: Path, restart: bool) -> None:
    path = tmp_path / "test.db"
    listings = {1: [make_listing(i) for i in range(1, 31)], 2: [make_listing(50)]}
    client = _client(listings)
    notifier = Recorder()
    store = ListingStore(path)
    store.register_shops([Shop(1), Shop(2)])
    assert poller.run_once(client, store, notifier, 2) == 0
    with patch.object(poller, "refresh_images", _abort), pytest.raises(RuntimeError):
        poller.run_once(client, store, notifier, 1)
    if restart:
        store.close()
        store = ListingStore(path)
        store.register_shops([Shop(1), Shop(2)])

    # Another shop's poll doesn't deliver them either
    listings[2].append(make_listing(51))
    assert poller.run_once(client, store, notifier, 2) == 1
    assert notifier.sent["all"] == [[51]]

    assert poller.run_once(client, store, notifier, 1) == 0
    assert notifier.initial[-1] == list(range(1, 31))
    assert store.pending() == []
    listings[1].append(make_listing(31))
    assert poller.run_once(client, store, notifier, 1) == 1
    assert notifier.sent["all"] == [[51], [31]]
    store.close()


def test_an_aborted_first_run_can_notify_the_existing_items(tmp_path: Path) -> None:
    client = _client({1: [make_listing(1)]})
    notifier = Recorder()
    with ListingStore(tmp_path / "test.db") as store:
        with patch.object(poller, "refresh_images", _abort), pytest.raises(RuntimeError):
            poller.run_once(client, store, notifier, 1, notify_existing=True)
        assert store.first_run_unfinished(1)
        [group] = queue_summary(store._db)
        assert (group.queued, group.held, group.next_due) == (2, 2, None)  # two targets
        assert poller.run_once(client, store, notifier, 1, notify_existing=True) == 1
        assert not store.first_run_unfinished(1)
        assert notifier.sent["all"] == [[1]]


def test_a_first_run_without_items_to_record_is_finished(tmp_path: Path) -> None:
    listings: dict[int, list[Listing]] = {1: []}
    client = _client(listings)
    notifier = Recorder()
    no_items = Filters(exclude=(Rule.keyword("item"),))
    with ListingStore(tmp_path / "test.db") as store:
        # A shop without listings: the first poll with some is its first run
        poller.run_once(client, store, notifier, 1)
        assert not store.first_run_unfinished(1)
        listings[1] = [make_listing(1)]
        assert poller.run_once(client, store, notifier, 1, filters=no_items) == 0
        assert not store.first_run_unfinished(1)
        listings[1].append(make_listing(2, "Mug"))
        assert poller.run_once(client, store, notifier, 1, filters=no_items) == 1
        assert notifier.sent["all"] == [[2]]


def test_queued_items_of_other_shops_pass_their_current_filters(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO)
    path = tmp_path / "test.db"
    shops = [Shop(1), Shop(2)]
    listings = {1: [make_listing(1)], 2: [make_listing(2)]}
    client = _client(listings)
    notifier = Recorder()
    start = time.time()
    night = Schedule(
        quiet_hours=f"{datetime.fromtimestamp(start):%H:%M}-"
        f"{datetime.fromtimestamp(start + 3600):%H:%M}"
    )
    with ListingStore(path) as store, patch("time.time", return_value=start):
        store.register_shops(shops)
        for shop_id in (1, 2):
            poller.run_once(client, store, notifier, shop_id, schedule=night)
        listings[2] += [make_listing(3, "Gift card"), make_listing(4, "Mug")]
        poller.run_once(client, store, notifier, 2, schedule=night)
        assert len(store.pending()) == 2

    # Restarted with a new filter for shop 2; shop 1 is polled first
    filters = {1: Filters(), 2: Filters(exclude=(Rule.keyword("gift card"),))}
    with ListingStore(path) as store, patch("time.time", return_value=start + 7200):
        store.register_shops(shops)
        sent = poller.run_once(
            client, store, notifier, 1, schedule=night, filters=filters[1], shop_filters=filters
        )
        assert sent == 1
        assert notifier.sent["all"] == [[4]]
        assert store.listing(3).filtered  # type: ignore[union-attr]
        assert store.polls()[-1].filtered == 0  # none of shop 1
    assert "Filtered (exclude keyword 'gift card'): Gift card 3" in caplog.text
