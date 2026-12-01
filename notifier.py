"""Telegram alert formatting and rate-limit-safe delivery."""

from __future__ import annotations

from dataclasses import dataclass
import html
import logging
import time

import requests

import config
from scraper import Product

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class AlertEvent:
    """Represents a stock or new-listing alert to be sent."""

    product: Product
    event_type: str  # "IN_STOCK", "RESTOCK", or "OUT_OF_STOCK"
    priority: bool

    @property
    def tag(self) -> str:
        tag_map = {
            "IN_STOCK": "✅ IN STOCK",
            "RESTOCK": "🔄 RESTOCK",
            "OUT_OF_STOCK": "🔴 OUT OF STOCK",
        }
        base_tag = tag_map.get(self.event_type, self.event_type)
        parts = []
        if self.priority:
            parts.append("🔥 PRIORITY")
        parts.append(base_tag)
        parts.append(self.product.store)
        return " | ".join(parts)


def format_stock_level(in_stock: bool, stock_qty: int | None) -> str:
    """Format remaining stock quantity and stock level label."""
    if stock_qty is None:
        return "🟢 In Stock" if in_stock else "🔴 Out of Stock"
    if not in_stock or stock_qty <= 0:
        return "🔴 Out of Stock (0 left)"
    if stock_qty <= 5:
        return f"🟡 Low Stock ({stock_qty} left)"
    if stock_qty <= 20:
        return f"🟢 Medium Stock ({stock_qty} left)"
    return f"🟢 High Stock ({stock_qty} left)"


def _format_rupee(raw_value: str) -> str:
    try:
        num = float(raw_value)
    except (TypeError, ValueError):
        return f"₹{raw_value}" if raw_value else "N/A"
    if num.is_integer():
        return f"₹{int(num)}"
    return f"₹{num:.2f}"


def format_price_line(price: str, mrp: str) -> str:
    """Format selling price and optional MRP discount."""
    price_str = _format_rupee(price)
    if mrp and price and mrp != price:
        try:
            if float(mrp) > float(price):
                return f"{price_str} (MRP {_format_rupee(mrp)})"
        except ValueError:
            pass
    return price_str


def format_telegram_message(alert: AlertEvent) -> str:
    """Render an AlertEvent as an HTML-formatted Telegram message."""
    p = alert.product
    safe_title = html.escape(p.title)
    safe_url = html.escape(p.url)
    price_text = format_price_line(p.price, p.mrp)
    stock_text = format_stock_level(p.in_stock, p.stock_qty)
    return (
        f"<b>{html.escape(alert.tag)}</b>\n"
        f"{safe_title}\n"
        f"💰 Price: {html.escape(price_text)}\n"
        f"📦 Stock: {html.escape(stock_text)}\n"
        f'🔗 <a href="{safe_url}">View on {html.escape(p.store)}</a>'
    )


def format_console_preview(alert: AlertEvent) -> str:
    """Render an AlertEvent as plain text for --dry-run output."""
    p = alert.product
    price_text = format_price_line(p.price, p.mrp)
    stock_text = format_stock_level(p.in_stock, p.stock_qty)
    return (
        f"[{alert.tag}] {p.title}\n"
        f"  ID: {p.product_id} | Price: {price_text} | Stock: {stock_text}\n"
        f"  URL: {p.url}"
    )


class TelegramNotifier:
    """Sends alerts to a Telegram chat while respecting rate limits."""

    def __init__(self, bot_token: str, chat_id: str) -> None:
        self.bot_token = bot_token.strip()
        self.chat_id = chat_id.strip()
        self._endpoint = f"{config.TELEGRAM_API_BASE}{self.bot_token}/sendMessage"
        self._session = requests.Session()

    def send_alert(self, alert: AlertEvent) -> None:
        """Send one alert message with 429 Retry-After and transient error retries."""
        payload = {
            "chat_id": self.chat_id,
            "text": format_telegram_message(alert),
            "parse_mode": "HTML",
            "disable_web_page_preview": False,
        }

        for attempt in range(1, config.TELEGRAM_MAX_RETRIES + 1):
            try:
                resp = self._session.post(
                    self._endpoint,
                    json=payload,
                    timeout=config.REQUEST_TIMEOUT_SECONDS,
                )
            except requests.RequestException as exc:
                wait_s = 2 ** attempt
                logger.warning(
                    "Telegram network error (attempt %d/%d): %s; retrying in %ds",
                    attempt,
                    config.TELEGRAM_MAX_RETRIES,
                    exc,
                    wait_s,
                )
                time.sleep(wait_s)
                continue

            if resp.status_code == 200:
                return

            if resp.status_code == 429:
                retry_after = 5
                try:
                    retry_after = int(
                        resp.json().get("parameters", {}).get("retry_after", 5)
                    )
                except ValueError:
                    pass
                wait_s = retry_after + 1
                logger.warning(
                    "Telegram rate limit hit (429); sleeping %ds before retry", wait_s
                )
                time.sleep(wait_s)
                continue

            if resp.status_code >= 500:
                wait_s = 2 ** attempt
                logger.warning(
                    "Telegram server error %d (attempt %d/%d); retrying in %ds",
                    resp.status_code,
                    attempt,
                    config.TELEGRAM_MAX_RETRIES,
                    wait_s,
                )
                time.sleep(wait_s)
                continue

            raise RuntimeError(
                f"Telegram API error {resp.status_code}: {resp.text}"
            )

        raise RuntimeError(
            f"Failed to send Telegram alert after {config.TELEGRAM_MAX_RETRIES} attempts"
        )

    def send_alerts(self, alerts: list[AlertEvent]) -> int:
        """Send all alerts sequentially with pacing to avoid flood limits."""
        sent = 0
        for idx, alert in enumerate(alerts):
            self.send_alert(alert)
            sent += 1
            if idx < len(alerts) - 1:
                time.sleep(config.TELEGRAM_INTER_MESSAGE_DELAY_SECONDS)
        return sent
