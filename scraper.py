"""Multi-store Hot Wheels scrapers (FirstCry, Blinkit, Karz and Dolls, Redliner, Circle, Flipkart, Amazon)."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
import html
import json
import logging
import re
import shutil
import subprocess
import time
from typing import Any
from urllib.parse import quote, quote_plus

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
    series: str = ""
    pack_count: int | None = None
    included_models: str = ""
    condition: str = ""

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


def _normalize_space(text: str) -> str:
    return re.sub(r"\s+", " ", text.replace("\xa0", " ").replace("\u200b", "")).strip()


_CCA_TEXT_PATTERN = re.compile(r"(?<![a-z0-9])(?:cca|cool\s*chic(?:\s*auto)?)(?![a-z0-9])", re.IGNORECASE)


def _infer_diecast_brand(text: str, default: str = "Hot Wheels") -> str:
    lowered = text.lower()
    if "majorette" in lowered:
        return "Majorette"
    if "matchbox" in lowered or "match box" in lowered:
        return "Matchbox"
    if _CCA_TEXT_PATTERN.search(lowered):
        return "CCA"
    if "hot wheel" in lowered or "hotwheel" in lowered:
        return "Hot Wheels"
    return default


def _is_hot_wheels_text(text: str) -> bool:
    lowered = text.lower()
    return "hot wheel" in lowered or "hotwheel" in lowered


def _is_target_diecast_text(text: str) -> bool:
    return bool(_infer_diecast_brand(text, default=""))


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
        backoff_factor=0.4,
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
    batches = [
        (idx // batch_size + 1, in_stock_ids[idx : idx + batch_size])
        for idx in range(0, len(in_stock_ids), batch_size)
    ]

    def _check_batch(batch_no: int, batch: list[str], use_shared: bool) -> set[str]:
        bad: set[str] = set()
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
        worker_session = session if use_shared else _create_http_session(("POST",))
        if not use_shared:
            worker_session.cookies.update(session.cookies)
        try:
            resp = worker_session.post(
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
                batch_no,
                exc,
            )
            return bad

        serviceability = result.get("groupserviceability") or {}
        for pid in batch:
            if pid in serviceability:
                try:
                    is_ok = int(serviceability[pid] or 0) > 0
                except (TypeError, ValueError):
                    is_ok = False
                if not is_ok:
                    bad.add(pid)
            elif pid == batch[0] and "IsServicable" in result:
                try:
                    is_ok = int(result.get("IsServicable") or 0) > 0
                except (TypeError, ValueError):
                    is_ok = False
                if not is_ok:
                    bad.add(pid)
        return bad

    if len(batches) > 1 and isinstance(session, requests.Session):
        with ThreadPoolExecutor(max_workers=min(4, len(batches))) as pool:
            futures = [pool.submit(_check_batch, bn, b, False) for bn, b in batches]
            for fut in as_completed(futures):
                undeliverable_ids.update(fut.result())
    else:
        for bn, b in batches:
            undeliverable_ids.update(_check_batch(bn, b, True))

    if undeliverable_ids:
        logger.info(
            "[FirstCry] excluded %d in-stock item(s) undeliverable to %s.",
            len(undeliverable_ids),
            pincode,
        )
        for pid in sorted(undeliverable_ids):
            logger.debug("[FirstCry] undeliverable to %s: %s (%s)", pincode, pid, products[pid].title)

    return {pid: p for pid, p in products.items() if pid not in undeliverable_ids}


def _fetch_firstcry_target(
    cat_id: str,
    subcat_id: str,
    brand_id: str,
    label: str,
    normalized_pcode: str,
    sort_expression: str,
    out_of_stock: str,
) -> dict[str, Product]:
    worker = _create_http_session(("GET",))
    worker.headers.update(
        {
            "Accept": "application/json, text/javascript, */*; q=0.01",
            "X-Requested-With": "XMLHttpRequest",
            "Referer": config.FIRSTCRY_REFERER,
        }
    )
    products: dict[str, Product] = {}
    page_no = 1
    while True:
        params = _build_firstcry_query_params(
            page_no=page_no,
            cat_id=cat_id,
            subcat_id=subcat_id,
            brand_id=brand_id,
            pincode=normalized_pcode,
        )
        params["SortExpression"] = sort_expression
        params["OutOfStock"] = out_of_stock
        resp = worker.get(
            config.FIRSTCRY_API_URL,
            params=params,
            timeout=config.REQUEST_TIMEOUT_SECONDS,
        )
        if resp.status_code == 403:
            raise RuntimeError(
                "FirstCry returned 403 Forbidden (rate-limited/WAF; increase loop interval)"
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
            "[FirstCry %s | %s oos=%r] page %d -> %d items (unique: %d)",
            label,
            sort_expression,
            out_of_stock,
            page_no,
            len(items),
            len(products),
        )
        if len(items) < config.PAGE_SIZE:
            break
        page_no += 1
        time.sleep(config.FIRSTCRY_PAGE_DELAY_SECONDS)
    return products


def _fetch_firstcry_pass(
    session: requests.Session,
    normalized_pcode: str,
    sort_expression: str,
    out_of_stock: str,
) -> dict[str, Product]:
    """Fetch one FirstCry query pass concurrently across configured listing targets."""
    targets = list(config.LISTING_TARGETS)
    products: dict[str, Product] = {}
    with ThreadPoolExecutor(max_workers=min(3, len(targets))) as pool:
        futures = [
            pool.submit(
                _fetch_firstcry_target,
                cat_id,
                subcat_id,
                brand_id,
                label,
                normalized_pcode,
                sort_expression,
                out_of_stock,
            )
            for cat_id, subcat_id, brand_id, label in targets
        ]
        for fut in as_completed(futures):
            products.update(fut.result())
    return products


def fetch_firstcry_products(pincode: str = config.DEFAULT_PINCODE) -> dict[str, Product]:
    """Fetch all Hot Wheels listings across configured FirstCry targets and passes."""
    normalized_pcode = (pincode or "").strip() or "0"
    session = _create_http_session(("GET", "POST"))
    session.headers.update(
        {
            "Accept": "application/json, text/javascript, */*; q=0.01",
            "X-Requested-With": "XMLHttpRequest",
            "Referer": config.FIRSTCRY_REFERER,
        }
    )

    products: dict[str, Product] = {}
    passes_succeeded = 0
    last_exc: Exception | None = None
    passes = list(
        getattr(
            config,
            "FIRSTCRY_QUERY_PASSES",
            ((config.SORT_EXPRESSION, "", "default"),),
        )
    )

    query_runs: list[tuple[str, str, str, str]] = [
        (sort_expr, oos_flag, pass_label, normalized_pcode)
        for sort_expr, oos_flag, pass_label in passes
    ]
    # FirstCry's listing endpoint with a specific pcode omits some in-stock items
    # that are still serviceable at that pincode; also scan pcode="0" and let
    # _filter_firstcry_deliverable verify exact pincode serviceability.
    if normalized_pcode != "0":
        query_runs.append(("Popularity", "", "unfiltered catalog Popularity", "0"))

    for idx, (sort_expr, oos_flag, pass_label, pass_pcode) in enumerate(query_runs):
        if idx > 0:
            time.sleep(0.05)
        try:
            pass_products = _fetch_firstcry_pass(
                session=session,
                normalized_pcode=pass_pcode,
                sort_expression=sort_expr,
                out_of_stock=oos_flag,
            )
            passes_succeeded += 1
            for pid, parsed in pass_products.items():
                existing = products.get(pid)
                if existing is None or (parsed.in_stock and not existing.in_stock):
                    products[pid] = parsed
        except Exception as exc:
            last_exc = exc
            logger.warning("[FirstCry] pass '%s' failed (%s).", pass_label, exc)

    if passes_succeeded == 0 and last_exc is not None:
        raise last_exc

    if normalized_pcode != "0":
        session.cookies.set(
            "globalPincode", normalized_pcode, domain=".firstcry.com", path="/"
        )

    return _filter_firstcry_deliverable(session, products, normalized_pcode)


def _iter_blinkit_snippet_datas(snippets: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Collect product data dicts from top-level and nested Blinkit snippets."""
    collected: list[dict[str, Any]] = []
    for snippet in snippets:
        if not isinstance(snippet, dict):
            continue
        data = snippet.get("data")
        if isinstance(data, dict):
            collected.append(data)
            for nested_key in ("snippets", "items"):
                nested = data.get(nested_key)
                if isinstance(nested, list):
                    collected.extend(_iter_blinkit_snippet_datas(nested))
        elif "product_id" in snippet or "identity" in snippet:
            collected.append(snippet)
    return collected


