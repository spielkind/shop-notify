import json
import logging
import os
import signal
import socket
import sqlite3
import threading
from collections.abc import Iterator
from contextlib import closing, contextmanager
from decimal import Decimal
from pathlib import Path
from typing import Any
from unittest.mock import patch

import httpx
import pytest

from shop_notify import __main__ as cli
from shop_notify import __version__, api
from shop_notify.config import ApiSettings
from shop_notify.db import SCHEMA_VERSION, ListingStore
from shop_notify.filters import Filters
from shop_notify.models import Listing, ListingImage, Money
from shop_notify.scheduling import Schedule
from shop_notify.shops import Shop
from tests.helpers import deliver, make_listing, sync

SCHEMA_FILE = Path(__file__).parent.parent / "docs" / "schema" / "api.schema.json"


def at(seconds: float) -> Any:
    return patch("shop_notify.db.time.time", return_value=seconds)


@pytest.fixture
def db(tmp_path: Path) -> Path:
    """Two listings: a ring that sells out, and a mug; three polls, the last one failed."""
    path = tmp_path / "shop-notify.db"
    ring = make_listing(1, "Silver ring").model_copy(
        update={"price": Money(amount=2500, divisor=100, currency_code="EUR")}
    )
    mug = make_listing(2, "Mug 50%")
    with ListingStore(path) as store:
        with at(1_000):
            deliver(store, sync(store, [ring, mug]).pending)
            store.record_poll(reported=2, received=2, complete=True)
        with at(2_000):
            store.record_states({1: "sold_out"}, store.sync([mug]))
            store.record_poll(reported=1, received=1, complete=True)
        with at(3_000):
            store.record_poll(error="Etsy is down")
    return path


@pytest.fixture
def server(db: Path) -> Iterator[httpx.Client]:
    with serving(db) as client:
        yield client


@contextmanager
def serving(db_path: Path) -> Iterator[httpx.Client]:
    """Serve the API for ``db_path`` on a free port and return a client for it."""
    server = api.ApiServer(("127.0.0.1", 0), db_path)
    # a short poll interval, so that shutting down doesn't slow the tests down
    threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True).start()
    try:
        with httpx.Client(base_url=f"http://127.0.0.1:{server.server_port}") as client:
            yield client
    finally:
        server.shutdown()
        server.server_close()


def ids(response: httpx.Response, key: str) -> list[tuple[int, str]]:
    return [(item["listing_id"], item["event"]) for item in response.json()[key]]


# --- endpoints ---------------------------------------------------------------------


def test_health(server: httpx.Client) -> None:
    response = server.get("/api/health")
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert (body["version"], body["schema_version"]) == (__version__, SCHEMA_VERSION)
    assert body["last_poll"]["error"] == "Etsy is down"
    assert body["last_poll"]["time"] == "1970-01-01T00:50:00Z"
    assert body["error"] is None


def test_responses_are_json_that_is_not_cached(server: httpx.Client) -> None:
    response = server.get("/api/health")
    assert response.headers["content-type"] == "application/json"
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["x-content-type-options"] == "nosniff"
    # no Python version in the Server header
    assert response.headers["server"].strip() == "shop-notify"


def test_health_without_a_readable_database(tmp_path: Path) -> None:
    with serving(tmp_path / "missing.db") as client:
        response = client.get("/api/health")
    assert response.status_code == 503
    body = response.json()
    assert (body["status"], body["last_poll"]) == ("unavailable", None)
    assert "No database at" in body["error"]


def test_polls_newest_first_in_pages(server: httpx.Client) -> None:
    first = server.get("/api/polls", params={"limit": 2}).json()
    assert [p["error"] for p in first["polls"]] == ["Etsy is down", None]
    assert first["polls"][1]["received"] == 1
    assert first["next"] == first["polls"][1]["id"]

    rest = server.get("/api/polls", params={"limit": 2, "before": first["next"]}).json()
    assert [p["received"] for p in rest["polls"]] == [2]
    assert rest["next"] is None

    since = server.get("/api/polls", params={"since": "1970-01-01T00:30:00Z"}).json()
    assert len(since["polls"]) == 2


