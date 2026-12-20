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
    event_type: str  # "IN_STOCK", "RESTOCK", "PRICE_DROP", or "OUT_OF_STOCK"
    priority: bool
    target: bool = False

    @property
    def tag(self) -> str:
        tag_map = {
            "IN_STOCK": "✅ IN STOCK",
            "RESTOCK": "🔄 RESTOCK",
            "PRICE_DROP": "💸 PRICE DROP",
            "OUT_OF_STOCK": "🔴 OUT OF STOCK",
        }
        base_tag = tag_map.get(self.event_type, self.event_type)
        parts = []
        if self.target:
            parts.append("🎯 TARGET")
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
    lines = [
        f"<b>{html.escape(alert.tag)}</b>",
        safe_title,
        f"💰 Price: {html.escape(price_text)}",
        f"📦 Stock: {html.escape(stock_text)}",
    ]
    if p.condition:
        lines.append(f"🏷️ Condition: {html.escape(p.condition)}")
    lines.append(f'🔗 <a href="{safe_url}">View on {html.escape(p.store)}</a>')
    return "\n".join(lines)


def format_console_preview(alert: AlertEvent) -> str:
    """Render an AlertEvent as plain text for --dry-run output."""
    p = alert.product
    price_text = format_price_line(p.price, p.mrp)
    stock_text = format_stock_level(p.in_stock, p.stock_qty)
    cond_part = f" | Cond: {p.condition}" if p.condition else ""
    return (
        f"[{alert.tag}] {p.title}\n"
        f"  ID: {p.product_id} | Price: {price_text} | Stock: {stock_text}{cond_part}\n"
        f"  URL: {p.url}"
    )


def _format_digest_stock(product: Product) -> str:
    if product.stock_qty is not None and product.stock_qty > 0:
        return f"{product.stock_qty} left"
    return "In Stock"


def format_still_in_stock_digests(
    products: list[Product],
    priority_map: dict[str, bool],
    per_message: int = config.DIGEST_ITEMS_PER_MESSAGE,
    preserve_order: bool = False,
) -> list[str]:
    """Render a 30-minute summary of currently in-stock cars split within Telegram limits."""
    if not products:
        return []

    ordered = (
        list(products)
        if preserve_order
        else sorted(
            products,
            key=lambda p: (not priority_map.get(p.product_id, False), p.store, p.title),
        )
    )
    chunk_size = max(1, per_message)
    chunks = [ordered[i : i + chunk_size] for i in range(0, len(ordered), chunk_size)]
    total = len(ordered)
    total_chunks = len(chunks)

    messages: list[str] = []
    offset = 0
    for idx, chunk in enumerate(chunks, start=1):
        part_suffix = f" ({idx}/{total_chunks})" if total_chunks > 1 else ""
        lines = [f"<b>📦 STILL IN STOCK — {total} Car(s){part_suffix}</b>", ""]
        for num, p in enumerate(chunk, start=offset + 1):
            prio = "🔥 " if priority_map.get(p.product_id, False) else ""
            safe_title = html.escape(p.title)
            safe_url = html.escape(p.url)
            price_text = html.escape(format_price_line(p.price, p.mrp))
            stock_text = html.escape(_format_digest_stock(p))
            store_text = html.escape(p.store)
            lines.append(
                f'{num}. {prio}<a href="{safe_url}">{safe_title}</a> '
                f"— {price_text} ({stock_text}) [{store_text}]"
            )
        offset += len(chunk)
        messages.append("\n".join(lines))
    return messages


def format_search_results(
    query: str,
    matches: list[tuple[Product, bool]],
    per_message: int = 12,
    max_items: int = 20,
) -> list[str]:
    """Render Telegram HTML message(s) for /search and /watch instant checks.

    Each entry in `matches` is `(product, is_at_mrp)`.
    """
    safe_query = html.escape(query)
    if not matches:
        return [
            f"🔎 <b>Search:</b> {safe_query}\n"
            "No live in-stock listings found across enabled stores right now."
        ]

    total = len(matches)
    shown = matches[: max(1, max_items)]
    chunk_size = max(1, per_message)
    chunks = [shown[i : i + chunk_size] for i in range(0, len(shown), chunk_size)]
    total_chunks = len(chunks)

    messages: list[str] = []
    offset = 0
    for idx, chunk in enumerate(chunks, start=1):
        part_suffix = f" ({idx}/{total_chunks})" if total_chunks > 1 else ""
        truncated_note = f" (showing top {len(shown)})" if total > len(shown) and idx == 1 else ""
        lines = [
            f"🔎 <b>Search: {safe_query}</b> — {total} match(es){truncated_note}{part_suffix}",
            "",
        ]
        for num, (p, is_at_mrp) in enumerate(chunk, start=offset + 1):
            mrp_badge = "✅ MRP" if is_at_mrp else "⚠️ Above MRP"
            safe_title = html.escape(p.title)
            safe_url = html.escape(p.url)
            price_text = html.escape(format_price_line(p.price, p.mrp))
            stock_text = html.escape(_format_digest_stock(p))
            store_text = html.escape(p.store)
            cond_suffix = f" • {html.escape(p.condition)}" if p.condition else ""
            lines.append(
                f'{num}. <a href="{safe_url}">{safe_title}</a>\n'
                f"   💰 {price_text} [{mrp_badge}] • {stock_text} • {store_text}{cond_suffix}"
            )
        offset += len(chunk)
        messages.append("\n".join(lines))
    return messages