def parse_blinkit_payload(payload: dict[str, Any]) -> tuple[dict[str, Product], str | None]:
    """Extract Hot Wheels products and next pagination URL from Blinkit JSON."""
    products: dict[str, Product] = {}
    resp = payload.get("response") or {}
    for data in _iter_blinkit_snippet_datas(resp.get("snippets") or []):
        raw_pid = str(data.get("product_id") or (data.get("identity") or {}).get("id") or "").strip()
        if not raw_pid:
            continue

        title = str((data.get("name") or {}).get("text") or "").strip()
        raw_brand = str((data.get("brand_name") or {}).get("text") or "").strip()
        if not title or not _is_target_diecast_text(f"{raw_brand} {title}"):
            continue
        brand = _infer_diecast_brand(f"{raw_brand} {title}")
        if brand == "Matchbox":
            lowered_combo = f"{raw_brand} {title}".lower()
            if (
                "sticks" in lowered_combo
                or "safety match" in lowered_combo
                or (
                    raw_brand.lower() not in {"matchbox", "mattel", ""}
                    and not any(
                        tok in lowered_combo
                        for tok in ("die cast", "die-cast", "diecast", "1:64", "toy car", "mattel", "moving parts")
                    )
                )
            ):
                continue

        raw_inv = data.get("inventory")
        if raw_inv is None or raw_inv == "":
            stock_qty: int | None = None
        else:
            try:
                stock_qty = int(raw_inv)
            except (TypeError, ValueError):
                stock_qty = 0

        is_sold_out = bool(data.get("is_sold_out", False))
        prod_state = str(data.get("product_state") or "").lower()
        unavailable_state = prod_state in {"out_of_stock", "coming_soon", "unavailable"}
        has_stock = True if stock_qty is None else stock_qty > 0
        in_stock = (not is_sold_out) and (not unavailable_state) and has_stock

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


