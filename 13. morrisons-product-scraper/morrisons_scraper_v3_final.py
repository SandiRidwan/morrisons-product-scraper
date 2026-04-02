"""
╔══════════════════════════════════════════════════════════════════════════╗
║  MORRISONS SCRAPER v3 — PRODUCTION READY (CONFIRMED)                   ║
║                                                                          ║
║  CONFIRMED DARI DEBUG OUTPUT:                                            ║
║  ✓ Endpoint: GET /api/webproductpagews/v6/product-pages                 ║
║  ✓ Products: response.productGroups[].decoratedProducts[]               ║
║  ✓ Pagination: response.metadata.nextPageToken                          ║
║  ✓ Total: sum(additionalPageInfo.categories[].productCount)             ║
║  ✓ Image CDN: /productimages/{size}/{retailerProductId}.webp            ║
║  ✓ Fields: name, brand, packSizeDescription, price.amount, available    ║
║                                                                          ║
║  INSTALL: pip install requests pandas gspread google-auth               ║
║  DEBUG:   python morrisons_scraper_v3.py debug                          ║
║  RUN:     python morrisons_scraper_v3.py                                ║
╚══════════════════════════════════════════════════════════════════════════╝
"""

import requests, json, time, random, re, math
import pandas as pd
import gspread
from google.oauth2.service_account import Credentials
from datetime import datetime, timezone

# ══════════════════════════════════════════════════════════════════════════
# KONFIGURASI
# ══════════════════════════════════════════════════════════════════════════
SPREADSHEET_ID   = "YOUR_SPREADSHEET_ID_HERE"
CREDENTIALS_FILE = "YOUR.json"

MAX_PAGE_SIZE = 96      # Confirmed stable. Bisa naik ke 300 tapi 96 lebih aman
                         # API Morrisons return ~96 produk per token page
DELAY_MIN     = 1.5
DELAY_MAX     = 3.5
OUTPUT_CSV    = "morrisons_products.csv"

# Image CDN sizes yang tersedia di Morrisons
# Format: /productimages/{width}/{retailerProductId}.{format}
IMG_SIZES     = [540, 270, 90]   # Ambil resolusi terbesar dulu
IMG_FORMAT    = "jpg"

# ══════════════════════════════════════════════════════════════════════════
# 10 TARGET KATEGORI — DIKONFIRMASI DARI HAR ANALYSIS
# ══════════════════════════════════════════════════════════════════════════
TARGET_CATEGORIES = {
    "Food Cupboard": {
        "categoryId":         "c2fe6663-6cbf-4ed5-86f1-c306d0360dfb",
        "retailerCategoryId": "102705",
    },
    "Treats & Snacks": {
        "categoryId":         "0a43d8e7-9ce4-47e2-880a-0dd5bbaa9b25",
        "retailerCategoryId": "193648",
    },
    "Dietary & Lifestyle Foods": {
        "categoryId":         "4850370a-3a5e-4956-ade7-00d0bf47783d",
        "retailerCategoryId": "192319",
    },
    "World Foods": {
        "categoryId":         "f4d47513-e02c-41a2-99bc-cc01763c3467",
        "retailerCategoryId": "182137",
    },
    "Drinks": {
        "categoryId":         "d36e4c96-e988-4e43-84e3-f1fd513f4778",
        "retailerCategoryId": "103644",
    },
    "Beer, Wines & Spirits": {
        "categoryId":         "b182dd9d-bdfe-487e-b583-74007e5b1e69",
        "retailerCategoryId": "103120",
    },
    "Toiletries & Beauty": {
        "categoryId":         "c1fea557-544f-4111-945b-eb8a72a99d2e",
        "retailerCategoryId": "102838",
    },
    "Health, Wellbeing & Medicines": {
        "categoryId":         "eccda9dc-19b2-482c-bf43-e833bf5c1c0d",
        "retailerCategoryId": "103497",
    },
    "Baby & Toddler": {
        "categoryId":         "a5f0280a-acd2-42f9-873d-6478fac6522d",
        "retailerCategoryId": "177598",
    },
    "Household": {
        "categoryId":         "2bbf0ff7-f6f8-4a03-9f01-940174963086",
        "retailerCategoryId": "102063",
    },
}

