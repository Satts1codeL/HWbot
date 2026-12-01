"""Multi-store Hot Wheels scrapers (FirstCry, Blinkit, Flipkart, Amazon India)."""

from __future__ import annotations

from dataclasses import dataclass
import html
import json
import logging
import re
import time
from typing import Any

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

import config

logger = logging.getLogger(__name__)

_STRIP_CHARS = (
    "(", ")", "/", "#", "|", "`", '"', "~", "@", "=", "$",
    "[", "]", "_", "*", "°", "©", "É", "™", ",",
)

_BROWSER_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/131.0.0.0 Safari/537.36"
)


@dataclass(frozen=True)
class Product:
    """Normalized representation of a product listing across stores."""

    product_id: str
    title: str
    brand: str
    price: str
    mrp: str
    url: str
    in_stock: bool
    stock_qty: int | None
    store: str = "FirstCry"

    def to_state_dict(self) -> dict[str, Any]:
        """Serialize fields persisted in data/seen_products.json."""
        data: dict[str, Any] = {
            "title": self.title,
            "price": self.price,
            "mrp": self.mrp,
            "url": self.url,
            "in_stock": self.in_stock,
        }
        if self.store != "FirstCry":
            data["store"] = self.store
        return data


def _is_hot_wheels_text(text: str) -> bool:
    lowered = text.lower()
    return "hot wheels" in lowered or "hotwheels" in lowered


def _clean_price(raw: Any) -> str:
    if raw is None:
        return ""
    cleaned = re.sub(r"[^\d.]", "", str(raw))
    return cleaned


def replace_symbols(text: str) -> str:
    """Convert a brand/product name into FirstCry's URL slug format."""
    if not text:
        return ""
    slug = text.lower()
    slug = slug.replace("% ", "-").replace("%", "")
    slug = slug.replace(" ", "-")
    slug = slug.replace("\ufffd", "")
    slug = slug.replace("?", "-").replace(":", "-").replace(".", "")
    slug = slug.replace("&", "and").replace("+", "").replace("/", "-")
    slug = slug.replace("!", "").replace("'", "")
    slug = slug.replace(" - ", "-").replace("- ", "-").replace(" -", "-")
    while "---" in slug:
        slug = slug.replace("---", "-")
    while "--" in slug:
        slug = slug.replace("--", "-")
    slug = re.sub(r"\s", "-", slug)
    for ch in _STRIP_CHARS:
        slug = slug.replace(ch, "")
    slug = slug.replace("é", "e")
    return slug.strip("-")


def build_firstcry_url(raw: dict[str, Any]) -> str:
    """Construct the canonical FirstCry direct product URL."""
    pinf_id = str(raw.get("PInfId") or raw.get("PId") or "").strip()
    if str(raw.get("ofrTp", "")).lower() == "combooffer":
        return f"https://www.firstcry.com/combopack.aspx?proid={pinf_id}"
    brand_slug = replace_symbols(str(raw.get("BNm") or "hot-wheels"))
    title_slug = replace_symbols(str(raw.get("PNm") or "product"))
    return f"https://www.firstcry.com/{brand_slug}/{title_slug}/{pinf_id}/product-detail"


def _create_http_session(methods: tuple[str, ...] = ("GET", "POST")) -> requests.Session:
    session = requests.Session()
    retry = Retry(
        total=config.MAX_RETRIES,
        backoff_factor=1.0,
        status_forcelist=(429, 500, 502, 503, 504),
        allowed_methods=methods,
    )
    adapter = HTTPAdapter(max_retries=retry)
    session.mount("https://", adapter)
    session.mount("http://", adapter)
    session.headers.update(
        {
            "User-Agent": _BROWSER_UA,
            "Accept-Language": "en-IN,en;q=0.9",
        }
    )
    return session


