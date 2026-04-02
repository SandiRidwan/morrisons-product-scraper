"""
╔══════════════════════════════════════════════════════════════════════════╗
║  MORRISONS — RE-SCRAPE dengan 3 PERBAIKAN BESAR                        ║
║                                                                          ║
║  TEMUAN BARU dari api_desc_2.json:                                      ║
║  1. Image URL v3: /images-v3/{productId}/{imageId}/{size}.jpg           ║
║     → Resolusi sampai 1280x1280, 4 foto berbeda per produk             ║
║  2. categoryPath: array langsung di listing response                    ║
║     → cat1..cat5 akurat dan lengkap                                    ║
║  3. iconAttributes: dietary/lifestyle tags per produk                   ║
║     → "Suitable for vegetarians", "Vegan", dll → others fields         ║
║                                                                          ║
║  Script ini re-fetch listing untuk ambil semua field baru ini           ║
║  dan update CSV + Google Sheets.                                         ║
║                                                                          ║
║  RUN: python morrisons_update_fields.py                                 ║
╚══════════════════════════════════════════════════════════════════════════╝
"""

import requests, json, time, random, re, math
import pandas as pd, gspread
from google.oauth2.service_account import Credentials
from datetime import datetime, timezone

# ══════════════════════════════════════════════════════════════════════════
# KONFIGURASI
# ══════════════════════════════════════════════════════════════════════════
SPREADSHEET_ID    = "YOUR_SPREADSHEET_ID_HERE"
CREDENTIALS_FILE  = "YOUR.json"
INPUT_CSV         = "morrisons_products.csv"
OUTPUT_CSV        = "morrisons_products.csv"

MAX_PAGE_SIZE     = 96
DELAY_MIN         = 1.2
DELAY_MAX         = 3.0
IMAGE_SIZE        = "500x500"   # Resolusi image: 300x300, 500x500, 800x800, 1280x1280

TARGET_CATEGORIES = {
    "Food Cupboard":                {"categoryId": "c2fe6663-6cbf-4ed5-86f1-c306d0360dfb"},
    "Treats & Snacks":              {"categoryId": "0a43d8e7-9ce4-47e2-880a-0dd5bbaa9b25"},
    "Dietary & Lifestyle Foods":    {"categoryId": "4850370a-3a5e-4956-ade7-00d0bf47783d"},
    "World Foods":                  {"categoryId": "f4d47513-e02c-41a2-99bc-cc01763c3467"},
    "Drinks":                       {"categoryId": "d36e4c96-e988-4e43-84e3-f1fd513f4778"},
    "Beer, Wines & Spirits":        {"categoryId": "b182dd9d-bdfe-487e-b583-74007e5b1e69"},
    "Toiletries & Beauty":          {"categoryId": "c1fea557-544f-4111-945b-eb8a72a99d2e"},
    "Health, Wellbeing & Medicines":{"categoryId": "eccda9dc-19b2-482c-bf43-e833bf5c1c0d"},
    "Baby & Toddler":               {"categoryId": "a5f0280a-acd2-42f9-873d-6478fac6522d"},
    "Household":                    {"categoryId": "2bbf0ff7-f6f8-4a03-9f01-940174963086"},
}

USER_AGENTS = [
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36",
]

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
# IMAGE URL BUILDER — v3 CDN (CONFIRMED dari api_desc_2.json)
# Pattern: /images-v3/{productId}/{imageId}/{size}.jpg
# ══════════════════════════════════════════════════════════════════════════
def build_images_v3(item, size=IMAGE_SIZE):
    """
    Build image URLs dari imagePaths atau imageIds + productId.
    Morrisons v3 CDN memberikan resolusi jauh lebih tinggi.
    """
    # Cara 1: imagePaths sudah berisi base URL
    image_paths = item.get("imagePaths") or []
    if image_paths:
        urls = []
        fmt = "jpg"
        # Cek format dari imageConfig
        ic = item.get("imageConfig") or {}
        if "webp" in (ic.get("availableFormats") or []):
            fmt = "webp"
        for path in image_paths[:10]:
            url = f"{path}/{size}.{fmt}"
            urls.append(url)
        return urls

    # Cara 2: build dari productId + imageIds
    product_id = item.get("productId") or ""
    image_ids  = item.get("imageIds") or []
    if product_id and image_ids:
        ic  = item.get("imageConfig") or {}
        fmt = "webp" if "webp" in (ic.get("availableFormats") or []) else "jpg"
        return [
            f"https://groceries.morrisons.com/images-v3/{product_id}/{img_id}/{size}.{fmt}"
            for img_id in image_ids[:10]
        ]

    # Cara 3: ambil dari images array langsung (sudah ada src)
    images = item.get("images") or []
    if images:
        return [img.get("src","") for img in images[:10] if img.get("src")]

    # Cara 4: fallback ke CDN lama
    rid = str(item.get("retailerProductId") or "")
    ic  = item.get("imageConfig") or {}
    fmt = "webp" if "webp" in (ic.get("availableFormats") or []) else "jpg"
    return [
        f"https://groceries.morrisons.com/productimages/540/{rid}.{fmt}"
    ]


