# FirstCry Hot Wheels Stock & New-Listing Monitor

![Workflow Status](https://github.com/Satts1codeL/HWbot/actions/workflows/monitor.yml/badge.svg)
![Python](https://img.shields.io/badge/Python-3.11+-blue?logo=python&logoColor=white)
![Telegram](https://img.shields.io/badge/Alerts-Telegram_Bot-26A5E4?logo=telegram&logoColor=white)



[![Satts1codeL's GitHub activity graph](https://github-readme-activity-graph.vercel.app/graph?username=Satts1codeL&theme=github-compact&hide_border=true)](https://github.com/ashutosh00710/github-readme-activity-graph)


Monitors Hot Wheels listings across **FirstCry India** and **Blinkit** (quick delivery) for pincode `700152` / GPS `22.4676, 88.4260` by default, filters out non-car noise, tags high-interest castings/car brands, and sends instant Telegram alerts for in-stock listings, restocks, and out-of-stock updates.

## How It Works

1. **Multi-Store Scraping (`scraper.py`)**:
   - **FirstCry**: Internal `ProductFilter.svc/GetSubcategoryWisePagingProducts` JSON API with pincode filtering (`pcode` + `globalPincode` cookie), followed by batch `tatapi/oam/checkdeliveryinfo` verification so undeliverable items for your pincode are excluded.
   - **Blinkit**: `POST /v1/layout/search` JSON API using `LOCATION_LAT` and `LOCATION_LON` dark-store headers (and optional `BLINKIT_PROXY`).
   *(Standard Flipkart/Amazon catalog monitors are disabled so non-quick-delivery listings are not alerted; Flipkart Minutes `HYPERLOCAL` requires an authenticated location session and Amazon Fresh/Now returns 0 Hot Wheels listings for `700152`. Zepto and Swiggy Instamart gate direct HTTP requests behind AWS WAF JavaScript bot challenges.)*
2. **Noise Filtering & Priority Tagging (`config.py`, `monitor.py`)**:
   - **Hard Exclude**: Drops titles matching `HARD_EXCLUDE_KEYWORDS` (monster trucks, tracks, playsets, launchers, etc.).
   - **Car-Brand Whitelist (`REQUIRE_CAR_BRAND`)**: Drops fantasy castings and non-car toys that do not match `ALLOWED_CAR_KEYWORDS` (`CAR_BRAND_KEYWORDS` + `CAR_MODEL_KEYWORDS`).
   - **Priority Tagging**: Tags matches against `PRIORITY_KEYWORDS` (Pantone, Silver Series, F1, Porsche, Nissan, Ferrari, etc.) with `🔥 PRIORITY`.
3. **State Tracking & 30-Minute Still-In-Stock Digest (`data/seen_products.json`, `data/digest_state.json`)**:
   - Tracks `title`, `price`, `mrp`, `url`, and `in_stock` keyed by product ID.
   - Automatically seeds on the first run (when `data/seen_products.json` does not exist) without sending Telegram spam.
   - Every 30 minutes (`--digest-interval 30`, or `--digest-now` to trigger immediately), sends a concise summary of all currently in-stock car-brand/media listings so active stock isn't forgotten.
4. **Telegram Delivery (`notifier.py`)**: Formats HTML alerts with tag, title, price/MRP, stock status, and direct product URL, with pacing and automatic `429 Retry-After` handling.

## Local Setup

1. **Install dependencies** (Python 3.10+):
   ```bash
   pip install -r requirements.txt
   ```

2. **Create `.env`** from `.env.example`:
   ```bash
   cp .env.example .env
   ```
   Fill in:
   - `TELEGRAM_BOT_TOKEN`: Bot token from [@BotFather](https://t.me/BotFather)
   - `TELEGRAM_CHAT_ID`: Your Telegram user/group/channel chat ID
   - `FIRSTCRY_PINCODE`: 6-digit Indian pincode (or `0` / blank to disable pincode filtering)

3. **Test with `--dry-run`** (no Telegram messages sent, state file untouched):
   ```bash
   python monitor.py --dry-run
   ```

4. **Seed initial baseline** (optional — also happens automatically on first non-dry run):
   ```bash
   python monitor.py --seed
   ```

5. **Run normally**:
   ```bash
   python monitor.py
   ```

## Customizing Filters

Edit [`config.py`](config.py):
- `HARD_EXCLUDE_KEYWORDS`: Case-insensitive terms to ignore completely.
- `PRIORITY_KEYWORDS`: Case-insensitive terms that add the `🔥 PRIORITY` tag.
- `LISTING_TARGETS`: Category/subcategory/brand targets to scan.

## GitHub Actions Automation

The workflow at [`.github/workflows/monitor.yml`](.github/workflows/monitor.yml) runs every 5 minutes (`*/5 * * * *`) and supports manual runs via `workflow_dispatch`.

1. Push this repository to GitHub.
2. In your GitHub repo, go to **Settings → Secrets and variables → Actions** and add:
   - `TELEGRAM_BOT_TOKEN`
   - `TELEGRAM_CHAT_ID`
   - `FIRSTCRY_PINCODE` (defaults to `700152` if omitted)
   - `LOCATION_LAT` / `LOCATION_LON` (optional; defaults to `22.4676` / `88.4260`)
   - `BLINKIT_PROXY` (optional; Indian proxy URL if Blinkit's Cloudflare WAF blocks GitHub's US runner IP)
3. Under **Settings → Actions → General → Workflow permissions**, ensure **Read and write permissions** is enabled (the workflow also declares `permissions: contents: write`) so it can commit updates to `data/seen_products.json`.
4. Trigger the workflow once manually from the **Actions** tab (or wait for the first cron run) to seed `data/seen_products.json`.

### Running Blinkit Locally from India (No Proxy Needed)
If GitHub Actions' US runner IP is blocked by Blinkit/Cloudflare and you do not use `BLINKIT_PROXY`, you can run Blinkit alone every 5 minutes on your Windows PC using a separate state file (so it never conflicts with GitHub Actions commits):
```powershell
python monitor.py --stores Blinkit --state-file data/blinkit_seen.json
```

### Running 24/7 on Android (Termux)
Run both FirstCry and Blinkit directly from your phone's Indian IP every 60 seconds:
```bash
python monitor.py --loop 60
```

## Reliable External 5-Minute Cron (No GitHub Queue Lag)

GitHub Actions' built-in `schedule` trigger frequently delays or drops `*/5 * * * *` runs under shared runner load. To guarantee exact 5-minute runs 24/7, trigger `workflow_dispatch` from an external cron:

### Option A: cron-job.org (60-second setup, no code/CLI)
1. Create a **Fine-grained Personal Access Token** at **GitHub → Settings → Developer settings → Personal access tokens → Fine-grained tokens**:
   - Repository access: **Only select repositories → `Satts1codeL/HWbot`**
   - Permissions → Repository permissions → **Actions: Read and write**
2. Create a free job at [cron-job.org](https://cron-job.org) with:
   - **URL**: `https://api.github.com/repos/Satts1codeL/HWbot/actions/workflows/monitor.yml/dispatches`
   - **Schedule**: Every **5 minutes**
   - **Request Method**: `POST`
   - **Headers**:
     - `Accept`: `application/vnd.github+json`
     - `Authorization`: `Bearer YOUR_GITHUB_PAT`
     - `Content-Type`: `application/json`
     - `User-Agent`: `hwbot-cron`
     - `X-GitHub-Api-Version`: `2022-11-28`
   - **Request Body**: `{"ref":"master"}`

### Option B: Cloudflare Worker ([`cloudflare-worker/`](cloudflare-worker))
Deploy the included Worker (`*/5 * * * *` cron trigger):
```bash
cd cloudflare-worker
npx wrangler secret put GITHUB_TOKEN
npx wrangler deploy
```