# ══════════════════════════════════════════════════════════════════════════
# OUTPUT COLUMNS (sesuai spec client)
# ══════════════════════════════════════════════════════════════════════════
OUTPUT_COLUMNS = [
    "crawl_timestamp","shop_id","shop_name","shop_country","shop_language","shop_currency",
    "shop_product_id",
    "Image1","Image2","Image3","Image4","Image5","Image6","Image7","Image8","Image9","Image10",
    "Product_URL","category_path","cat1","cat2","cat3","cat4","cat5",
    "Brand","Name","Price",
    "product_description1","product_description2","product_description3","product_description4",
    "product_description5","product_description6","product_description7","product_description8",
    "product_description9","product_description10",
    "qty_range","min_qty","max_qty",
    "others1","others2","others3","others4","others5","others6","others7","others8","others9","others10",
    "others11","others12","others13","others14","others15","others16","others17","others18","others19","others20",
]

# ══════════════════════════════════════════════════════════════════════════
# HTTP SESSION
# ══════════════════════════════════════════════════════════════════════════
USER_AGENTS = [
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/121.0.0.0 Safari/537.36",
]

SESSION = requests.Session()
SESSION.headers.update({
    "accept":                          "application/json; charset=utf-8",
    "accept-language":                 "en-GB",
    "accept-encoding":                 "gzip, deflate, br",
    "user-agent":                      random.choice(USER_AGENTS),
    "referer":                         "https://groceries.morrisons.com/",
    "ecom-request-source":             "web",
    "ecom-request-source-version":     "2.0.0-2026-03-27-08h11m51s-ccaa7920",
    "sec-fetch-dest":                  "empty",
    "sec-fetch-mode":                  "cors",
    "sec-fetch-site":                  "same-origin",
})

def init_session():
    """Kunjungi homepage untuk dapat cookies session (global_sid, VISITORID, dsb)."""
    print("  Init session...", end=" ", flush=True)
    try:
        SESSION.get("https://groceries.morrisons.com/", timeout=15)
        SESSION.get("https://groceries.morrisons.com/cookie-consent", timeout=10)
        cookies = list(SESSION.cookies.keys())
        print(f"cookies: {cookies}")
        return True
    except Exception as e:
        print(f"WARN: {e}")
        return False


# ══════════════════════════════════════════════════════════════════════════
# API GET — Dengan retry + exponential backoff
# ══════════════════════════════════════════════════════════════════════════
def api_get(url, params=None, max_retries=4):
    time.sleep(random.uniform(DELAY_MIN, DELAY_MAX))

    for attempt in range(max_retries):
        try:
            resp = SESSION.get(url, params=params, timeout=25)

            if resp.status_code == 200:
                return resp.json()

            elif resp.status_code == 429:
                wait = (2 ** attempt) * 8 + random.uniform(2, 8)
                print(f"\n    [429 Rate Limit] Tunggu {wait:.0f}s...")
                time.sleep(wait)
                SESSION.headers["user-agent"] = random.choice(USER_AGENTS)

            elif resp.status_code in (401, 403):
                print(f"\n    [{resp.status_code}] Auth — re-init session")
                init_session()
                time.sleep(3)

            elif resp.status_code == 404:
                return None

            elif resp.status_code in (500, 502, 503):
                wait = (2 ** attempt) * 4
                print(f"\n    [{resp.status_code}] Server error — tunggu {wait:.0f}s")
                time.sleep(wait)

            else:
                print(f"\n    [HTTP {resp.status_code}] {resp.text[:150]}")
                return None

        except requests.exceptions.ConnectionError:
            wait = (2 ** attempt) * 3
            print(f"\n    [ConnErr] attempt {attempt+1}, tunggu {wait:.0f}s")
            time.sleep(wait)
        except requests.exceptions.Timeout:
            print(f"\n    [Timeout] attempt {attempt+1}")
            time.sleep(5)
        except Exception as e:
            print(f"\n    [Err] {e}")
            return None

    return None