# ══════════════════════════════════════════════════════════════════════════
# TRANSFORM PRODUCT — versi updated dengan semua field baru
# ══════════════════════════════════════════════════════════════════════════
def transform_product(item, cat_name):
    row = {col: "" for col in OUTPUT_COLUMNS}

    # ── Static ──────────────────────────────────────────────────────
    row["crawl_timestamp"] = datetime.now(timezone.utc).isoformat()
    row["shop_id"]         = "morrisons_uk"
    row["shop_name"]       = "Morrisons"
    row["shop_country"]    = "GB"
    row["shop_language"]   = "en"
    row["shop_currency"]   = "GBP"

    # ── IDs ─────────────────────────────────────────────────────────
    rid = str(item.get("retailerProductId") or "")
    row["shop_product_id"] = rid

    # ── Availability ─────────────────────────────────────────────────
    if item.get("available") is False:
        return None
    if item.get("outOfStock") is True:
        return None

    # ── Name + Weight ─────────────────────────────────────────────────
    name = str(item.get("name") or "").strip()
    pack = str(item.get("packSizeDescription") or "").strip()
    if pack and pack not in name:
        name = f"{name} {pack}".strip()
    row["Name"]  = re.sub(r'\s+', ' ', name)  # Normalize multiple spaces

    # ── Brand ─────────────────────────────────────────────────────────
    row["Brand"] = str(item.get("brand") or "").strip()

    # ── Price ─────────────────────────────────────────────────────────
    price_obj = item.get("price") or {}
    if isinstance(price_obj, dict):
        amt = price_obj.get("amount") or price_obj.get("value") or ""
        row["Price"] = f"£{amt}" if amt else ""
    elif isinstance(price_obj, (int, float)):
        row["Price"] = f"£{price_obj:.2f}"

    # ── Product URL ───────────────────────────────────────────────────
    slug = re.sub(r'[^a-z0-9]+', '-', row["Name"].lower()).strip('-')
    row["Product_URL"] = f"https://groceries.morrisons.com/products/{slug}/{rid}"

    # ── Images — v3 CDN (UPGRADED) ────────────────────────────────────
    img_urls = build_images_v3(item)
    for i, url in enumerate(img_urls[:10], 1):
        row[f"Image{i}"] = url

    # ── Category — dari categoryPath (CONFIRMED di api_desc_2.json) ──
    # categoryPath = ["Food Cupboard", "Jams, Honey & Spreads", "Chocolate & Sweet Spreads", "Sweet Spreads"]
    cat_path = item.get("categoryPath") or []
    if not cat_path:
        # Fallback: pakai nama kategori scraping saja
        cat_path = ["Morrisons", cat_name]

    row["category_path"] = " > ".join(cat_path)
    for i, c in enumerate(cat_path[:5], 1):
        row[f"cat{i}"] = c

    # ── Others ────────────────────────────────────────────────────────
    other_idx = 1

    # Unit price
    up = item.get("unitPrice") or {}
    if isinstance(up, dict):
        up_amt  = (up.get("price") or {}).get("amount","")
        up_unit = up.get("unit","").replace("fop.price.per.","per ").replace("_"," ")
        if up_amt:
            row[f"others{other_idx}"] = f"Unit Price: £{up_amt} {up_unit}".strip()
            other_idx += 1

    # iconAttributes — dietary/lifestyle tags (BARU dari api_desc_2)
    icons = item.get("iconAttributes") or []
    if icons:
        labels = [ic.get("label","") for ic in icons if ic.get("label")]
        if labels:
            row[f"others{other_idx}"] = f"Dietary/Lifestyle: {', '.join(labels)}"
            other_idx += 1

    # isNew flag
    if item.get("isNew"):
        row[f"others{other_idx}"] = "New Product: Yes"
        other_idx += 1

    # Alcohol flag
    if item.get("alcohol"):
        row[f"others{other_idx}"] = "Alcohol: Yes"
        other_idx += 1

    # timeRestricted
    if item.get("timeRestricted"):
        row[f"others{other_idx}"] = "Time Restricted: Yes"
        other_idx += 1

    # ratingSummary
    rating = item.get("ratingSummary") or {}
    if rating and float(rating.get("overallRating","0") or 0) > 0:
        row[f"others{other_idx}"] = f"Rating: {rating['overallRating']} ({rating.get('count',0)} reviews)"
        other_idx += 1

    # Promotions dari item
    promotions = item.get("promotions") or []
    if promotions:
        promo_str = "; ".join([
            p.get("promotionDescription") or p.get("description") or str(p)
            for p in promotions[:3] if isinstance(p, dict)
        ])
        if promo_str:
            row[f"others{other_idx}"] = f"Promotions: {promo_str}"
            other_idx += 1

    # Min/Max qty
    min_q = str(item.get("minQuantity") or "1")
    max_q = str(item.get("maxQuantity") or "")
    row["min_qty"]   = min_q
    row["max_qty"]   = max_q
    row["qty_range"] = f"{min_q}-{max_q}" if max_q else min_q

    return row