def _post_blinkit_via_curl(
    url: str,
    lat: str,
    lon: str,
    proxy: str | None = None,
) -> dict[str, Any] | None:
    """Fallback to system curl when Cloudflare blocks Python requests TLS fingerprint."""
    curl_bin = shutil.which("curl") or shutil.which("curl.exe")
    if not curl_bin:
        return None

    cmd = [
        curl_bin,
        "-sS",
        "--max-time",
        str(config.REQUEST_TIMEOUT_SECONDS),
        "-w",
        "\n%{http_code}",
        "-X",
        "POST",
        url,
        "-H",
        f"User-Agent: {_BROWSER_UA}",
        "-H",
        "Accept: application/json, text/plain, */*",
        "-H",
        "Accept-Language: en-IN,en;q=0.9",
        "-H",
        "Origin: https://blinkit.com",
        "-H",
        "Referer: https://blinkit.com/",
        "-H",
        f"lat: {str(lat).strip()}",
        "-H",
        f"lon: {str(lon).strip()}",
        "-H",
        "app_client: consumer_web",
        "-H",
        "Content-Type: application/json",
        "-d",
        "{}",
    ]
    if proxy:
        cmd.extend(["--proxy", proxy.strip()])

    try:
        res = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=config.REQUEST_TIMEOUT_SECONDS + 5,
        )
    except Exception as exc:
        logger.debug("[Blinkit] curl fallback failed: %s", exc)
        return None

    if res.returncode != 0 or "\n" not in res.stdout:
        return None
    body, status_str = res.stdout.rsplit("\n", 1)
    if status_str.strip() != "200":
        logger.debug("[Blinkit] curl fallback HTTP %s", status_str.strip())
        return None
    try:
        data = json.loads(body)
        return data if isinstance(data, dict) else None
    except ValueError:
        return None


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

    queries = getattr(config, "BLINKIT_SEARCH_QUERIES", ("hot wheels",))
    products: dict[str, Product] = {}
    use_curl = False

    def _fetch_blinkit_query_via_curl(query: str) -> dict[str, Product]:
        q_products: dict[str, Product] = {}
        q_url: str | None = (
            f"https://blinkit.com/v1/layout/search?q={quote_plus(query)}&search_type=type_to_search"
            if queries != ("hot wheels",)
            else config.BLINKIT_SEARCH_URL
        )
        for page in range(1, config.BLINKIT_MAX_PAGES + 1):
            if not q_url:
                break
            q_payload = _post_blinkit_via_curl(q_url, lat=lat, lon=lon, proxy=proxy)
            if q_payload is None:
                break
            page_products, next_u = parse_blinkit_payload(q_payload)
            for pid, prod in page_products.items():
                existing = q_products.get(pid)
                if existing is None or (prod.in_stock and not existing.in_stock):
                    q_products[pid] = prod
            logger.debug("[Blinkit %r] page %d -> %d HW items", query, page, len(page_products))
            if not page_products or not next_u:
                break
            q_url = next_u if next_u.startswith("http") else f"https://blinkit.com{next_u}"
        return q_products

    for q_idx, query in enumerate(queries):
        if use_curl:
            remaining = queries[q_idx:]
            with ThreadPoolExecutor(max_workers=min(4, len(remaining))) as pool:
                for q_prods in pool.map(_fetch_blinkit_query_via_curl, remaining):
                    for pid, prod in q_prods.items():
                        existing = products.get(pid)
                        if existing is None or (prod.in_stock and not existing.in_stock):
                            products[pid] = prod
            break
        if q_idx > 0:
            time.sleep(0.05)
        url: str | None = (
            f"https://blinkit.com/v1/layout/search?q={quote_plus(query)}&search_type=type_to_search"
            if queries != ("hot wheels",)
            else config.BLINKIT_SEARCH_URL
        )
        for page in range(1, config.BLINKIT_MAX_PAGES + 1):
            if not url:
                break
            payload: dict[str, Any] | None = None
            resp = session.post(url, json={}, timeout=config.REQUEST_TIMEOUT_SECONDS)
            if resp.status_code == 403:
                payload = _post_blinkit_via_curl(url, lat=lat, lon=lon, proxy=proxy)
                if payload is not None:
                    use_curl = True
                else:
                    if not proxy:
                        raise RuntimeError(
                            "Blinkit returned 403 Forbidden (likely Cloudflare/datacenter IP block; "
                            "set BLINKIT_PROXY or run Blinkit from an Indian IP)"
                        )
                    resp.raise_for_status()
            else:
                resp.raise_for_status()
                payload = resp.json()

            page_products, next_url = parse_blinkit_payload(payload or {})
            for pid, prod in page_products.items():
                existing = products.get(pid)
                if existing is None or (prod.in_stock and not existing.in_stock):
                    products[pid] = prod
            logger.debug("[Blinkit %r] page %d -> %d HW items", query, page, len(page_products))
            if not page_products or not next_url:
                break
            url = next_url if next_url.startswith("http") else f"https://blinkit.com{next_url}"
            if use_curl:
                # Finish remaining pages for this query via curl before parallelizing rest
                payload_pg = _post_blinkit_via_curl(url, lat=lat, lon=lon, proxy=proxy)
                if payload_pg is not None:
                    more_prods, _ = parse_blinkit_payload(payload_pg)
                    for pid, prod in more_prods.items():
                        existing = products.get(pid)
                        if existing is None or (prod.in_stock and not existing.in_stock):
                            products[pid] = prod
                break
            time.sleep(0.05)

    return products