def test_events_newest_first_in_pages(server: httpx.Client) -> None:
    response = server.get("/api/events")
    assert ids(response, "events") == [
        (1, "sold_out"),
        (2, "notified"),
        (1, "notified"),
        (2, "new"),
        (1, "new"),
    ]
    assert response.json()["next"] is None
    first = response.json()["events"][0]
    assert first["title"] == "Silver ring 1"
    assert first["time"] == "1970-01-01T00:33:20Z"

    page = server.get("/api/events", params={"limit": 3}).json()
    assert len(page["events"]) == 3
    rest = server.get("/api/events", params={"limit": 3, "before": page["next"]}).json()
    assert [e["event"] for e in rest["events"]] == ["new", "new"]
    assert rest["next"] is None


@pytest.mark.parametrize(
    ("params", "expected"),
    [
        ({"event": "sold_out,new"}, [(1, "sold_out"), (2, "new"), (1, "new")]),
        ({"q": "RING"}, [(1, "sold_out"), (1, "notified"), (1, "new")]),
        ({"q": "50%"}, [(2, "notified"), (2, "new")]),
        ({"listing_id": 2, "event": "new"}, [(2, "new")]),
        ({"since": "1970-01-01T00:20:00+00:00"}, [(1, "sold_out")]),
    ],
)
def test_events_can_be_filtered(
    server: httpx.Client, params: dict[str, Any], expected: list[tuple[int, str]]
) -> None:
    assert ids(server.get("/api/events", params=params), "events") == expected


def test_a_listing_with_its_events(server: httpx.Client) -> None:
    response = server.get("/api/listings/1")
    assert response.status_code == 200
    body = response.json()
    listing = body["listing"]
    assert listing["status"] == "sold_out"
    assert listing["listing"]["title"] == "Silver ring 1"
    assert listing["listing"]["price"] == {"amount": 2500, "divisor": 100, "currency_code": "EUR"}
    assert listing["sold_out_since"] == "1970-01-01T00:33:20Z"
    assert (listing["filtered"], listing["pending"]) == (False, None)
    assert [e["event"] for e in body["events"]] == ["sold_out", "notified", "new"]


def listing_ids(response: httpx.Response) -> list[int]:
    return [item["listing"]["listing_id"] for item in response.json()["listings"]]


def test_listings_in_the_shop_by_default(server: httpx.Client) -> None:
    response = server.get("/api/listings")
    assert response.status_code == 200
    assert listing_ids(response) == [2]
    body = response.json()
    assert body["counts"] == {"listed": 1, "missing": 0, "sold_out": 1, "gone": 0}
    assert body["next"] is None
    mug = body["listings"][0]
    assert (mug["status"], mug["listing"]["title"]) == ("listed", "Mug 50% 2")
    assert (mug["image_url"], mug["thumbnail_url"]) == (None, None)


@pytest.mark.parametrize(
    ("params", "expected"),
    [
        ({"status": "all"}, [2, 1]),
        ({"status": "sold_out"}, [1]),
        ({"status": "gone"}, []),
        ({"status": "all", "q": "ring"}, [1]),
        ({"status": "all", "limit": 1, "before": 2}, [1]),
        ({"status": "all", "sort": "oldest"}, [1, 2]),
        ({"status": "all", "sort": "title"}, [2, 1]),
    ],
)
def test_listings_can_be_filtered(
    server: httpx.Client, params: dict[str, Any], expected: list[int]
) -> None:
    assert listing_ids(server.get("/api/listings", params=params)) == expected


def test_listings_in_pages(server: httpx.Client) -> None:
    page = server.get("/api/listings", params={"status": "all", "limit": 1}).json()
    assert [item["listing"]["listing_id"] for item in page["listings"]] == [2]
    assert page["next"] == 2