# ══════════════════════════════════════════════════════════════════════════
# IMAGE URL BUILDER
# Morrisons CDN: groceries.morrisons.com/productimages/{size}/{id}.{fmt}
# ══════════════════════════════════════════════════════════════════════════
def build_image_urls(retailer_product_id, image_config=None, max_images=10):
    """
    Build image URLs dari retailerProductId.
    
    Morrisons pakai CDN pattern:
    https://groceries.morrisons.com/productimages/{width}/{retailerProductId}.jpg
    
    Width options: 540 (large), 270 (medium), 90 (thumbnail)
    
    imageConfig dari API: {"availableFormats": ["jpg", "webp"]}
    Kadang ada {"images": [{"url": "..."}]} juga.
    """
    urls = []
    pid = str(retailer_product_id)

    if not pid or pid == "None":
        return urls

    # Ambil format yang tersedia (default jpg)
    fmt = IMG_FORMAT
    if image_config and isinstance(image_config, dict):
        formats = image_config.get("availableFormats") or []
        if "webp" in formats:
            fmt = "webp"  # webp lebih kecil, tapi jpg lebih kompatibel
        elif "jpg" in formats:
            fmt = "jpg"

        # Cek apakah ada list images langsung
        direct_imgs = image_config.get("images") or image_config.get("urls") or []
        if direct_imgs:
            for img in direct_imgs[:max_images]:
                if isinstance(img, dict):
                    img = img.get("url") or img.get("src") or ""
                if img:
                    urls.append(str(img))
            if urls:
                return urls[:max_images]

    # Build CDN URLs untuk berbagai ukuran
    base = "https://groceries.morrisons.com/productimages"
    for size in IMG_SIZES[:max_images]:
        url = f"{base}/{size}/{pid}.{fmt}"
        urls.append(url)

    return urls[:max_images]


# ══════════════════════════════════════════════════════════════════════════
# PARSE PRODUCT GROUPS → extract semua decoratedProducts
# CONFIRMED STRUCTURE dari debug:
# response = {
#   "productGroups": [
#     {
#       "type": "featured" | "regular" | ...,
#       "decoratedProducts": [
#         {
#           "productId": UUID,
#           "retailerProductId": "108407216",
#           "name": "Morrisons The Best Strawberry Conserve  340g",
#           "brand": "Morrisons The Best",
#           "packSizeDescription": "340g",
#           "price": {"amount": "2.55", "currency": "GBP"},
#           "unitPrice": {"price": {"amount": "7.50"}, "unit": "fop.price.per.kg"},
#           "available": true,
#           "imageConfig": {"availableFormats": ["jpg", "webp"]},
#           "quantityInBasket": 0,
#           "maxQuantityReached": false,
#           ...
#         }
#       ]
#     }
#   ],
#   "metadata": {...},
#   "additionalPageInfo": {...},   <- berisi pageToken untuk next page
#   "missedPromotions": [...]
# }
# ══════════════════════════════════════════════════════════════════════════
def extract_products_from_response(data):
    """
    Extract semua decoratedProducts dari semua productGroups.
    Return: (products_list, next_page_token, total_count)

    CONFIRMED DARI DEBUG:
    - nextPageToken ada di: data["metadata"]["nextPageToken"]
    - totalCount ada di:    data["additionalPageInfo"]["categories"][i]["productCount"]
                            (sum semua sub-kategori = total produk di parent category)
    - products ada di:      data["productGroups"][i]["decoratedProducts"]
    """
    products   = []
    next_token = None
    total      = 0

    if not isinstance(data, dict):
        return products, None, 0

    # ── 1. Extract products dari semua productGroups ───────────────
    for group in (data.get("productGroups") or []):
        if not isinstance(group, dict):
            continue
        for item in (group.get("decoratedProducts") or []):
            if isinstance(item, dict):
                products.append(item)

    # ── 2. nextPageToken — CONFIRMED di metadata.nextPageToken ─────
    metadata   = data.get("metadata") or {}
    add_info   = data.get("additionalPageInfo") or {}

    next_token = (
        metadata.get("nextPageToken") or           # ← CONFIRMED
        metadata.get("pageToken") or
        add_info.get("nextPageToken") or
        add_info.get("pageToken") or
        data.get("nextPageToken") or
        None
    )

    # ── 3. Total count — sum productCount dari sub-kategori ────────
    # CONFIRMED: additionalPageInfo.categories[].productCount
    # Tidak ada single totalCount di root; jumlahkan semua sub-cat
    sub_cats = add_info.get("categories") or []
    if sub_cats:
        total = sum(int(c.get("productCount") or 0) for c in sub_cats if isinstance(c, dict))

    # Fallback ke field lain jika sub_cats kosong
    if not total:
        total = (
            add_info.get("totalProductCount") or
            add_info.get("totalCount") or
            metadata.get("totalProductCount") or
            metadata.get("totalCount") or
            data.get("totalProductCount") or
            data.get("totalCount") or
            0
        )

    return products, next_token, int(total) if total else 0


