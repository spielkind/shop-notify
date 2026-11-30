"""The shops to watch: from ``ETSY_SHOP_NAME``/``ETSY_SHOP_ID`` and ``SHOPS_CONFIG``.

See ``docs/multiple-shops.md``. Each shop can name Apprise tags (``notify``) that add
the targets carrying them, and filters that apply in addition to the global ones.
"""

import json
import logging
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Self

import yaml
from pydantic import BaseModel, ConfigDict, ValidationError, model_validator

from shop_notify.etsy import EtsyClient, EtsyError
from shop_notify.filters import FilterError, Filters

log = logging.getLogger(__name__)


class ShopConfigError(ValueError):
    """Raised for an invalid shop configuration, with a message that names the culprit."""


@dataclass(frozen=True)
class ShopConfig:
    """A configured shop, before its name is resolved to an ID."""

    name: str | None = None
    shop_id: int | None = None
    notify: tuple[str, ...] = ()
    filters: Filters = field(default_factory=Filters)

    @property
    def label(self) -> str:
        return self.name or f"shop {self.shop_id}"

    def same_shop(self, other: ShopConfig) -> bool:
        if self.shop_id is not None and self.shop_id == other.shop_id:
            return True
        return bool(self.name and other.name and self.name.casefold() == other.name.casefold())


@dataclass(frozen=True)
class Shop:
    """A shop to watch, with its ID resolved."""

    shop_id: int
    name: str | None = None
    notify: frozenset[str] = frozenset()
    shop_filters: Filters = field(default_factory=Filters)
    """The filters of this shop only (shown in its summary)."""
    filters: Filters = field(default_factory=Filters)
    """The global filters combined with the shop's own: a listing must pass both."""

    @property
    def label(self) -> str:
        return self.name or f"shop {self.shop_id}"

    def summary(self) -> str:
        """JSON summary of the shop's own settings, without URLs or credentials."""
        return json.dumps(
            {"notify": sorted(self.notify), "filters": self.shop_filters.describe()},
            ensure_ascii=False,
        )


class _ShopSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str | None = None
    id: int | None = None
    notify: list[str] = []
    filters: dict[str, object] | None = None

    @model_validator(mode="after")
    def _named(self) -> Self:
        if self.name is not None and not self.name.strip():
            raise ValueError("empty name")
        if self.name is None and self.id is None:
            raise ValueError("each shop needs a 'name' or an 'id'")
        if any(not tag.strip() for tag in self.notify):
            raise ValueError("empty tag in notify")
        return self


class _FileSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    shops: list[_ShopSpec] = []


def load_file(path: Path) -> list[ShopConfig]:
    """The shops of a ``shops.yml``; raises ``ShopConfigError`` if it is invalid."""
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except OSError as e:
        raise ShopConfigError(f"{path}: {e.strerror or e}") from e
    except yaml.YAMLError as e:
        raise ShopConfigError(f"{path}: invalid YAML: {e}") from e
    try:
        spec = _FileSpec.model_validate(data or {})
    except ValidationError as e:
        problems = "; ".join(
            f"{'.'.join(map(str, err['loc'])) or 'top level'}: {err['msg']}" for err in e.errors()
        )
        raise ShopConfigError(f"{path}: {problems}") from e
    shops = []
    for index, shop in enumerate(spec.shops):
        source = f"{path}: shops.{index}.filters"
        try:
            filters = Filters.from_dict(shop.filters, source=source) if shop.filters else Filters()
        except FilterError as e:
            raise ShopConfigError(str(e)) from e
        shops.append(
            ShopConfig(
                name=shop.name.strip() if shop.name else None,
                shop_id=shop.id,
                notify=tuple(dict.fromkeys(tag.strip() for tag in shop.notify)),
                filters=filters,
            )
        )
    _check_duplicates(shops, str(path))
    return shops


def _split(value: str | None) -> list[str]:
    return [part.strip() for part in (value or "").split(",") if part.strip()]


def from_env(names: str | None, ids: str | None) -> list[ShopConfig]:
    """The shops of ``ETSY_SHOP_NAME`` and ``ETSY_SHOP_ID`` (comma-separated lists).

    A single name together with a single ID is one shop, as up to version 1.x: the ID
    is watched and the name is shown in notifications.
    """
    name_list, id_texts = _split(names), _split(ids)
    for text in id_texts:
        if not text.isdigit():
            raise ShopConfigError(f"ETSY_SHOP_ID: invalid shop ID {text!r}")
    id_list = [int(text) for text in id_texts]
    if len(name_list) == 1 and len(id_list) == 1:
        shops = [ShopConfig(name=name_list[0], shop_id=id_list[0])]
    else:
        shops = [ShopConfig(shop_id=i) for i in id_list] + [ShopConfig(name=n) for n in name_list]
    _check_duplicates(shops, "ETSY_SHOP_NAME/ETSY_SHOP_ID")
    return shops