def test_listings_with_their_images(server: httpx.Client, db: Path) -> None:
    with ListingStore(db) as store:
        store.record_images(
            [2],
            {2: ListingImage("https://i.etsystatic.com/2.jpg", "https://i.etsystatic.com/2s.jpg")},
        )
    mug = server.get("/api/listings").json()["listings"][0]
    assert (mug["image_url"], mug["thumbnail_url"]) == (
        "https://i.etsystatic.com/2.jpg",
        "https://i.etsystatic.com/2s.jpg",
    )
    assert server.get("/api/listings/2").json()["listing"]["image_url"] == mug["image_url"]


@pytest.mark.parametrize(
    ("query", "error"),
    [
        ("status=sold", "status: Input should be 'listed', 'missing', 'sold_out', 'gone' or 'all'"),
        ("since=2026-01-01T00:00:00Z", "since: Extra inputs are not permitted"),
        ("limit=0", "limit: Input should be greater than or equal to 1"),
        ("sort=price", "sort: Input should be 'newest', 'oldest'"),
        ("sort=title&before=2", "before: only works with sort=newest"),
        ("before=999", "before: unknown cursor 999"),
    ],
)
def test_invalid_listing_parameters(server: httpx.Client, query: str, error: str) -> None:
    response = server.get(f"/api/listings?{query}")
    assert response.status_code == 400
    assert error in response.json()["error"]


def test_an_unknown_listing(server: httpx.Client) -> None:
    response = server.get("/api/listings/3")
    assert response.status_code == 404
    assert response.json() == {"error": "Listing 3 is not in the database"}


@pytest.mark.parametrize(
    "path", ["/", "/api", "/api/listing", "/api/listings/abc", "/api/listings/0", "/api/polls/"]
)
def test_unknown_endpoints(server: httpx.Client, path: str) -> None:
    response = server.get(path)
    assert response.status_code == 404
    assert response.json()["error"].startswith("No such endpoint")


@pytest.mark.parametrize("method", ["POST", "PUT", "PATCH", "DELETE"])
def test_the_api_is_read_only(server: httpx.Client, db: Path, method: str) -> None:
    before = db.read_bytes()
    response = server.request(method, "/api/events", json={"event": "new"})
    assert response.status_code == 405
    assert response.headers["allow"] == "GET"
    assert response.json() == {"error": "Use GET for /api/events"}
    assert db.read_bytes() == before


@pytest.mark.parametrize(
    ("query", "error"),
    [
        ("limit=0", "limit: Input should be greater than or equal to 1"),
        ("limit=501", "limit: Input should be less than or equal to 500"),
        ("limit=x", "limit: Input should be a valid integer"),
        ("before=0", "before: Input should be greater than 0"),
        ("since=2026-10-01", "since: Input should have timezone info"),
        ("event=Sold+Out", "event: String should match pattern"),
        ("q=", "q: String should have at least 1 character"),
        ("q=" + "x" * 201, "q: String should have at most 200 characters"),
        ("listing_id=-1", "listing_id: Input should be greater than 0"),
        ("foo=1", "foo: Extra inputs are not permitted"),
        ("limit=1&limit=2", "parameter given more than once: limit"),
        ("&".join(f"p{i}=1" for i in range(21)), "Max number of fields exceeded"),
    ],
)
def test_invalid_parameters(server: httpx.Client, query: str, error: str) -> None:
    response = server.get(f"/api/events?{query}")
    assert response.status_code == 400
    assert error in response.json()["error"]


@pytest.mark.parametrize("path", ["/api/health?x=1", "/api/listings/1?x=1"])
def test_endpoints_without_parameters(server: httpx.Client, path: str) -> None:
    response = server.get(path)
    assert response.status_code == 400
    assert response.json() == {"error": "unexpected parameter(s): x"}


def test_a_database_that_disappears(server: httpx.Client, db: Path) -> None:
    db.unlink()
    response = server.get("/api/events")
    assert response.status_code == 503
    assert "No database at" in response.json()["error"]


def test_a_database_with_another_schema(server: httpx.Client, db: Path) -> None:
    connection = sqlite3.connect(db)
    connection.execute(f"PRAGMA user_version = {SCHEMA_VERSION + 1}")
    connection.close()
    assert server.get("/api/polls").status_code == 503
    assert server.get("/api/health").json()["status"] == "unavailable"