def _build_firstcry_query_params(
    page_no: int,
    cat_id: str,
    subcat_id: str,
    brand_id: str,
    pincode: str,
) -> dict[str, Any]:
    params: dict[str, Any] = {
        "PageNo": page_no,
        "PageSize": config.PAGE_SIZE,
        "SortExpression": config.SORT_EXPRESSION,
        "SubCatId": subcat_id,
        "BrandId": brand_id,
        "Price": "",
        "Age": "",
        "Color": "",
        "OptionalFilter": "",
        "OutOfStock": "",
        "combo": "",
        "discount": "",
        "searchwithincat": "",
        "ProductidQstr": "",
        "searchrank": "",
        "pmonths": "",
        "cgen": "",
        "PriceQstr": "",
        "DiscountQstr": "",
        "sorting": "",
        "rating": "",
        "offer": "",
        "CatId": cat_id,
        "skills": "",
        "material": "",
        "curatedcollections": "",
        "measurement": "",
        "gender": "",
        "exclude": "",
        "p": "",
        "premium": "",
        "pcode": pincode,
        "isclub": "0",
        "deliverytype": "",
        "authors": "",
        "booktype": "",
        "character": "",
        "collections": "",
        "format": "",
        "genre": "",
        "booklanguage": "",
        "publication": "",
        "skill": "",
    }
    for i in range(1, 16):
        params[f"Type{i}"] = ""
    return params


def _parse_firstcry_product(raw: dict[str, Any]) -> Product | None:
    pinf_id = str(raw.get("PInfId") or raw.get("PId") or "").strip()
    title = str(raw.get("PNm") or "").strip()
    if not pinf_id or not title:
        return None

    try:
        stock_qty = int(raw.get("CrntStock") or 0)
    except (TypeError, ValueError):
        stock_qty = 0

    mrp = str(raw.get("MRP") or "").strip()
    disc_price = str(raw.get("discprice") or "").strip()
    price = disc_price if disc_price and disc_price != "0" else mrp

    return Product(
        product_id=pinf_id,
        title=title,
        brand=str(raw.get("BNm") or "Hot Wheels").strip(),
        price=price,
        mrp=mrp,
        url=build_firstcry_url(raw),
        in_stock=stock_qty > 0,
        stock_qty=stock_qty,
        store="FirstCry",
    )


def _filter_firstcry_deliverable(
    session: requests.Session,
    products: dict[str, Product],
    pincode: str,
) -> dict[str, Product]:
    """Drop in-stock FirstCry products that are not serviceable at `pincode`."""
    if not pincode or pincode == "0":
        return products

    in_stock_ids = [pid for pid, p in products.items() if p.in_stock]
    if not in_stock_ids:
        return products

    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json, text/javascript, */*; q=0.01",
        "Origin": "https://www.firstcry.com",
        "Referer": "https://www.firstcry.com/",
    }
    undeliverable_ids: set[str] = set()
    batch_size = config.FIRSTCRY_DELIVERY_BATCH_SIZE

    for idx in range(0, len(in_stock_ids), batch_size):
        batch = in_stock_ids[idx : idx + batch_size]
        payload = {
            "ProductIDs": batch[0],
            "Pincode": pincode,
            "ComboId": 0,
            "CheckTAT": True,
            "CheckDropShipment": False,
            "CheckCOD": False,
            "subCatID": 94,
            "MRP": 179,
            "AddressType": "Home",
            "Discount": 0,
            "minQty": 1,
            "CatID": 5,
            "ftk": "",
            "groupproducts": ",".join(batch),
        }
        try:
            resp = session.post(
                config.FIRSTCRY_DELIVERY_URL,
                json=payload,
                headers=headers,
                timeout=config.REQUEST_TIMEOUT_SECONDS,
            )
            resp.raise_for_status()
            result = (resp.json() or {}).get("Result") or {}
        except Exception as exc:
            logger.warning(
                "[FirstCry] delivery check failed for batch %d (%s); keeping batch items.",
                idx // batch_size + 1,
                exc,
            )
            continue

        serviceability = result.get("groupserviceability") or {}
        for pid in batch:
            if pid in serviceability:
                try:
                    is_ok = int(serviceability[pid] or 0) > 0
                except (TypeError, ValueError):
                    is_ok = False
                if not is_ok:
                    undeliverable_ids.add(pid)
            elif pid == batch[0] and "IsServicable" in result:
                try:
                    is_ok = int(result.get("IsServicable") or 0) > 0
                except (TypeError, ValueError):
                    is_ok = False
                if not is_ok:
                    undeliverable_ids.add(pid)

    if undeliverable_ids:
        logger.info(
            "[FirstCry] excluded %d in-stock item(s) undeliverable to %s.",
            len(undeliverable_ids),
            pincode,
        )
        for pid in sorted(undeliverable_ids):
            logger.debug("[FirstCry] undeliverable to %s: %s (%s)", pincode, pid, products[pid].title)

    return {pid: p for pid, p in products.items() if pid not in undeliverable_ids}


def fetch_firstcry_products(pincode: str = config.DEFAULT_PINCODE) -> dict[str, Product]:
    """Fetch all Hot Wheels listings across configured FirstCry targets."""
    normalized_pcode = (pincode or "").strip() or "0"
    session = _create_http_session(("GET", "POST"))
    session.headers.update(
        {
            "Accept": "application/json, text/javascript, */*; q=0.01",
            "X-Requested-With": "XMLHttpRequest",
            "Referer": config.FIRSTCRY_REFERER,
        }
    )
    if normalized_pcode != "0":
        session.cookies.set(
            "globalPincode", normalized_pcode, domain=".firstcry.com", path="/"
        )

    products: dict[str, Product] = {}
    for cat_id, subcat_id, brand_id, label in config.LISTING_TARGETS:
        page_no = 1
        while True:
            params = _build_firstcry_query_params(
                page_no=page_no,
                cat_id=cat_id,
                subcat_id=subcat_id,
                brand_id=brand_id,
                pincode=normalized_pcode,
            )
            resp = session.get(
                config.FIRSTCRY_API_URL,
                params=params,
                timeout=config.REQUEST_TIMEOUT_SECONDS,
            )
            resp.raise_for_status()
            payload = resp.json()
            raw_pr = payload.get("ProductResponse")
            pr = json.loads(raw_pr) if isinstance(raw_pr, str) else (raw_pr or {})
            items = pr.get("Products") or []
            if not items:
                break

            for raw_item in items:
                parsed = _parse_firstcry_product(raw_item)
                if parsed is not None:
                    products[parsed.product_id] = parsed

            logger.debug(
                "[FirstCry %s] page %d -> %d items (unique: %d)",
                label,
                page_no,
                len(items),
                len(products),
            )
            if len(items) < config.PAGE_SIZE:
                break
            page_no += 1
            time.sleep(0.15)

    return _filter_firstcry_deliverable(session, products, normalized_pcode)


