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
    format_search_results,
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

    @patch("scraper._post_blinkit_via_curl", return_value=None)
    @patch("scraper._create_http_session")
    def test_fetch_blinkit_products_applies_proxy_and_403_message(
        self,
        mock_session_factory: MagicMock,
        _mock_curl: MagicMock,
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
        self.assertEqual(
            config.ENABLED_STORES,
            ("FirstCry", "Blinkit", "Karz and Dolls", "Redliner", "Circle", "Flipkart"),
        )
        self.assertEqual(monitor._resolve_target_stores(""), config.ENABLED_STORES)
        self.assertEqual(monitor._resolve_target_stores("blinkit"), ("Blinkit",))
        self.assertEqual(
            monitor._resolve_target_stores("knd,redliner,circlestore,flipkart"),
            ("Karz and Dolls", "Redliner", "Circle", "Flipkart"),
        )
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
        self.assertEqual(config.STILL_IN_STOCK_DIGEST_INTERVAL_MINUTES, 0)
        self.assertEqual(monitor.parse_args([]).digest_interval, 0)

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

    def test_digest_only_triggers_when_stock_changed(self) -> None:
        with TemporaryDirectory() as tmpdir:
            digest_file = Path(tmpdir) / "digest.json"
            p1 = [_make_product("1", "Hot Wheels Porsche 911")]
            sig1 = monitor.compute_in_stock_signature(p1)
            monitor.save_digest_timestamp(digest_file, stock_hash=sig1)

            # No alerts and identical in-stock set -> should NOT trigger digest.
            self.assertFalse(
                monitor.has_stock_changed_since_digest(digest_file, p1, [])
            )

            # If a stock alert fired earlier while digest wasn't due, pending flag persists.
            monitor.mark_digest_stock_changed(digest_file)
            self.assertTrue(
                monitor.has_stock_changed_since_digest(digest_file, p1, [])
            )

            # Saving digest timestamp clears pending flag; different stock set also triggers.
            monitor.save_digest_timestamp(digest_file, stock_hash=sig1)
            p2 = [_make_product("1", "Hot Wheels Porsche 911"), _make_product("2", "Hot Wheels Civic")]
            self.assertTrue(
                monitor.has_stock_changed_since_digest(digest_file, p2, [])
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


class NewStoresAndMrpFilterTests(unittest.TestCase):
    def test_parse_karzanddolls_html_handles_nbsp_slug_and_discounts(self) -> None:
        payload = {
            "props": {
                "pageProps": {
                    "products": [
                        {
                            "id": 101,
                            "pid": "BwL6916N4q",
                            "pro_name": "KOOL KOMBI HOT WHEELS 80TH ANNIVERSARY",
                            "product_sname": "HOT WHEELS PREMIUM POP CULTURE 2025",
                            "slug": "kool\xa0kombi\xa080th",
                            "act_price": 549,
                            "dis_price": 514,
                            "in_stock": 1,
                        },
                        {
                            "id": 102,
                            "pid": "Out1",
                            "pro_name": "PORSCHE 911 GT3",
                            "product_sname": "HOT WHEELS MAINLINES",
                            "slug": "porsche-911-gt3",
                            "act_price": 179,
                            "dis_price": 167,
                            "in_stock": 0,
                        },
                    ]
                }
            }
        }
        page_html = f'<html><script id="__NEXT_DATA__" type="application/json">{json.dumps(payload)}</script></html>'
        products = scraper.parse_karzanddolls_html(page_html, "/hot-wheels/pop-culture")
        self.assertEqual(set(products.keys()), {"karzanddolls:BwL6916N4q", "karzanddolls:Out1"})
        p1 = products["karzanddolls:BwL6916N4q"]
        self.assertEqual(p1.price, "514")
        self.assertEqual(p1.mrp, "549")
        self.assertTrue(p1.in_stock)
        self.assertIn("%C2%A0", p1.url)
        self.assertFalse(products["karzanddolls:Out1"].in_stock)

    def test_parse_redliner_html_extracts_price_stock_and_pages(self) -> None:
        page_html = """
        <div>Page 1 of 4</div>
        <a href="https://redliner.in/listing/8764/hot-wheels-porsche-911" class="listing-card">
          <div class="listing-body">
            <span class="listing-category">Hotwheels Mainline</span>
            <h4 class="listing-title">Hot Wheels Porsche 911 GT3</h4>
            <div class="listing-stock-subtle"><span>5 left</span></div>
            <p class="listing-price">Rs.179 MRP + Rs.150 Flat Shipping</p>
          </div>
        </a>
        <a href="https://redliner.in/listing/9999/hot-wheels-supra" class="listing-card">
          <div class="listing-body">
            <span class="listing-category">Hotwheels Silver series</span>
            <h4 class="listing-title">Hot Wheels Toyota Supra</h4>
            <div class="listing-stock-subtle"><span>0 left</span></div>
            <p class="listing-price">SOLD OUT</p>
          </div>
        </a>
        """
        products, total_pages = scraper.parse_redliner_html(page_html)
        self.assertEqual(total_pages, 4)
        p1 = products["redliner:8764"]
        self.assertEqual(p1.price, "179")
        self.assertEqual(p1.stock_qty, 5)
        self.assertEqual(p1.series, "Hotwheels Mainline")
        self.assertTrue(p1.in_stock)
        self.assertFalse(products["redliner:9999"].in_stock)

    def test_parse_circle_payload_extracts_series_bundle_and_condition(self) -> None:
        items = [
            {
                "id": "uuid-1",
                "name": "Hot Wheels Datsun 240Z Die-Cast Car",
                "price": 159,
                "original_price": 179,
                "condition": "lightly-used",
                "product_status": "Active",
                "product_display": "Y",
                "product_url_key": "hot-wheels-datsun-240z",
                "attributes": {"hw_series": ["Mainline"]},
                "specifications": [{"key": "series", "value": "Mainline"}],
                "dynamic_data": {"included": {"whats_included": ["Single Car Included"]}},
            },
            {
                "id": "uuid-2",
                "name": "Hot Wheels Set of 2 Die-Cast Cars",
                "price": 350,
                "original_price": 358,
                "condition": "brand-new",
                "product_status": "Active",
                "product_display": "Y",
                "product_url_key": "hw-set-2",
                "attributes": {"hw_series": ["Mainline"]},
                "dynamic_data": {
                    "included": {
                        "whats_included": ["Multiple Cars Included"],
                        "how_many_cars_are_included": 2,
                        "which_cars_are_included": "Porsche 911 GT3, Honda Civic",
                    }
                },
            },
        ]
        products = scraper.parse_circle_payload(items)
        self.assertEqual(products["circle:uuid-1"].condition, "lightly-used")
        self.assertEqual(products["circle:uuid-1"].pack_count, 1)
        self.assertEqual(products["circle:uuid-2"].pack_count, 2)
        self.assertEqual(
            products["circle:uuid-2"].included_models,
            "Porsche 911 GT3, Honda Civic",
        )

    def test_tier_aware_mrp_and_bundle_filters(self) -> None:
        cases = [
            # Mainline at 180 and discounted 167 -> pass
            (scraper.Product("1", "Hot Wheels Porsche 911", "HW", "180", "179", "u", True, 1, "Redliner", "Hotwheels Mainline"), True),
            (scraper.Product("2", "Hot Wheels Honda Civic", "HW", "167", "179", "u", True, 1, "Karz and Dolls", "mainlines"), True),
            # Fake MRP / scalped mainline on Flipkart & Redliner -> reject
            (scraper.Product("3", "Hot Wheels McLaren Elva Surfs Up", "HW", "296", "299", "u", True, None, "Flipkart"), False),
            (scraper.Product("4", "Hot Wheels Honda", "HW", "300", "300", "u", True, 1, "Redliner", "Hotwheels Mainline"), False),
            # Silver series at 300 -> pass, 350 -> reject
            (scraper.Product("5", "Hot Wheels Neon Speeders Nissan GT-R", "HW", "300", "299", "u", True, 1, "Redliner", "Hotwheels Silver series"), True),
            (scraper.Product("6", "Hot Wheels Silver Series Porsche", "HW", "350", "299", "u", True, 1, "Circle", "Silver Series"), False),
            # Premium at 550 & discounted 399 -> pass; F1 Premium at 799 -> pass; scalped 1000 -> reject
            (scraper.Product("7", "Hot Wheels Boulevard Mazda 323 GTR", "HW", "550", "549", "u", True, 1, "Redliner", "Hotwheels Premium"), True),
            (scraper.Product("8", "Hot Wheels Pop Culture Honda Civic", "HW", "399", "549", "u", True, 1, "Karz and Dolls", "pop culture"), True),
            (scraper.Product("9", "Aston Martin Aramco Formula One Team", "HW", "799", "799", "u", True, 1, "Karz and Dolls", "HOT WHEELS FORMULA 1 TEAM PREMIUM 2025"), True),
            (scraper.Product("10", "Hot Wheels Boulevard BMW M3 GTR", "HW", "1750", "549", "u", True, 1, "Circle", "Premium"), False),
            # Team Transport at 1399/1400 -> pass
            (scraper.Product("11", "07 Honda Civic Type R Kousoku Hauler", "HW", "1299", "1399", "u", True, 1, "Karz and Dolls", "TEAM TRANSPORT"), True),
            # Packs & Bundles
            (scraper.Product("12", "HOT WHEELS Ferrari Die-Cast Toy Cars (Pack of 5)", "HW", "854", "899", "u", True, None, "Flipkart"), True),
            (scraper.Product("13", "HOT WHEELS Formula-1 Die-Cast Race Toy Car (Pack of 10)", "HW", "1881", "1999", "u", True, None, "Flipkart"), True),
            (scraper.Product("14", "Hot Wheels Set of 2 Die-Cast Cars", "HW", "350", "358", "u", True, None, "Circle", "Mainline", 2, "Porsche 911 GT3, Honda Civic", "lightly-used"), True),
            # Mixed bundle with a fantasy car -> reject
            (scraper.Product("14b", "Hot Wheels Set of 2 Die-Cast Cars", "HW", "358", "358", "u", True, None, "Circle", "Mainline", 2, "1983 Porsche 928s, Dessert Drifter", "brand-new"), False),
            (scraper.Product("14c", "Hot Wheels Ferrari F2004 & Head Gasket (Set)", "HW", "358", "358", "u", True, None, "Circle", "Mainline", 2, "Ferrari F2004", "brand-new"), False),
            # Generic bundle without good mainlines on marketplace -> reject
            (scraper.Product("15", "Hot Wheels Mainline Set of 3", "HW", "537", "537", "u", True, 1, "Redliner", "Hotwheels Mainline"), False),
            (scraper.Product("15b", "1 + 2 fantasy) kick sauber F1+ 2 fantasy", "HW", "537", "537", "u", True, 1, "Redliner", "Hotwheels Mainline"), False),
            # Wholesale 72 pcs box -> reject
            (scraper.Product("16", "HOT WHEELS MAINLINE 2026 Q CASE 72 PCS BOX", "HW", "12888", "12888", "u", True, 1, "Karz and Dolls", "mainlines"), False),
            # Flipkart 5 Car Gift Pack, Pack of 2, and Vintage Silver Series -> pass
            (scraper.Product("17", "HOT WHEELS 5 Car Gift Pack (HW Fun Park JBJ88)", "HW", "899", "899", "u", True, None, "Flipkart"), True),
            (scraper.Product("18", "HOT WHEELS Die Cast Toy Car (Pack of 2)", "HW", "203", "359", "u", True, None, "Flipkart"), True),
            (scraper.Product("19", "HOT WHEELS 1:64 Scale Die-Cast Vintage Alfa Romeo GTV6 30 Toy Car", "HW", "296", "299", "u", True, None, "Flipkart"), True),
        ]
        for prod, expected in cases:
            with self.subTest(pid=prod.product_id, title=prod.title):
                self.assertEqual(monitor.passes_product_filters(prod), expected)

    def test_parse_flipkart_html_rejects_clone_brands_and_reads_subtitle_pack(self) -> None:
        state = {
            "pageDataV4": {
                "page": {
                    "data": {
                        "10003": [
                            {
                                "widget": {
                                    "data": {
                                        "products": [
                                            {
                                                "productInfo": {
                                                    "value": {
                                                        "id": "REAL2PACK",
                                                        "titles": {
                                                            "superTitle": "HOT WHEELS",
                                                            "title": "HOT WHEELS Die Cast Toy Car (Pack of 2)",
                                                            "subtitle": "Multicolor, Pack of: 2",
                                                        },
                                                        "availability": {"displayState": "IN_STOCK"},
                                                        "pricing": {
                                                            "prices": [
                                                                {"strikeOff": True, "value": 359},
                                                                {"strikeOff": False, "value": 203},
                                                            ]
                                                        },
                                                        "baseUrl": "/hot-wheels-2pk/p/itm1",
                                                    }
                                                }
                                            },
                                            {
                                                "productInfo": {
                                                    "value": {
                                                        "id": "FAKE1",
                                                        "titles": {
                                                            "superTitle": "CountryLink",
                                                            "title": "CountryLink Hot Wheels Ferrari Style 1:64 Scale Metal Car",
                                                            "subtitle": "Red, Pack of: 1",
                                                        },
                                                        "availability": {"displayState": "IN_STOCK"},
                                                        "pricing": {
                                                            "prices": [{"strikeOff": False, "value": 197}]
                                                        },
                                                        "baseUrl": "/fake/p/itm2",
                                                    }
                                                }
                                            },
                                        ]
                                    }
                                }
                            }
                        ]
                    }
                }
            }
        }
        page_html = f"<script>window.__INITIAL_STATE__ = {json.dumps(state)};</script>"
        products = scraper.parse_flipkart_html(page_html)
        self.assertEqual(set(products.keys()), {"flipkart:REAL2PACK"})
        self.assertEqual(products["flipkart:REAL2PACK"].pack_count, 2)

    def test_price_drop_alert_and_partial_store_missing_grace(self) -> None:
        # 1. Price drop on already in-stock item (179 -> 1) fires PRICE_DROP once
        prev_state = {
            "circle:abc": {
                "title": "Hot Wheels Porsche 911 GT3",
                "price": "179",
                "mrp": "179",
                "url": "https://www.circlestore.in/product/abc",
                "in_stock": True,
                "store": "Circle",
            }
        }
        live_drop = {
            "circle:abc": scraper.Product(
                "circle:abc",
                "Hot Wheels Porsche 911 GT3",
                "Hot Wheels",
                "1",
                "179",
                "https://www.circlestore.in/product/abc",
                True,
                None,
                "Circle",
            )
        }
        alerts, _, _ = monitor.evaluate_alerts(live_drop, prev_state)
        self.assertEqual(len(alerts), 1)
        self.assertEqual(alerts[0].event_type, "PRICE_DROP")

        # Subsequent poll at same ₹1 price does not re-alert
        prev_state["circle:abc"]["price"] = "1"
        alerts2, _, _ = monitor.evaluate_alerts(live_drop, prev_state)
        self.assertEqual(alerts2, [])

        # 2. Flipkart partial catalog missing grace prevents false OOS on 1-4 misses
        with TemporaryDirectory() as tmpdir:
            state_path = Path(tmpdir) / "state.json"
            fk_state = {
                "flipkart:FK1": {
                    "title": "HOT WHEELS 5 Car Gift Pack",
                    "price": "899",
                    "mrp": "899",
                    "url": "https://www.flipkart.com/x",
                    "in_stock": True,
                    "store": "Flipkart",
                }
            }
            for expected_miss in range(1, config.MISSING_POLLS_BEFORE_OOS):
                monitor.save_state(state_path, {}, fk_state, succeeded_stores={"Flipkart"})
                fk_state = json.loads(state_path.read_text(encoding="utf-8"))
                self.assertTrue(fk_state["flipkart:FK1"]["in_stock"])
                self.assertEqual(fk_state["flipkart:FK1"]["missing_polls"], expected_miss)

            # On threshold miss, marks out of stock
            monitor.save_state(state_path, {}, fk_state, succeeded_stores={"Flipkart"})
            fk_state = json.loads(state_path.read_text(encoding="utf-8"))
            self.assertFalse(fk_state["flipkart:FK1"]["in_stock"])
            self.assertNotIn("missing_polls", fk_state["flipkart:FK1"])

    def test_tier_filter_and_sort_modes(self) -> None:
        self.assertEqual(
            monitor._resolve_target_tiers("mainline,ss,car culture,tt,5-pack"),
            ("mainline", "silver", "premium", "team-transport", "pack"),
        )
        self.assertEqual(monitor._resolve_target_tiers("all"), ())
        with self.assertRaises(ValueError):
            monitor._resolve_target_tiers("bogus-tier")

        products = {
            "1": scraper.Product("1", "Hot Wheels Porsche 911 GT3", "HW", "179", "179", "u", True, 1, "Redliner", "Hotwheels Mainline"),
            "2": scraper.Product("2", "Hot Wheels Neon Speeders Nissan GT-R", "HW", "299", "299", "u", True, 1, "Circle", "Silver Series"),
            "3": scraper.Product("3", "Hot Wheels Pop Culture Honda Civic", "HW", "399", "549", "u", True, 1, "Karz and Dolls", "pop culture"),
            "4": scraper.Product("4", "Hot Wheels Ferrari Team Transport", "HW", "1399", "1399", "u", True, 1, "Karz and Dolls", "team transport"),
            "5": scraper.Product("5", "Hot Wheels Ferrari 5-Pack", "HW", "750", "899", "u", True, 1, "Flipkart"),
        }
        self.assertEqual(monitor.detect_product_tier(products["1"]), "mainline")
        self.assertEqual(monitor.detect_product_tier(products["2"]), "silver")
        self.assertEqual(monitor.detect_product_tier(products["3"]), "premium")
        self.assertEqual(monitor.detect_product_tier(products["4"]), "team-transport")
        self.assertEqual(monitor.detect_product_tier(products["5"]), "pack")

        alerts, passed, _ = monitor.evaluate_alerts(
            products,
            {},
            allowed_tiers=("mainline", "premium"),
            sort_by="price",
        )
        self.assertEqual(passed, 2)
        self.assertEqual([a.product.product_id for a in alerts], ["1", "3"])

        in_stock_discount, _ = monitor.filter_passing_in_stock(
            products, sort_by="discount"
        )
        self.assertEqual(in_stock_discount[0].product_id, "3")  # ~27.3% off vs 16.6% off

        in_stock_store, _ = monitor.filter_passing_in_stock(
            products, sort_by="store"
        )
        self.assertEqual(
            [p.store for p in in_stock_store],
            ["Circle", "Flipkart", "Karz and Dolls", "Karz and Dolls", "Redliner"],
        )

    @patch("scraper._post_blinkit_via_curl")
    @patch("scraper._create_http_session")
    def test_blinkit_falls_back_to_curl_when_requests_returns_403(
        self,
        mock_session_factory: MagicMock,
        mock_curl: MagicMock,
    ) -> None:
        session = MagicMock()
        session.headers = {}
        resp = MagicMock()
        resp.status_code = 403
        session.post.return_value = resp
        mock_session_factory.return_value = session
        mock_curl.return_value = {
            "response": {
                "snippets": [
                    {
                        "data": {
                            "product_id": "1413904",
                            "name": {"text": "Hot Wheels Porsche 911 GT3"},
                            "brand_name": {"text": "Hot Wheels"},
                            "inventory": 2,
                            "is_sold_out": False,
                            "product_state": "available",
                            "normal_price": {"text": "₹179"},
                            "mrp": {"text": "₹179"},
                        }
                    }
                ]
            }
        }
        prods = scraper.fetch_blinkit_products("22.4676", "88.4260")
        self.assertEqual(set(prods.keys()), {"blinkit:1413904"})
        self.assertTrue(prods["blinkit:1413904"].in_stock)

    @patch("notifier.requests.Session.get")
    def test_telegram_commands_update_settings_and_ignore_other_chats(
        self, mock_get: MagicMock
    ) -> None:
        upd_resp = MagicMock()
        upd_resp.status_code = 200
        upd_resp.json.return_value = {
            "ok": True,
            "result": [
                {
                    "update_id": 100,
                    "message": {"chat": {"id": 999999}, "text": "/stores firstcry"},
                },
                {
                    "update_id": 101,
                    "message": {"chat": {"id": 12345}, "text": "/stores circle,redliner"},
                },
                {
                    "update_id": 102,
                    "message": {"chat": {"id": 12345}, "text": "/tiers mainline,premium"},
                },
                {
                    "update_id": 103,
                    "message": {"chat": {"id": 12345}, "text": "/sort price"},
                },
                {
                    "update_id": 104,
                    "message": {"chat": {"id": 12345}, "text": "/digest"},
                },
            ],
        }
        mock_get.return_value = upd_resp

        notifier = TelegramNotifier("tok", "12345")
        with TemporaryDirectory() as tmpdir:
            settings_file = Path(tmpdir) / "settings.json"
            with patch.object(notifier, "send_html_messages") as mock_send:
                settings, wants_digest = monitor.process_telegram_commands(
                    notifier, settings_file
                )
            self.assertTrue(wants_digest)
            self.assertEqual(settings["stores"], ["Circle", "Redliner"])
            self.assertEqual(settings["tiers"], ["mainline", "premium"])
            self.assertEqual(settings["sort"], "price")
            self.assertEqual(settings["last_update_id"], 105)
            self.assertEqual(len(mock_send.call_args.args[0]), 4)

            # Verify /pause and /resume + /stores all
            reply_pause, _ = monitor.apply_telegram_command("/pause", settings)
            self.assertIn("paused", reply_pause.lower())
            self.assertTrue(settings["paused"])
            _, _ = monitor.apply_telegram_command("/stores all", settings)
            self.assertNotIn("stores", settings)
            _, _ = monitor.apply_telegram_command("/tiers all", settings)
            self.assertNotIn("tiers", settings)
            _, _ = monitor.apply_telegram_command("/brands majorette,cca", settings)
            self.assertEqual(settings["brands"], ["majorette", "cca"])
            _, _ = monitor.apply_telegram_command("/brands all", settings)
            self.assertNotIn("brands", settings)
            _, _ = monitor.apply_telegram_command("/resume", settings)
            self.assertFalse(settings["paused"])

    def test_majorette_matchbox_cca_parsing_mrp_and_brand_filter(self) -> None:
        # 1. Circle Die Cast Models category drops non-diecast substring false matches ("Meccanico")
        circle_items = [
            {
                "id": "m1",
                "name": "Emporio Armani Meccanico Skeleton Watch",
                "category_id": config.CIRCLE_DIECAST_CATEGORY_ID,
                "price": 180,
                "original_price": 180,
                "product_status": "Active",
                "product_display": "Y",
                "product_url_key": "watch",
            },
            {
                "id": "m2",
                "name": "Majorette Mercedes-AMG A 35 Die-Cast Car",
                "category_id": config.CIRCLE_DIECAST_CATEGORY_ID,
                "price": 399,
                "original_price": 399,
                "product_status": "Active",
                "product_display": "Y",
                "product_url_key": "maj-a35",
            },
        ]
        parsed_circle = scraper.parse_circle_payload(circle_items)
        self.assertEqual(set(parsed_circle.keys()), {"circle:m2"})
        self.assertEqual(parsed_circle["circle:m2"].brand, "Majorette")

        # 2. Brand-specific MRP rules
        mj_basic = scraper.Product("1", "FIAT 500 ICON YELLOW", "Majorette", "185", "199", "u", True, None, "Karz and Dolls", "MAJORETTE BASIC CAR")
        mj_deluxe = scraper.Product("2", "BMW 2002 TURBO", "Majorette", "549", "649", "u", True, None, "Karz and Dolls", "MAJORETTE BMW EDITION")
        mj_5pack = scraper.Product("3", "LAMBORGHINI 5 PIECES GIFTPACK", "Majorette", "1449", "1699", "u", True, None, "Karz and Dolls", "majorette giftset")
        mbx_basic = scraper.Product("4", "Matchbox 1968 Ford Mustang Fastback", "Matchbox", "179", "179", "u", True, 1, "Redliner", "matchbox")
        mbx_mp = scraper.Product("5", "Matchbox Ford GT40 with functioning hood", "Matchbox", "399", "399", "u", True, 1, "FirstCry")
        cca_basic = scraper.Product("6", "CCA Bentley flying spur", "CCA", "329", "329", "u", True, 1, "Redliner", "cca")
        cca_acrylic = scraper.Product("7", "CCA Acrylic Case BMW M4 GT3", "CCA", "549", "549", "u", True, 1, "Redliner", "cca")
        cca_scalp = scraper.Product("8", "CCA Bentley flying spur", "CCA", "750", "329", "u", True, 1, "Circle", "CCA")

        for p in (mj_basic, mj_deluxe, mj_5pack, mbx_basic, mbx_mp, cca_basic, cca_acrylic):
            with self.subTest(pid=p.product_id, title=p.title):
                self.assertTrue(monitor.passes_product_filters(p))
        self.assertFalse(monitor.passes_product_filters(cca_scalp))

        # 3. Brand filter isolates selected brands cleanly
        self.assertEqual(monitor._resolve_target_brands("hw,mj,mbx,cca"), ("hotwheels", "majorette", "matchbox", "cca"))
        self.assertTrue(monitor.passes_product_filters(cca_acrylic, allowed_brands=("cca",)))
        self.assertFalse(monitor.passes_product_filters(mbx_basic, allowed_brands=("cca",)))

        # 4. Blinkit drops literal wooden matchboxes (e.g. Homelites/Cycle sticks)
        blinkit_payload = {
            "response": {
                "snippets": [
                    {
                        "data": {
                            "product_id": "103786",
                            "name": {"text": "Big Matchbox by Homelites"},
                            "brand_name": {"text": "Homelites"},
                            "inventory": 10,
                            "is_sold_out": False,
                            "normal_price": {"text": "₹10"},
                        }
                    },
                    {
                        "data": {
                            "product_id": "730251",
                            "name": {"text": "PureSprk Large Matchbox (215 sticks) by Cycle"},
                            "brand_name": {"text": "Cycle"},
                            "inventory": 2,
                            "is_sold_out": False,
                            "normal_price": {"text": "₹10"},
                        }
                    },
                    {
                        "data": {
                            "product_id": "888001",
                            "name": {"text": "Matchbox 1968 Ford Mustang Die-Cast Car"},
                            "brand_name": {"text": "Matchbox"},
                            "inventory": 3,
                            "is_sold_out": False,
                            "normal_price": {"text": "₹179"},
                            "mrp": {"text": "₹179"},
                        }
                    },
                ]
            }
        }
        blinkit_prods, _ = scraper.parse_blinkit_payload(blinkit_payload)
        self.assertEqual(set(blinkit_prods.keys()), {"blinkit:888001"})

    def test_regression_recovered_listings_filters(self) -> None:
        should_pass = [
            # Circle mainline sold at 179/180 with older card original_price 149/167
            scraper.Product("c1", "Hot Wheels '85 Honda City Turbo II Car", "Hot Wheels", "180", "167", "u", True, None, "Circle", "Mainline"),
            scraper.Product("c2", "Hot Wheels Party Wagon Die-Cast Car", "Hot Wheels", "179", "149", "u", True, None, "Circle", "Mainline"),
            scraper.Product("c3", "Hot Wheels DB5 Safari Edition Die-Cast Car", "Hot Wheels", "179", "179", "u", True, None, "Circle", "Mainline"),
            # FirstCry Formula1 (no space) at discounted 719.1 / MRP 799
            scraper.Product("f1", "Hot Wheels Premium 2025 Formula1 Aston Martin Aramco #14", "Hot Wheels", "719.1", "799", "u", True, 5, "FirstCry"),
            # Majorette Wave Collection w/ display case & rubber tires (899) and Isuzu NPR (827.31)
            scraper.Product("mj1", "Majorette 1965 FORD GT40 MK1 Metal Die Cast Model Car with Display Case and Rubber Tires - Wave 5 Collection", "Majorette", "809.1", "899", "u", True, 5, "FirstCry"),
            scraper.Product("mj2", "Majorette Isuzu NPR Toyota Sprinter Trueno AE86", "Majorette", "827.31", "1199", "u", True, 5, "FirstCry"),
            scraper.Product("mj3", "Majorette Mazda RX-7 FD3S Jdm Legends - Multi colour", "Majorette", "649", "649", "u", True, 10, "FirstCry"),
            scraper.Product("mj4", "Majorette Audi RS E Tron GT Die Cast Free Wheel Car", "Majorette", "584.1", "649", "u", True, 10, "FirstCry"),
            scraper.Product("mj5", "1955 PORSCHE 550 SPYDER", "Majorette", "719", "899", "u", True, None, "Karz and Dolls", "1:64 MAJORETTE PREMIUM CARS | majorette premium cars"),
            scraper.Product("mj6", "Majorette Collection 1965 Shelby GT350, 1:64 Scale, Rubber Wheels, Screw Display", "Majorette", "899", "899", "u", True, 1, "Redliner", "Majorette"),
            scraper.Product("mj7", "Majorette Nissan Cefiro A31 Die-Cast Car", "Majorette", "399", "399", "u", True, None, "Circle", "Castheads"),
            # Explicit licensed 2-car pair written as "Car A + Car B" at 2x mainline MRP
            scraper.Product("r2", "Audi Quattro + Audi RS5 fastback", "Hot Wheels", "360", "360", "u", True, 1, "Redliner", "Hotwheels Mainline"),
            scraper.Product("r3", "Land Rover Discovery Sport + Land Rover 6x6", "Matchbox", "360", "360", "u", True, 1, "Redliner", "Matchbox"),
            # Karz and Dolls Pop Culture castings whose series tag holds Pop Culture
            scraper.Product("kd1", "DAIRY DELIVERY MTV", "Hot Wheels", "399", "549", "u", True, None, "Karz and Dolls", "HOT WHEELS POP CULTURE 2024 MIX 3 | pop culture"),
            scraper.Product("kd2", "KOOL KOMBI HOT WHEELS 80TH ANNIVERSARY", "Hot Wheels", "514", "549", "u", True, None, "Karz and Dolls", "HOT WHEELS PREMIUM POP CULTURE | pop culture"),
            # Bundle prefix "Set of 2 , Car A and Car B" must not leave "2" as a fantasy segment
            scraper.Product("r1", "Set of 2 , Honda odyssey and Classic Tv series Batmobile", "Hot Wheels", "358", "358", "u", True, 1, "Redliner", "Hotwheels Mainline"),
        ]
        for prod in should_pass:
            with self.subTest(pid=prod.product_id, title=prod.title):
                self.assertTrue(monitor.passes_product_filters(prod))

        # Mainline card (mrp=179) mis-tagged as Premium and sold at 499 must still be rejected
        mistagged = scraper.Product("bad1", "Hot Wheels Premium Honda Civic", "Hot Wheels", "499", "179", "u", True, None, "Circle", "Premium")
        self.assertFalse(monitor.passes_product_filters(mistagged))
        # Unspecified "(1+1)" pair and scalped 300 single mainline must still be rejected
        self.assertFalse(monitor.passes_product_filters(
            scraper.Product("bad2", "Datsun 240z (1+1)", "Hot Wheels", "358", "358", "u", True, 1, "Redliner", "Hotwheels Mainline")
        ))
        # CCA basic: Circle allows up to 550 for counter-offers; other stores stay capped at 400; 700 rejected everywhere
        self.assertTrue(monitor.passes_product_filters(
            scraper.Product("cca_mag", "CCA 1967 Beetle Die-Cast Car 1:54 Magnetic", "CCA", "300", "499", "u", True, None, "Circle", "")
        ))
        self.assertTrue(monitor.passes_product_filters(
            scraper.Product("cca_offer", "CCA BMW M4 GT3 Die-Cast Car", "CCA", "550", "599", "u", True, None, "Circle", "")
        ))
        self.assertFalse(monitor.passes_product_filters(
            scraper.Product("cca_red_550", "CCA BMW M4 GT3 Die-Cast Car", "CCA", "550", "550", "u", True, 1, "Redliner", "cca")
        ))
        self.assertFalse(monitor.passes_product_filters(
            scraper.Product("cca_high", "CCA BMW M4 GT3 Die-Cast Car", "CCA", "700", "700", "u", True, None, "Circle", "")
        ))

    def test_target_watchlist_and_search(self) -> None:
        products = {
            "1": scraper.Product("1", "Hot Wheels Nissan Skyline GT-R (R34)", "Hot Wheels", "179", "179", "https://example.com/1", True, 2, "Redliner", "Hotwheels Mainline"),
            "2": scraper.Product("2", "Hot Wheels Nissan Skyline GTR R34", "Hot Wheels", "499", "179", "https://example.com/2", True, 1, "Circle", "Mainline"),
            "3": scraper.Product("3", "Hot Wheels Porsche 911 GT3", "Hot Wheels", "179", "179", "https://example.com/3", True, 3, "FirstCry"),
            "4": scraper.Product("4", "Hot Wheels Bone Shaker", "Hot Wheels", "179", "179", "https://example.com/4", True, 1, "Redliner", "Hotwheels Mainline"),
        }

        # 1. Search matches both GT-R and GTR and puts MRP first
        matches = monitor.search_products(products, "skyline r34")
        self.assertEqual([p.product_id for p, _ in matches], ["1", "2"])
        self.assertEqual([at_mrp for _, at_mrp in matches], [True, False])

        # 2. Search HTML formatting shows MRP vs Above MRP badges
        msgs = format_search_results("skyline r34", matches)
        self.assertEqual(len(msgs), 1)
        self.assertIn("✅ MRP", msgs[0])
        self.assertIn("⚠️ Above MRP", msgs[0])

        # 3. Target alerts badge with 🎯 TARGET, sort first, and bypass car-brand/tier filters while enforcing MRP
        alerts, _, _ = monitor.evaluate_alerts(
            products,
            {},
            allowed_tiers=("premium",),
            targets=("bone shaker", "skyline r34"),
        )
        self.assertEqual([a.product.product_id for a in alerts], ["1", "4"])
        self.assertTrue(all(a.target for a in alerts))
        self.assertIn("🎯 TARGET", alerts[0].tag)

        # 4. Telegram /watch, /targets, /unwatch, /search commands
        settings: dict = {}
        reply_w, _ = monitor.apply_telegram_command("/watch Ferrari F40", settings)
        self.assertIn("Ferrari F40", reply_w)
        self.assertEqual(settings["targets"], ["Ferrari F40"])
        self.assertEqual(settings["pending_searches"], ["Ferrari F40"])

        reply_t, _ = monitor.apply_telegram_command("/targets", settings)
        self.assertIn("Ferrari F40", reply_t)

        reply_s, _ = monitor.apply_telegram_command("/search Civic Type R", settings)
        self.assertIn("Civic Type R", reply_s)
        self.assertIn("Civic Type R", settings["pending_searches"])

        reply_u, _ = monitor.apply_telegram_command("/unwatch ferrari f40", settings)
        self.assertIn("Removed", reply_u)
        self.assertNotIn("targets", settings)


if __name__ == "__main__":
    unittest.main()
