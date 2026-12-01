"""Main entry point for the FirstCry Hot Wheels stock & new-listing monitor."""

from __future__ import annotations

import argparse
import json
import logging
import os
from pathlib import Path
import re
import sys
from typing import Any

from dotenv import load_dotenv

import config
from notifier import AlertEvent, TelegramNotifier, format_console_preview
from scraper import Product, fetch_all_products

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
_PRIORITY_PATTERN = _compile_keyword_pattern(config.PRIORITY_KEYWORDS)


def is_excluded(title: str) -> bool:
    """Return True if the product title matches any hard-exclude keyword."""
    return bool(_EXCLUDE_PATTERN.search(title))


def is_allowed_car(title: str) -> bool:
    """Return True if the product title matches a known car brand or licensed model."""
    return bool(_ALLOWED_CAR_PATTERN.search(title))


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
    merged: dict[str, dict[str, Any]] = {}
    for pid, entry in previous_state.items():
        if not isinstance(entry, dict):
            continue
        copied = dict(entry)
        if (
            succeeded_stores
            and pid not in products
            and _infer_store_from_state(pid, copied) in succeeded_stores
            and copied.get("in_stock")
        ):
            copied["in_stock"] = False
        merged[pid] = copied

    for pid, product in products.items():
        merged[pid] = product.to_state_dict()

    with state_file.open("w", encoding="utf-8") as fh:
        json.dump(merged, fh, indent=2, ensure_ascii=False, sort_keys=True)
        fh.write("\n")


_EVENT_ORDER = {"IN_STOCK": 0, "RESTOCK": 1, "OUT_OF_STOCK": 2}


def evaluate_alerts(
    live_products: dict[str, Product],
    previous_state: dict[str, dict[str, Any]],
) -> tuple[list[AlertEvent], int, int]:
    """Compare live products against previous state and build AlertEvents."""
    alerts: list[AlertEvent] = []
    excluded_count = 0
    passed_count = 0

    for pid in sorted(live_products.keys()):
        product = live_products[pid]
        if is_excluded(product.title):
            excluded_count += 1
            continue
        if config.REQUIRE_CAR_BRAND and not is_allowed_car(product.title):
            excluded_count += 1
            continue
        passed_count += 1

        priority = is_priority(product.title)
        prev = previous_state.get(pid)
        if prev is None:
            event_type = "IN_STOCK" if product.in_stock else "OUT_OF_STOCK"
            alerts.append(
                AlertEvent(product=product, event_type=event_type, priority=priority)
            )
        else:
            was_in_stock = bool(prev.get("in_stock", False))
            if not was_in_stock and product.in_stock:
                alerts.append(
                    AlertEvent(product=product, event_type="RESTOCK", priority=priority)
                )
            elif was_in_stock and not product.in_stock:
                alerts.append(
                    AlertEvent(product=product, event_type="OUT_OF_STOCK", priority=priority)
                )

    # Deliver priority alerts first, then in-stock/restock before out-of-stock.
    alerts.sort(
        key=lambda a: (not a.priority, _EVENT_ORDER.get(a.event_type, 9), a.product.title)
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
        "--state-file",
        type=Path,
        default=config.STATE_FILE,
        help="Path to JSON state file (defaults to data/seen_products.json).",
    )
    parser.add_argument(
        "--verbose",
        action="store_true",
        help="Enable debug logging.",
    )
    return parser.parse_args(argv)


_CANONICAL_STORES = {
    "firstcry": "FirstCry",
    "blinkit": "Blinkit",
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


def main(argv: list[str] | None = None) -> int:
    _configure_stdio_utf8()
    args = parse_args(argv)

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s [%(levelname)s] %(message)s",
    )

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

    target_stores = _resolve_target_stores(args.stores)
    state_file: Path = args.state_file
    state_exists = state_file.exists()
    previous_state = load_state(state_file)

    logger.info(
        "Fetching Hot Wheels listings across %s (pcode=%s, lat=%s, lon=%s)...",
        ", ".join(target_stores),
        pincode,
        lat,
        lon,
    )
    live_products, succeeded_stores = fetch_all_products(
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

    if not succeeded_stores:
        logger.warning("All configured store fetches failed; skipping state update.")
        return 1

    # Explicit --seed or automatic first-run seeding (for real runs)
    if args.seed or (not state_exists and not args.dry_run):
        reason = "--seed flag" if args.seed else "first run (state file missing)"
        alerts, passed_count, excluded_count = evaluate_alerts(live_products, {})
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
            logger.info("Seeded %d products into %s without sending alerts.", len(live_products), state_file)
        return 0

    known_stores = _seeded_stores(previous_state)
    new_stores = sorted(s for s in succeeded_stores if s not in known_stores)

    if new_stores and not args.dry_run:
        logger.info(
            "First run for store(s) %s; seeding their listings silently without Telegram spam.",
            ", ".join(new_stores),
        )
        monitored_products = {
            pid: p for pid, p in live_products.items() if p.store in known_stores
        }
    else:
        monitored_products = live_products

    alerts, passed_count, excluded_count = evaluate_alerts(monitored_products, previous_state)
    priority_count = sum(1 for a in alerts if a.priority)
    logger.info(
        "Filter summary: %d passed (%d excluded). Alerts triggered: %d (%d priority).",
        passed_count,
        excluded_count,
        len(alerts),
        priority_count,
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
        logger.info("[DRY RUN] State file was NOT modified and no Telegram messages were sent.")
        return 0

    if alerts:
        if not bot_token or not chat_id:
            logger.error(
                "TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID must be set to send %d alert(s).",
                len(alerts),
            )
            return 1
        notifier = TelegramNotifier(bot_token=bot_token, chat_id=chat_id)
        sent = notifier.send_alerts(alerts)
        logger.info("Sent %d Telegram alert(s).", sent)

    save_state(state_file, live_products, previous_state, succeeded_stores=succeeded_stores)
    logger.info("Updated state in %s.", state_file)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