# ══════════════════════════════════════════════════════════════════════════
# SESSION SETUP
# ══════════════════════════════════════════════════════════════════════════
def make_session():
    sess = requests.Session()
    sess.headers.update({
        "accept":              "application/json; charset=utf-8",
        "accept-language":     "en-GB",
        "accept-encoding":     "gzip, deflate, br",
        "user-agent":          random.choice(USER_AGENTS),
        "ecom-request-source": "web",
        "ecom-request-source-version": "2.0.0-2026-03-27-08h11m51s-ccaa7920",
        "referer":             "https://groceries.morrisons.com/",
        "sec-fetch-dest":      "empty",
        "sec-fetch-mode":      "cors",
        "sec-fetch-site":      "same-origin",
    })
    try:
        sess.get("https://groceries.morrisons.com/", timeout=15)
        sess.get("https://groceries.morrisons.com/cookie-consent", timeout=10)
    except Exception:
        pass
    return sess

def api_get(sess, url, params=None):
    time.sleep(random.uniform(DELAY_MIN, DELAY_MAX))
    for attempt in range(4):
        try:
            r = sess.get(url, params=params, timeout=25)
            if r.status_code == 200:
                return r.json()
            elif r.status_code == 429:
                wait = (2**attempt)*8
                print(f"\n  [429] Tunggu {wait}s...")
                time.sleep(wait)
            elif r.status_code in (500,502,503):
                time.sleep((2**attempt)*3)
            else:
                return None
        except Exception as e:
            time.sleep(3*(attempt+1))
    return None


# ══════════════════════════════════════════════════════════════════════════
# FETCH ALL CATEGORIES
# ══════════════════════════════════════════════════════════════════════════
def fetch_all():
    sess     = make_session()
    BASE_URL = "https://groceries.morrisons.com/api/webproductpagews/v6/product-pages"
    all_rows = []
    seen_ids = set()

    for cat_name, cat_info in TARGET_CATEGORIES.items():
        print(f"\n{'='*55}")
        print(f"  {cat_name}")
        print(f"{'='*55}")

        page_token  = None
        page_num    = 1
        total_count = 0
        cat_rows    = []

        while True:
            params = {
                "categoryId":            cat_info["categoryId"],
                "tag":                   "web,category-item",
                "maxPageSize":           MAX_PAGE_SIZE,
                "maxProductsToDecorate": MAX_PAGE_SIZE,
                "sortOptionId":          "favorite",
            }
            if page_token is None:
                params["includeAdditionalPageInfo"] = "true"
            else:
                params["pageToken"] = page_token

            pct = f"{len(cat_rows)}/{total_count}" if total_count else f"hal {page_num}"
            print(f"  Fetching {pct}...", end=" ", flush=True)

            data = api_get(sess, BASE_URL, params)
            if data is None:
                print("ERROR/STOP")
                break

            # Extract products
            products_page = []
            for group in (data.get("productGroups") or []):
                for item in (group.get("decoratedProducts") or []):
                    products_page.append(item)

            # Pagination
            metadata   = data.get("metadata") or {}
            next_token = metadata.get("nextPageToken")

            # Total dari sub-categories
            add_info = data.get("additionalPageInfo") or {}
            if not total_count:
                sub_cats = add_info.get("categories") or []
                total_count = sum(int(c.get("productCount",0)) for c in sub_cats if isinstance(c,dict))

            print(f"+{len(products_page)} produk  (total: {len(cat_rows)+len(products_page)})")

            if not products_page:
                break

            # Transform
            for item in products_page:
                row = transform_product(item, cat_name)
                if row is None:
                    continue
                pid = row["shop_product_id"]
                if pid in seen_ids:
                    continue
                seen_ids.add(pid)
                cat_rows.append(row)

            if not next_token:
                break
            page_token = next_token
            page_num  += 1
            if page_num > 500:
                break

        all_rows.extend(cat_rows)
        print(f"  Done: {len(cat_rows)} produk valid")

    return all_rows