def _iter_flipkart_products_from_state(state: dict[str, Any]) -> list[dict[str, Any]]:
    """Collect product dicts across all Flipkart pageDataV4 widget slots."""
    data_map = state.get("pageDataV4", {}).get("page", {}).get("data", {})
    if not isinstance(data_map, dict):
        return []
    collected: list[dict[str, Any]] = []
    for slot_list in data_map.values():
        if not isinstance(slot_list, list):
            continue
        for slot in slot_list:
            if not isinstance(slot, dict):
                continue
            widget_data = (slot.get("widget") or {}).get("data") or {}
            for item in widget_data.get("products") or []:
                if isinstance(item, dict):
                    collected.append(item)
    return collected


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
    products: dict[str, Product] = {}

    for item in _iter_flipkart_products_from_state(state):
        val = (item.get("productInfo") or {}).get("value") or {}
        raw_id = str(val.get("id") or "").strip()
        titles = val.get("titles") or {}
        title = str(titles.get("title") or "").strip()
        super_title = str(titles.get("superTitle") or "").strip()
        subtitle = str(titles.get("subtitle") or "").strip()
        if not raw_id or not title or not _is_target_diecast_text(f"{super_title} {title}"):
            continue

        # Reject third-party clone brands (e.g. CountryLink/Arizuul/calyxia) stuffing brand names in titles.
        if super_title and not _is_target_diecast_text(super_title) and "mattel" not in super_title.lower():
            continue
        brand = _infer_diecast_brand(f"{super_title} {title}")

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

        pack_count: int | None = None
        pack_m = re.search(r"pack\s+of\s*:?\s*(\d+)", subtitle, re.I)
        if pack_m:
            try:
                cnt = int(pack_m.group(1))
                if cnt > 0:
                    pack_count = cnt
            except ValueError:
                pass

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
            brand=brand,
            price=price,
            mrp=mrp,
            url=full_url,
            in_stock=in_stock,
            stock_qty=None,
            store="Flipkart",
            pack_count=pack_count,
        )

    return products


