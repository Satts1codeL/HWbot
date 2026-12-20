"""Configuration for the FirstCry Hot Wheels stock & new-listing monitor."""

from pathlib import Path

# Store integration settings
# Enabled stores: FirstCry, Blinkit (quick delivery), Karz and Dolls, Redliner,
# Circle (circlestore.in), and Flipkart (with strict tier-aware MRP filtering).
ENABLED_STORES = (
    "FirstCry",
    "Blinkit",
    "Karz and Dolls",
    "Redliner",
    "Circle",
    "Flipkart",
)

# Optional Hot Wheels tier filter: empty tuple () monitors all tiers.
# Valid canonical tiers: "mainline", "silver", "premium", "team-transport", "pack"
ENABLED_TIERS: tuple[str, ...] = ()

# Default alert ordering: "priority", "price", "store", "tier", or "discount"
DEFAULT_ALERT_SORT = "priority"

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
BLINKIT_SEARCH_QUERIES = (
    "hot wheels",
    "hotwheels",
    "hot wheels car",
    "hot wheels 5 pack",
    "majorette",
    "matchbox car",
    "cca diecast",
)
BLINKIT_MAX_PAGES = 2
FLIPKART_SEARCH_URLS = (
    "https://www.flipkart.com/search?q=hot+wheels&p%5B%5D=facets.brand%255B%255D%3DHOT%2BWHEELS&sort=recency_desc",
    "https://www.flipkart.com/search?q=hot+wheels&p%5B%5D=facets.brand%255B%255D%3DHOT%2BWHEELS&sort=price_asc&page=1",
    "https://www.flipkart.com/search?q=hot+wheels&p%5B%5D=facets.brand%255B%255D%3DHOT%2BWHEELS&sort=price_asc&page=2",
    "https://www.flipkart.com/search?q=hot+wheels&p%5B%5D=facets.brand%255B%255D%3DHOT%2BWHEELS&sort=price_asc&page=3",
    "https://www.flipkart.com/search?q=hot+wheels&p%5B%5D=facets.brand%255B%255D%3DHOT%2BWHEELS&sort=popularity",
    "https://www.flipkart.com/search?q=hot+wheels+silver+series&sort=price_asc",
    "https://www.flipkart.com/search?q=hot+wheels+premium&sort=price_asc",
    "https://www.flipkart.com/search?q=hot+wheels+5+pack&sort=price_asc",
    "https://www.flipkart.com/search?q=hot+wheels&p%5B%5D=facets.price_range.from%3DMin&p%5B%5D=facets.price_range.to%3D300",
    "https://www.flipkart.com/search?q=majorette+diecast+car&p%5B%5D=facets.brand%255B%255D%3DMajorette&sort=price_asc",
    "https://www.flipkart.com/search?q=matchbox+diecast+car&p%5B%5D=facets.brand%255B%255D%3DMatchbox&sort=price_asc",
    "https://www.flipkart.com/search?q=cca+diecast+car&sort=price_asc",
)
AMAZON_SEARCH_URLS = (
    "https://www.amazon.in/s?k=hot+wheels",
)

# Karz and Dolls, Redliner, and Circle (circlestore.in) endpoints
KARZANDDOLLS_BASE_URL = "https://www.karzanddolls.com"
KARZANDDOLLS_CATEGORY_PATHS = (
    "/hot-wheels/mainlines",
    "/hot-wheels/car-culture",
    "/hot-wheels/boulevard-series",
    "/hot-wheels/pop-culture",
    "/hot-wheels/fast-and-furious",
    "/hot-wheels/card-art-premiums",
    "/hot-wheels/team-transport",
    "/hot-wheels/gift-pack",
    "/hot-wheels/character-cars",
    "/hot-wheels/disney-cars",
    "/majorette/majorette-basic-cars",
    "/majorette/majorette-premium-cars",
    "/majorette/majorette-giftset",
    "/majorette/majorette-transport",
    "/matchbox/matchbox-basic-cars",
    "/matchbox/matchbox-moving-parts",
    "/matchbox/matchbox-superfast",
    "/matchbox/matchbox-convoys",
    "/matchbox/matchbox-working-rigs",
)

REDLINER_BROWSE_URL = "https://redliner.in/browse.php"
REDLINER_CATEGORIES = (
    "hw-mainline",
    "hw-silver-series",
    "hw-premium",
    "hw-tt",
    "hw-5pack",
    "hw-dual-pack",
    "treasure-hunt",
    "super-treasure-hunt",
    "majorette",
    "matchbox",
    "cca",
)
REDLINER_MAX_PAGES = 12

