"""Configuration for the FirstCry Hot Wheels stock & new-listing monitor."""

from pathlib import Path

# Store integration settings
# Only FirstCry and Blinkit (quick delivery) are enabled.
# Standard Flipkart/Amazon catalog listings are disabled because Flipkart Minutes
# (HYPERLOCAL) requires an authenticated hyperlocal session and Amazon Fresh/Now
# returns 0 Hot Wheels listings for 700152.
ENABLED_STORES = ("FirstCry", "Blinkit")

# Default GPS coordinates near pincode 700152 (Panchpota / Dhalua, Kolkata)
DEFAULT_PINCODE = "700152"
DEFAULT_LAT = "22.4676"
DEFAULT_LON = "88.4260"

# FirstCry internal JSON listing & pincode deliverability endpoints
FIRSTCRY_API_URL = (
    "https://www.firstcry.com/svcs/ProductFilter.svc/GetSubcategoryWisePagingProducts"
)
FIRSTCRY_DELIVERY_URL = "https://www.firstcry.com/tatapi/oam/checkdeliveryinfo"
FIRSTCRY_DELIVERY_BATCH_SIZE = 50
FIRSTCRY_REFERER = (
    "https://www.firstcry.com/hot-wheels/toy-cars,-trains-and-vehicles/5/94/113"
)