def _fetch_flipkart_single_url(url: str) -> dict[str, Product]:
    session = _create_http_session(("GET",))
    session.headers.update(
        {
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        }
    )
    resp = session.get(url, timeout=config.REQUEST_TIMEOUT_SECONDS)
    resp.raise_for_status()
    return parse_flipkart_html(resp.text)


def fetch_flipkart_products() -> dict[str, Product]:
    """Fetch Hot Wheels listings concurrently across Flipkart search pages."""
    urls = list(config.FLIPKART_SEARCH_URLS)
    products: dict[str, Product] = {}
    pages_succeeded = 0
    last_exc: Exception | None = None

    with ThreadPoolExecutor(max_workers=min(6, len(urls))) as pool:
        futures = {pool.submit(_fetch_flipkart_single_url, url): url for url in urls}
        for fut in as_completed(futures):
            url = futures[fut]
            try:
                parsed = fut.result()
                pages_succeeded += 1
                for pid, prod in parsed.items():
                    existing = products.get(pid)
                    if existing is None or (prod.in_stock and not existing.in_stock):
                        products[pid] = prod
            except Exception as exc:
                last_exc = exc
                logger.warning("[Flipkart] query failed (%s): %s", url, exc)

    if pages_succeeded == 0 and last_exc is not None:
        raise last_exc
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


def parse_karzanddolls_html(
    page_html: str,
    category_path: str = "",
) -> dict[str, Product]:
    """Extract Hot Wheels listings from a Karz and Dolls Next.js __NEXT_DATA__ page."""
    match = re.search(
        r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>',
        page_html,
        re.S,
    )
    if not match:
        return {}

    payload = json.loads(match.group(1))
    items = (
        payload.get("props", {})
        .get("pageProps", {})
        .get("products")
        or []
    )
    cat_hint = category_path.strip("/").split("/")[-1].replace("-", " ") if category_path else ""

    products: dict[str, Product] = {}
    for item in items:
        if not isinstance(item, dict):
            continue
        raw_id = str(item.get("pid") or item.get("id") or "").strip()
        title = _normalize_space(str(item.get("pro_name") or ""))
        if not raw_id or not title:
            continue

        sname = _normalize_space(str(item.get("product_sname") or ""))
        series_parts = [p for p in (sname, cat_hint) if p]
        series = " | ".join(series_parts)

        mrp = _clean_price(item.get("act_price"))
        price = _clean_price(item.get("dis_price")) or mrp
        if not mrp:
            mrp = price

        try:
            in_stock = int(item.get("in_stock") or 0) > 0
        except (TypeError, ValueError):
            in_stock = False

        raw_slug = str(item.get("slug") or "").strip()
        encoded_slug = quote(raw_slug, safe="-_")
        url = (
            f"{config.KARZANDDOLLS_BASE_URL}/details/{encoded_slug}?pid={quote_plus(raw_id)}"
            if encoded_slug
            else f"{config.KARZANDDOLLS_BASE_URL}/hot-wheels/mainlines"
        )

        brand = _infer_diecast_brand(f"{category_path} {sname} {title}")
        key = f"karzanddolls:{raw_id}"
        products[key] = Product(
            product_id=key,
            title=title,
            brand=brand,
            price=price,
            mrp=mrp,
            url=url,
            in_stock=in_stock,
            stock_qty=None,
            store="Karz and Dolls",
            series=series,
        )

    return products


def _fetch_karzanddolls_category(path: str) -> dict[str, Product]:
    session = _create_http_session(("GET",))
    session.headers.update(
        {
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        }
    )
    url = f"{config.KARZANDDOLLS_BASE_URL}{path}"
    resp = session.get(url, timeout=config.REQUEST_TIMEOUT_SECONDS)
    if resp.status_code == 404:
        return {}
    resp.raise_for_status()
    return parse_karzanddolls_html(resp.text, category_path=path)