CIRCLE_API_URL = "https://circleapi.circlestore.in/rest/v1/products_unified"
CIRCLE_PUBLIC_KEY = "sb_publishable_30W0gBBZy5F_DYBuNTiXFQ_NjkZGIKL"
CIRCLE_HOT_WHEELS_CATEGORY_ID = 140
CIRCLE_DIECAST_CATEGORY_ID = 134
CIRCLE_LOW_PRICE_LIMIT = 500
CIRCLE_HIGH_PRICE_LIMIT = 400

# Optional diecast brand filter: empty tuple () monitors all supported brands.
# Valid canonical brands: "hotwheels", "majorette", "matchbox", "cca"
ENABLED_BRANDS: tuple[str, ...] = ()

# Optional static target watchlist (merged with Telegram /watch targets).
# Example: ("Ferrari F40", "Skyline R34", "Porsche 911 GT3")
WATCH_TARGETS: tuple[str, ...] = ()
SEARCH_MAX_RESULTS = 20

# Partial/search-ranked marketplaces can rotate items off page 1 between polls;
# wait this many consecutive missing polls before marking an item out of stock.
PARTIAL_CATALOG_STORES = ("Flipkart", "Circle")
MISSING_POLLS_BEFORE_OOS = 5

# Alert when an already-in-stock product drops in price significantly (e.g. Rs.1 giveaways)
PRICE_DROP_ALERT_PERCENT = 25.0
PRICE_DROP_LOW_PRICE_THRESHOLD = 50.0

# Rounded-off Indian MRP caps per Hot Wheels sub-brand (discounts below MRP always pass)
ENFORCE_MRP_FILTER = True
MRP_MAINLINE_SINGLE = 180
MRP_SILVER_SINGLE = 300
MRP_PREMIUM_SINGLE = 550
MRP_F1_PREMIUM_SINGLE = 800
MRP_TEAM_TRANSPORT = 1400
MRP_CAR_CULTURE_2PACK = 1500
MRP_5PACK = 900
MRP_SILVER_5PACK = 1500
MRP_PREMIUM_5PACK = 2750
MRP_10PACK = 1800
MRP_F1_10PACK = 2000
MRP_SILVER_6PACK_BOX = 2000
MAX_BUNDLE_CAR_COUNT = 10

# Majorette, Matchbox, and CCA rounded Indian MRP caps
MRP_MAJORETTE_BASIC = 200
MRP_MAJORETTE_PREMIUM = 450
MRP_MAJORETTE_DELUXE = 650
MRP_MAJORETTE_COLLECTION = 900
MRP_MAJORETTE_TRANSPORTER = 900
MRP_MAJORETTE_MOVING_TRAILER = 1200
MRP_MAJORETTE_5PACK = 1800
MRP_MAJORETTE_10PACK = 3500

MRP_MATCHBOX_BASIC = 180
MRP_MATCHBOX_MOVING_PARTS = 400
MRP_MATCHBOX_COLLECTORS = 650
MRP_MATCHBOX_8PACK = 1440

MRP_CCA_BASIC = 400
MRP_CCA_CIRCLE_OFFER = 550
MRP_CCA_ACRYLIC = 650

# Listing targets: (CatId, SubCatId, BrandId, Label)
# Note: CatId="5", SubCatId="" (0/0/113) is a superset of CatId="5", SubCatId="94" (5/94/113).
LISTING_TARGETS = [
    ("5", "", "113", "Hot Wheels (0/0/113)"),
    ("5", "", "1335", "Majorette (0/0/1335)"),
    ("5", "", "161", "Matchbox (0/0/161)"),
]

PAGE_SIZE = 20
SORT_EXPRESSION = "NewArrivals"
# FirstCry's NewArrivals sort with OutOfStock="" drops ~25% of products across pages.
# Querying OutOfStock="0" (in-stock only) + OutOfStock="" sorted by Popularity covers
# both brand-new arrivals and the full catalog/restocks.
FIRSTCRY_QUERY_PASSES = (
    ("NewArrivals", "0", "in-stock NewArrivals"),
    ("Popularity", "", "full catalog Popularity"),
)
FIRSTCRY_PAGE_DELAY_SECONDS = 0.05
REQUEST_TIMEOUT_SECONDS = 12
MAX_RETRIES = 2