# Blinkit, Flipkart, and Amazon endpoints
BLINKIT_SEARCH_URL = (
    "https://blinkit.com/v1/layout/search?q=hot+wheels&search_type=type_to_search"
)
BLINKIT_MAX_PAGES = 3
FLIPKART_SEARCH_URLS = (
    "https://www.flipkart.com/search?q=hot+wheels&sort=recency_desc",
    "https://www.flipkart.com/search?q=hot+wheels",
)
AMAZON_SEARCH_URLS = (
    "https://www.amazon.in/s?k=hot+wheels",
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
DIGEST_STATE_FILE = Path(__file__).resolve().parent / "data" / "digest_state.json"
STILL_IN_STOCK_DIGEST_INTERVAL_MINUTES = 30
DIGEST_ITEMS_PER_MESSAGE = 15

# Case-insensitive whole-word/phrase blocklist: matching products are ignored.
# Uses word boundaries in monitor.py so e.g. "track" blocks "Track Set" without
# blocking "Circle Tracker", and "hot wheels city" avoids blocking "Honda City".
HARD_EXCLUDE_KEYWORDS = [
    "monster truck",
    "monster trucks",
    "onster truck",
    "onster trucks",
    "crawler",
    "track",
    "tracks",
    "playset",
    "playsets",
    "launcher",
    "launchers",
    "stunt",
    "stunts",
    "skate",
    "mario kart",
    "color shifters",
    "color-shifters",
    "remote control",
    "rc",
    "pull back",
    "mega bloks",
    "mega construx",
    "hot wheels city",
    "hotwheels city",
    "hopper ball",
    "helicopter",
    "super rigs",
]

# Require listings to match a recognized car brand / licensed model / F1 team
# so fantasy castings and non-car toys are filtered out automatically.
REQUIRE_CAR_BRAND = True

# Known automotive brands (every major make/alias) so mainlines are prioritized
# and recognized uniformly. Matched with word boundaries in monitor.py.
CAR_BRAND_KEYWORDS = [
    # Japanese
    "nissan",
    "datsun",
    "toyota",
    "honda",
    "acura",
    "mazda",
    "subaru",
    "mitsubishi",
    "suzuki",
    "lexus",
    "infiniti",
    "isuzu",
    "daihatsu",
    "scion",
    # German
    "porsche",
    "bmw",
    "mercedes",
    "mercedes-benz",
    "amg",
    "maybach",
    "audi",
    "volkswagen",
    "vw",
    "opel",
    "ruf",
    "smart",
    # Italian
    "ferrari",
    "scuderia ferrari",
    "lamborghini",
    "pagani",
    "maserati",
    "alfa romeo",
    "fiat",
    "lancia",
    "abarth",
    "de tomaso",
    "pininfarina",
    # British
    "mclaren",
    "aston martin",
    "lotus",
    "jaguar",
    "bentley",
    "rolls-royce",
    "rolls royce",
    "land rover",
    "range rover",
    "mini cooper",
    "mini jcw",
    "austin mini",
    "morris mini",
    "mg",
    "triumph",
    "tvr",
    "morgan",
    "gordon murray",
    "mcmurtry",
    "austin",
    "morris",
    "vauxhall",
    "ariel",
    "bac",
    "ginetta",
    "noble",
    "brabham",
    "radford",
    # American
    "ford",
    "chevrolet",
    "chevy",
    "chevelle",
    "camaro",
    "corvette",
    "dodge",
    "plymouth",
    "pontiac",
    "buick",
    "cadillac",
    "chrysler",
    "jeep",
    "ram",
    "gmc",
    "tesla",
    "rivian",
    "lucid",
    "shelby",
    "oldsmobile",
    "mercury",
    "lincoln",
    "hummer",
    "studebaker",
    "delorean",
    "dmc",
    "hennessey",
    "saleen",
    "czinger",
    "amc",
    "packard",
    "hudson",
    "saturn",
    # French / Swedish / European / Korean / Australian / Indian / Other
    "bugatti",
    "koenigsegg",
    "renault",
    "peugeot",
    "citroen",
    "alpine",
    "rimac",
    "polestar",
    "volvo",
    "saab",
    "hyundai",
    "kia",
    "genesis",
    "holden",
    "skoda",
    "seat",
    "cupra",
    "dacia",
    "spyker",
    "donkervoort",
    "zenvo",
    "w motors",
    "lykan",
    "byd",
    "nio",
    "zeekr",
    "tata",
    "mahindra",
    "maruti",
    "hindustan",
]

# Standalone licensed car model / F1 team names used when titles omit the make
CAR_MODEL_KEYWORDS = [
    "dino 206",
    "skyline",
    "supra",
    "civic",
    "rx-7",
    "gt-r",
    "911",
    "rs 6",
    "rs6",
    "mustang",
    "firebird",
    "el camino",
    "impala",
    "bel air",
    "charger",
    "challenger",
    "viper",
    "road runner",
    "bronco",
    "f-150",
    "silverado",
    "wrangler",
    "defender",
    "countach",
    "aventador",
    "huracan",
    "f40",
    "laferrari",
    "chiron",
    "veyron",
    "senna",
    "taycan",
    "panamera",
    "cayenne",
    "nsx",
    "s2000",
    "silvia",
    "miata",
    "mx-5",
    "impreza",
    "wrx",
    "eclipse",
    "beetle",
    "scirocco",
    "toronado",
    "bat",
    "batman",
    "batmobile",
    "bat-mobile",
    "bat boat",
    "batwing",
    "batcycle",
    "batpod",
    "batcopter",
    "formula 1",
    "formula one",
    "f1",
    "red bull racing",
    "williams racing",
    "haas",
    "sauber",
]

# Movie, TV, and gaming media-related Hot Wheels cars (Fast & Furious, Knight Rider, etc.)
MEDIA_CAR_KEYWORDS = [
    "fast & furious",
    "fast and furious",
    "k.i.t.t.",
    "kitt",
    "knight rider",
    "ecto-1",
    "ecto 1",
    "ghostbusters",
    "back to the future",
    "time machine",
    "james bond",
    "007",
    "party wagon",
    "tmnt",
    "ninja turtles",
    "pizza planet",
    "guinevere",
    "mystery machine",
    "scooby-doo",
    "scooby doo",
    "bumblebee",
    "optimus prime",
    "transformers",
    "gran turismo",
    "forza",
    "need for speed",
    "initial d",
    "a-team",
    "dukes of hazzard",
    "general lee",
    "jurassic",
    "mad max",
    "cyberpunk",
    "quadra",
    "flintstones",
    "jetsons",
    "snoopy",
    "barbie",
    "screen time",
    "pop culture",
]

ALLOWED_CAR_KEYWORDS = [
    *CAR_BRAND_KEYWORDS,
    *CAR_MODEL_KEYWORDS,
    *MEDIA_CAR_KEYWORDS,
]

# Priority series, packs, and iconic model names + all known car brands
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
    "skyline",
    "supra",
    "civic",
    "rx-7",
    "gt-r",
    "911",
    "mustang",
    *CAR_BRAND_KEYWORDS,
]

# Telegram settings
TELEGRAM_API_BASE = "https://api.telegram.org/bot"
TELEGRAM_INTER_MESSAGE_DELAY_SECONDS = 0.6
TELEGRAM_MAX_RETRIES = 4
