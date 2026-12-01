"""Configuration for the FirstCry Hot Wheels stock & new-listing monitor."""

from pathlib import Path

# FirstCry internal JSON listing endpoint discovered during live recon
FIRSTCRY_API_URL = (
    "https://www.firstcry.com/svcs/ProductFilter.svc/GetSubcategoryWisePagingProducts"
)
FIRSTCRY_REFERER = (
    "https://www.firstcry.com/hot-wheels/toy-cars,-trains-and-vehicles/5/94/113"
)

# Listing targets: (CatId, SubCatId, BrandId, Label)
# Note: CatId="5", SubCatId="" (0/0/113) is a superset of CatId="5", SubCatId="94" (5/94/113).
LISTING_TARGETS = [
    ("5", "", "113", "Hot Wheels (0/0/113)"),
]

PAGE_SIZE = 20
SORT_EXPRESSION = "NewArrivals"
REQUEST_TIMEOUT_SECONDS = 20
MAX_RETRIES = 3

STATE_FILE = Path(__file__).resolve().parent / "data" / "seen_products.json"

# Case-insensitive blocklist: any product whose title contains one of these is ignored.
HARD_EXCLUDE_KEYWORDS = [
    "monster truck",
    "monster trucks",
    "crawler",
    "track",
    "playset",
    "launcher",
    "stunt",
    "skate",
    "mario kart",
    "color shifters",
    "remote control",
    "rc ",
    "pull back",
    "mega bloks",
    "mega construx",
    "city",
]

# Case-insensitive priority keywords: matching products are tagged as "🔥 PRIORITY".
PRIORITY_KEYWORDS = [
    "pantone",
    "silver series",
    "silvia",
    "pack of 5",
    "5 pack",
    "5-pack",
    "bundle of 5",
    "premium",
    "car culture",
    "boulevard",
    "pop culture",
    "vintage club",
    "formula 1",
    "f1",
    "porsche",
    "nissan",
    "toyota",
    "honda",
    "mazda",
    "subaru",
    "mitsubishi",
    "ferrari",
    "lamborghini",
    "mercedes",
    "bmw",
    "audi",
    "ford",
    "chevrolet",
    "dodge",
    "mclaren",
    "aston martin",
    "bugatti",
    "pagani",
    "volkswagen",
    "koenigsegg",
    "skyline",
    "supra",
    "civic",
    "rx-7",
    "gt-r",
    "911",
    "corvette",
    "mustang",
]

# Telegram settings
TELEGRAM_API_BASE = "https://api.telegram.org/bot"
TELEGRAM_INTER_MESSAGE_DELAY_SECONDS = 0.6
TELEGRAM_MAX_RETRIES = 4
