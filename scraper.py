"""FirstCry Hot Wheels scraper using the internal ProductFilter JSON endpoint."""

from __future__ import annotations

from dataclasses import dataclass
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


@dataclass(frozen=True)
class Product:
    """Normalized representation of a FirstCry product listing."""

    product_id: str
    title: str
    brand: str
    price: str
    mrp: str
    url: str
    in_stock: bool
    stock_qty: int

    def to_state_dict(self) -> dict[str, Any]:
        """Serialize fields persisted in data/seen_products.json."""
        return {
            "title": self.title,
            "price": self.price,
            "mrp": self.mrp,
            "url": self.url,
            "in_stock": self.in_stock,
        }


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


def build_product_url(raw: dict[str, Any]) -> str:
    """Construct the canonical FirstCry direct product URL."""
    pinf_id = str(raw.get("PInfId") or raw.get("PId") or "").strip()
    if str(raw.get("ofrTp", "")).lower() == "combooffer":
        return f"https://www.firstcry.com/combopack.aspx?proid={pinf_id}"
    brand_slug = replace_symbols(str(raw.get("BNm") or "hot-wheels"))
    title_slug = replace_symbols(str(raw.get("PNm") or "product"))
    return f"https://www.firstcry.com/{brand_slug}/{title_slug}/{pinf_id}/product-detail"


def _build_session(pincode: str) -> requests.Session:
    session = requests.Session()
    retry = Retry(
        total=config.MAX_RETRIES,
        backoff_factor=1.0,
        status_forcelist=(429, 500, 502, 503, 504),
        allowed_methods=("GET",),
    )
    adapter = HTTPAdapter(max_retries=retry)
    session.mount("https://", adapter)
    session.mount("http://", adapter)

    session.headers.update(
        {
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/131.0.0.0 Safari/537.36"
            ),
            "Accept": "application/json, text/javascript, */*; q=0.01",
            "Accept-Language": "en-US,en;q=0.9",
            "X-Requested-With": "XMLHttpRequest",
            "Referer": config.FIRSTCRY_REFERER,
        }
    )
    if pincode and pincode != "0":
        session.cookies.set("globalPincode", pincode, domain=".firstcry.com", path="/")
    return session


def _build_query_params(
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


def _parse_product(raw: dict[str, Any]) -> Product | None:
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
        url=build_product_url(raw),
        in_stock=stock_qty > 0,
        stock_qty=stock_qty,
    )


def fetch_all_products(pincode: str = "0") -> dict[str, Product]:
    """Fetch all Hot Wheels listings across configured FirstCry targets."""
    normalized_pcode = (pincode or "").strip() or "0"
    session = _build_session(normalized_pcode)
    products: dict[str, Product] = {}

    for cat_id, subcat_id, brand_id, label in config.LISTING_TARGETS:
        page_no = 1
        while True:
            params = _build_query_params(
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
                parsed = _parse_product(raw_item)
                if parsed is not None:
                    products[parsed.product_id] = parsed

            logger.debug(
                "[%s] page %d -> %d items (total unique: %d)",
                label,
                page_no,
                len(items),
                len(products),
            )
            if len(items) < config.PAGE_SIZE:
                break
            page_no += 1
            time.sleep(0.15)

    return products