# ══════════════════════════════════════════════════════════════════════════
# FETCH SEMUA PRODUK 1 KATEGORI (dengan pagination)
# ══════════════════════════════════════════════════════════════════════════
def fetch_category(cat_name, cat_info):
    """
    Fetch semua produk dari satu kategori menggunakan token-based pagination.

    CONFIRMED DARI DEBUG:
    - Page 1: kirim includeAdditionalPageInfo=true, TANPA pageToken
    - Page 2+: kirim pageToken dari metadata.nextPageToken, TANPA includeAdditionalPageInfo
    - Selesai kalau: metadata.nextPageToken tidak ada / None

    Return: list of raw decoratedProduct dicts.
    """
    BASE_URL    = "https://groceries.morrisons.com/api/webproductpagews/v6/product-pages"
    all_prods   = []
    page_token  = None   # None = page pertama
    page_num    = 1
    total_count = 0

    while True:
        # ── Build params ───────────────────────────────────────────
        params = {
            "categoryId":            cat_info["categoryId"],
            "tag":                   "web,category-item",
            "maxPageSize":           MAX_PAGE_SIZE,
            "maxProductsToDecorate": MAX_PAGE_SIZE,
            "sortOptionId":          "favorite",
        }
        if page_token is None:
            # Page 1: minta additionalPageInfo (untuk total count & sub-cat info)
            params["includeAdditionalPageInfo"] = "true"
        else:
            # Page 2+: kirim token, tidak perlu additionalPageInfo lagi
            params["pageToken"] = page_token

        # ── Progress display ──────────────────────────────────────
        if total_count > 0:
            pct = min(100, int(len(all_prods) / total_count * 100))
            print(f"  Hal {page_num} | {len(all_prods)}/{total_count} ({pct}%)", end=" ", flush=True)
        else:
            print(f"  Hal {page_num}", end=" ", flush=True)

        # ── Fetch ─────────────────────────────────────────────────
        data = api_get(BASE_URL, params=params)
        if data is None:
            print("→ ERROR/STOP")
            break

        prods_page, next_token, count = extract_products_from_response(data)

        # Simpan total count dari page 1
        if count and total_count == 0:
            total_count = count

        print(f"→ +{len(prods_page)} produk", end="  ")

        if not prods_page:
            print("(kosong, selesai)")
            break

        all_prods.extend(prods_page)
        print(f"| total: {len(all_prods)}")

        # ── Cek selesai: tidak ada next token ─────────────────────
        if not next_token:
            print(f"  Tidak ada nextPageToken → selesai")
            break

        # Jika sudah cukup (berdasarkan total count)
        if total_count and len(all_prods) >= total_count:
            print(f"  Semua {total_count} produk selesai di-fetch")
            break

        page_token = next_token
        page_num  += 1

        if page_num > 500:  # Safety cap
            print("  [SAFETY] > 500 hal, stop")
            break

    print(f"  [{cat_name}] DONE: {len(all_prods)} produk raw")
    return all_prods


