# 🛒 Morrisons.com Product Data Scraper

> End-to-end web scraping pipeline for Morrisons UK grocery store — extracting 15,000+ products across 10 categories into Google Sheets, completed same-day.

![Python](https://img.shields.io/badge/Python-3.11+-blue?logo=python&logoColor=white)
![Playwright](https://img.shields.io/badge/Playwright-async-green?logo=playwright&logoColor=white)
![Google Sheets](https://img.shields.io/badge/Google%20Sheets-API-brightgreen?logo=googlesheets&logoColor=white)
![Status](https://img.shields.io/badge/Status-Completed-success)

---

## 📌 Project Overview

**Client requirement:** Scrape all available (in-stock) products from 10 Morrisons.com categories and deliver clean, structured data into Google Sheets — within the same day.

**What made this challenging:**
- No public API documentation
- Dynamic React frontend with token-based pagination
- Product descriptions only rendered in DOM, not exposed via any JSON endpoint
- URL structure had silently changed, causing the first reconnaissance session to miss the listing endpoint entirely

**Final result:** 15,000+ products scraped with 57 data fields per product, including HTML descriptions from 15,000 individual product pages, delivered within the deadline.

---

## 🗂️ Repository Structure

```
morrisons-scraper/
│
├── 📡 PHASE 1 — Reconnaissance
│   └── morrisons_endpoint_detector.py   # Network interceptor, HAR recorder
│
├── 🔍 PHASE 2 — Inspection & Analysis  
│   └── morrisons_html_inspector.py      # DOM selector scanner, API interceptor
│
├── ⚙️ PHASE 3 — Core Scraper
│   └── morrisons_scraper_v3_final.py    # Main listing scraper (v6/product-pages API)
│
├── 🔄 PHASE 4 — Field Updates
│   ├── morrisons_update_fields.py       # Upgrade images to v3 CDN + categoryPath fix
│   └── morrisons_fetch_descriptions_v2.py  # BOP endpoint description fetcher (attempt)
│
├── 🎭 PHASE 5 — Description Scraper
│   └── morrisons_playwright_desc.py     # Playwright HTML scraper for descriptions
│
├── requirements.txt
├── .gitignore
└── README.md
```

---

## 🔬 Technical Approach

### 1. API Discovery via HAR Analysis

Rather than immediately writing a scraper, the first step was passive reconnaissance — recording all network traffic while a real browser navigated the site.

```
133 HTTP requests captured → 10 relevant JSON endpoints → 1 confirmed listing endpoint
```

Key finding: Morrisons had silently migrated category URLs from `/browse/{slug}` to `/categories/{slug}/{id}`, which meant the listing endpoint never fired in the first session.

### 2. JS Bundle Reverse Engineering

Analyzed the 1.8MB minified JS bundle (`index-DLPEwGRz.js`) to confirm the full API architecture:

| Finding | Value |
|---|---|
| Architecture | BFF pattern — browser → `/api/{service}` → `/core-api/` |
| Listing endpoint | `GET /api/webproductpagews/v6/product-pages` |
| Pagination | Token-based (`pageToken`) — not `?page=N` |
| Max page size | `300` (hardcoded as `sl=300` in JS) |
| Auth required | None — session cookie only |

```javascript
// Extracted from JS bundle:
// url: `/v6/product-pages?${params}`, service: "web_product_page_ws"
// pathPrefix: { client: "/api/webproductpagews", server: "/core-api" }
// maxPageSize hardcoded: const sl = 300
```

### 3. Description Dead-Ends (3 attempts)

| Attempt | Endpoint | Result |
|---|---|---|
| #1 | `v5/products/bop?retailerProductId={number}` | 404 — needs UUID not number |
| #2 | `v5/products/bop?retailerProductId={UUID}` | 200 — but no description fields in response |
| #3 | `v6/products` (alternatives endpoint) | 200 — better images found, still no description |

**Root cause:** `bopData.detailedDescription` is injected directly into the React DOM — it never travels over a JSON API call. Only retrievable via full browser rendering.

### 4. Playwright HTML Scraping (Final Solution)

- 5 parallel browser contexts with distinct user agents
- CSS/image/font resources blocked → 3-4x faster page loads  
- 8-layer fallback selector chain (Schema.org JSON-LD → `data-test` attrs → accordion auto-click → `<p>` extraction)
- Checkpoint every 200 products for crash recovery
- Partial Sheets update — only description columns, preserving existing data

---

## 📊 Data Output

**57 columns per product:**

| Column Group | Fields |
|---|---|
| Shop metadata | `shop_id`, `shop_name`, `shop_country`, `shop_language`, `shop_currency` |
| Product core | `shop_product_id`, `Name`, `Brand`, `Price` |
| Images | `Image1` – `Image10` (v3 CDN, up to 1280×1280px, 4 angles per product) |
| URL & Category | `Product_URL`, `category_path`, `cat1` – `cat5` |
| Descriptions | `product_description1` – `product_description10` (HTML format) |
| Quantity | `qty_range`, `min_qty`, `max_qty` |
| Others | `others1` – `others20` (unit price, dietary tags, allergens, nutrition, etc.) |

**10 categories scraped:**

| Category | Category ID |
|---|---|
| Food Cupboard | `c2fe6663-6cbf-4ed5-86f1-c306d0360dfb` |
| Treats & Snacks | `0a43d8e7-9ce4-47e2-880a-0dd5bbaa9b25` |
| Dietary & Lifestyle Foods | `4850370a-3a5e-4956-ade7-00d0bf47783d` |
| World Foods | `f4d47513-e02c-41a2-99bc-cc01763c3467` |
| Drinks | `d36e4c96-e988-4e43-84e3-f1fd513f4778` |
| Beer, Wines & Spirits | `b182dd9d-bdfe-487e-b583-74007e5b1e69` |
| Toiletries & Beauty | `c1fea557-544f-4111-945b-eb8a72a99d2e` |
| Health, Wellbeing & Medicines | `eccda9dc-19b2-482c-bf43-e833bf5c1c0d` |
| Baby & Toddler | `a5f0280a-acd2-42f9-873d-6478fac6522d` |
| Household | `2bbf0ff7-f6f8-4a03-9f01-940174963086` |

---

## ⚙️ Setup & Usage

### Prerequisites

```bash
pip install -r requirements.txt
playwright install chromium
```

### Google Sheets Credentials

1. Go to [Google Cloud Console](https://console.cloud.google.com)
2. Create a project → Enable **Google Sheets API** + **Google Drive API**
3. Create a **Service Account** → download `credentials.json`
4. Create a Google Sheet → share with the service account email (Editor)
5. Copy the **Spreadsheet ID** from the URL

### Running the Pipeline

```bash
# Step 1: Discover API endpoints (optional — already documented above)
python morrisons_endpoint_detector.py

# Step 2: Run main scraper
python morrisons_scraper_v3_final.py

# Step 3: Upgrade image URLs + fix category paths
python morrisons_update_fields.py

# Step 4: Fetch descriptions via Playwright
python morrisons_playwright_desc.py

# Resume if interrupted
python morrisons_playwright_desc.py resume
```

### Debug Mode

Every script supports a `debug` subcommand that tests 3–5 products and prints full output before committing to a full run:

```bash
python morrisons_scraper_v3_final.py debug
python morrisons_playwright_desc.py debug
```

---

## 🛠️ Tech Stack

| Tool | Purpose |
|---|---|
| `requests` | HTTP calls to Morrisons internal API |
| `playwright` (async) | Network recording, DOM scraping, JS rendering |
| `aiohttp` | Async concurrent HTTP for UUID/BOP fetching |
| `pandas` | Data cleaning, deduplication, normalization |
| `gspread` | Google Sheets API — batch upload & partial update |
| HAR file analysis | Passive API discovery without touching the server |
| JS bundle analysis | Confirm endpoint structure, parameters, pagination logic |

---

## 📝 Key Lessons

**Investigate before you code.** In this project, ~80% of the time was spent understanding the target — JS bundle analysis, HAR deep-dives, network intercept — not writing the scraper itself. That upfront investment made the actual execution clean and fast.

**Internal APIs are usually better than HTML** — but not always. Morrisons' listing API returned richer, more structured data than any HTML parser could. But product descriptions were the exception: rendered only in the DOM, invisible to any API call.

**Assume nothing about where data lives.** Always validate before building a fetcher around an assumption.

---

## ⚠️ Disclaimer

This project was built for a legitimate client data project. Scraping should always respect a website's Terms of Service, `robots.txt`, and rate limits. This repository is shared for educational and portfolio purposes only.

---

## 📬 Contact

Open to freelance data engineering, scraping, and automation projects.

Connect on [LinkedIn](https://linkedin.com) · [Upwork](https://upwork.com)