def parse_blinkit_payload(payload: dict[str, Any]) -> tuple[dict[str, Product], str | None]:
    """Extract Hot Wheels products and next pagination URL from Blinkit JSON."""
    products: dict[str, Product] = {}
    resp = payload.get("response") or {}
    for snippet in resp.get("snippets") or []:
        data = snippet.get("data") or {}
        raw_pid = str(data.get("product_id") or (data.get("identity") or {}).get("id") or "").strip()
        if not raw_pid:
            continue

        title = str((data.get("name") or {}).get("text") or "").strip()
        brand = str((data.get("brand_name") or {}).get("text") or "").strip()
        if not title or not _is_hot_wheels_text(f"{brand} {title}"):
            continue

        try:
            stock_qty = int(data.get("inventory") or 0)
        except (TypeError, ValueError):
            stock_qty = 0

        is_sold_out = bool(data.get("is_sold_out", False))
        prod_state = str(data.get("product_state") or "").lower()
        in_stock = (not is_sold_out) and stock_qty > 0 and prod_state != "out_of_stock"

        price = _clean_price((data.get("normal_price") or {}).get("text"))
        mrp = _clean_price((data.get("mrp") or {}).get("text")) or price

        key = f"blinkit:{raw_pid}"
        products[key] = Product(
            product_id=key,
            title=title,
            brand=brand or "Hot Wheels",
            price=price,
            mrp=mrp,
            url=f"https://blinkit.com/prn/x/prid/{raw_pid}",
            in_stock=in_stock,
            stock_qty=stock_qty,
            store="Blinkit",
        )

    next_url = (resp.get("pagination") or {}).get("next_url")
    return products, next_url


def fetch_blinkit_products(
    lat: str,
    lon: str,
    proxy: str | None = None,
) -> dict[str, Product]:
    """Fetch Hot Wheels inventory from Blinkit dark store at (lat, lon)."""
    session = _create_http_session(("POST",))
    session.headers.update(
        {
            "Accept": "application/json, text/plain, */*",
            "Origin": "https://blinkit.com",
            "Referer": "https://blinkit.com/",
            "lat": str(lat).strip(),
            "lon": str(lon).strip(),
            "app_client": "consumer_web",
        }
    )
    if proxy:
        clean_proxy = proxy.strip()
        session.proxies.update({"http": clean_proxy, "https": clean_proxy})

    products: dict[str, Product] = {}
    url: str | None = config.BLINKIT_SEARCH_URL
    for page in range(1, config.BLINKIT_MAX_PAGES + 1):
        if not url:
            break
        resp = session.post(url, json={}, timeout=config.REQUEST_TIMEOUT_SECONDS)
        if resp.status_code == 403 and not proxy:
            raise RuntimeError(
                "Blinkit returned 403 Forbidden (likely Cloudflare/datacenter IP block; "
                "set BLINKIT_PROXY or run Blinkit from an Indian IP)"
            )
        resp.raise_for_status()
        page_products, next_url = parse_blinkit_payload(resp.json())
        products.update(page_products)
        logger.debug("[Blinkit] page %d -> %d HW items", page, len(page_products))
        if not page_products or not next_url:
            break
        url = next_url if next_url.startswith("http") else f"https://blinkit.com{next_url}"
        time.sleep(0.2)

    return products


