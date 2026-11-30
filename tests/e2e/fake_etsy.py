"""Minimal stand-in for the Etsy API v3 used by the end-to-end test.

GET  /v3/application/shops?shop_name=…           → one of the two test shops
GET  /v3/application/shops/<id>                   → one of the two test shops
GET  /v3/application/shops/<id>/listings/active   → current listings, newest first
GET  /v3/application/listings/batch               → main image per listing
GET  /image.png                                   → sample image
POST /_add                                        → publish one more listing
POST /_add?shop=2[&title=…]                       → … in the second shop (no tricks there)
POST /_add_reserved                               → publish a "Reserved listing for Martin"
POST /_hide_once                                  → leave out the oldest listing once
POST /_hide_for/<seconds>                         → leave out the oldest listing for a while;
                                                    it comes back 1.00 more expensive
POST /_sell_out_for/<seconds>                     → the newest listing is sold out for a while,
                                                    then restocked with a single item
POST /_fail_batch_for/<seconds>                   → make listings/batch return 500 for a while
                                                    (the listing-state lookup fails)

Every response reports a large daily quota, so Shop Notify keeps POLL_INTERVAL.

Run with: python fake_etsy.py PORT
"""

import json
import sys
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

SHOP_ID = 4711
SHOP_NAME = "TestShop"
SECOND_SHOP_ID = 4712
SECOND_SHOP_NAME = "SecondShop"
SHOPS = {SHOP_ID: SHOP_NAME, SECOND_SHOP_ID: SECOND_SHOP_NAME}
IMAGE = Path(__file__).resolve().parents[2] / "docs" / "images" / "sample-item.png"

listings: list[dict[str, object]] = []
# The second shop: plain listings, none of the tricks of the first one
second_listings: list[dict[str, object]] = []
port = 0
state: dict[str, float] = {
    "hide_once": 0,
    "hidden_until": 0,
    "sold_out_until": 0,
    "sold_out_id": 0,
    "fail_batch_until": 0,
}


def add_listing(title: str | None = None) -> dict[str, object]:
    number = len(listings) + 1
    listing = {
        "listing_id": 1000 + number,
        "title": title or f"Handmade test item {number}",
        "url": f"https://www.etsy.com/listing/{1000 + number}/test-item",
        "last_modified_timestamp": int(time.time()),
        "state_timestamp": int(time.time()),
        "price": {"amount": 1250 + number, "divisor": 100, "currency_code": "EUR"},
        "quantity": 5,
        "state": "active",
        "image_url": f"http://localhost:{port}/image.png",
    }
    listings.insert(0, listing)
    return listing


def add_second_listing(title: str | None = None) -> dict[str, object]:
    number = len(second_listings) + 1
    listing = {
        "listing_id": 2000 + number,
        "title": title or f"Second shop item {number}",
        "url": f"https://www.etsy.com/listing/{2000 + number}/second-item",
        "last_modified_timestamp": int(time.time()),
        "state_timestamp": int(time.time()),
        "price": {"amount": 2000 + number, "divisor": 100, "currency_code": "EUR"},
        "quantity": 3,
        "state": "active",
        "image_url": f"http://localhost:{port}/image.png",
    }
    second_listings.insert(0, listing)
    return listing


def page_of(items: list[dict[str, object]], query: dict[str, list[str]]) -> dict[str, object]:
    offset = int(query.get("offset", ["0"])[0])
    limit = int(query.get("limit", ["100"])[0])
    page = [{k: v for k, v in item.items() if k != "image_url"} for item in items]
    return {"count": len(items), "results": page[offset : offset + limit]}


def listing_state(item: dict[str, object]) -> str:
    """The state Etsy reports for a single listing."""
    if item["listing_id"] == state["sold_out_id"] and time.time() < state["sold_out_until"]:
        return "sold_out"
    if item is listings[-1] and time.time() < state["hidden_until"]:
        return "inactive"
    return "active"