# ══════════════════════════════════════════════════════════════════════════
# TRANSFORM: 1 decoratedProduct → 1 output row
# BERDASARKAN CONFIRMED FIELDS DARI DEBUG:
# retailerProductId, name, brand, packSizeDescription,
# price{amount, currency}, available, imageConfig{availableFormats}
# ══════════════════════════════════════════════════════════════════════════
def transform_product(item, cat_name, cat_info):
    """
    Transform satu decoratedProduct dict menjadi output row dict.
    Return None jika produk out of stock.
    """
    row = {col: "" for col in OUTPUT_COLUMNS}

    # ── Static ──────────────────────────────────────────────────────
    row["crawl_timestamp"] = datetime.now(timezone.utc).isoformat()
    row["shop_id"]         = "morrisons_uk"
    row["shop_name"]       = "Morrisons"
    row["shop_country"]    = "GB"
    row["shop_language"]   = "en"
    row["shop_currency"]   = "GBP"

    # ── IDs ─────────────────────────────────────────────────────────
    retailer_id = str(item.get("retailerProductId") or item.get("productId") or "")
    product_uuid= str(item.get("productId") or "")
    row["shop_product_id"] = retailer_id

    # ── Availability — WAJIB skip jika False ────────────────────────
    available = item.get("available")
    if available is False:
        return None   # ← SKIP produk ini

    # Juga cek field lain
    if item.get("outOfStock") is True or item.get("isOutOfStock") is True:
        return None

    # ── Name + Weight ────────────────────────────────────────────────
    # CONFIRMED: "name" sudah include size ("Strawberry Conserve  340g")
    # "packSizeDescription" = "340g" (untuk crosscheck/append jika belum ada)
    name              = str(item.get("name") or "").strip()
    pack_size_desc    = str(item.get("packSizeDescription") or "").strip()

    # Kalau packSizeDescription belum ada di name, append
    if pack_size_desc and pack_size_desc not in name:
        name = f"{name} {pack_size_desc}".strip()

    row["Name"]  = name

    # ── Brand ────────────────────────────────────────────────────────
    row["Brand"] = str(item.get("brand") or "").strip()

    # ── Price ────────────────────────────────────────────────────────
    # CONFIRMED: price = {"amount": "2.55", "currency": "GBP"}
    price_obj = item.get("price") or {}
    if isinstance(price_obj, dict):
        amount   = price_obj.get("amount") or price_obj.get("value") or ""
        currency = price_obj.get("currency") or "GBP"
        symbol   = "£" if currency == "GBP" else currency
        row["Price"] = f"{symbol}{amount}" if amount else ""
    elif isinstance(price_obj, (int, float)):
        row["Price"] = f"£{price_obj:.2f}"
    elif isinstance(price_obj, str):
        row["Price"] = f"£{price_obj}" if not price_obj.startswith("£") else price_obj

    # ── Product URL ──────────────────────────────────────────────────
    slug = re.sub(r'[^a-z0-9]+', '-', name.lower()).strip('-')
    row["Product_URL"] = (
        item.get("productUrl") or
        item.get("url") or
        f"https://groceries.morrisons.com/products/{slug}/{retailer_id}"
    )

    # ── Images ───────────────────────────────────────────────────────
    # CONFIRMED: imageConfig = {"availableFormats": ["jpg", "webp"]}
    image_config = item.get("imageConfig") or {}
    img_urls = build_image_urls(retailer_id, image_config, max_images=10)
    for i, url in enumerate(img_urls[:10], 1):
        row[f"Image{i}"] = url

    # ── Category ─────────────────────────────────────────────────────
    breadcrumbs = item.get("breadcrumbs") or []
    if breadcrumbs and isinstance(breadcrumbs[0], dict):
        cats = [b.get("name","") for b in breadcrumbs if b.get("name")]
    elif breadcrumbs and isinstance(breadcrumbs[0], str):
        cats = breadcrumbs
    else:
        cats = ["Morrisons", cat_name]

    if cat_name not in cats:
        cats.append(cat_name)

    row["category_path"] = " > ".join([c for c in cats if c])
    for i, c in enumerate(cats[:5], 1):
        row[f"cat{i}"] = c

    # ── Descriptions (spec: harus ada HTML tags) ─────────────────────
    desc_sources = [
        item.get("description"),
        item.get("longDescription"),
        item.get("shortDescription"),
        item.get("marketingDescription"),
        item.get("productDescription"),
        item.get("displayMarketing"),
        item.get("legal"),
        item.get("legalDescription"),
    ]
    # Build structured HTML desc dari field-field product
    structured_desc = []

    # Desc dari summary jika ada
    summary = item.get("summary") or item.get("tagline") or ""
    if summary:
        structured_desc.append(f"<p>{summary}</p>")

    # Ingredients
    ingredients = item.get("ingredients") or (item.get("productDetails") or {}).get("ingredients") or ""
    if ingredients:
        structured_desc.append(f"<p><strong>Ingredients:</strong> {ingredients}</p>")

    # Storage
    storage = item.get("storageInfo") or item.get("storage") or ""
    if storage:
        structured_desc.append(f"<p><strong>Storage:</strong> {storage}</p>")

    desc_idx = 1
    # Dulu isi dari desc_sources
    for d in desc_sources:
        if not d or not str(d).strip():
            continue
        d = str(d).strip()
        if not re.search(r'<[a-zA-Z]', d):
            d = f"<p>{d}</p>"
        if desc_idx <= 10:
            row[f"product_description{desc_idx}"] = d
            desc_idx += 1

    # Lanjut isi structured desc
    for d in structured_desc:
        if desc_idx > 10:
            break
        row[f"product_description{desc_idx}"] = d
        desc_idx += 1

    # ── Qty range ────────────────────────────────────────────────────
    min_q = str(item.get("minQuantity") or item.get("minimumQuantity") or "1")
    max_q = str(item.get("maxQuantity") or item.get("maximumQuantity") or "")
    row["min_qty"]   = min_q
    row["max_qty"]   = max_q
    row["qty_range"] = f"{min_q}-{max_q}" if max_q else min_q

    # ── Others (nutrition, unit price, allergens, dll) ───────────────
    # CONFIRMED: unitPrice = {"price": {"amount": "7.50"}, "unit": "fop.price.per.kg"}
    unit_price_obj = item.get("unitPrice") or {}
    if isinstance(unit_price_obj, dict):
        up_price = (unit_price_obj.get("price") or {}).get("amount") or ""
        up_unit  = unit_price_obj.get("unit") or ""
        # Beautify unit label
        up_unit  = up_unit.replace("fop.price.per.", "per ").replace("_", " ")
        if up_price and up_unit:
            row["others1"] = f"Unit Price: £{up_price} {up_unit}"
        elif up_price:
            row["others1"] = f"Unit Price: £{up_price}"

    # Nutritional info
    nutrition = (
        item.get("nutritionalInfo") or
        item.get("nutrition") or
        (item.get("productDetails") or {}).get("nutrition") or ""
    )
    if nutrition:
        row["others2"] = f"Nutritional Info: {nutrition}"

    # Allergens
    allergens = item.get("allergens") or item.get("allergenInfo") or ""
    if allergens:
        row["others3"] = f"Allergens: {allergens}"

    # Country of origin
    origin = item.get("countryOfOrigin") or item.get("origin") or ""
    if origin:
        row["others4"] = f"Country of Origin: {origin}"

    # Net contents / pack size
    net = item.get("netContents") or item.get("netWeight") or pack_size_desc
    if net:
        row["others5"] = f"Net Contents: {net}"

    # GTIN/Barcode
    gtin = item.get("gtin") or item.get("barcode") or item.get("ean") or ""
    if gtin:
        row["others6"] = f"GTIN: {gtin}"

    # Product type / tags
    product_type = item.get("type") or item.get("productType") or ""
    if product_type and product_type not in ("REGULAR",):
        row["others7"] = f"Type: {product_type}"

    # Promotions / offers (dari wrapper atau item)
    promotions = item.get("promotions") or []
    if promotions:
        if isinstance(promotions, list) and promotions:
            promo_str = "; ".join([
                p.get("promotionDescription") or p.get("description") or str(p)
                for p in promotions[:3]
                if isinstance(p, dict)
            ])
            if promo_str:
                row["others8"] = f"Promotions: {promo_str}"

    # Tax info
    tax_codes = item.get("taxCodesDisplayNames") or []
    if tax_codes:
        row["others9"] = f"Tax: {', '.join(str(t) for t in tax_codes)}"

    # Featured campaign
    campaign = item.get("featuredProductCampaign") or {}
    if campaign:
        row["others10"] = f"Campaign: {campaign.get('campaignName','')}"

    return row