def parse_flipkart_html(page_html: str) -> dict[str, Product]:
    """Extract Hot Wheels listings from Flipkart search __INITIAL_STATE__."""
    match = re.search(
        r"window\.__INITIAL_STATE__\s*=\s*(\{.*?\});\s*</script>",
        page_html,
        re.S,
    )
    if not match:
        return {}

    state = json.loads(match.group(1))
    slots = (
        state.get("pageDataV4", {})
        .get("page", {})
        .get("data", {})
        .get("10003", [])
    )

    products: dict[str, Product] = {}
    for slot in slots:
        widget_data = (slot.get("widget") or {}).get("data") or {}
        for item in widget_data.get("products") or []:
            val = (item.get("productInfo") or {}).get("value") or {}
            raw_id = str(val.get("id") or "").strip()
            title = str((val.get("titles") or {}).get("title") or "").strip()
            if not raw_id or not title or not _is_hot_wheels_text(title):
                continue

            display_state = str(
                (val.get("availability") or {}).get("displayState") or ""
            ).upper()
            buyable = str(
                (val.get("buyability") or {}).get("intent") or ""
            ).lower()
            in_stock = display_state == "IN_STOCK" or (
                not display_state and buyable == "positive"
            )

            price = ""
            mrp = ""
            for p_entry in (val.get("pricing") or {}).get("prices") or []:
                val_str = _clean_price(p_entry.get("value"))
                if p_entry.get("strikeOff"):
                    mrp = val_str
                else:
                    price = val_str
            if not price:
                price = mrp
            if not mrp:
                mrp = price

            base_url = str(val.get("baseUrl") or "").strip()
            full_url = (
                base_url
                if base_url.startswith("http")
                else f"https://www.flipkart.com{base_url}"
            )
            key = f"flipkart:{raw_id}"
            products[key] = Product(
                product_id=key,
                title=title,
                brand="Hot Wheels",
                price=price,
                mrp=mrp,
                url=full_url,
                in_stock=in_stock,
                stock_qty=None,
                store="Flipkart",
            )

    return products


def fetch_flipkart_products() -> dict[str, Product]:
    """Fetch Hot Wheels listings from Flipkart search pages."""
    session = _create_http_session(("GET",))
    session.headers.update(
        {
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        }
    )

    products: dict[str, Product] = {}
    for url in config.FLIPKART_SEARCH_URLS:
        resp = session.get(url, timeout=config.REQUEST_TIMEOUT_SECONDS)
        resp.raise_for_status()
        parsed = parse_flipkart_html(resp.text)
        products.update(parsed)
        time.sleep(0.25)

    if not products:
        raise RuntimeError("Flipkart returned 0 Hot Wheels listings (possible block or layout change)")
    return products


def _strip_html(raw: str) -> str:
    text = html.unescape(re.sub(r"<[^>]+>", " ", raw))
    text = text.replace("\u200b", "").replace("\xa0", " ")
    return re.sub(r"\s+", " ", text).strip()


_AMAZON_BOILERPLATE_H2 = {"more results", "filters", "results", "related searches"}


