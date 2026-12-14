"""Unit tests for FirstCry/Blinkit scrapers, deliverability filtering, and monitor state."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import MagicMock, patch

import config
import monitor
from notifier import (
    AlertEvent,
    TelegramNotifier,
    format_still_in_stock_digests,
    format_telegram_message,
)
import scraper


def _make_product(
    pid: str,
    title: str = "Hot Wheels Porsche 911 GT3",
    in_stock: bool = True,
    stock_qty: int | None = 5,
    store: str = "FirstCry",
) -> scraper.Product:
    return scraper.Product(
        product_id=pid,
        title=title,
        brand="Hot Wheels",
        price="179",
        mrp="179",
        url=f"https://example.com/{pid}",
        in_stock=in_stock,
        stock_qty=stock_qty,
        store=store,
    )


class FirstCryDeliveryFilterTests(unittest.TestCase):
    def test_drops_undeliverable_in_stock_items_for_pincode(self) -> None:
        session = MagicMock()
        resp = MagicMock()
        resp.json.return_value = {
            "Result": {
                "IsServicable": 12,
                "groupserviceability": {
                    "101": 1,
                    "102": 0,
                },
            }
        }
        session.post.return_value = resp

        products = {
            "101": _make_product("101", in_stock=True),
            "102": _make_product("102", in_stock=True),
            "103": _make_product("103", in_stock=False, stock_qty=0),
        }

        filtered = scraper._filter_firstcry_deliverable(session, products, "700152")
        self.assertEqual(set(filtered.keys()), {"101", "103"})
        session.post.assert_called_once()

    def test_skips_delivery_check_when_pincode_is_zero(self) -> None:
        session = MagicMock()
        products = {"101": _make_product("101", in_stock=True)}
        filtered = scraper._filter_firstcry_deliverable(session, products, "0")
        self.assertEqual(filtered, products)
        session.post.assert_not_called()

    def test_keeps_items_if_delivery_api_errors(self) -> None:
        session = MagicMock()
        session.post.side_effect = RuntimeError("timeout")
        products = {"101": _make_product("101", in_stock=True)}
        filtered = scraper._filter_firstcry_deliverable(session, products, "700152")
        self.assertEqual(filtered, products)

    @patch("scraper._filter_firstcry_deliverable")
    @patch("scraper._fetch_firstcry_pass")
    @patch("scraper._create_http_session")
    def test_fetch_firstcry_products_supplements_with_pcode_zero(
        self,
        mock_session_factory: MagicMock,
        mock_fetch_pass: MagicMock,
        mock_filter_deliv: MagicMock,
    ) -> None:
        session = MagicMock()
        session.headers = {}
        mock_session_factory.return_value = session
        p_700 = _make_product("101", "Hot Wheels 96 Chevrolet Impala SS", in_stock=True)
        p_0 = _make_product("102", "Hot Wheels Batmobile Purple", in_stock=True)
        mock_fetch_pass.side_effect = [
            {"101": p_700},
            {"101": p_700},
            {"102": p_0},
        ]
        mock_filter_deliv.side_effect = lambda _s, prods, _p: prods

        result = scraper.fetch_firstcry_products("700152")
        self.assertEqual(set(result.keys()), {"101", "102"})
        pcodes_queried = [call.kwargs["normalized_pcode"] for call in mock_fetch_pass.call_args_list]
        self.assertEqual(pcodes_queried, ["700152", "700152", "0"])
        session.cookies.set.assert_called_once_with(
            "globalPincode", "700152", domain=".firstcry.com", path="/"
        )


class BlinkitScraperTests(unittest.TestCase):
    def test_parse_blinkit_payload_filters_to_hot_wheels(self) -> None:
        payload = {
            "response": {
                "snippets": [
                    {
                        "data": {
                            "product_id": "1413904",
                            "name": {"text": "Hot Wheels '85 Honda City Turbo II Die Cast Car"},
                            "brand_name": {"text": "Hot Wheels"},
                            "inventory": 3,
                            "is_sold_out": False,
                            "product_state": "available",
                            "normal_price": {"text": "₹179"},
                            "mrp": {"text": "₹179"},
                        }
                    },
                    {
                        "data": {
                            "product_id": "999999",
                            "name": {"text": "Uno Card Game"},
                            "brand_name": {"text": "Mattel"},
                            "inventory": 5,
                            "is_sold_out": False,
                            "product_state": "available",
                            "normal_price": {"text": "₹150"},
                        }
                    },
                ],
                "pagination": {"next_url": "/v1/layout/search?offset=12"},
            }
        }
        products, next_url = scraper.parse_blinkit_payload(payload)
        self.assertEqual(list(products.keys()), ["blinkit:1413904"])
        p = products["blinkit:1413904"]
        self.assertTrue(p.in_stock)
        self.assertEqual(p.stock_qty, 3)
        self.assertEqual(p.store, "Blinkit")
        self.assertEqual(next_url, "/v1/layout/search?offset=12")

    @patch("scraper._create_http_session")
    def test_fetch_blinkit_products_applies_proxy_and_403_message(
        self, mock_session_factory: MagicMock
    ) -> None:
        session = MagicMock()
        session.headers = {}
        session.proxies = {}
        resp = MagicMock()
        resp.status_code = 403
        session.post.return_value = resp
        mock_session_factory.return_value = session

        with self.assertRaises(RuntimeError) as ctx:
            scraper.fetch_blinkit_products("22.4676", "88.4260", proxy=None)
        self.assertIn("BLINKIT_PROXY", str(ctx.exception))

        resp.status_code = 200
        resp.json.return_value = {"response": {"snippets": []}}
        scraper.fetch_blinkit_products(
            "22.4676", "88.4260", proxy="http://127.0.0.1:8080"
        )
        self.assertEqual(
            session.proxies,
            {"http": "http://127.0.0.1:8080", "https": "http://127.0.0.1:8080"},
        )


class MonitorStateAndCliTests(unittest.TestCase):
    def test_save_state_marks_absent_succeeded_store_items_out_of_stock(self) -> None:
        with TemporaryDirectory() as tmpdir:
            state_path = Path(tmpdir) / "state.json"
            previous = {
                "blinkit:1413904": {
                    "title": "Hot Wheels Honda City",
                    "price": "179",
                    "mrp": "179",
                    "url": "https://blinkit.com/prn/x/prid/1413904",
                    "in_stock": True,
                    "store": "Blinkit",
                },
                "101": {
                    "title": "Hot Wheels Porsche",
                    "price": "179",
                    "mrp": "179",
                    "url": "https://firstcry.com/101",
                    "in_stock": True,
                },
            }
            live = {"101": _make_product("101", in_stock=True)}
            monitor.save_state(
                state_path,
                live,
                previous,
                succeeded_stores={"FirstCry", "Blinkit"},
            )
            saved = json.loads(state_path.read_text(encoding="utf-8"))
            self.assertFalse(saved["blinkit:1413904"]["in_stock"])
            self.assertTrue(saved["101"]["in_stock"])

    def test_resolve_target_stores_and_enabled_stores(self) -> None:
        self.assertEqual(config.ENABLED_STORES, ("FirstCry", "Blinkit"))
        self.assertEqual(monitor._resolve_target_stores(""), ("FirstCry", "Blinkit"))
        self.assertEqual(monitor._resolve_target_stores("blinkit"), ("Blinkit",))
        with self.assertRaises(ValueError):
            monitor._resolve_target_stores("unknownstore")

    def test_exclude_and_priority_filters(self) -> None:
        self.assertTrue(monitor.is_excluded("Hot Wheels Color Shifters Splash Track Set"))
        self.assertFalse(monitor.is_excluded("Hot Wheels Circle Tracker"))
        self.assertFalse(monitor.is_excluded("Hot Wheels Car Culture Track Day Porsche 964"))
        self.assertTrue(monitor.is_priority("Hot Wheels '85 Honda City Turbo II"))

    def test_car_brand_filter_drops_fantasy_cars_and_allows_assortments(self) -> None:
        products = {
            "1": _make_product("1", "Hot Wheels Sandivore Die Cast Toy Car - Blue"),
            "2": _make_product("2", "HOT WHEELS LET'S RACE Die Cast Toy Cars Pack of 5"),
            "3": _make_product("3", "Hot Wheels Mini JCW Electric Die Cast Toy Car"),
            "4": _make_product("4", "Hot Wheels Dino 206 GT (150/250) Die Cast Toy Car"),
            "5": _make_product("5", "Hot Wheels Mcmurtry Spirling Die Cast Car #25/250"),
            "6": _make_product("6", "Hot Wheels Custom '66 Toronado Die Cast Car"),
            "7": _make_product("7", "Hot Wheels Tooned Volkswagen Golf Mk1 Die Cast Car"),
            "8": _make_product("8", "Hot Wheels Tooned Bone Shaker Die Cast Car"),
            "9": _make_product("9", "Hot Wheels Radford Type 62-2 Roadster"),
            "10": _make_product("10", "Hot Wheels Classic Tv Series The Batman Batmobile"),
            "11": _make_product("11", "Hot Wheels Combat Jet Skystriker Toy - Silver"),
            "12": _make_product("12", "Hot Wheels Premium Fast & Furious Bundle of 5"),
            "13": _make_product("13", "K.I.T.T. Super Pursuit Mode"),
            "14": _make_product("14", "Hot Wheels Party Wagon Die-Cast Toy Car - Yellow"),
            "15": _make_product("15", "Hot Wheels Pizza Planet Truck Toy Car - Grey"),
            "16": _make_product("16", "Hot Wheels 1:64 Scale Toy Car (Colour & Designs may vary, Multicolour)", store="Blinkit"),
            "17": _make_product("17", "Hot Wheels SF90 Stradale Die Cast Car"),
            "18": _make_product("18", "Hot Wheels Color Shifters Splash Track Set Science Lab", store="Blinkit"),
        }
        alerts, passed, excluded = monitor.evaluate_alerts(products, {})
        self.assertEqual(passed, 14)
        self.assertEqual(excluded, 4)
        self.assertEqual(
            {a.product.product_id for a in alerts},
            {"2", "3", "4", "5", "6", "7", "9", "10", "12", "13", "14", "15", "16", "17"},
        )

    def test_blinkit_payload_handles_omitted_inventory_and_coming_soon(self) -> None:
        payload = {
            "response": {
                "snippets": [
                    {
                        "data": {
                            "product_id": "111",
                            "name": {"text": "Hot Wheels 1:64 Scale Toy Car"},
                            "brand_name": {"text": "Hot Wheels"},
                            "is_sold_out": False,
                            "product_state": "available",
                            "normal_price": {"text": "₹179"},
                        }
                    },
                    {
                        "data": {
                            "product_id": "222",
                            "name": {"text": "Hot Wheels 5-Pack"},
                            "brand_name": {"text": "Hot Wheels"},
                            "inventory": 0,
                            "is_sold_out": False,
                            "product_state": "coming_soon",
                            "normal_price": {"text": "₹899"},
                        }
                    },
                ]
            }
        }
        products, _ = scraper.parse_blinkit_payload(payload)
        self.assertTrue(products["blinkit:111"].in_stock)
        self.assertIsNone(products["blinkit:111"].stock_qty)
        self.assertFalse(products["blinkit:222"].in_stock)

    def test_blinkit_never_silently_swallowed_when_unseeded(self) -> None:
        live = {
            "blinkit:444563": _make_product(
                "blinkit:444563",
                "Hot Wheels 1:64 Scale Toy Car (Colour & Designs may vary, Multicolour)",
                store="Blinkit",
            )
        }
        self.assertFalse(monitor._should_silently_seed_new_store("Blinkit", live))

    def test_save_digest_timestamp_preserves_seeded_stores(self) -> None:
        with TemporaryDirectory() as tmpdir:
            digest_file = Path(tmpdir) / "digest.json"
            monitor._save_recorded_seeded_stores(digest_file, {"FirstCry", "Blinkit"})
            now = datetime(2026, 12, 6, 9, 30, tzinfo=timezone.utc)
            monitor.save_digest_timestamp(digest_file, now=now)
            self.assertEqual(
                monitor._load_recorded_seeded_stores(digest_file),
                {"FirstCry", "Blinkit"},
            )
            self.assertFalse(monitor.is_digest_due(digest_file, 30, now=now))

    def test_telegram_message_format(self) -> None:
        alert = AlertEvent(
            product=_make_product("blinkit:1", "Hot Wheels '85 Honda City", store="Blinkit"),
            event_type="IN_STOCK",
            priority=True,
        )
        msg = format_telegram_message(alert)
        self.assertIn("🔥 PRIORITY | ✅ IN STOCK | Blinkit", msg)
        self.assertIn("View on Blinkit", msg)

    def test_digest_formatting_and_chunking(self) -> None:
        products = [
            _make_product("1", "Hot Wheels Ferrari F40", stock_qty=4),
            _make_product("2", "Hot Wheels Batman 5-Pack", stock_qty=2),
            _make_product("3", "Hot Wheels Porsche 911 GT3", stock_qty=10),
        ]
        prio_map = {"1": True, "2": False, "3": True}
        msgs = format_still_in_stock_digests(products, prio_map, per_message=2)
        self.assertEqual(len(msgs), 2)
        self.assertIn("📦 STILL IN STOCK — 3 Car(s) (1/2)", msgs[0])
        self.assertIn("1. 🔥", msgs[0])
        self.assertIn("Hot Wheels Ferrari F40", msgs[0])
        self.assertIn("📦 STILL IN STOCK — 3 Car(s) (2/2)", msgs[1])
        self.assertIn("3. <a href=", msgs[1])

    def test_digest_due_logic_and_state_file_pairing(self) -> None:
        self.assertEqual(
            monitor.resolve_digest_state_file(config.STATE_FILE),
            config.DIGEST_STATE_FILE,
        )
        custom = Path("data/blinkit_seen.json")
        self.assertEqual(
            monitor.resolve_digest_state_file(custom),
            Path("data/blinkit_seen_digest.json"),
        )

        with TemporaryDirectory() as tmpdir:
            digest_file = Path(tmpdir) / "digest.json"
            now = datetime(2026, 12, 1, 15, 30, tzinfo=timezone.utc)
            self.assertTrue(monitor.is_digest_due(digest_file, 30, now=now))
            self.assertFalse(monitor.is_digest_due(digest_file, 0, now=now))

            monitor.save_digest_timestamp(digest_file, now=now)
            self.assertFalse(
                monitor.is_digest_due(digest_file, 30, now=now + timedelta(minutes=15))
            )
            self.assertTrue(
                monitor.is_digest_due(
                    digest_file, 30, now=now + timedelta(minutes=29, seconds=10)
                )
            )
            self.assertTrue(
                monitor.is_digest_due(
                    digest_file, 30, now=now + timedelta(minutes=5), force=True
                )
            )

    @patch("notifier.requests.Session.post")
    def test_send_html_messages_posts_with_preview_disabled(
        self, mock_post: MagicMock
    ) -> None:
        resp = MagicMock()
        resp.status_code = 200
        mock_post.return_value = resp

        notifier = TelegramNotifier("tok", "chat")
        sent = notifier.send_html_messages(["<b>Hi</b>"], disable_web_page_preview=True)
        self.assertEqual(sent, 1)
        payload = mock_post.call_args.kwargs["json"]
        self.assertTrue(payload["disable_web_page_preview"])
        self.assertEqual(payload["text"], "<b>Hi</b>")

    @patch("monitor.time.sleep")
    @patch("monitor._run_once")
    def test_loop_mode_retries_after_error_and_stops_on_interrupt(
        self, mock_run_once: MagicMock, mock_sleep: MagicMock
    ) -> None:
        mock_run_once.side_effect = [RuntimeError("net"), 0]
        mock_sleep.side_effect = [None, KeyboardInterrupt()]

        rc = monitor.main(["--loop", "60", "--digest-now"])
        self.assertEqual(rc, 0)
        self.assertEqual(mock_run_once.call_count, 2)
        first_call_args = mock_run_once.call_args_list[0].args[0]
        self.assertFalse(first_call_args.digest_now)
        mock_sleep.assert_called_with(60)

    def test_collector_series_and_firstcry_typo_pass_filters(self) -> None:
        self.assertTrue(
            monitor.passes_product_filters(
                _make_product(
                    "23973354",
                    "Hot Wheels Pantone 2304 Custom Personnalise 69 Volkswahen Squareback Die-cast Free Wheel Toy Car - Light ,green",
                )
            )
        )
        self.assertTrue(
            monitor.passes_product_filters(
                _make_product(
                    "22912945",
                    "Hot Wheels Premium Legends Tour Vehcile Die Cast Free Wheel Car Pack Of 2  - White",
                )
            )
        )
        self.assertFalse(
            monitor.passes_product_filters(
                _make_product("999", "Hot Wheels Pantone Monster Truck")
            )
        )

    @patch("monitor.TelegramNotifier")
    @patch("monitor.fetch_all_products_with_errors")
    @patch("monitor.time.monotonic", return_value=120.0)
    def test_store_failure_alert_fires_when_uptime_under_one_hour(
        self,
        _mock_mono: MagicMock,
        mock_fetch: MagicMock,
        mock_notifier_cls: MagicMock,
    ) -> None:
        with TemporaryDirectory() as tmpdir:
            state_path = Path(tmpdir) / "state.json"
            state_path.write_text("{}", encoding="utf-8")
            args = monitor.parse_args(["--state-file", str(state_path)])
            mock_fetch.return_value = ({}, set(), {"Blinkit": "403"})
            failure_counts: dict[str, int] = {}
            last_failure_alert: dict[str, float] = {}

            with patch.dict(
                "os.environ",
                {"TELEGRAM_BOT_TOKEN": "tok", "TELEGRAM_CHAT_ID": "chat"},
                clear=False,
            ):
                for _ in range(3):
                    monitor._run_once(
                        args,
                        failure_counts=failure_counts,
                        last_failure_alert=last_failure_alert,
                    )

            mock_notifier_cls.return_value.send_html_messages.assert_called_once()
            self.assertEqual(last_failure_alert["Blinkit"], 120.0)


if __name__ == "__main__":
    unittest.main()