# ══════════════════════════════════════════════════════════════════════════
# GOOGLE SHEETS UPLOAD
# ══════════════════════════════════════════════════════════════════════════
def upload_to_sheets(df):
    print(f"\n{'='*60}")
    print("UPLOAD KE GOOGLE SHEETS...")

    scopes = [
        "https://spreadsheets.google.com/feeds",
        "https://www.googleapis.com/auth/drive",
    ]
    creds = Credentials.from_service_account_file(CREDENTIALS_FILE, scopes=scopes)
    gc    = gspread.authorize(creds)
    sh    = gc.open_by_key(SPREADSHEET_ID)
    ws    = sh.sheet1

    ws.clear()
    ws.append_row(OUTPUT_COLUMNS, value_input_option="USER_ENTERED")
    print(f"  Header: {len(OUTPUT_COLUMNS)} kolom ✓")

    rows      = df.reindex(columns=OUTPUT_COLUMNS, fill_value="").values.tolist()
    BATCH     = 500
    for i in range(0, len(rows), BATCH):
        chunk = rows[i:i+BATCH]
        ws.append_rows(chunk, value_input_option="USER_ENTERED")
        print(f"  Upload {i+1}–{i+len(chunk)} ✓")
        time.sleep(2)

    print(f"\n  DONE — {len(df)} produk diupload")
    print(f"  URL: https://docs.google.com/spreadsheets/d/{SPREADSHEET_ID}")