def test_unexpected_errors_are_logged_but_not_shown(
    server: httpx.Client, caplog: pytest.LogCaptureFixture
) -> None:
    with patch.object(ListingStore, "polls", side_effect=RuntimeError("secret detail")):
        response = server.get("/api/polls")
    assert response.status_code == 500
    assert response.json() == {"error": "Internal error"}
    assert "secret detail" not in response.text
    assert "Error answering GET /api/polls" in caplog.text
    assert "secret detail" in caplog.text


def test_requests_are_logged_at_debug_level(
    server: httpx.Client, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.DEBUG, logger="shop_notify.api"):
        server.get("/api/health")
    assert '"GET /api/health HTTP/1.1" 200' in caplog.text


# --- running the API -----------------------------------------------------------------
# serve() configures logging itself, so its messages are checked on stderr


@pytest.mark.usefixtures("restore_signals", "restore_logging")
def test_serve_until_terminated(db: Path, capsys: pytest.CaptureFixture[str]) -> None:
    servers: list[api.ApiServer] = []

    class Recorded(api.ApiServer):
        def __init__(self, *args: Any) -> None:
            super().__init__(*args)
            servers.append(self)

    answers: list[int] = []

    def use_and_stop() -> None:
        while not servers:
            threading.Event().wait(0.01)
        port = servers[0].server_port
        answers.append(httpx.get(f"http://127.0.0.1:{port}/api/health").status_code)
        os.kill(os.getpid(), signal.SIGTERM)

    client = threading.Thread(target=use_and_stop)
    client.start()
    with patch.object(api, "ApiServer", Recorded):
        code = api.serve(ApiSettings(db_path=db, api_port=0))
    client.join()
    assert (code, answers) == (0, [200])
    err = capsys.readouterr().err
    assert f"API at http://127.0.0.1:{servers[0].server_port}/api/ reading {db}" in err
    assert "Received SIGTERM, shutting down" in err


@pytest.mark.usefixtures("restore_logging")
def test_serve_needs_a_free_port(db: Path, capsys: pytest.CaptureFixture[str]) -> None:
    with socket.socket() as taken:
        taken.bind(("127.0.0.1", 0))
        taken.listen()
        port = taken.getsockname()[1]
        assert api.serve(ApiSettings(db_path=db, api_port=port)) == 1
    assert f"Can't serve the API on 127.0.0.1:{port}" in capsys.readouterr().err