def _check_duplicates(shops: Sequence[ShopConfig], source: str) -> None:
    for index, shop in enumerate(shops):
        if any(shop.same_shop(other) for other in shops[:index]):
            raise ShopConfigError(f"{source}: {shop.label} is listed more than once")


def configured(names: str | None, ids: str | None, path: Path | None) -> list[ShopConfig]:
    """The shops of the environment merged with those of ``path``, in that order.

    A shop in both is the same shop: the file adds its settings.
    """
    shops = from_env(names, ids)
    for extra in load_file(path) if path is not None else []:
        index = next((i for i, shop in enumerate(shops) if shop.same_shop(extra)), None)
        if index is None:
            shops.append(extra)
            continue
        shop = shops[index]
        shops[index] = ShopConfig(
            name=shop.name or extra.name,
            shop_id=shop.shop_id if shop.shop_id is not None else extra.shop_id,
            notify=extra.notify,
            filters=extra.filters,
        )
    if not shops:
        raise ShopConfigError(
            "no shop configured: set ETSY_SHOP_NAME, ETSY_SHOP_ID or SHOPS_CONFIG"
        )
    return shops


def resolve(
    client: EtsyClient, configs: Iterable[ShopConfig], global_filters: Filters
) -> list[Shop]:
    """Look up the IDs of shops configured by name; raises ``ShopConfigError``."""
    shops: list[Shop] = []
    for config in configs:
        shop_id = config.shop_id
        if shop_id is None:
            assert config.name
            try:
                shop_id = client.find_shop_id(config.name)
            except EtsyError as e:
                raise ShopConfigError(f"Could not resolve shop {config.name!r}: {e}") from e
        duplicate = next((shop for shop in shops if shop.shop_id == shop_id), None)
        if duplicate is not None:
            raise ShopConfigError(
                f"{config.label} and {duplicate.label} are the same shop (ID {shop_id})"
            )
        shops.append(
            Shop(
                shop_id=shop_id,
                name=config.name,
                notify=frozenset(config.notify),
                shop_filters=config.filters,
                filters=global_filters.combine(config.filters, config.label),
            )
        )
    return shops


def target_shops(
    shops: Sequence[Shop], tags: Mapping[str, frozenset[str]]
) -> dict[str, frozenset[int] | None]:
    """The shops each delivery target receives; None = all shops.

    A target's routing tags are those of its tags that a shop names in ``notify``
    (digest-group tags included). A target without such tags receives all shops, so
    untagged targets and digest groups without ``shops.yml`` work as before; one with
    routing tags only the shops naming one of them.
    """
    referenced = set().union(*(shop.notify for shop in shops))
    routes: dict[str, frozenset[int] | None] = {}
    for target, target_tags in tags.items():
        routing = target_tags & referenced
        routes[target] = (
            frozenset(shop.shop_id for shop in shops if shop.notify & routing) if routing else None
        )
    return routes


def check_tags(
    shops: Sequence[Shop], tags: Mapping[str, frozenset[str]], digest_groups: Iterable[str]
) -> list[str]:
    """Raise ``ShopConfigError`` for unknown tags; return warnings about ignored ones.

    Once any shop routes by tags, a target tag that no shop names and that isn't a
    digest group is probably a typo: it is ignored, and is warned about.
    """
    known = set().union(*tags.values()) if tags else set()
    for shop in shops:
        unknown = shop.notify - known
        if unknown:
            raise ShopConfigError(
                f"{shop.label}: notify names tag(s) {', '.join(sorted(unknown))} that no "
                "notification target has"
            )
    used = set().union(*(shop.notify for shop in shops))
    if not used:
        return []
    warnings = [
        f"Notification tag {tag!r} is named by no shop's notify and is no digest group - "
        "it is ignored (a target without other such tags receives all shops)"
        for tag in sorted(known - used - set(digest_groups))
    ]
    routes = target_shops(shops, tags).values()
    warnings += [
        f"{shop.label}: no notification target receives it - every target has tags that "
        "select other shops; add one of them to its notify"
        for shop in shops
        if not any(route is None or shop.shop_id in route for route in routes)
    ]
    return warnings