STATE_FILE = Path(__file__).resolve().parent / "data" / "seen_products.json"
DIGEST_STATE_FILE = Path(__file__).resolve().parent / "data" / "digest_state.json"
BOT_SETTINGS_FILE = Path(__file__).resolve().parent / "data" / "bot_settings.json"
STILL_IN_STOCK_DIGEST_INTERVAL_MINUTES = 0
DIGEST_ITEMS_PER_MESSAGE = 15

# Case-insensitive whole-word/phrase blocklist: matching products are ignored.
# Uses word boundaries in monitor.py so e.g. "track set" blocks "Track Set" without
# blocking "Circle Tracker" or "Track Day", and "hot wheels city" avoids blocking "Honda City".
HARD_EXCLUDE_KEYWORDS = [
    "monster truck",
    "monster trucks",
    "onster truck",
    "onster trucks",
    "crawler",
    "track set",
    "track sets",
    "track builder",
    "track creator",
    "track fleet",
    "race track",
    "racetrack",
    "loop track",
    "stunt track",
    "stunt tracks",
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
    "protector",
    "protectors",
    "protector case",
    "display hooks",
    "wall mount",
    "display rack",
    "kinder joy",
    "color reveal",
    "colour reveal",
    "iso offer",
    "72 pcs",
    "36 pcs",
    "24 pcs",
    "case box",
    "1:18",
    "moto x-blade",
    "keychain",
    "keyring",
]

# Require listings to match a recognized car brand / licensed model / F1 team
# (or an allowed assortment / multipack / bypass store) so fantasy single castings
# and non-car toys are filtered out automatically.
REQUIRE_CAR_BRAND = True

# Quick-commerce stores with small, often generically titled Hot Wheels catalogs
# bypass the car-brand requirement (HARD_EXCLUDE_KEYWORDS still apply).
CAR_BRAND_BYPASS_STORES = ("Blinkit",)

# Official multi-car packs allowed even when title doesn't name a specific car make.
OFFICIAL_PACK_BYPASS_KEYWORDS = [
    "pack of 2",
    "2-pack",
    "2 pack",
    "pack of 5",
    "5-pack",
    "5 pack",
    "5 car",
    "5-car",
    "5 pieces",
    "5-pieces",
    "bundle of 5",
    "set of 5",
    "pack of 10",
    "10-pack",
    "10 pack",
    "10 car",
    "10-car",
    "10 pieces",
    "multipack",
]

# Generic retailer assortment titles (e.g. Blinkit/FirstCry 1:64 Scale Toy Car)
# that are allowed only on official retail/quick-commerce stores, NOT peer-to-peer
# or third-party marketplaces where sellers bundle fantasy castings.
RETAILER_ASSORTMENT_STORES = ("FirstCry", "Blinkit")
ASSORTMENT_BYPASS_KEYWORDS = [
    "1:64 scale toy car",
    "1:64 scale die-cast",
    "1:64 scale die cast",
    "colour & designs may vary",
    "color & design may vary",
    "colours & designs may vary",
    "colors & designs may vary",
    "color may vary",
    "colour may vary",
    "assorted",
    *OFFICIAL_PACK_BYPASS_KEYWORDS,
]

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
    "mitsubishil",  # common FirstCry typo
    "suzuki",
    "lexus",
    "infiniti",
    "isuzu",
    "daihatsu",
    "scion",
    # German
    "porsche",
    "porshe",  # common FirstCry typo
    "trabant",
    "bmw",
    "mercedes",
    "mercedes-benz",
    "amg",
    "maybach",
    "audi",
    "volkswagen",
    "volkwagen",  # common FirstCry typo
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
    "chevorlet",  # common FirstCry typo
    "chevy",
    "chevelle",
    "camaro",
    "corvette",
    "dodge",
    "doodge",  # common Karz and Dolls typo
    "glickenhaus",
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
    "db5",
    "kool kombi",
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
    "f50",
    "enzo",
    "sf90",
    "365 gtb4",
    "308 gts",
    "499p",
    "250 gto",
    "458",
    "488",
    "296",
    "f12",
    "812",
    "monza sp",
    "testarossa",
    "daytona sp3",
    "fxx",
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
    "squareback",
    "volkswahen",  # common FirstCry title typo for Volkswagen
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
    "toy story",
    "mutt cutts",
    "packin pacer",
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
    "pantone",
    "car culture",
    "boulevard",
    "silver series",
    "vintage club",
    "legends tour",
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