def fetch_karzanddolls_products() -> dict[str, Product]:
    """Fetch Hot Wheels listings concurrently across Karz and Dolls category pages."""
    paths = list(config.KARZANDDOLLS_CATEGORY_PATHS)
    products: dict[str, Product] = {}
    pages_succeeded = 0
    last_exc: Exception | None = None

    with ThreadPoolExecutor(max_workers=min(8, len(paths))) as pool:
        futures = {pool.submit(_fetch_karzanddolls_category, path): path for path in paths}
        for fut in as_completed(futures):
            path = futures[fut]
            try:
                parsed = fut.result()
                pages_succeeded += 1
                for pid, prod in parsed.items():
                    existing = products.get(pid)
                    if existing is None or (prod.in_stock and not existing.in_stock):
                        products[pid] = prod
            except Exception as exc:
                last_exc = exc
                logger.warning("[Karz and Dolls] failed %s (%s).", path, exc)

    if pages_succeeded == 0 and last_exc is not None:
        raise last_exc
    return products


def parse_redliner_html(page_html: str) -> tuple[dict[str, Product], int]:
    """Extract Hot Wheels listings and total page count from Redliner browse HTML."""
    total_pages = 1
    page_m = re.search(r"Page\s+\d+\s+of\s+(\d+)", page_html, re.I)
    if page_m:
        try:
            total_pages = max(1, int(page_m.group(1)))
        except ValueError:
            total_pages = 1

    blocks = re.split(r'(?=<a\s+href="https://redliner\.in/listing/\d+)', page_html)
    products: dict[str, Product] = {}

    for raw_block in blocks[1:]:
        card = raw_block.split("</a>", 1)[0]
        url_m = re.search(r'href="(https://redliner\.in/listing/(\d+)/[^"]*)"', card)
        if not url_m:
            continue
        url = url_m.group(1).strip()
        listing_id = url_m.group(2).strip()

        title_m = re.search(r'class="listing-title[^"]*"[^>]*>(.*?)</h\d>', card, re.S)
        title = _strip_html(title_m.group(1)) if title_m else ""
        if not title:
            continue

        cat_m = re.search(r'class="listing-category[^"]*"[^>]*>(.*?)</span>', card, re.S)
        category = _strip_html(cat_m.group(1)) if cat_m else ""

        stk_m = re.search(
            r'class="listing-stock-subtle[^"]*"[^>]*>.*?(\d+)\s*left',
            card,
            re.S | re.I,
        )
        stock_qty: int | None = int(stk_m.group(1)) if stk_m else None

        price_block_m = re.search(r'class="listing-price[^"]*"[^>]*>(.*?)</p>', card, re.S)
        price_block = _strip_html(price_block_m.group(1)) if price_block_m else ""
        sold_out = "sold out" in price_block.lower() or stock_qty == 0

        price_m = re.search(r"(?:Rs\.?|₹)\s*([\d,]+(?:\.\d+)?)", price_block, re.I)
        price = _clean_price(price_m.group(1)) if price_m else ""

        brand = _infer_diecast_brand(f"{category} {title}")
        key = f"redliner:{listing_id}"
        products[key] = Product(
            product_id=key,
            title=title,
            brand=brand,
            price=price,
            mrp=price,
            url=url,
            in_stock=(not sold_out) and bool(price),
            stock_qty=stock_qty,
            store="Redliner",
            series=category,
        )

    return products, total_pages


def _fetch_redliner_page(page: int) -> tuple[dict[str, Product], int]:
    session = _create_http_session(("GET",))
    session.headers.update(
        {
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        }
    )
    params: list[tuple[str, str]] = [
        ("in_stock", "1"),
        ("mrp", "1"),
        ("sort", "newest"),
        ("page", str(page)),
    ]
    for cat in config.REDLINER_CATEGORIES:
        params.append(("category[]", cat))
    resp = session.get(
        config.REDLINER_BROWSE_URL,
        params=params,
        timeout=config.REQUEST_TIMEOUT_SECONDS,
    )
    resp.raise_for_status()
    return parse_redliner_html(resp.text)


def fetch_redliner_products() -> dict[str, Product]:
    """Fetch in-stock MRP Hot Wheels listings concurrently from Redliner."""
    max_pages = max(1, getattr(config, "REDLINER_MAX_PAGES", 12))
    products, discovered_pages = _fetch_redliner_page(1)
    total_pages = min(max_pages, discovered_pages)
    if total_pages <= 1 or not products:
        return products

    with ThreadPoolExecutor(max_workers=min(6, total_pages - 1)) as pool:
        futures = {pool.submit(_fetch_redliner_page, p): p for p in range(2, total_pages + 1)}
        for fut in as_completed(futures):
            page = futures[fut]
            try:
                parsed, _ = fut.result()
                products.update(parsed)
            except Exception as exc:
                logger.warning("[Redliner] page %d failed (%s).", page, exc)

    return products