def parse_amazon_html(page_html: str) -> dict[str, Product]:
    """Extract Hot Wheels listings from Amazon India search result cards."""
    cards = re.split(r'(?=<div[^>]+data-component-type="s-search-result")', page_html)
    products: dict[str, Product] = {}

    for raw_card in cards[1:]:
        # Bound trailing card so footer pagination/filter blocks cannot bleed in.
        card = re.split(
            r'cel_widget_id="MAIN-PAGINATION|class="s-pagination-strip|id="navFooter',
            raw_card,
            maxsplit=1,
        )[0]
        asin_match = re.search(r'data-asin="([A-Z0-9]{10})"', card[:400])
        if not asin_match:
            continue
        asin = asin_match.group(1)

        title_start = card.find('data-cy="title-recipe"')
        if title_start != -1:
            title_end = -1
            for marker in ('data-cy="reviews-block"', 'data-cy="price-recipe"', 'data-cy="delivery-recipe"'):
                pos = card.find(marker, title_start)
                if pos != -1 and (title_end == -1 or pos < title_end):
                    title_end = pos
            title_block = card[title_start:title_end] if title_end != -1 else card[title_start:title_start + 2500]
        else:
            title_block = card[:3000]

        h2_matches = re.findall(r"<h2[^>]*>(.*?)</h2>", title_block, re.S)
        h2_texts = [
            t for t in (_strip_html(h) for h in h2_matches)
            if t and t.lower() not in _AMAZON_BOILERPLATE_H2
        ]
        if not h2_texts:
            continue

        if len(h2_texts) >= 2:
            brand = h2_texts[0]
            raw_title = h2_texts[-1]
            full_title = (
                raw_title
                if _is_hot_wheels_text(raw_title)
                else f"{brand} {raw_title}".strip()
            )
        else:
            brand = "Hot Wheels"
            full_title = h2_texts[0]

        if not _is_hot_wheels_text(full_title) or full_title.lower() in {"hot wheels", "hotwheels"}:
            continue

        price_match = re.search(r'class="a-price-whole">([^<]+)<', card)
        price = _clean_price(price_match.group(1)) if price_match else ""
        mrp_match = re.search(
            r'class="a-price a-text-price"[^>]*>.*?class="a-offscreen">([^<]+)<',
            card,
            re.S,
        )
        mrp = _clean_price(mrp_match.group(1)) if mrp_match else price
        if not price:
            price = mrp

        unavail = bool(re.search(r"currently unavailable|out of stock", card, re.I))
        in_stock = (not unavail) and bool(price)

        key = f"amazon:{asin}"
        products[key] = Product(
            product_id=key,
            title=full_title,
            brand=brand or "Hot Wheels",
            price=price,
            mrp=mrp,
            url=f"https://www.amazon.in/dp/{asin}",
            in_stock=in_stock,
            stock_qty=None,
            store="Amazon",
        )

    return products


def fetch_amazon_products() -> dict[str, Product]:
    """Fetch Hot Wheels listings from Amazon India search pages."""
    session = _create_http_session(("GET",))
    session.headers.update(
        {
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Upgrade-Insecure-Requests": "1",
        }
    )

    products: dict[str, Product] = {}
    for url in config.AMAZON_SEARCH_URLS:
        resp = session.get(url, timeout=config.REQUEST_TIMEOUT_SECONDS)
        resp.raise_for_status()
        parsed = parse_amazon_html(resp.text)
        products.update(parsed)
        time.sleep(0.25)

    if not products:
        raise RuntimeError("Amazon returned 0 search cards (possible rate-limit/bot challenge)")
    return products


def fetch_all_products(
    pincode: str = config.DEFAULT_PINCODE,
    lat: str = config.DEFAULT_LAT,
    lon: str = config.DEFAULT_LON,
    stores: tuple[str, ...] | list[str] | None = None,
    blinkit_proxy: str | None = None,
) -> tuple[dict[str, Product], set[str]]:
    """Fetch listings across enabled stores, degrading gracefully per store."""
    all_products: dict[str, Product] = {}
    succeeded_stores: set[str] = set()

    store_fetchers = {
        "FirstCry": lambda: fetch_firstcry_products(pincode=pincode),
        "Blinkit": lambda: fetch_blinkit_products(lat=lat, lon=lon, proxy=blinkit_proxy),
        "Flipkart": fetch_flipkart_products,
        "Amazon": fetch_amazon_products,
    }

    target_stores = stores if stores is not None else config.ENABLED_STORES
    for store in target_stores:
        fetcher = store_fetchers.get(store)
        if fetcher is None:
            logger.warning("Unknown store %r; skipping.", store)
            continue
        try:
            items = fetcher()
            all_products.update(items)
            succeeded_stores.add(store)
            in_stock = sum(1 for p in items.values() if p.in_stock)
            logger.info(
                "[%s] fetched %d products (%d in stock, %d out of stock).",
                store,
                len(items),
                in_stock,
                len(items) - in_stock,
            )
        except Exception as exc:
            logger.warning("[%s] fetch failed (%s); skipping this store.", store, exc)

    return all_products, succeeded_stores