class TelegramNotifier:
    """Sends alerts to a Telegram chat while respecting rate limits."""

    def __init__(self, bot_token: str, chat_id: str) -> None:
        self.bot_token = bot_token.strip()
        self.chat_id = chat_id.strip()
        self._api_base = f"{config.TELEGRAM_API_BASE}{self.bot_token}"
        self._endpoint = f"{self._api_base}/sendMessage"
        self._session = requests.Session()

    def _post_message(self, text: str, disable_web_page_preview: bool = False) -> None:
        """Post one HTML message with 429 Retry-After and transient error retries."""
        payload = {
            "chat_id": self.chat_id,
            "text": text,
            "parse_mode": "HTML",
            "disable_web_page_preview": disable_web_page_preview,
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

    def send_alert(self, alert: AlertEvent) -> None:
        """Send one alert message with 429 Retry-After and transient error retries."""
        self._post_message(format_telegram_message(alert), disable_web_page_preview=False)

    def send_alerts(self, alerts: list[AlertEvent]) -> int:
        """Send all alerts sequentially with pacing to avoid flood limits."""
        sent = 0
        for idx, alert in enumerate(alerts):
            self.send_alert(alert)
            sent += 1
            if idx < len(alerts) - 1:
                time.sleep(config.TELEGRAM_INTER_MESSAGE_DELAY_SECONDS)
        return sent

    def register_commands(self, commands: list[dict[str, str]]) -> None:
        """Register bot slash commands in Telegram's autocomplete menu."""
        try:
            self._session.post(
                f"{self._api_base}/setMyCommands",
                json={"commands": commands},
                timeout=min(10, config.REQUEST_TIMEOUT_SECONDS),
            )
        except Exception as exc:
            logger.debug("Failed to register Telegram bot commands: %s", exc)

    def get_chat_commands(
        self, offset: int | None = None
    ) -> tuple[list[str], int | None]:
        """Poll recent slash commands sent by the authorized Telegram chat."""
        params: dict[str, str | int] = {
            "timeout": 0,
            "allowed_updates": '["message"]',
        }
        if offset is not None:
            params["offset"] = offset
        try:
            resp = self._session.get(
                f"{self._api_base}/getUpdates",
                params=params,
                timeout=min(10, config.REQUEST_TIMEOUT_SECONDS),
            )
            if resp.status_code != 200:
                logger.debug("Telegram getUpdates HTTP %d", resp.status_code)
                return [], offset
            payload = resp.json()
        except Exception as exc:
            logger.debug("Telegram getUpdates error: %s", exc)
            return [], offset

        results = payload.get("result") if isinstance(payload, dict) else None
        if not isinstance(results, list):
            return [], offset

        commands: list[str] = []
        next_offset = offset
        for upd in results:
            if not isinstance(upd, dict):
                continue
            upd_id = upd.get("update_id")
            if isinstance(upd_id, int):
                next_offset = upd_id + 1
            msg = upd.get("message")
            if not isinstance(msg, dict):
                continue
            sender_chat_id = str((msg.get("chat") or {}).get("id") or "")
            if sender_chat_id != self.chat_id:
                continue
            text = str(msg.get("text") or "").strip()
            if text.startswith("/"):
                commands.append(text)

        return commands, next_offset

    def send_html_messages(
        self,
        messages: list[str],
        disable_web_page_preview: bool = True,
    ) -> int:
        """Send preformatted HTML messages sequentially with pacing."""
        sent = 0
        for idx, msg in enumerate(messages):
            self._post_message(msg, disable_web_page_preview=disable_web_page_preview)
            sent += 1
            if idx < len(messages) - 1:
                time.sleep(config.TELEGRAM_INTER_MESSAGE_DELAY_SECONDS)
        return sent

    def register_commands(self, commands: list[dict[str, str]]) -> None:
        """Register bot slash commands in Telegram's autocomplete menu."""
        try:
            self._session.post(
                f"{self._api_base}/setMyCommands",
                json={"commands": commands},
                timeout=min(10, config.REQUEST_TIMEOUT_SECONDS),
            )
        except Exception as exc:
            logger.debug("Failed to register Telegram bot commands: %s", exc)

    def get_chat_commands(
        self, offset: int | None = None
    ) -> tuple[list[str], int | None]:
        """Poll recent slash commands sent by the authorized Telegram chat."""
        params: dict[str, str | int] = {
            "timeout": 0,
            "allowed_updates": '["message"]',
        }
        if offset is not None:
            params["offset"] = offset
        try:
            resp = self._session.get(
                f"{self._api_base}/getUpdates",
                params=params,
                timeout=min(10, config.REQUEST_TIMEOUT_SECONDS),
            )
            if resp.status_code != 200:
                logger.debug("Telegram getUpdates HTTP %d", resp.status_code)
                return [], offset
            payload = resp.json()
        except Exception as exc:
            logger.debug("Telegram getUpdates error: %s", exc)
            return [], offset

        results = payload.get("result") if isinstance(payload, dict) else None
        if not isinstance(results, list):
            return [], offset

        commands: list[str] = []
        next_offset = offset
        for upd in results:
            if not isinstance(upd, dict):
                continue
            upd_id = upd.get("update_id")
            if isinstance(upd_id, int):
                next_offset = upd_id + 1
            msg = upd.get("message")
            if not isinstance(msg, dict):
                continue
            sender_chat_id = str((msg.get("chat") or {}).get("id") or "")
            if sender_chat_id != self.chat_id:
                continue
            text = str(msg.get("text") or "").strip()
            if text.startswith("/"):
                commands.append(text)

        return commands, next_offset