def parse_circle_payload(items: list[dict[str, Any]]) -> dict[str, Product]:
    """Extract Hot Wheels listings from Circle's Supabase products_unified JSON."""
    products: dict[str, Product] = {}
    for item in items:
        if not isinstance(item, dict):
            continue
        raw_id = str(item.get("id") or "").strip()
        title = _normalize_space(str(item.get("name") or ""))
        if not raw_id or not title:
            continue

        status = str(item.get("product_status") or "").lower()
        display = str(item.get("product_display") or "").upper()
        in_stock = status == "active" and display == "Y"

        price = _clean_price(item.get("price"))
        mrp = _clean_price(item.get("original_price")) or price

        attrs = item.get("attributes") or {}
        hw_series = attrs.get("hw_series") if isinstance(attrs, dict) else None
        series_tokens: list[str] = []
        if isinstance(hw_series, list):
            series_tokens.extend(str(s) for s in hw_series if s)
        specs = item.get("specifications") or []
        if isinstance(specs, list):
            for spec in specs:
                if isinstance(spec, dict) and str(spec.get("key") or "").lower() == "series":
                    val = str(spec.get("value") or "").strip()
                    if val:
                        series_tokens.append(val)

        dynamic_data = item.get("dynamic_data") or {}
        included = dynamic_data.get("included") if isinstance(dynamic_data, dict) else {}
        pack_count: int | None = None
        included_models = ""
        if isinstance(included, dict):
            raw_count = included.get("how_many_cars_are_included")
            if raw_count not in (None, ""):
                try:
                    parsed_cnt = int(float(str(raw_count)))
                    if parsed_cnt > 0:
                        pack_count = parsed_cnt
                except (TypeError, ValueError):
                    pass
            elif included.get("whats_included") == ["Single Car Included"]:
                pack_count = 1
            raw_models = included.get("which_cars_are_included")
            if isinstance(raw_models, str) and raw_models.strip():
                included_models = _normalize_space(raw_models)

        series_str = " | ".join(series_tokens)
        cat_id = item.get("category_id")
        if cat_id is not None and cat_id != config.CIRCLE_HOT_WHEELS_CATEGORY_ID:
            if not _is_target_diecast_text(f"{title} {series_str}"):
                continue
        brand = _infer_diecast_brand(f"{title} {series_str}")

        url_key = str(item.get("product_url_key") or raw_id).strip()
        key = f"circle:{raw_id}"
        products[key] = Product(
            product_id=key,
            title=title,
            brand=brand,
            price=price,
            mrp=mrp,
            url=f"https://www.circlestore.in/product/{quote(url_key, safe='-_')}",
            in_stock=in_stock,
            stock_qty=None,
            store="Circle",
            series=series_str,
            pack_count=pack_count,
            included_models=included_models,
            condition=str(item.get("condition") or "").strip(),
        )

    return products


def _fetch_circle_query(params: dict[str, str]) -> dict[str, Product]:
    session = _create_http_session(("GET",))
    session.headers.update(
        {
            "apikey": config.CIRCLE_PUBLIC_KEY,
            "Authorization": f"Bearer {config.CIRCLE_PUBLIC_KEY}",
            "Accept": "application/json",
        }
    )
    resp = session.get(
        config.CIRCLE_API_URL,
        params=params,
        timeout=config.REQUEST_TIMEOUT_SECONDS,
    )
    resp.raise_for_status()
    payload = resp.json()
    return parse_circle_payload(payload) if isinstance(payload, list) else {}