class Handler(BaseHTTPRequestHandler):
    def _json(self, data: object) -> None:
        body = json.dumps(data).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("x-limit-per-day", "1000000")
        self.send_header("x-remaining-today", "999000")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        url = urlparse(self.path)
        query = parse_qs(url.query)
        if url.path == "/image.png":
            body = IMAGE.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "image/png")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        elif not self.headers.get("x-api-key"):
            self.send_error(403, "missing x-api-key")
        elif url.path == "/v3/application/shops":
            shops = [
                {"shop_id": shop_id, "shop_name": name}
                for shop_id, name in SHOPS.items()
                if query.get("shop_name") == [name]
            ]
            self._json({"count": len(shops), "results": shops})
        elif url.path.removeprefix("/v3/application/shops/") in map(str, SHOPS):
            shop_id = int(url.path.rsplit("/", 1)[1])
            self._json({"shop_id": shop_id, "shop_name": SHOPS[shop_id]})
        elif url.path == f"/v3/application/shops/{SECOND_SHOP_ID}/listings/active":
            self._json(page_of(second_listings, query))
        elif url.path == f"/v3/application/shops/{SHOP_ID}/listings/active":
            # like a gap in Etsy's listing index: a missing listing is gone everywhere
            oldest_hidden = state["hide_once"] or time.time() < state["hidden_until"]
            sold_out_now = time.time() < state["sold_out_until"]
            state["hide_once"] = 0
            visible = [
                item
                for n, item in enumerate(listings)
                if not (oldest_hidden and n == len(listings) - 1)
                and not (sold_out_now and item["listing_id"] == state["sold_out_id"])
            ]
            self._json(page_of(visible, query))
        elif url.path == "/v3/application/listings/batch":
            if time.time() < state["fail_batch_until"]:
                self.send_error(500, "batch temporarily unavailable")
                return
            ids = {int(i) for i in query["listing_ids"][0].split(",")}
            results = [
                {
                    "listing_id": item["listing_id"],
                    "state": listing_state(item),
                    "images": [
                        {
                            "rank": 1,
                            "url_570xN": item["image_url"],
                            "url_170x135": item["image_url"],
                        }
                    ],
                }
                for item in listings + second_listings
                if item["listing_id"] in ids
            ]
            self._json({"count": len(results), "results": results})
        else:
            self.send_error(404)

    def do_POST(self) -> None:
        url = urlparse(self.path)
        query = parse_qs(url.query)
        if url.path == "/_add" and query.get("shop") == ["2"]:
            self._json(add_second_listing(query.get("title", [None])[0]))
        elif self.path == "/_add":
            self._json(add_listing())
        elif self.path == "/_add_reserved":
            self._json(add_listing("Reserved listing for Martin"))
        elif self.path == "/_hide_once":
            state["hide_once"] = 1
            self._json({})
        elif self.path.startswith("/_sell_out_for/"):
            newest = listings[0]
            state["sold_out_id"] = float(newest["listing_id"])  # type: ignore[arg-type]
            state["sold_out_until"] = time.time() + float(self.path.rsplit("/", 1)[1])
            newest["quantity"] = 1  # restocked with a single item
            self._json({})
        elif self.path.startswith("/_fail_batch_for/"):
            state["fail_batch_until"] = time.time() + float(self.path.rsplit("/", 1)[1])
            self._json({})
        elif self.path.startswith("/_hide_for/"):
            state["hidden_until"] = time.time() + float(self.path.rsplit("/", 1)[1])
            price = listings[-1]["price"]
            assert isinstance(price, dict)
            price["amount"] += 100
            self._json({})
        else:
            self.send_error(404)


if __name__ == "__main__":
    port = int(sys.argv[1])
    for _ in range(3):
        add_listing()
    for _ in range(2):
        add_second_listing()
    ThreadingHTTPServer(("127.0.0.1", port), Handler).serve_forever()