# ══════════════════════════════════════════════════════════════════════════
# MERGE DENGAN CSV LAMA (preserve existing descriptions jika ada)
# ══════════════════════════════════════════════════════════════════════════
def merge_with_existing(new_rows):
    """
    Jika CSV lama ada, ambil product_description1..10 yang sudah ada
    dan merge ke data baru.
    """
    import os
    if not os.path.exists(INPUT_CSV):
        return new_rows

    print(f"\nMerge dengan {INPUT_CSV} yang sudah ada...")
    old_df = pd.read_csv(INPUT_CSV, dtype=str).fillna("")

    # Build dict: shop_product_id → descriptions lama
    old_descs = {}
    desc_cols = [f"product_description{i}" for i in range(1,11)]
    for _, r in old_df.iterrows():
        pid = r.get("shop_product_id","")
        if pid:
            descs = {col: r.get(col,"") for col in desc_cols if r.get(col,"")}
            if descs:
                old_descs[pid] = descs

    print(f"  Produk dengan description lama: {len(old_descs)}")

    # Merge ke new_rows
    merged = 0
    for row in new_rows:
        pid = row.get("shop_product_id","")
        if pid in old_descs:
            for col, val in old_descs[pid].items():
                if val and not row.get(col,""):
                    row[col] = val
            merged += 1

    print(f"  Descriptions di-merge: {merged} produk")
    return new_rows


# ══════════════════════════════════════════════════════════════════════════
# UPLOAD KE GOOGLE SHEETS
# ══════════════════════════════════════════════════════════════════════════
def upload_to_sheets(df):
    print(f"\n{'='*55}")
    print("UPLOAD KE GOOGLE SHEETS...")
    scopes = ["https://spreadsheets.google.com/feeds", "https://www.googleapis.com/auth/drive"]
    creds  = Credentials.from_service_account_file(CREDENTIALS_FILE, scopes=scopes)
    gc     = gspread.authorize(creds)
    ws     = gc.open_by_key(SPREADSHEET_ID).sheet1
    ws.clear()
    ws.append_row(OUTPUT_COLUMNS, value_input_option="USER_ENTERED")
    rows = df.values.tolist()
    BATCH = 500
    for i in range(0, len(rows), BATCH):
        chunk = rows[i:i+BATCH]
        ws.append_rows(chunk, value_input_option="USER_ENTERED")
        print(f"  Upload {i+1}–{i+len(chunk)} ✓")
        time.sleep(2)
    print(f"\n  DONE — {len(df)} produk")
    print(f"  https://docs.google.com/spreadsheets/d/{SPREADSHEET_ID}")


# ══════════════════════════════════════════════════════════════════════════
# MAIN
# ══════════════════════════════════════════════════════════════════════════
def main():
    print("=" * 55)
    print("  MORRISONS UPDATE — image v3 + categoryPath + tags")
    print(f"  {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
    print("=" * 55)

    # Fetch semua produk dengan field baru
    all_rows = fetch_all()
    print(f"\nTotal produk raw: {len(all_rows)}")

    # Merge descriptions dari CSV lama
    all_rows = merge_with_existing(all_rows)

    # Finalisasi
    df = (
        pd.DataFrame(all_rows)
        .drop_duplicates(subset=["shop_product_id"])
        .reindex(columns=OUTPUT_COLUMNS, fill_value="")
        .fillna("")
    )

    df.to_csv(OUTPUT_CSV, index=False, encoding="utf-8-sig")
    print(f"\nCSV saved: {OUTPUT_CSV} ({len(df)} baris)")

    # Sample: verifikasi image URL baru
    sample = df[df["Image1"].str.contains("images-v3", na=False)]
    print(f"Produk dengan image v3 URL: {len(sample)}/{len(df)}")
    print(f"Sample Image1: {df['Image1'].iloc[0] if len(df) > 0 else 'N/A'}")

    # Sample: verifikasi categoryPath
    sample_cat = df[df["cat2"].str.strip() != ""]
    print(f"Produk dengan cat2 (sub-kategori): {len(sample_cat)}/{len(df)}")

    if SPREADSHEET_ID != "PASTE_SPREADSHEET_ID_DISINI":
        upload_to_sheets(df)
    else:
        print("\n[INFO] Isi SPREADSHEET_ID untuk upload ke Sheets")

    print(f"\n{'='*55}")
    print(f"  SELESAI — {len(df)} produk")
    print(f"  {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
    print(f"{'='*55}")


if __name__ == "__main__":
    main()