# ══════════════════════════════════════════════════════════════════════════
# MAIN
# ══════════════════════════════════════════════════════════════════════════
def main():
    print("=" * 60)
    print("  MORRISONS SCRAPER v3 — START")
    print(f"  {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
    print("=" * 60)

    init_session()

    all_rows = []
    seen_ids = set()

    for cat_name, cat_info in TARGET_CATEGORIES.items():
        print(f"\n{'='*60}")
        print(f"  {cat_name}")
        print(f"{'='*60}")

        # Fetch semua produk dari API
        raw_products = fetch_category(cat_name, cat_info)

        if not raw_products:
            print(f"  [!] Tidak ada produk")
            continue

        # Transform setiap produk
        cat_rows = []
        skipped  = 0

        for item in raw_products:
            row = transform_product(item, cat_name, cat_info)

            if row is None:
                skipped += 1
                continue

            pid = row["shop_product_id"]
            if pid in seen_ids:
                continue
            if pid:
                seen_ids.add(pid)

            cat_rows.append(row)

        all_rows.extend(cat_rows)
        print(f"  Hasil: {len(cat_rows)} valid | {skipped} skip (OOS)")
        print(f"  Grand total: {len(all_rows)}")

        # Simpan checkpoint
        if all_rows:
            (pd.DataFrame(all_rows)
             .reindex(columns=OUTPUT_COLUMNS, fill_value="")
             .to_csv(OUTPUT_CSV, index=False, encoding="utf-8-sig"))
            print(f"  Checkpoint: {OUTPUT_CSV}")

    # ── Finalisasi ────────────────────────────────────────────────
    if not all_rows:
        print("\n[!] TIDAK ADA DATA")
        return

    df = (
        pd.DataFrame(all_rows)
        .drop_duplicates(subset=["shop_product_id"])
        .reindex(columns=OUTPUT_COLUMNS, fill_value="")
        .fillna("")
    )

    df.to_csv(OUTPUT_CSV, index=False, encoding="utf-8-sig")
    print(f"\nCSV: {OUTPUT_CSV} ({len(df)} baris)")

    if SPREADSHEET_ID != "PASTE_SPREADSHEET_ID_DISINI":
        upload_to_sheets(df)
    else:
        print("[INFO] Isi SPREADSHEET_ID untuk upload otomatis")
        print(f"       Data sudah ada di: {OUTPUT_CSV}")

    print(f"\n{'='*60}")
    print(f"  SELESAI — {len(df)} produk total")
    print(f"  {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
    print(f"{'='*60}")


# ══════════════════════════════════════════════════════════════════════════
# DEBUG — python morrisons_scraper_v3.py debug
# ══════════════════════════════════════════════════════════════════════════
def debug():
    """
    Test Food Cupboard, ambil 5 produk, print struktur + transformed output.
    Gunakan ini untuk verifikasi sebelum full run.
    """
    print("=== DEBUG MODE ===")
    init_session()

    cat_info = TARGET_CATEGORIES["Food Cupboard"]
    BASE_URL = "https://groceries.morrisons.com/api/webproductpagews/v6/product-pages"

    params = {
        "categoryId":                cat_info["categoryId"],
        "tag":                       "web,category-item",
        "maxPageSize":               5,
        "maxProductsToDecorate":     5,
        "includeAdditionalPageInfo": "true",
        "sortOptionId":              "favorite",
    }

    data = api_get(BASE_URL, params=params)
    if not data:
        print("GAGAL — cek koneksi internet")
        return

    prods, next_token, total = extract_products_from_response(data)

    print(f"\n✓ RESPONSE OK")
    print(f"  Total produk di kategori: {total}")
    print(f"  nextPageToken: {next_token}")
    print(f"  Produk di page ini: {len(prods)}")
    print()

    # Sub-kategori dari additionalPageInfo
    add_info = data.get("additionalPageInfo") or {}
    sub_cats = add_info.get("categories") or []
    if sub_cats:
        print(f"  Sub-kategori ({len(sub_cats)} total):")
        for sc in sub_cats[:5]:
            print(f"    - {sc.get('name','?')}: {sc.get('productCount',0)} produk")
        if len(sub_cats) > 5:
            print(f"    ... (+{len(sub_cats)-5} lagi)")
    print()

    # Print setiap produk
    for i, p in enumerate(prods[:3], 1):
        print(f"─── PRODUK {i} ───")
        print(json.dumps(p, indent=2, ensure_ascii=False)[:600])
        print()
        row = transform_product(p, "Food Cupboard", cat_info)
        if row:
            print("→ Transformed:")
            for col in ["shop_product_id","Name","Brand","Price",
                        "Image1","Image2","Product_URL","category_path","others1"]:
                v = row.get(col, "")
                if v:
                    print(f"  {col}: {v}")
        else:
            print("→ SKIPPED (out of stock)")
        print()

    print("=== DEBUG SELESAI ===")
    print("Jika output di atas terlihat benar, jalankan full run:")
    print("  python morrisons_scraper_v3.py")


if __name__ == "__main__":
    import sys
    if len(sys.argv) > 1 and sys.argv[1] == "debug":
        debug()
    else:
        main()