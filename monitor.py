"""Main entry point for the FirstCry Hot Wheels stock & new-listing monitor."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
import logging
import os
from pathlib import Path
import re
import sys
import time
from typing import Any

from dotenv import load_dotenv

import config
from notifier import (
    AlertEvent,
    TelegramNotifier,
    format_console_preview,
    format_search_results,
    format_still_in_stock_digests,
)
from scraper import Product, fetch_all_products_with_errors

logger = logging.getLogger(__name__)


def _configure_stdio_utf8() -> None:
    """Ensure UTF-8 output on Windows consoles when printing emoji alert tags."""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if callable(reconfigure):
            try:
                reconfigure(encoding="utf-8", errors="replace")
            except OSError:
                pass


def _compile_keyword_pattern(keywords: list[str]) -> re.Pattern[str]:
    """Compile case-insensitive whole-word/phrase matcher for keyword lists."""
    escaped = sorted((re.escape(k.strip()) for k in keywords if k.strip()), key=len, reverse=True)
    if not escaped:
        return re.compile(r"(?!)")
    return re.compile(r"(?<![a-z0-9])(?:" + "|".join(escaped) + r")(?![a-z0-9])", re.IGNORECASE)


_EXCLUDE_PATTERN = _compile_keyword_pattern(config.HARD_EXCLUDE_KEYWORDS)
_ALLOWED_CAR_PATTERN = _compile_keyword_pattern(config.ALLOWED_CAR_KEYWORDS)
_OFFICIAL_PACK_PATTERN = _compile_keyword_pattern(
    getattr(config, "OFFICIAL_PACK_BYPASS_KEYWORDS", [])
)
_ASSORTMENT_BYPASS_PATTERN = _compile_keyword_pattern(
    getattr(config, "ASSORTMENT_BYPASS_KEYWORDS", [])
)
_PRIORITY_PATTERN = _compile_keyword_pattern(config.PRIORITY_KEYWORDS)

_PACK_COUNT_PATTERNS = (
    re.compile(r"\b(?:pack|set|bundle|lot)\s+of\s+(\d+)\b", re.IGNORECASE),
    re.compile(r"\b(\d+)\s*-\s*pack\b", re.IGNORECASE),
    re.compile(r"\b(\d+)\s+packs?\b", re.IGNORECASE),
    re.compile(r"\b(\d+)\s*-?\s*car\s+(?:gift\s+|box\s+)?(?:pack|set)\b", re.IGNORECASE),
    re.compile(r"\bgift\s+pack\s+(\d+)\s*car\b", re.IGNORECASE),
    re.compile(r"\b(\d+)\s+pcs?\b", re.IGNORECASE),
    re.compile(r"\b(\d+)\s+pieces?\b", re.IGNORECASE),
)
_SILVER_SERIES_PATTERN = _compile_keyword_pattern(
    [
        "silver series",
        "hw-silver-series",
        "neon speeders",
        "neon speeder",
        "vintage",
        "vintage club",
        "with exclusive wheels",
        "pantone",
        "ultra hots",
        "card art premiums",
        "card art",
    ]
)
_PREMIUM_PATTERN = _compile_keyword_pattern(
    [
        "car culture",
        "boulevard",
        "pop culture",
        "hw-premium",
        "hw premium",
        "real riders",
        "elite 64",
        "premium",
    ]
)
_TEAM_TRANSPORT_PATTERN = _compile_keyword_pattern(
    [
        "team transport",
        "hw-tt",
    ]
)
_F1_PATTERN = _compile_keyword_pattern(
    [
        "formula 1",
        "formula-1",
        "formula1",
        "formula one",
        "f1",
    ]
)
_F1_PREMIUM_TEAM_PATTERN = _compile_keyword_pattern(
    [
        "premium",
        "oracle red bull",
        "aston martin aramco",
        "bwt alpine",
        "williams racing",
        "scuderia ferrari hp",
        "kick sauber",
        "racing bulls",
    ]
)
_UNCOUNTED_BUNDLE_PATTERN = _compile_keyword_pattern(
    [
        "combo",
        "lot",
        "bundle",
        "box set",
        "diorama",
    ]
)


_FANTASY_MENTION_PATTERN = re.compile(r"\bfantas(?:y|ies)\b", re.IGNORECASE)
_NO_FANTASY_MENTION_PATTERN = re.compile(r"\b(?:no|non|without)\s*[-]?\s*fantas(?:y|ies)\b", re.IGNORECASE)


def is_excluded(title: str) -> bool:
    """Return True if the product title matches any hard-exclude keyword or fantasy bundle."""
    if _EXCLUDE_PATTERN.search(title):
        return True
    if _FANTASY_MENTION_PATTERN.search(title) and not _NO_FANTASY_MENTION_PATTERN.search(title):
        return True
    return False


def is_allowed_car(title: str) -> bool:
    """Return True if the product title matches a known car brand or licensed model."""
    return bool(_ALLOWED_CAR_PATTERN.search(title))


def is_assortment_or_multipack(title: str, store: str = "") -> bool:
    """Return True if the title is an allowed pack or retailer assortment listing."""
    if _OFFICIAL_PACK_PATTERN.search(title):
        return True
    retailer_stores = getattr(config, "RETAILER_ASSORTMENT_STORES", ())
    if store and retailer_stores and store not in retailer_stores:
        return False
    return bool(_ASSORTMENT_BYPASS_PATTERN.search(title))


def _parse_numeric_price(raw: str) -> float | None:
    if not raw:
        return None
    cleaned = re.sub(r"[^\d.]", "", str(raw))
    if not cleaned:
        return None
    try:
        return float(cleaned)
    except ValueError:
        return None


def _detect_pack_count(product: Product) -> int | None:
    if product.pack_count is not None and product.pack_count > 0:
        return product.pack_count
    haystack = f"{product.title} {product.series}".strip()
    for pat in _PACK_COUNT_PATTERNS:
        m = pat.search(haystack)
        if m:
            try:
                cnt = int(m.group(1))
                if cnt > 0:
                    return cnt
            except ValueError:
                pass
    lowered = haystack.lower()
    if "dual pack" in lowered or "hw-dual-pack" in lowered:
        return 2
    if "hw-5pack" in lowered or "5packs" in lowered:
        return 5
    # Detect explicit licensed pairs like "Audi Quattro + Audi RS5 fastback" (excludes "(1+1)").
    if "+" in product.title and not re.search(r"\b\d+\s*\+\s*\d+\b", product.title):
        parts = _split_bundle_cars(product.title)
        if 2 <= len(parts) <= 4 and all(is_allowed_car(part) for part in parts):
            return len(parts)
    return None


_MAJORETTE_MOVING_TRAILER_PATTERN = _compile_keyword_pattern(
    ["moving trailer", "isuzu npr"]
)
_MAJORETTE_COLLECTION_PATTERN = _compile_keyword_pattern(
    [
        "with display case and rubber tires",
        "rubber tires",
        "rubber wheels",
        "screw display",
        "majorette collection",
        "auto collection",
        "wave 1 collection",
        "wave 2 collection",
        "wave 3 collection",
        "wave 4 collection",
        "wave 5 collection",
        "wave 6 collection",
        "wave 1",
        "wave 2",
        "wave 3",
        "wave 4",
        "wave 5",
        "wave 6",
    ]
)
_MAJORETTE_TRANSPORTER_PATTERN = _compile_keyword_pattern(
    ["transporter", "city transporter", "transport", "wagon trailer"]
)
_MAJORETTE_DELUXE_PATTERN = _compile_keyword_pattern(
    ["deluxe", "dtm", "bmw edition", "black edition", "jdm legends", "display case", "with display", "collections", "tune ups"]
)
_MAJORETTE_PREMIUM_PATTERN = _compile_keyword_pattern(
    ["premium", "racing", "showroom", "vintage", "castheads"]
)
_MATCHBOX_COLLECTORS_PATTERN = _compile_keyword_pattern(
    ["collectors", "collector", "working rigs", "adventure pack", "convoys", "convoy", "superfast"]
)
_MATCHBOX_MOVING_PARTS_PATTERN = _compile_keyword_pattern(
    ["moving parts", "functioning hood", "functioning body", "opening parts"]
)
_CCA_ACRYLIC_PATTERN = _compile_keyword_pattern(
    ["acrylic case", "with case", "display case"]
)
_COLLECTOR_SERIES_ALLOW_PATTERN = _compile_keyword_pattern(
    ["pop culture", "car culture", "boulevard", "fast & furious", "fast and furious"]
)


def normalize_brand_key(raw_brand: str) -> str:
    lowered = (raw_brand or "").lower()
    if "majorette" in lowered:
        return "majorette"
    if "matchbox" in lowered or "match box" in lowered:
        return "matchbox"
    if re.search(r"(?<![a-z0-9])(?:cca|cool\s*chic)(?![a-z0-9])", lowered):
        return "cca"
    return "hotwheels"


def _detect_unit_mrp_cap(product: Product) -> int:
    haystack = f"{product.title} {product.series}".strip()
    brand_key = normalize_brand_key(product.brand)

    if brand_key == "majorette":
        if _MAJORETTE_MOVING_TRAILER_PATTERN.search(haystack):
            return config.MRP_MAJORETTE_MOVING_TRAILER
        if _MAJORETTE_TRANSPORTER_PATTERN.search(haystack):
            return config.MRP_MAJORETTE_TRANSPORTER
        if _MAJORETTE_COLLECTION_PATTERN.search(haystack):
            return config.MRP_MAJORETTE_COLLECTION
        if _MAJORETTE_DELUXE_PATTERN.search(haystack):
            return config.MRP_MAJORETTE_DELUXE
        if _MAJORETTE_PREMIUM_PATTERN.search(haystack):
            return config.MRP_MAJORETTE_PREMIUM
        return config.MRP_MAJORETTE_BASIC

    if brand_key == "matchbox":
        if _MATCHBOX_COLLECTORS_PATTERN.search(haystack):
            return config.MRP_MATCHBOX_COLLECTORS
        if _MATCHBOX_MOVING_PARTS_PATTERN.search(haystack):
            return config.MRP_MATCHBOX_MOVING_PARTS
        return config.MRP_MATCHBOX_BASIC

    if brand_key == "cca":
        if _CCA_ACRYLIC_PATTERN.search(haystack):
            return config.MRP_CCA_ACRYLIC
        if product.store == "Circle":
            return getattr(config, "MRP_CCA_CIRCLE_OFFER", config.MRP_CCA_BASIC)
        return config.MRP_CCA_BASIC

    if _TEAM_TRANSPORT_PATTERN.search(haystack):
        return config.MRP_TEAM_TRANSPORT
    is_f1 = bool(_F1_PATTERN.search(haystack))
    if is_f1 and _F1_PREMIUM_TEAM_PATTERN.search(haystack) and not _OFFICIAL_PACK_PATTERN.search(haystack):
        return config.MRP_F1_PREMIUM_SINGLE
    if _SILVER_SERIES_PATTERN.search(haystack):
        return config.MRP_SILVER_SINGLE
    if _PREMIUM_PATTERN.search(haystack):
        return config.MRP_PREMIUM_SINGLE
    return config.MRP_MAINLINE_SINGLE


def detect_product_tier(product: Product) -> str:
    """Classify a product into a canonical diecast tier."""
    pack_count = _detect_pack_count(product)
    haystack = f"{product.title} {product.series}".strip()
    if (
        (pack_count is not None and pack_count >= 2)
        or _OFFICIAL_PACK_PATTERN.search(product.title)
        or _UNCOUNTED_BUNDLE_PATTERN.search(haystack)
    ):
        return "pack"

    brand_key = normalize_brand_key(product.brand)
    unit_cap = _detect_unit_mrp_cap(product)
    if brand_key == "majorette":
        if unit_cap >= config.MRP_MAJORETTE_MOVING_TRAILER or _MAJORETTE_TRANSPORTER_PATTERN.search(haystack):
            return "team-transport"
        if unit_cap >= config.MRP_MAJORETTE_DELUXE:
            return "premium"
        if unit_cap >= config.MRP_MAJORETTE_PREMIUM:
            return "silver"
        return "mainline"
    if brand_key == "matchbox":
        if unit_cap >= config.MRP_MATCHBOX_COLLECTORS:
            return "premium"
        if unit_cap >= config.MRP_MATCHBOX_MOVING_PARTS:
            return "silver"
        return "mainline"
    if brand_key == "cca":
        if unit_cap >= config.MRP_CCA_ACRYLIC:
            return "premium"
        return "silver"

    if unit_cap >= config.MRP_TEAM_TRANSPORT:
        return "team-transport"
    if unit_cap >= config.MRP_PREMIUM_SINGLE:
        return "premium"
    if unit_cap >= config.MRP_SILVER_SINGLE:
        return "silver"
    return "mainline"


def passes_mrp_filter(product: Product) -> bool:
    """Return True if product price is at or below its brand/sub-brand MRP cap."""
    if not getattr(config, "ENFORCE_MRP_FILTER", True):
        return True

    price = _parse_numeric_price(product.price)
    mrp = _parse_numeric_price(product.mrp)
    if price is None or price <= 0:
        # Allow pre-seeded/out-of-stock listings with no price only on official retailers.
        return not product.in_stock and product.store in getattr(
            config, "RETAILER_ASSORTMENT_STORES", ()
        )

    brand_key = normalize_brand_key(product.brand)
    unit_cap = _detect_unit_mrp_cap(product)
    pack_count = _detect_pack_count(product)
    haystack = f"{product.title} {product.series}".strip()

    # Catch cheap mainline cards (<=180) mis-tagged as a higher tier and sold above 180,
    # while allowing older mainline MRPs (149/167) sold at/below the rounded 180 cap.
    if (
        brand_key == "hotwheels"
        and pack_count in (None, 1)
        and unit_cap > config.MRP_MAINLINE_SINGLE
        and mrp is not None
        and 0 < mrp <= config.MRP_MAINLINE_SINGLE + 1
        and price > config.MRP_MAINLINE_SINGLE + 1
    ):
        return False

    if pack_count is not None:
        if pack_count > config.MAX_BUNDLE_CAR_COUNT:
            return False
        if pack_count == 1:
            max_allowed = unit_cap
        elif pack_count == 2:
            if brand_key == "hotwheels" and unit_cap >= config.MRP_PREMIUM_SINGLE:
                max_allowed = max(2 * unit_cap, config.MRP_CAR_CULTURE_2PACK)
            else:
                max_allowed = 2 * unit_cap
        elif pack_count == 5:
            if brand_key == "majorette":
                max_allowed = config.MRP_MAJORETTE_5PACK
            elif brand_key == "hotwheels" and unit_cap >= config.MRP_PREMIUM_SINGLE:
                max_allowed = config.MRP_PREMIUM_5PACK
            elif brand_key == "hotwheels" and unit_cap == config.MRP_SILVER_SINGLE:
                max_allowed = config.MRP_SILVER_5PACK
            else:
                max_allowed = config.MRP_5PACK
        elif pack_count == 6 and brand_key == "hotwheels" and unit_cap == config.MRP_SILVER_SINGLE:
            max_allowed = config.MRP_SILVER_6PACK_BOX
        elif pack_count == 8 and brand_key == "matchbox":
            max_allowed = config.MRP_MATCHBOX_8PACK
        elif pack_count == 10:
            if brand_key == "majorette":
                max_allowed = config.MRP_MAJORETTE_10PACK
            else:
                max_allowed = (
                    config.MRP_F1_10PACK if _F1_PATTERN.search(haystack) else config.MRP_10PACK
                )
        else:
            max_allowed = pack_count * unit_cap
        return price <= max_allowed

    # Official retailers (FirstCry, Karz and Dolls) sell Majorette singles at MRP/discount
    # even when titles omit tier words like "Deluxe" / "Collection".
    if (
        brand_key == "majorette"
        and product.store in ("FirstCry", "Karz and Dolls")
        and mrp is not None
        and 0 < mrp <= config.MRP_MAJORETTE_COLLECTION
        and price <= mrp + 1
    ):
        return True

    if _UNCOUNTED_BUNDLE_PATTERN.search(haystack):
        return price <= unit_cap

    return price <= unit_cap


def _split_bundle_cars(text: str) -> list[str]:
    """Split a bundle model list or title into individual car segments."""
    # Protect phrases containing '&' or 'and' that are single series/model names,
    # and strip pack-count prefixes ("Set of 2", "Pack of 3") before splitting.
    protected = re.sub(r"fast\s*(?:&|and)\s*furious", "FastFurious", text, flags=re.IGNORECASE)
    protected = re.sub(
        r"\b(?:set|pack|bundle|lot)\s+of\s+\d+\b",
        " ",
        protected,
        flags=re.IGNORECASE,
    )
    parts = re.split(r"\s*(?:,|\+|&|/|\band\b)\s*", protected, flags=re.IGNORECASE)
    cleaned: list[str] = []
    for part in parts:
        item = re.sub(
            r"\b(?:hot\s*wheels?|die-?cast|mainlines?|cars?|sets?|combo|pack|of)\b",
            " ",
            part,
            flags=re.IGNORECASE,
        )
        item = re.sub(r"[()\[\]]", " ", item)
        item = re.sub(r"\s+", " ", item).strip(" -:")
        if item and not re.fullmatch(r"\d+", item):
            cleaned.append(item)
    return cleaned


def _bundle_has_fantasy(product: Product) -> bool:
    """Return True if a non-official multi-car bundle appears to include fantasy cars."""
    if _OFFICIAL_PACK_PATTERN.search(product.title):
        return False
    pack_count = _detect_pack_count(product)
    is_bundle = (pack_count is not None and pack_count >= 2) or bool(
        re.search(r"\b(?:combo|set|bundle)\b", product.title, re.IGNORECASE)
    )
    if not is_bundle:
        return False

    if product.included_models:
        parts = _split_bundle_cars(product.included_models)
        if len(parts) >= 2 and any(not is_allowed_car(part) for part in parts):
            return True

    # Also inspect explicit "Car A & Car B" or "Car A + Car B" bundle titles.
    if re.search(r"(?:\+|&|,\s*)", product.title) and not re.search(
        r"fast\s*(?:&|and)\s*furious", product.title, re.IGNORECASE
    ):
        title_parts = _split_bundle_cars(product.title)
        if len(title_parts) >= 2 and any(not is_allowed_car(part) for part in title_parts):
            return True

    return False


def passes_product_filters(
    product: Product,
    allowed_tiers: tuple[str, ...] | None = None,
    allowed_brands: tuple[str, ...] | None = None,
) -> bool:
    """Return True if product passes exclude, brand, tier, car-brand/bundle, and MRP filters."""
    filter_text = f"{product.title} {product.included_models}".strip()
    if is_excluded(filter_text):
        return False
    if not passes_mrp_filter(product):
        return False
    target_brands = (
        getattr(config, "ENABLED_BRANDS", ()) if allowed_brands is None else allowed_brands
    )
    if target_brands and normalize_brand_key(product.brand) not in target_brands:
        return False
    target_tiers = (
        getattr(config, "ENABLED_TIERS", ()) if allowed_tiers is None else allowed_tiers
    )
    if target_tiers and detect_product_tier(product) not in target_tiers:
        return False
    if not config.REQUIRE_CAR_BRAND:
        return True
    if product.store in getattr(config, "CAR_BRAND_BYPASS_STORES", ()):
        return True
    if _bundle_has_fantasy(product):
        return False
    if _COLLECTOR_SERIES_ALLOW_PATTERN.search(product.series):
        return True
    return is_allowed_car(filter_text) or is_assortment_or_multipack(
        product.title, store=product.store
    )


def is_priority(title: str) -> bool:
    """Return True if the product title matches any priority or car-brand keyword."""
    return bool(_PRIORITY_PATTERN.search(title))


def load_state(state_file: Path) -> dict[str, dict[str, Any]]:
    """Load seen products state from JSON, returning {} if absent."""
    if not state_file.exists():
        return {}
    with state_file.open("r", encoding="utf-8") as fh:
        data = json.load(fh)
    if not isinstance(data, dict):
        raise ValueError(f"State file {state_file} must contain a JSON object")
    return data


def save_state(
    state_file: Path,
    products: dict[str, Product],
    previous_state: dict[str, dict[str, Any]],
    succeeded_stores: set[str] | None = None,
) -> None:
    """Persist product state deterministically so git diffs stay clean."""
    state_file.parent.mkdir(parents=True, exist_ok=True)
    partial_stores = set(getattr(config, "PARTIAL_CATALOG_STORES", ()))
    missing_threshold = max(1, int(getattr(config, "MISSING_POLLS_BEFORE_OOS", 5)))
    merged: dict[str, dict[str, Any]] = {}
    for pid, entry in previous_state.items():
        if not isinstance(entry, dict):
            continue
        copied = dict(entry)
        store_name = _infer_store_from_state(pid, copied)
        if (
            succeeded_stores
            and pid not in products
            and store_name in succeeded_stores
            and copied.get("in_stock")
        ):
            if store_name in partial_stores:
                missing_polls = int(copied.get("missing_polls") or 0) + 1
                if missing_polls >= missing_threshold:
                    copied["in_stock"] = False
                    copied.pop("missing_polls", None)
                else:
                    copied["missing_polls"] = missing_polls
            else:
                copied["in_stock"] = False
                copied.pop("missing_polls", None)
        merged[pid] = copied

    for pid, product in products.items():
        merged[pid] = product.to_state_dict()

    with state_file.open("w", encoding="utf-8") as fh:
        json.dump(merged, fh, indent=2, ensure_ascii=False, sort_keys=True)
        fh.write("\n")


_EVENT_ORDER = {"IN_STOCK": 0, "RESTOCK": 1, "PRICE_DROP": 2, "OUT_OF_STOCK": 3}


def _is_significant_price_drop(prev_price_raw: Any, curr_price_raw: str) -> bool:
    prev_price = _parse_numeric_price(str(prev_price_raw or ""))
    curr_price = _parse_numeric_price(curr_price_raw)
    if not prev_price or not curr_price or curr_price >= prev_price:
        return False
    low_thresh = float(getattr(config, "PRICE_DROP_LOW_PRICE_THRESHOLD", 50.0))
    pct_thresh = float(getattr(config, "PRICE_DROP_ALERT_PERCENT", 25.0))
    if curr_price <= low_thresh:
        return True
    drop_pct = ((prev_price - curr_price) / prev_price) * 100.0
    return drop_pct >= pct_thresh


_CANONICAL_TIERS = {
    "mainline": "mainline",
    "mainlines": "mainline",
    "ml": "mainline",
    "silver": "silver",
    "silver series": "silver",
    "silver-series": "silver",
    "ss": "silver",
    "premium": "premium",
    "premiums": "premium",
    "car culture": "premium",
    "boulevard": "premium",
    "pop culture": "premium",
    "f1": "premium",
    "team-transport": "team-transport",
    "team transport": "team-transport",
    "tt": "team-transport",
    "transport": "team-transport",
    "pack": "pack",
    "packs": "pack",
    "5-pack": "pack",
    "5pack": "pack",
    "10-pack": "pack",
    "bundle": "pack",
    "bundles": "pack",
    "set": "pack",
}
_VALID_SORT_MODES = ("priority", "price", "store", "tier", "discount")
_TIER_ORDER = {
    "mainline": 0,
    "silver": 1,
    "premium": 2,
    "team-transport": 3,
    "pack": 4,
}


def _discount_pct(product: Product) -> float:
    price = _parse_numeric_price(product.price)
    mrp = _parse_numeric_price(product.mrp)
    if not price or not mrp or mrp <= price:
        return 0.0
    return ((mrp - price) / mrp) * 100.0


def _product_sort_key(product: Product, priority: bool, sort_mode: str) -> tuple[Any, ...]:
    price = _parse_numeric_price(product.price)
    numeric_price = price if price is not None else float("inf")
    if sort_mode == "price":
        return (numeric_price, not priority, product.store, product.title)
    if sort_mode == "store":
        return (product.store, not priority, numeric_price, product.title)
    if sort_mode == "tier":
        tier = detect_product_tier(product)
        return (_TIER_ORDER.get(tier, 9), not priority, numeric_price, product.title)
    if sort_mode == "discount":
        return (-_discount_pct(product), numeric_price, not priority, product.title)
    return (not priority, product.store, product.title)


_CANONICAL_BRANDS = {
    "hotwheels": "hotwheels",
    "hot wheels": "hotwheels",
    "hw": "hotwheels",
    "majorette": "majorette",
    "mj": "majorette",
    "matchbox": "matchbox",
    "match box": "matchbox",
    "mbx": "matchbox",
    "cca": "cca",
    "cool chic": "cca",
    "cool chic auto": "cca",
}


def _resolve_target_brands(raw_brands: str) -> tuple[str, ...]:
    if not raw_brands.strip():
        return tuple(getattr(config, "ENABLED_BRANDS", ()))
    resolved: list[str] = []
    for part in raw_brands.split(","):
        key = part.strip().lower()
        if not key:
            continue
        if key == "all":
            return ()
        canonical = _CANONICAL_BRANDS.get(key)
        if canonical is None:
            raise ValueError(f"Unknown brand name: {part.strip()!r}")
        if canonical not in resolved:
            resolved.append(canonical)
    return tuple(resolved)


def _resolve_target_tiers(raw_tiers: str) -> tuple[str, ...]:
    if not raw_tiers.strip():
        return tuple(getattr(config, "ENABLED_TIERS", ()))
    resolved: list[str] = []
    for part in raw_tiers.split(","):
        key = part.strip().lower()
        if not key:
            continue
        if key == "all":
            return ()
        canonical = _CANONICAL_TIERS.get(key)
        if canonical is None:
            raise ValueError(f"Unknown tier name: {part.strip()!r}")
        if canonical not in resolved:
            resolved.append(canonical)
    return tuple(resolved)


def matches_query(product: Product, query: str) -> bool:
    """Return True if every token in `query` matches product text/brand/series/models."""
    tokens = [tok for tok in re.split(r"\s+", (query or "").strip().lower()) if tok]
    if not tokens:
        return False
    haystack = " ".join(
        part
        for part in (product.title, product.brand, product.series, product.included_models)
        if part
    ).lower()
    # Normalize hyphens/apostrophes gently so e.g. "gt-r" matches "gtr" and "gt-r".
    compact_haystack = re.sub(r"[-']", "", haystack)
    for tok in tokens:
        compact_tok = re.sub(r"[-']", "", tok)
        if tok not in haystack and compact_tok not in compact_haystack:
            return False
    return True


def matches_any_target(product: Product, targets: tuple[str, ...] | list[str]) -> bool:
    """Return True if `product` matches any casting on the target watchlist."""
    return any(matches_query(product, t) for t in targets if t and t.strip())


def search_products(
    live_products: dict[str, Product],
    query: str,
    in_stock_only: bool = True,
) -> list[tuple[Product, bool]]:
    """Search live products for `query`, returning `(product, is_at_mrp)` sorted by MRP then price."""
    results: list[tuple[Product, bool]] = []
    for product in live_products.values():
        if in_stock_only and not product.in_stock:
            continue
        if not matches_query(product, query):
            continue
        results.append((product, passes_mrp_filter(product)))
    results.sort(
        key=lambda item: (
            not item[1],
            _parse_numeric_price(item[0].price)
            if _parse_numeric_price(item[0].price) is not None
            else float("inf"),
            item[0].store,
            item[0].title,
        )
    )
    return results


def _merge_targets(
    settings: dict[str, Any],
    cli_watch: str = "",
) -> tuple[str, ...]:
    merged: list[str] = []
    seen_lower: set[str] = set()
    sources: list[str] = []
    sources.extend(getattr(config, "WATCH_TARGETS", ()))
    raw_saved = settings.get("targets")
    if isinstance(raw_saved, list):
        sources.extend(str(t) for t in raw_saved if isinstance(t, str))
    if cli_watch.strip():
        sources.extend(part.strip() for part in cli_watch.split(",") if part.strip())
    for item in sources:
        clean = item.strip()
        key = clean.lower()
        if clean and key not in seen_lower:
            seen_lower.add(key)
            merged.append(clean)
    return tuple(merged)


def evaluate_alerts(
    live_products: dict[str, Product],
    previous_state: dict[str, dict[str, Any]],
    allowed_tiers: tuple[str, ...] | None = None,
    sort_by: str | None = None,
    allowed_brands: tuple[str, ...] | None = None,
    targets: tuple[str, ...] | list[str] = (),
) -> tuple[list[AlertEvent], int, int]:
    """Compare live products against previous state and build AlertEvents."""
    alerts: list[AlertEvent] = []
    excluded_count = 0
    passed_count = 0
    sort_mode = (sort_by or getattr(config, "DEFAULT_ALERT_SORT", "priority")).strip().lower()

    for pid in sorted(live_products.keys()):
        product = live_products[pid]
        is_target = bool(targets) and matches_any_target(product, targets)
        if is_target:
            # Targets bypass brand/tier/car-brand filters but still respect MRP and exclusions.
            if not passes_mrp_filter(product):
                excluded_count += 1
                continue
        elif not passes_product_filters(
            product, allowed_tiers=allowed_tiers, allowed_brands=allowed_brands
        ):
            excluded_count += 1
            continue
        passed_count += 1

        priority = is_priority(product.title)
        prev = previous_state.get(pid)
        if prev is None:
            event_type = "IN_STOCK" if product.in_stock else "OUT_OF_STOCK"
            alerts.append(
                AlertEvent(
                    product=product,
                    event_type=event_type,
                    priority=priority,
                    target=is_target,
                )
            )
        else:
            was_in_stock = bool(prev.get("in_stock", False))
            if not was_in_stock and product.in_stock:
                alerts.append(
                    AlertEvent(
                        product=product,
                        event_type="RESTOCK",
                        priority=priority,
                        target=is_target,
                    )
                )
            elif was_in_stock and not product.in_stock:
                alerts.append(
                    AlertEvent(
                        product=product,
                        event_type="OUT_OF_STOCK",
                        priority=priority,
                        target=is_target,
                    )
                )
            elif was_in_stock and product.in_stock and _is_significant_price_drop(
                prev.get("price"), product.price
            ):
                alerts.append(
                    AlertEvent(
                        product=product,
                        event_type="PRICE_DROP",
                        priority=priority,
                        target=is_target,
                    )
                )

    if sort_mode == "priority":
        alerts.sort(
            key=lambda a: (
                not a.target,
                not a.priority,
                _EVENT_ORDER.get(a.event_type, 9),
                a.product.title,
            )
        )
    else:
        alerts.sort(
            key=lambda a: (
                not a.target,
                _EVENT_ORDER.get(a.event_type, 9),
                *_product_sort_key(a.product, a.priority, sort_mode),
            )
        )
    return alerts, passed_count, excluded_count


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Monitor Hot Wheels stock & new listings on FirstCry India & Blinkit."
    )
    parser.add_argument(
        "--seed",
        action="store_true",
        help="Record all current listings to state file without sending Telegram alerts.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Print alerts that would be sent without messaging Telegram or saving state.",
    )
    parser.add_argument(
        "--stores",
        type=str,
        default="",
        help="Comma-separated store names to monitor (defaults to config.ENABLED_STORES).",
    )
    parser.add_argument(
        "--tiers",
        type=str,
        default="",
        help="Comma-separated diecast tiers to alert on: mainline,silver,premium,team-transport,pack (default: all).",
    )
    parser.add_argument(
        "--brands",
        type=str,
        default="",
        help="Comma-separated diecast brands to alert on: hotwheels,majorette,matchbox,cca (default: all).",
    )
    parser.add_argument(
        "--sort",
        type=str,
        choices=_VALID_SORT_MODES,
        default=None,
        help="Sort order for alerts/digests: priority, price, store, tier, or discount (default: priority).",
    )
    parser.add_argument(
        "--search",
        type=str,
        default="",
        help="Search live listings for a specific model (e.g. --search 'Ferrari F40') and exit.",
    )
    parser.add_argument(
        "--watch",
        type=str,
        default="",
        help="Comma-separated target castings to highlight (merged with Telegram /watch list).",
    )
    parser.add_argument(
        "--state-file",
        type=Path,
        default=config.STATE_FILE,
        help="Path to JSON state file (defaults to data/seen_products.json).",
    )
    parser.add_argument(
        "--digest-interval",
        type=int,
        default=config.STILL_IN_STOCK_DIGEST_INTERVAL_MINUTES,
        help="Minutes between automatic still-in-stock digests (0 disables; default 0, use /digest in Telegram).",
    )
    parser.add_argument(
        "--digest-now",
        action="store_true",
        help="Force sending the still-in-stock digest on this run.",
    )
    parser.add_argument(
        "--loop",
        type=int,
        default=0,
        help="Repeat monitor continuously every N seconds (e.g. 60 or 120 for Termux/VPS).",
    )
    parser.add_argument(
        "--verbose",
        action="store_true",
        help="Enable debug logging.",
    )
    return parser.parse_args(argv)


def resolve_digest_state_file(state_file: Path) -> Path:
    """Return the digest timestamp file paired with `state_file`."""
    if state_file.resolve() == config.STATE_FILE.resolve():
        return config.DIGEST_STATE_FILE
    return state_file.with_name(f"{state_file.stem}_digest.json")


def resolve_bot_settings_file(state_file: Path) -> Path:
    """Return the Telegram bot settings file paired with `state_file`."""
    if state_file.resolve() == config.STATE_FILE.resolve():
        return getattr(
            config,
            "BOT_SETTINGS_FILE",
            config.STATE_FILE.with_name("bot_settings.json"),
        )
    return state_file.with_name(f"{state_file.stem}_settings.json")


def load_bot_settings(settings_file: Path) -> dict[str, Any]:
    """Load persisted Telegram filter/sort/pause settings."""
    if not settings_file.exists():
        return {}
    try:
        data = json.loads(settings_file.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def save_bot_settings(settings_file: Path, settings: dict[str, Any]) -> None:
    """Persist Telegram filter/sort/pause settings."""
    settings_file.parent.mkdir(parents=True, exist_ok=True)
    settings_file.write_text(
        json.dumps(settings, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )


_COMMANDS_MENU_VERSION = 2
_TELEGRAM_BOT_COMMANDS = [
    {"command": "search", "description": "Search live listings for a model (e.g. /search Ferrari F40)"},
    {"command": "watch", "description": "Track a specific casting (e.g. /watch Skyline R34)"},
    {"command": "unwatch", "description": "Remove a target casting (or /unwatch all)"},
    {"command": "targets", "description": "List all watched target castings"},
    {"command": "status", "description": "Show active websites, brands, tiers, sort & targets"},
    {"command": "stores", "description": "Filter websites (e.g. /stores circle,redliner or all)"},
    {"command": "brands", "description": "Filter brands (hotwheels,majorette,matchbox,cca,all)"},
    {"command": "tiers", "description": "Filter tiers (mainline,silver,premium,team-transport,pack,all)"},
    {"command": "sort", "description": "Sort order (priority, price, store, tier, discount)"},
    {"command": "digest", "description": "Send current in-stock summary now"},
    {"command": "pause", "description": "Pause stock alerts"},
    {"command": "resume", "description": "Resume stock alerts"},
    {"command": "help", "description": "Show available commands"},
]


def _format_bot_status(settings: dict[str, Any]) -> str:
    stores = settings.get("stores") or list(config.ENABLED_STORES)
    brands = settings.get("brands") or []
    tiers = settings.get("tiers") or []
    targets = list(_merge_targets(settings))
    sort_mode = settings.get("sort") or getattr(config, "DEFAULT_ALERT_SORT", "priority")
    paused = bool(settings.get("paused", False))
    brand_label = ", ".join(brands) if brands else "all"
    tier_label = ", ".join(tiers) if tiers else "all"
    target_label = ", ".join(targets) if targets else "none"
    state_label = "⏸️ PAUSED" if paused else "▶️ RUNNING"
    return (
        f"<b>🤖 HWbot Settings ({state_label})</b>\n"
        f"🏬 <b>Websites:</b> {', '.join(stores)}\n"
        f"🏎️ <b>Brands:</b> {brand_label}\n"
        f"🏷️ <b>Tiers:</b> {tier_label}\n"
        f"🎯 <b>Targets:</b> {target_label}\n"
        f"↕️ <b>Sort:</b> {sort_mode}"
    )


def _format_bot_help(settings: dict[str, Any]) -> str:
    return (
        f"{_format_bot_status(settings)}\n\n"
        "<b>Commands:</b>\n"
        "• <code>/search Ferrari F40</code> — search live stock across all stores\n"
        "• <code>/watch Skyline R34</code> — track a target casting (alerts first with 🎯)\n"
        "• <code>/unwatch Skyline R34</code> (or <code>all</code>) — stop tracking\n"
        "• <code>/targets</code> — list watched castings\n"
        "• <code>/stores circle,redliner</code> (or <code>all</code>)\n"
        "  Valid: FirstCry, Blinkit, Karz and Dolls (knd), Redliner, Circle, Flipkart\n"
        "• <code>/brands hotwheels,majorette,matchbox,cca</code> (or <code>all</code>)\n"
        "• <code>/tiers mainline,premium</code> (or <code>all</code>)\n"
        "  Valid: mainline, silver, premium, team-transport, pack, all\n"
        "• <code>/sort price</code>\n"
        "  Valid: priority, price, store, tier, discount\n"
        "• <code>/digest</code> — send current in-stock cars now\n"
        "• <code>/pause</code> / <code>/resume</code> — pause or resume alerts\n"
        "• <code>/status</code> — show current settings"
    )


def apply_telegram_command(
    raw_text: str,
    settings: dict[str, Any],
) -> tuple[str, bool]:
    """Apply one Telegram slash command to `settings`; return (reply_html, trigger_digest)."""
    parts = raw_text.strip().split(maxsplit=1)
    cmd_token = parts[0].lower().split("@", 1)[0]
    arg_text = parts[1].strip() if len(parts) > 1 else ""

    if cmd_token in ("/help", "/start"):
        return _format_bot_help(settings), False
    if cmd_token == "/status":
        return _format_bot_status(settings), False
    if cmd_token == "/digest":
        return "📦 Preparing current in-stock summary...", True
    if cmd_token == "/pause":
        settings["paused"] = True
        return "⏸️ Alerts paused. Send <code>/resume</code> to continue.", False
    if cmd_token == "/resume":
        settings["paused"] = False
        return "▶️ Alerts resumed!\n" + _format_bot_status(settings), False

    if cmd_token in ("/targets", "/watchlist"):
        active = list(_merge_targets(settings))
        if not active:
            return (
                "🎯 No target castings yet.\n"
                "Add one with <code>/watch Ferrari F40</code> or search with <code>/search Ferrari F40</code>.",
                False,
            )
        lines = ["<b>🎯 Watched Targets:</b>"]
        for idx, t in enumerate(active, start=1):
            lines.append(f"{idx}. {t}")
        lines.append("\nRemove with <code>/unwatch &lt;name&gt;</code> or <code>/unwatch all</code>.")
        return "\n".join(lines), False

    if cmd_token in ("/watch", "/target"):
        if not arg_text:
            return "Usage: <code>/watch Ferrari F40</code>", False
        clean_target = re.sub(r"\s+", " ", arg_text).strip()
        existing = list(settings.get("targets") or [])
        if clean_target.lower() not in {t.lower() for t in existing}:
            existing.append(clean_target)
            settings["targets"] = existing
        pending = list(settings.get("pending_searches") or [])
        if clean_target.lower() not in {q.lower() for q in pending}:
            pending.append(clean_target)
            settings["pending_searches"] = pending
        return (
            f"🎯 Now tracking <b>{clean_target}</b>!\n"
            "Checking live stock across enabled stores right now...",
            False,
        )

    if cmd_token == "/unwatch":
        if not arg_text:
            return "Usage: <code>/unwatch Ferrari F40</code> or <code>/unwatch all</code>", False
        if arg_text.lower() == "all":
            settings.pop("targets", None)
            return "✅ Cleared all watched target castings.", False
        existing = list(settings.get("targets") or [])
        needle = arg_text.strip().lower()
        remaining = [t for t in existing if t.lower() != needle]
        if len(remaining) == len(existing):
            return f"ℹ️ <b>{arg_text}</b> was not on your target list.", False
        if remaining:
            settings["targets"] = remaining
        else:
            settings.pop("targets", None)
        return f"✅ Removed <b>{arg_text}</b> from your target list.", False

    if cmd_token in ("/search", "/find"):
        if not arg_text:
            return "Usage: <code>/search Ferrari F40</code>", False
        clean_query = re.sub(r"\s+", " ", arg_text).strip()
        pending = list(settings.get("pending_searches") or [])
        if clean_query.lower() not in {q.lower() for q in pending}:
            pending.append(clean_query)
            settings["pending_searches"] = pending
        return f"🔎 Searching live stock for <b>{clean_query}</b>...", False

    if cmd_token == "/stores":
        if not arg_text:
            return (
                "Usage: <code>/stores firstcry,blinkit,circle</code> or <code>/stores all</code>\n"
                f"Active: {', '.join(settings.get('stores') or config.ENABLED_STORES)}",
                False,
            )
        if arg_text.lower() == "all":
            settings.pop("stores", None)
            return "✅ Websites reset to all enabled stores.\n" + _format_bot_status(settings), False
        try:
            resolved = list(_resolve_target_stores(arg_text))
        except ValueError as exc:
            return (
                f"❌ {exc}\nValid: FirstCry, Blinkit, Karz and Dolls (knd), Redliner, Circle, Flipkart",
                False,
            )
        settings["stores"] = resolved
        return "✅ Updated websites.\n" + _format_bot_status(settings), False

    if cmd_token == "/brands":
        if not arg_text:
            active_brands = settings.get("brands") or []
            return (
                "Usage: <code>/brands hotwheels,majorette</code> or <code>/brands all</code>\n"
                f"Active: {', '.join(active_brands) if active_brands else 'all'}",
                False,
            )
        try:
            resolved_brands = list(_resolve_target_brands(arg_text))
        except ValueError as exc:
            return (
                f"❌ {exc}\nValid: hotwheels, majorette, matchbox, cca, all",
                False,
            )
        if resolved_brands:
            settings["brands"] = resolved_brands
        else:
            settings.pop("brands", None)
        return "✅ Updated brands.\n" + _format_bot_status(settings), False

    if cmd_token == "/tiers":
        if not arg_text:
            active_tiers = settings.get("tiers") or []
            return (
                "Usage: <code>/tiers mainline,premium</code> or <code>/tiers all</code>\n"
                f"Active: {', '.join(active_tiers) if active_tiers else 'all'}",
                False,
            )
        try:
            resolved_tiers = list(_resolve_target_tiers(arg_text))
        except ValueError as exc:
            return (
                f"❌ {exc}\nValid: mainline, silver, premium, team-transport, pack, all",
                False,
            )
        if resolved_tiers:
            settings["tiers"] = resolved_tiers
        else:
            settings.pop("tiers", None)
        return "✅ Updated tiers.\n" + _format_bot_status(settings), False

    if cmd_token == "/sort":
        mode = arg_text.lower()
        if mode not in _VALID_SORT_MODES:
            return (
                f"Usage: <code>/sort price</code>\nValid modes: {', '.join(_VALID_SORT_MODES)}",
                False,
            )
        settings["sort"] = mode
        return "✅ Updated sort order.\n" + _format_bot_status(settings), False

    return "Unknown command. Send <code>/help</code> to see available commands.", False


def process_telegram_commands(
    notifier: TelegramNotifier,
    settings_file: Path,
    register_menu: bool = False,
) -> tuple[dict[str, Any], bool]:
    """Poll Telegram for new commands, update `settings_file`, and send replies."""
    settings = load_bot_settings(settings_file)
    if register_menu and settings.get("commands_version") != _COMMANDS_MENU_VERSION:
        notifier.register_commands(_TELEGRAM_BOT_COMMANDS)
        settings["commands_registered"] = True
        settings["commands_version"] = _COMMANDS_MENU_VERSION
        save_bot_settings(settings_file, settings)

    raw_offset = settings.get("last_update_id")
    offset = raw_offset if isinstance(raw_offset, int) else None
    result = notifier.get_chat_commands(offset=offset)
    if not isinstance(result, tuple) or len(result) != 2:
        return settings, False
    commands, next_offset = result
    if not isinstance(commands, list):
        return settings, False

    trigger_digest = False
    replies: list[str] = []
    for cmd_text in commands:
        if not isinstance(cmd_text, str):
            continue
        reply, wants_digest = apply_telegram_command(cmd_text, settings)
        replies.append(reply)
        if wants_digest:
            trigger_digest = True

    if isinstance(next_offset, int) and next_offset != raw_offset:
        settings["last_update_id"] = next_offset
        save_bot_settings(settings_file, settings)
    elif replies:
        save_bot_settings(settings_file, settings)

    if replies:
        try:
            notifier.send_html_messages(replies, disable_web_page_preview=True)
        except Exception as exc:
            logger.warning("Failed to send Telegram command reply: %s", exc)

    return settings, trigger_digest


def is_digest_due(
    digest_state_file: Path,
    interval_minutes: int,
    now: datetime | None = None,
    force: bool = False,
) -> bool:
    """Return True if the periodic still-in-stock digest should be sent."""
    if force:
        return True
    if interval_minutes <= 0:
        return False
    if not digest_state_file.exists():
        return True
    try:
        data = json.loads(digest_state_file.read_text(encoding="utf-8"))
        raw_ts = data.get("last_digest_at") if isinstance(data, dict) else None
        if not isinstance(raw_ts, str) or not raw_ts:
            return True
        last_dt = datetime.fromisoformat(raw_ts.replace("Z", "+00:00"))
        if last_dt.tzinfo is None:
            last_dt = last_dt.replace(tzinfo=timezone.utc)
    except Exception:
        return True

    current = now or datetime.now(timezone.utc)
    elapsed_seconds = (current - last_dt).total_seconds()
    # Subtract a 60s grace window so 5-minute cron jitter does not slip a 30m slot to 35m.
    threshold = max(0, interval_minutes * 60 - 60)
    return elapsed_seconds >= threshold


def _load_digest_metadata(digest_state_file: Path) -> dict[str, Any]:
    """Load digest/store metadata JSON, returning {} if absent or invalid."""
    if not digest_state_file.exists():
        return {}
    try:
        data = json.loads(digest_state_file.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _save_digest_metadata(digest_state_file: Path, payload: dict[str, Any]) -> None:
    digest_state_file.parent.mkdir(parents=True, exist_ok=True)
    digest_state_file.write_text(
        json.dumps(payload, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )


def compute_in_stock_signature(products: list[Product]) -> str:
    """Return a deterministic SHA-256 digest of currently in-stock passing product IDs."""
    ids = sorted(p.product_id for p in products)
    return hashlib.sha256(json.dumps(ids).encode("utf-8")).hexdigest()


def has_stock_changed_since_digest(
    digest_state_file: Path,
    in_stock_passing: list[Product],
    alerts: list[AlertEvent],
) -> bool:
    """Return True if stock changed since the latest digest snapshot."""
    if alerts:
        return True
    payload = _load_digest_metadata(digest_state_file)
    if payload.get("pending_stock_change"):
        return True
    last_sig = payload.get("last_digest_stock_hash")
    if not isinstance(last_sig, str) or not last_sig:
        return True
    return compute_in_stock_signature(in_stock_passing) != last_sig


def mark_digest_stock_changed(digest_state_file: Path) -> None:
    """Record that stock changed so the next due digest will be sent."""
    payload = _load_digest_metadata(digest_state_file)
    if payload.get("pending_stock_change") is True:
        return
    payload["pending_stock_change"] = True
    _save_digest_metadata(digest_state_file, payload)


def save_digest_timestamp(
    digest_state_file: Path,
    now: datetime | None = None,
    stock_hash: str | None = None,
) -> None:
    """Persist the timestamp and optional stock snapshot of the latest digest."""
    current = now or datetime.now(timezone.utc)
    payload = _load_digest_metadata(digest_state_file)
    payload["last_digest_at"] = (
        current.replace(microsecond=0).isoformat().replace("+00:00", "Z")
    )
    payload["pending_stock_change"] = False
    if stock_hash is not None:
        payload["last_digest_stock_hash"] = stock_hash
    _save_digest_metadata(digest_state_file, payload)


def _load_recorded_seeded_stores(digest_state_file: Path) -> set[str]:
    data = _load_digest_metadata(digest_state_file)
    raw = data.get("seeded_stores")
    if isinstance(raw, list):
        return {str(s) for s in raw if isinstance(s, str) and s}
    return set()


def _save_recorded_seeded_stores(
    digest_state_file: Path, seeded_stores: set[str]
) -> None:
    payload = _load_digest_metadata(digest_state_file)
    merged = sorted(set(_load_recorded_seeded_stores(digest_state_file)) | seeded_stores)
    if payload.get("seeded_stores") == merged:
        return
    payload["seeded_stores"] = merged
    _save_digest_metadata(digest_state_file, payload)


def filter_passing_in_stock(
    live_products: dict[str, Product],
    allowed_tiers: tuple[str, ...] | None = None,
    sort_by: str | None = None,
    allowed_brands: tuple[str, ...] | None = None,
) -> tuple[list[Product], dict[str, bool]]:
    """Return passing in-stock products and their priority flags."""
    passing: list[Product] = []
    priority_map: dict[str, bool] = {}
    for pid in sorted(live_products.keys()):
        product = live_products[pid]
        if not product.in_stock:
            continue
        if not passes_product_filters(
            product, allowed_tiers=allowed_tiers, allowed_brands=allowed_brands
        ):
            continue
        passing.append(product)
        priority_map[pid] = is_priority(product.title)

    sort_mode = (sort_by or getattr(config, "DEFAULT_ALERT_SORT", "priority")).strip().lower()
    passing.sort(key=lambda p: _product_sort_key(p, priority_map[p.product_id], sort_mode))
    return passing, priority_map


_CANONICAL_STORES = {
    "firstcry": "FirstCry",
    "blinkit": "Blinkit",
    "karz and dolls": "Karz and Dolls",
    "karzanddolls": "Karz and Dolls",
    "knd": "Karz and Dolls",
    "redliner": "Redliner",
    "circle": "Circle",
    "circlestore": "Circle",
    "flipkart": "Flipkart",
    "amazon": "Amazon",
}


def _resolve_target_stores(raw_stores: str) -> tuple[str, ...]:
    if not raw_stores.strip():
        return config.ENABLED_STORES
    resolved: list[str] = []
    for part in raw_stores.split(","):
        key = part.strip().lower()
        if not key:
            continue
        canonical = _CANONICAL_STORES.get(key)
        if canonical is None:
            raise ValueError(f"Unknown store name: {part.strip()!r}")
        if canonical not in resolved:
            resolved.append(canonical)
    return tuple(resolved) if resolved else config.ENABLED_STORES


def _infer_store_from_state(product_id: str, entry: dict[str, Any]) -> str:
    store = entry.get("store")
    if isinstance(store, str) and store:
        return store
    if product_id.startswith("blinkit:"):
        return "Blinkit"
    if product_id.startswith("karzanddolls:"):
        return "Karz and Dolls"
    if product_id.startswith("redliner:"):
        return "Redliner"
    if product_id.startswith("circle:"):
        return "Circle"
    if product_id.startswith("flipkart:"):
        return "Flipkart"
    if product_id.startswith("amazon:"):
        return "Amazon"
    return "FirstCry"


def _seeded_stores(previous_state: dict[str, dict[str, Any]]) -> set[str]:
    return {
        _infer_store_from_state(pid, entry)
        for pid, entry in previous_state.items()
        if isinstance(entry, dict)
    }


def _should_silently_seed_new_store(
    store: str,
    live_products: dict[str, Product],
) -> bool:
    """Only silently seed an unseen store when it has a large initial catalog (>15 items)."""
    if store in getattr(config, "CAR_BRAND_BYPASS_STORES", ()):
        return False
    in_stock_passing = sum(
        1
        for p in live_products.values()
        if p.store == store and p.in_stock and passes_product_filters(p)
    )
    return in_stock_passing > 15


def _run_once(
    args: argparse.Namespace,
    failure_counts: dict[str, int] | None = None,
    last_failure_alert: dict[str, float] | None = None,
) -> int:
    load_dotenv()
    pincode = os.getenv("FIRSTCRY_PINCODE", "").strip() or config.DEFAULT_PINCODE
    lat = os.getenv("LOCATION_LAT", "").strip() or config.DEFAULT_LAT
    lon = os.getenv("LOCATION_LON", "").strip() or config.DEFAULT_LON
    blinkit_proxy = (
        os.getenv("BLINKIT_PROXY", "").strip()
        or os.getenv("HTTPS_PROXY", "").strip()
        or None
    )
    bot_token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    chat_id = os.getenv("TELEGRAM_CHAT_ID", "").strip()

    state_file: Path = args.state_file
    digest_state_file = resolve_digest_state_file(state_file)
    settings_file = resolve_bot_settings_file(state_file)

    bot_settings = load_bot_settings(settings_file)
    command_digest_now = False
    if not args.dry_run and bot_token and chat_id:
        cmd_notifier = TelegramNotifier(bot_token=bot_token, chat_id=chat_id)
        bot_settings, command_digest_now = process_telegram_commands(
            cmd_notifier,
            settings_file,
            register_menu=(args.loop > 0),
        )

    pending_searches = [
        str(q).strip()
        for q in (bot_settings.get("pending_searches") or [])
        if isinstance(q, str) and str(q).strip()
    ]
    cli_search = getattr(args, "search", "").strip()
    if cli_search:
        pending_searches.append(cli_search)

    if (
        bot_settings.get("paused")
        and not args.dry_run
        and not args.seed
        and not command_digest_now
        and not pending_searches
    ):
        logger.info("Monitor is paused via Telegram (/resume to unpause); skipping cycle.")
        return 0

    if args.stores.strip():
        target_stores = _resolve_target_stores(args.stores)
    elif isinstance(bot_settings.get("stores"), list) and bot_settings["stores"]:
        target_stores = tuple(str(s) for s in bot_settings["stores"])
    else:
        target_stores = config.ENABLED_STORES

    if getattr(args, "tiers", "").strip():
        target_tiers = _resolve_target_tiers(args.tiers)
    elif isinstance(bot_settings.get("tiers"), list):
        target_tiers = tuple(str(t) for t in bot_settings["tiers"])
    else:
        target_tiers = tuple(getattr(config, "ENABLED_TIERS", ()))

    if getattr(args, "brands", "").strip():
        target_brands = _resolve_target_brands(args.brands)
    elif isinstance(bot_settings.get("brands"), list):
        target_brands = tuple(str(b) for b in bot_settings["brands"])
    else:
        target_brands = tuple(getattr(config, "ENABLED_BRANDS", ()))

    cli_sort = getattr(args, "sort", None)
    if cli_sort:
        sort_mode = cli_sort
    elif isinstance(bot_settings.get("sort"), str) and bot_settings["sort"] in _VALID_SORT_MODES:
        sort_mode = bot_settings["sort"]
    else:
        sort_mode = getattr(config, "DEFAULT_ALERT_SORT", "priority")

    active_targets = _merge_targets(bot_settings, getattr(args, "watch", ""))
    force_digest_now = bool(args.digest_now or command_digest_now)
    state_exists = state_file.exists()
    previous_state = load_state(state_file)

    logger.info(
        "Fetching listings across [%s] | brands=%s | tiers=%s | targets=%s | sort=%s (pcode=%s, lat=%s, lon=%s)...",
        ", ".join(target_stores),
        ",".join(target_brands) if target_brands else "all",
        ",".join(target_tiers) if target_tiers else "all",
        ",".join(active_targets) if active_targets else "none",
        sort_mode,
        pincode,
        lat,
        lon,
    )
    live_products, succeeded_stores, store_errors = fetch_all_products_with_errors(
        pincode=pincode,
        lat=lat,
        lon=lon,
        stores=target_stores,
        blinkit_proxy=blinkit_proxy,
    )
    in_stock_total = sum(1 for p in live_products.values() if p.in_stock)
    logger.info(
        "Fetched %d total products across %d store(s) (%d in stock, %d out of stock).",
        len(live_products),
        len(succeeded_stores),
        in_stock_total,
        len(live_products) - in_stock_total,
    )

    if failure_counts is not None and last_failure_alert is not None and not args.dry_run:
        for store in succeeded_stores:
            failure_counts[store] = 0
        now_ts = time.monotonic()
        warning_lines: list[str] = []
        for store, err in store_errors.items():
            failure_counts[store] = failure_counts.get(store, 0) + 1
            if failure_counts[store] >= 3 and (
                store not in last_failure_alert
                or (now_ts - last_failure_alert[store]) >= 3600
            ):
                warning_lines.append(
                    f"⚠️ <b>[{store}]</b> fetch failing ({failure_counts[store]}x): {err}"
                )
                last_failure_alert[store] = now_ts
        if warning_lines and bot_token and chat_id:
            try:
                TelegramNotifier(bot_token=bot_token, chat_id=chat_id).send_html_messages(
                    warning_lines, disable_web_page_preview=True
                )
            except Exception as exc:
                logger.warning("Failed to send store health alert: %s", exc)

    if not succeeded_stores:
        logger.warning("All configured store fetches failed; skipping state update.")
        return 1

    # One-shot CLI --search mode: print matches and exit without touching state
    if cli_search:
        matches = search_products(live_products, cli_search, in_stock_only=True)
        print(f"\n=== SEARCH: {cli_search!r} ({len(matches)} live in-stock match(es)) ===")
        max_results = int(getattr(config, "SEARCH_MAX_RESULTS", 20))
        if not matches:
            print("No matching in-stock listings found right now.")
        for idx, (prod, at_mrp) in enumerate(matches[:max_results], start=1):
            badge = "MRP" if at_mrp else "ABOVE MRP"
            cond = f" | Cond: {prod.condition}" if prod.condition else ""
            qty = f" | {prod.stock_qty} left" if prod.stock_qty is not None else ""
            mrp_part = f" (MRP {prod.mrp})" if prod.mrp and prod.mrp != prod.price else ""
            print(f"{idx}. [{prod.store} | {badge}] {prod.title} — ₹{prod.price}{mrp_part}{qty}{cond}")
            print(f"   {prod.url}")
        return 0

    # Deliver any pending Telegram /search or /watch instant stock lookups
    if pending_searches and not args.dry_run and bot_token and chat_id:
        search_notifier = TelegramNotifier(bot_token=bot_token, chat_id=chat_id)
        max_results = int(getattr(config, "SEARCH_MAX_RESULTS", 20))
        for query in pending_searches:
            matches = search_products(live_products, query, in_stock_only=True)
            msgs = format_search_results(query, matches, max_items=max_results)
            try:
                search_notifier.send_html_messages(msgs, disable_web_page_preview=True)
            except Exception as exc:
                logger.warning("Failed to send search results for %r: %s", query, exc)
        latest_settings = load_bot_settings(settings_file)
        latest_settings.pop("pending_searches", None)
        save_bot_settings(settings_file, latest_settings)
        if bot_settings.get("paused") and not args.seed and not command_digest_now:
            return 0

    # Explicit --seed or automatic first-run seeding (for real runs)
    if args.seed or (not state_exists and not args.dry_run):
        reason = "--seed flag" if args.seed else "first run (state file missing)"
        alerts, passed_count, excluded_count = evaluate_alerts(
            live_products,
            {},
            allowed_tiers=target_tiers,
            sort_by=sort_mode,
            allowed_brands=target_brands,
            targets=active_targets,
        )
        priority_count = sum(1 for a in alerts if a.priority)
        logger.info(
            "Seeding mode (%s): %d passed filters (%d priority), %d excluded.",
            reason,
            passed_count,
            priority_count,
            excluded_count,
        )
        if args.dry_run:
            logger.info("[DRY RUN] Would seed %d products to %s.", len(live_products), state_file)
        else:
            base_state = {} if args.seed else previous_state
            save_state(state_file, live_products, base_state, succeeded_stores=succeeded_stores)
            _save_recorded_seeded_stores(digest_state_file, succeeded_stores)
            seeded_in_stock, _ = filter_passing_in_stock(
                live_products,
                allowed_tiers=target_tiers,
                sort_by=sort_mode,
                allowed_brands=target_brands,
            )
            save_digest_timestamp(
                digest_state_file,
                stock_hash=compute_in_stock_signature(seeded_in_stock),
            )
            logger.info("Seeded %d products into %s without sending alerts.", len(live_products), state_file)
        return 0

    known_stores = _seeded_stores(previous_state) | _load_recorded_seeded_stores(
        digest_state_file
    )
    new_stores = sorted(
        s
        for s in succeeded_stores
        if s not in known_stores and _should_silently_seed_new_store(s, live_products)
    )

    if new_stores and not args.dry_run:
        logger.info(
            "First run for store(s) %s; seeding their listings silently without Telegram spam.",
            ", ".join(new_stores),
        )
        monitored_products = {
            pid: p for pid, p in live_products.items() if p.store not in new_stores
        }
    else:
        monitored_products = live_products

    alerts, passed_count, excluded_count = evaluate_alerts(
        monitored_products,
        previous_state,
        allowed_tiers=target_tiers,
        sort_by=sort_mode,
        allowed_brands=target_brands,
        targets=active_targets,
    )
    priority_count = sum(1 for a in alerts if a.priority)
    logger.info(
        "Filter summary: %d passed (%d excluded). Alerts triggered: %d (%d priority).",
        passed_count,
        excluded_count,
        len(alerts),
        priority_count,
    )

    in_stock_passing, priority_map = filter_passing_in_stock(
        monitored_products,
        allowed_tiers=target_tiers,
        sort_by=sort_mode,
        allowed_brands=target_brands,
    )
    stock_changed = has_stock_changed_since_digest(
        digest_state_file,
        in_stock_passing,
        alerts,
    )
    digest_due = is_digest_due(
        digest_state_file,
        args.digest_interval,
        force=force_digest_now,
    )
    should_send_digest = bool(in_stock_passing) and (
        force_digest_now or (digest_due and stock_changed)
    )
    digest_messages = (
        format_still_in_stock_digests(
            in_stock_passing,
            priority_map,
            preserve_order=True,
        )
        if should_send_digest
        else []
    )

    if args.dry_run:
        if not state_exists:
            logger.info(
                "[DRY RUN] No existing %s; previewing alerts against an empty baseline.",
                state_file,
            )
        elif new_stores:
            logger.info(
                "[DRY RUN] Unseeded store(s) %s would auto-seed silently on first real run.",
                ", ".join(new_stores),
            )
        if not alerts:
            print("No new listings or restocks detected.")
        else:
            print(f"\n=== DRY RUN: {len(alerts)} Telegram alert(s) would be sent ===")
            for alert in alerts:
                print(format_console_preview(alert))
                print("-" * 60)
        if digest_messages:
            print(
                f"\n=== DRY RUN: {len(digest_messages)} Still-In-Stock digest message(s) would be sent ==="
            )
            for msg in digest_messages:
                print(msg)
                print("-" * 60)
        logger.info("[DRY RUN] State file was NOT modified and no Telegram messages were sent.")
        return 0

    if alerts or digest_messages:
        if not bot_token or not chat_id:
            logger.error(
                "TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID must be set to send Telegram notifications."
            )
            return 1
        notifier = TelegramNotifier(bot_token=bot_token, chat_id=chat_id)
        if alerts:
            sent = notifier.send_alerts(alerts)
            logger.info("Sent %d Telegram alert(s).", sent)
        if digest_messages:
            sent_digests = notifier.send_html_messages(digest_messages, disable_web_page_preview=True)
            save_digest_timestamp(
                digest_state_file,
                stock_hash=compute_in_stock_signature(in_stock_passing),
            )
            logger.info(
                "Sent %d still-in-stock digest message(s) covering %d car(s).",
                sent_digests,
                len(in_stock_passing),
            )
        elif stock_changed and args.digest_interval > 0:
            mark_digest_stock_changed(digest_state_file)
    elif stock_changed and args.digest_interval > 0:
        mark_digest_stock_changed(digest_state_file)

    save_state(state_file, live_products, previous_state, succeeded_stores=succeeded_stores)
    _save_recorded_seeded_stores(digest_state_file, succeeded_stores)
    logger.info("Updated state in %s.", state_file)
    return 0


def main(argv: list[str] | None = None) -> int:
    _configure_stdio_utf8()
    args = parse_args(argv)

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s [%(levelname)s] %(message)s",
    )

    if args.loop <= 0 or args.seed or args.dry_run:
        return _run_once(args)

    logger.info("Starting continuous monitor loop every %d second(s)...", args.loop)
    failure_counts: dict[str, int] = {}
    last_failure_alert: dict[str, float] = {}
    try:
        while True:
            try:
                _run_once(
                    args,
                    failure_counts=failure_counts,
                    last_failure_alert=last_failure_alert,
                )
            except Exception as exc:
                logger.exception("Monitor cycle failed (%s); will retry after sleep.", exc)
            args.digest_now = False
            time.sleep(args.loop)
    except KeyboardInterrupt:
        logger.info("Monitor loop stopped by user.")
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