def fetch_circle_products() -> dict[str, Product]:
    """Fetch active Hot Wheels listings concurrently from Circle (circlestore.in)."""
    select_cols = (
        "id,name,price,original_price,condition,product_status,product_display,"
        "category_id,product_url_key,attributes,specifications,dynamic_data"
    )
    queries = (
        {
            "select": select_cols,
            "product_status": "eq.Active",
            "product_display": "eq.Y",
            "category_id": f"eq.{config.CIRCLE_HOT_WHEELS_CATEGORY_ID}",
            "price": f"lte.{config.MRP_MAINLINE_SINGLE}",
            "order": "updated_at.desc.nullslast",
            "limit": str(config.CIRCLE_LOW_PRICE_LIMIT),
        },
        {
            "select": select_cols,
            "product_status": "eq.Active",
            "product_display": "eq.Y",
            "category_id": f"eq.{config.CIRCLE_HOT_WHEELS_CATEGORY_ID}",
            "price": f"gt.{config.MRP_MAINLINE_SINGLE}",
            "and": f"(price.lte.{config.MRP_F1_10PACK})",
            "order": "updated_at.desc.nullslast",
            "limit": str(config.CIRCLE_HIGH_PRICE_LIMIT),
        },
        {
            "select": select_cols,
            "product_status": "eq.Active",
            "product_display": "eq.Y",
            "category_id": f"eq.{config.CIRCLE_DIECAST_CATEGORY_ID}",
            "or": "(name.ilike.*majorette*,name.ilike.*matchbox*,name.ilike.*cca*,name.ilike.*cool chic*)",
            "price": f"lte.{config.MRP_10PACK}",
            "order": "updated_at.desc.nullslast",
            "limit": "300",
        },
        {
            "select": select_cols,
            "product_status": "eq.Active",
            "product_display": "eq.Y",
            "category_id": f"neq.{config.CIRCLE_HOT_WHEELS_CATEGORY_ID}",
            "or": "(name.ilike.*hot wheel*,name.ilike.*hotwheel*,name.ilike.*majorette*,name.ilike.*matchbox*)",
            "price": f"lte.{config.MRP_10PACK}",
            "order": "updated_at.desc.nullslast",
            "limit": "150",
        },
    )

    products: dict[str, Product] = {}
    queries_succeeded = 0
    last_exc: Exception | None = None

    with ThreadPoolExecutor(max_workers=len(queries)) as pool:
        futures = [pool.submit(_fetch_circle_query, q) for q in queries]
        for fut in as_completed(futures):
            try:
                parsed = fut.result()
                queries_succeeded += 1
                products.update(parsed)
            except Exception as exc:
                last_exc = exc
                logger.warning("[Circle] query failed (%s).", exc)

    if queries_succeeded == 0 and last_exc is not None:
        raise last_exc
    return products


def fetch_all_products_with_errors(
    pincode: str = config.DEFAULT_PINCODE,
    lat: str = config.DEFAULT_LAT,
    lon: str = config.DEFAULT_LON,
    stores: tuple[str, ...] | list[str] | None = None,
    blinkit_proxy: str | None = None,
) -> tuple[dict[str, Product], set[str], dict[str, str]]:
    """Fetch listings concurrently across enabled stores, returning products, successes, and errors."""
    all_products: dict[str, Product] = {}
    succeeded_stores: set[str] = set()
    store_errors: dict[str, str] = {}

    store_fetchers = {
        "FirstCry": lambda: fetch_firstcry_products(pincode=pincode),
        "Blinkit": lambda: fetch_blinkit_products(lat=lat, lon=lon, proxy=blinkit_proxy),
        "Karz and Dolls": fetch_karzanddolls_products,
        "Redliner": fetch_redliner_products,
        "Circle": fetch_circle_products,
        "Flipkart": fetch_flipkart_products,
        "Amazon": fetch_amazon_products,
    }

    target_stores = list(stores if stores is not None else config.ENABLED_STORES)
    valid_stores: list[str] = []
    for store in target_stores:
        if store not in store_fetchers:
            logger.warning("Unknown store %r; skipping.", store)
        else:
            valid_stores.append(store)

    if not valid_stores:
        return all_products, succeeded_stores, store_errors

    with ThreadPoolExecutor(max_workers=len(valid_stores)) as pool:
        futures = {pool.submit(store_fetchers[s]): s for s in valid_stores}
        for fut in as_completed(futures):
            store = futures[fut]
            try:
                items = fut.result()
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
                store_errors[store] = str(exc)
                logger.warning("[%s] fetch failed (%s); skipping this store.", store, exc)

    return all_products, succeeded_stores, store_errors


def fetch_all_products(
    pincode: str = config.DEFAULT_PINCODE,
    lat: str = config.DEFAULT_LAT,
    lon: str = config.DEFAULT_LON,
    stores: tuple[str, ...] | list[str] | None = None,
    blinkit_proxy: str | None = None,
) -> tuple[dict[str, Product], set[str]]:
    """Fetch listings across enabled stores, degrading gracefully per store."""
    all_products, succeeded_stores, _ = fetch_all_products_with_errors(
        pincode=pincode,
        lat=lat,
        lon=lon,
        stores=stores,
        blinkit_proxy=blinkit_proxy,
    )
    return all_products, succeeded_stores