def test_main_runs_the_api(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    for key, value in {"DB_PATH": str(tmp_path / "x.db"), "API_PORT": "9999"}.items():
        monkeypatch.setenv(key, value)
    calls: list[ApiSettings] = []

    def fake_serve(settings: ApiSettings) -> int:
        calls.append(settings)
        return 0

    monkeypatch.setattr(api, "serve", fake_serve)
    with pytest.raises(SystemExit) as exit_info:
        cli.main(["api"])
    assert exit_info.value.code == 0
    [settings] = calls
    assert (settings.db_path, settings.api_host, settings.api_port) == (
        tmp_path / "x.db",
        "127.0.0.1",
        9999,
    )


def test_the_documented_schema_is_up_to_date() -> None:
    assert json.loads(SCHEMA_FILE.read_text(encoding="utf-8")) == api.schema(), (
        "Update it with: uv run python -m shop_notify.api > docs/schema/api.schema.json"
    )


@pytest.mark.parametrize("path", ["/api/polls", "/api/events"])
def test_unknown_cursor(server: httpx.Client, path: str) -> None:
    response = server.get(path, params={"before": 999999})
    assert response.status_code == 400
    assert response.json() == {"error": "before: unknown cursor 999999"}


def test_listing_events_are_limited_to_the_most_recent(
    server: httpx.Client, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(api, "MAX_LIMIT", 2)
    events = server.get("/api/listings/1").json()["events"]
    assert [e["event"] for e in events] == ["sold_out", "notified"]


# --- several shops -------------------------------------------------------------------


def cheaper(listing: Listing, amount: int) -> Listing:
    return listing.model_copy(
        update={"price": Money(amount=amount, divisor=100, currency_code="EUR")}
    )


@pytest.fixture
def shops_db(tmp_path: Path) -> Path:
    """Shops alpha (1) and beta (2) watched, gamma (3) watched before; a listing without a
    shop. Target "t1" gets everything immediately, "t2" (daily digest "family") alpha."""
    path = tmp_path / "shops.db"
    alpha = Shop(1, "alpha", frozenset({"family"}), Filters(max_price=Decimal(150)))
    shops = [alpha, Shop(2, "beta"), Shop(3, "gamma")]
    with ListingStore(path) as store, patch("shop_notify.outbox.time.time", return_value=1_000):
        store.register_shops(shops)
        outbox = store.configure_delivery(
            {"t1": "", "t2": "family"},
            Schedule(groups={"family": "daily"}),
            {"t1": None, "t2": frozenset({1})},
        )
        with at(1_000):
            store.sync([cheaper(make_listing(11, "Ring"), 2500)], shop_id=1)
            store.sync([make_listing(21, "Mug"), make_listing(22, "Cup")], shop_id=2)
            store.sync([make_listing(31, "Vase")], shop_id=3)
            store.sync([make_listing(41, "Old")], complete=False)
            store.record_poll(reported=1, received=1, complete=True, shop_id=1, interval=300)
            store.record_poll(reported=2, received=2, complete=True, shop_id=2, quota=(5000, 4990))
            store.record_poll(reported=1, received=1, complete=True, shop_id=3)
        # delivered to t1 (immediate): the cup and the listing without a shop; the
        # delivery of the mug failed
        for item in store.pending():
            if item.listing_id == 21:
                outbox.failed("t1", [item])
            elif item.listing_id in (22, 41):
                outbox.acknowledge("t1", [item])
        with at(2_000):
            store.sync([cheaper(make_listing(11, "Ring"), 2000)], shop_id=1)
            store.record_poll(error="Etsy is down", shop_id=2, interval=600, quota=(5000, 4980))
        with at(2_500):
            store.sync([cheaper(make_listing(11, "Ring"), 2250)], shop_id=1)
            store.record_poll(reported=1, received=1, complete=True, shop_id=1, interval=300)
        store.register_shops(shops[:2])
    return path


def test_shops(shops_db: Path) -> None:
    with serving(shops_db) as client:
        shops = client.get("/api/shops").json()["shops"]
        every = client.get("/api/shops", params={"all": "1"}).json()["shops"]
    assert [(s["shop_id"], s["name"], s["active"]) for s in shops] == [
        (1, "alpha", True),
        (2, "beta", True),
    ]
    alpha, beta = shops
    assert alpha["config"] == {"notify": ["family"], "filters": ["price <= 150"]}
    assert beta["config"] == {"notify": [], "filters": []}
    assert alpha["last_poll"]["time"] == "1970-01-01T00:41:40Z"
    assert (beta["last_poll"]["error"], beta["last_poll"]["shop_name"]) == ("Etsy is down", "beta")
    assert beta["last_success"] == "1970-01-01T00:16:40Z"
    assert beta["counts"] == {"listed": 2, "missing": 0, "sold_out": 0, "gone": 0}
    assert (alpha["pending"], beta["pending"]) == (1, 1)
    gamma = every[2]
    assert (gamma["shop_id"], gamma["active"], gamma["pending"]) == (3, False, 1)


def test_shops_without_config_or_polls(db: Path) -> None:
    with ListingStore(db) as store:
        store.register_shops([Shop(9)])
        store._db.execute("UPDATE shops SET config = NULL")
        store._db.commit()
    with serving(db) as client:
        [shop] = client.get("/api/shops").json()["shops"]
    assert (shop["name"], shop["config"]) == (None, {"notify": [], "filters": []})
    # the polls of the database were assigned to the only shop
    assert shop["last_poll"]["error"] == "Etsy is down"
    assert shop["counts"]["listed"] == 1


def test_health_per_shop(shops_db: Path) -> None:
    with serving(shops_db) as client, patch("shop_notify.api.time.time", return_value=3_000):
        body = client.get("/api/health").json()
    # the latest poll of the watched shops; alpha's interval
    assert (body["last_poll"]["shop_id"], body["interval"]) == (1, 300)
    assert body["quota"] is None
    assert body["shops"] == [
        {
            "shop_id": 1,
            "name": "alpha",
            "last_poll": "1970-01-01T00:41:40Z",
            "last_success": "1970-01-01T00:41:40Z",
            "error": None,
            "interval": 300,
            "stale": False,
        },
        {
            "shop_id": 2,
            "name": "beta",
            "last_poll": "1970-01-01T00:33:20Z",
            "last_success": "1970-01-01T00:16:40Z",
            "error": "Etsy is down",
            "interval": 600,
            "stale": True,
        },
    ]


def test_health_with_the_quota(shops_db: Path) -> None:
    with ListingStore(shops_db) as store, at(4_000):
        store.record_poll(shop_id=2, error="down", quota=(5000, 4970))
        store.register_shops([Shop(2, "beta"), Shop(4)])
    with serving(shops_db) as client:
        body = client.get("/api/health").json()
    assert body["quota"] == {"limit": 5000, "remaining": 4970, "time": "1970-01-01T01:06:40Z"}
    assert body["interval"] is None
    # no interval recorded: unknown; never polled: unknown
    assert [(s["shop_id"], s["stale"], s["last_poll"]) for s in body["shops"]] == [
        (2, None, "1970-01-01T01:06:40Z"),
        (4, None, None),
    ]


def test_never_successful_polls_are_stale(shops_db: Path) -> None:
    with ListingStore(shops_db) as store, at(4_000):
        store.register_shops([Shop(5)])
        store.record_poll(shop_id=5, error="unknown shop", interval=300)
    with serving(shops_db) as client:
        [shop] = client.get("/api/health").json()["shops"]
    assert (shop["last_success"], shop["stale"]) == (None, True)


def shops_of(response: httpx.Response, key: str) -> list[int | None]:
    return [item["shop_id"] for item in response.json()[key]]


def test_rows_of_the_watched_shops_by_default(shops_db: Path) -> None:
    with serving(shops_db) as client:
        listings = client.get("/api/listings", params={"sort": "title"})
        events = client.get("/api/events", params={"event": "new"})
        polls = client.get("/api/polls")
    assert [
        (item["listing"]["listing_id"], item["shop_id"], item["shop_name"])
        for item in listings.json()["listings"]
    ] == [(22, 2, "beta"), (21, 2, "beta"), (41, None, None), (11, 1, "alpha")]
    assert listings.json()["counts"]["listed"] == 4
    assert sorted(shops_of(events, "events"), key=str) == [1, 2, 2, None]
    assert shops_of(polls, "polls") == [1, 2, 2, 1]


@pytest.mark.parametrize("path", ["/api/listings", "/api/events", "/api/polls"])
def test_rows_of_one_shop(shops_db: Path, path: str) -> None:
    key = path.removeprefix("/api/")
    with serving(shops_db) as client:
        assert set(shops_of(client.get(path, params={"shop": 2}), key)) == {2}
        # also a shop no longer watched
        assert set(shops_of(client.get(path, params={"shop": 3}), key)) == {3}
        assert client.get(path, params={"shop": 99}).json()[key] == []
        response = client.get(path, params={"shop": "beta"})
    assert response.status_code == 400
    assert "shop: Input should be a valid integer" in response.json()["error"]


def test_listing_counts_of_one_shop(shops_db: Path) -> None:
    with serving(shops_db) as client:
        body = client.get("/api/listings", params={"shop": 1}).json()
    assert body["counts"] == {"listed": 1, "missing": 0, "sold_out": 0, "gone": 0}


def test_invalid_shops_parameter(server: httpx.Client) -> None:
    response = server.get("/api/shops", params={"active": "0"})
    assert response.status_code == 400


def test_queue(shops_db: Path) -> None:
    with serving(shops_db) as client:
        response = client.get("/api/queue")
    assert response.status_code == 200
    body = response.json()
    immediate, family = body["groups"]
    # t1: the ring (price drop), the mug (failed once); the vase of gamma is held
    assert immediate == {
        "name": "immediate",
        "cadence": "immediate",
        "next_digest": None,
        "queued": 3,
        "listings": 3,
        "failed": 1,
        "last_failure": "1970-01-01T00:16:40Z",
        "held": 1,
        "next_due": "1970-01-01T00:16:40Z",
    }
    # t2: only alpha's ring, in the next daily digest
    assert (family["name"], family["cadence"], family["queued"], family["held"]) == (
        "family",
        "daily",
        1,
        0,
    )
    assert family["next_digest"] == family["next_due"]
    assert family["next_digest"] > "1970-01-01T00:16:40Z"
    assert body["waiting"] == 0
    assert "t1" not in response.text


def test_queue_without_targets(db: Path) -> None:
    with ListingStore(db) as store:
        store.sync([make_listing(3)], complete=False)
    with serving(db) as client:
        body = client.get("/api/queue").json()
    # the test helper's target was immediate; nothing is queued for it anymore
    assert [(g["name"], g["queued"], g["next_due"]) for g in body["groups"]] == [
        ("immediate", 0, None)
    ]
    assert body["waiting"] == 1


def test_price_history(shops_db: Path, server: httpx.Client) -> None:
    with serving(shops_db) as client:
        prices = client.get("/api/listings/11").json()["prices"]
    eur = {"divisor": 100, "currency_code": "EUR"}
    assert prices == [
        {"time": "1970-01-01T00:16:40Z", "price": {"amount": 2500, **eur}},
        {"time": "1970-01-01T00:33:20Z", "price": {"amount": 2000, **eur}},
        {"time": "1970-01-01T00:41:40Z", "price": {"amount": 2250, **eur}},
    ]
    # without a change, the current price since first seen
    assert server.get("/api/listings/1").json()["prices"] == [
        {"time": "1970-01-01T00:16:40Z", "price": {"amount": 2500, **eur}}
    ]


@pytest.mark.parametrize(
    "details",
    [{}, {"new": "free"}, {"new": "x EUR"}, {"new_price": {"amount": "x"}, "new": None}],
)
def test_unreadable_prices_in_the_history(details: dict[str, Any]) -> None:
    assert api._price(details, "new") is None


def test_prices_of_events_before_2_0_are_read_from_the_text() -> None:
    assert api._price({"old": "24.99 EUR"}, "old") == Money(
        amount=2499, divisor=100, currency_code="EUR"
    )


@pytest.mark.parametrize(
    ("first", "second"),
    [
        (Money(amount=1500, divisor=1, currency_code="JPY"), 1200),
        (Money(amount=12345, divisor=1000, currency_code="KWD"), 12001),
    ],
)
def test_price_history_keeps_the_precision(tmp_path: Path, first: Money, second: int) -> None:
    path = tmp_path / "prices.db"
    item = make_listing(1).model_copy(update={"price": first})
    later = first.model_copy(update={"amount": second})
    changed = item.model_copy(update={"price": later})
    with ListingStore(path) as store:
        with at(1_000):
            store.sync([item])
        with at(2_000):
            store.sync([changed])
    with serving(path) as client:
        prices = client.get("/api/listings/1").json()["prices"]
    assert [p["price"] for p in prices] == [first.model_dump(), later.model_dump()]


def test_a_pre_release_database_needs_the_poller_first(db: Path) -> None:
    with closing(sqlite3.connect(db)) as connection:
        connection.execute("ALTER TABLE notification_outbox DROP COLUMN failed")
        connection.commit()
    with serving(db) as client:
        response = client.get("/api/queue")
        health = client.get("/api/health").json()
    assert response.status_code == 503
    assert "start the poller once to upgrade it" in response.json()["error"]
    assert health["status"] == "unavailable"
