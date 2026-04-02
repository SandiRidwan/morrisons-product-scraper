"""
╔══════════════════════════════════════════════════════════════════════════╗
║  MORRISONS — DESCRIPTION FETCHER v2                                     ║
║                                                                          ║
║  ROOT CAUSE FIX:                                                         ║
║  BOP endpoint butuh productId (UUID), BUKAN retailerProductId (angka)  ║
║  Error: "No productId exists for retailerProductId XXX"                 ║
║                                                                          ║
║  STRATEGI:                                                               ║
║  1. Re-fetch listing (cepat, sudah ada pageToken) → dapat UUID map      ║
║  2. Panggil BOP dengan UUID → dapat description lengkap                 ║
║  3. Update CSV + Google Sheets kolom description saja                   ║
║                                                                          ║
║  INSTALL: pip install requests pandas gspread google-auth aiohttp       ║
║  DEBUG:   python morrisons_fetch_descriptions_v2.py debug               ║
║  RUN:     python morrisons_fetch_descriptions_v2.py                     ║
║  RESUME:  python morrisons_fetch_descriptions_v2.py resume              ║
╚══════════════════════════════════════════════════════════════════════════╝
"""

import asyncio, aiohttp, requests
import pandas as pd, gspread
import json, time, random, re, os, sys, math
from datetime import datetime, timezone
from google.oauth2.service_account import Credentials

# ══════════════════════════════════════════════════════════════════════════
# KONFIGURASI
# ══════════════════════════════════════════════════════════════════════════
SPREADSHEET_ID    = "PASTE_SPREADSHEET_ID_DISINI"
CREDENTIALS_FILE  = "credentials.json"

INPUT_CSV         = "morrisons_products.csv"
OUTPUT_CSV        = "morrisons_products.csv"
UUID_MAP_FILE     = "uuid_map.json"        # retailerProductId → productId UUID
PROGRESS_FILE     = "desc_progress_v2.json"

CONCURRENT        = 8      # Request BOP paralel
DELAY_LISTING     = 1.5    # Delay antar listing page request
CHECKPOINT_EVERY  = 300    # Simpan progress tiap N produk

USER_AGENTS = [
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36",
]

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

# ══════════════════════════════════════════════════════════════════════════
# STEP 1: BUILD UUID MAP
# Re-fetch listing → kumpulkan retailerProductId → productId (UUID) mapping
# Ini cepat karena hanya baca field id, tidak perlu scrape ulang semua
# ══════════════════════════════════════════════════════════════════════════
def build_uuid_map():
    """
    Fetch semua listing page dari 10 kategori.
    Kumpulkan mapping: retailerProductId (str) → productId (UUID str)
    Simpan ke uuid_map.json untuk dipakai oleh description fetcher.
    """
    if os.path.exists(UUID_MAP_FILE):
        with open(UUID_MAP_FILE) as f:
            existing = json.load(f)
        print(f"UUID map sudah ada: {len(existing)} produk")
        print("Hapus uuid_map.json untuk rebuild dari scratch")
        return existing

    print("=" * 60)
    print("STEP 1: Build UUID map dari listing API...")
    print("=" * 60)

    sess = requests.Session()
    sess.headers.update({
        "accept":              "application/json; charset=utf-8",
        "accept-language":     "en-GB",
        "user-agent":          random.choice(USER_AGENTS),
        "ecom-request-source": "web",
        "ecom-request-source-version": "2.0.0-2026-03-27-08h11m51s-ccaa7920",
        "referer":             "https://groceries.morrisons.com/",
        "sec-fetch-dest":      "empty",
        "sec-fetch-mode":      "cors",
        "sec-fetch-site":      "same-origin",
    })

    # Init session cookies
    try:
        sess.get("https://groceries.morrisons.com/", timeout=15)
        sess.get("https://groceries.morrisons.com/cookie-consent", timeout=10)
    except Exception:
        pass

    uuid_map  = {}
    BASE_URL  = "https://groceries.morrisons.com/api/webproductpagews/v6/product-pages"

    for cat_name, cat_info in TARGET_CATEGORIES.items():
        print(f"\n  {cat_name}...")
        page_token = None
        page_num   = 1

        while True:
            params = {
                "categoryId":            cat_info["categoryId"],
                "tag":                   "web,category-item",
                "maxPageSize":           300,   # Max untuk speed
                "maxProductsToDecorate": 300,
                "sortOptionId":          "favorite",
            }
            if page_token is None:
                params["includeAdditionalPageInfo"] = "true"
            else:
                params["pageToken"] = page_token

            try:
                time.sleep(random.uniform(DELAY_LISTING, DELAY_LISTING + 1))
                resp = sess.get(BASE_URL, params=params, timeout=20)

                if resp.status_code != 200:
                    print(f"    [HTTP {resp.status_code}] skip halaman {page_num}")
                    break

                data = resp.json()

                # Extract semua productId UUID dari productGroups
                count_page = 0
                for group in (data.get("productGroups") or []):
                    for item in (group.get("decoratedProducts") or []):
                        rid = str(item.get("retailerProductId") or "")
                        uid = str(item.get("productId") or "")
                        if rid and uid:
                            uuid_map[rid] = uid
                            count_page += 1

                # Next page token
                next_token = (data.get("metadata") or {}).get("nextPageToken")
                print(f"    Hal {page_num}: +{count_page} UUID (total map: {len(uuid_map)})")

                if not next_token:
                    break

                page_token = next_token
                page_num  += 1

                if page_num > 500:
                    break

            except Exception as e:
                print(f"    ERROR: {e}")
                break

    # Simpan map
    with open(UUID_MAP_FILE, "w") as f:
        json.dump(uuid_map, f)

    print(f"\nUUID map saved: {len(uuid_map)} produk → {UUID_MAP_FILE}")
    return uuid_map


# ══════════════════════════════════════════════════════════════════════════
# STEP 2: FETCH BOP DENGAN productId UUID
# GET /api/webproductpagews/v5/products/bop?retailerProductId={UUID}
# CATATAN: Parameter namanya masih "retailerProductId" tapi isinya UUID!
# Ini quirk Morrisons API — confirmed dari error message di HAR
# ══════════════════════════════════════════════════════════════════════════
async def fetch_bop(session, product_uuid, retailer_id, semaphore):
    """
    Fetch product detail (BOP) menggunakan productId UUID.
    Return: dict description fields atau {}
    """
    # Parameter namanya "retailerProductId" tapi value-nya adalah UUID
    # Ini quirk dari Morrisons API — confirmed dari JS: 
    # url: `/webproductpagews/v5/products/bop?retailerProductId=${t}`
    # dimana t = productId UUID dari listing response
    url    = "https://groceries.morrisons.com/api/webproductpagews/v5/products/bop"
    params = {"retailerProductId": product_uuid}   # ← UUID bukan angka!

    headers = {
        "accept":               "application/json; charset=utf-8",
        "accept-language":      "en-GB",
        "user-agent":           random.choice(USER_AGENTS),
        "referer":              f"https://groceries.morrisons.com/products/{retailer_id}",
        "ecom-request-source":  "web",
        "ecom-request-source-version": "2.0.0-2026-03-27-08h11m51s-ccaa7920",
        "sec-fetch-dest":       "empty",
        "sec-fetch-mode":       "cors",
        "sec-fetch-site":       "same-origin",
    }

    async with semaphore:
        for attempt in range(3):
            try:
                async with session.get(
                    url, params=params, headers=headers,
                    timeout=aiohttp.ClientTimeout(total=20)
                ) as resp:
                    if resp.status == 200:
                        data = await resp.json(content_type=None)
                        return parse_bop_description(data)
                    elif resp.status == 404:
                        return {}
                    elif resp.status == 429:
                        wait = (2 ** attempt) * 6
                        print(f"\n  [429] Rate limit, tunggu {wait}s...")
                        await asyncio.sleep(wait)
                    else:
                        await asyncio.sleep(2 * (attempt + 1))

            except asyncio.TimeoutError:
                await asyncio.sleep(3 * (attempt + 1))
            except Exception:
                await asyncio.sleep(1)

    return {}


# ══════════════════════════════════════════════════════════════════════════
# STEP 3: PARSE DESCRIPTION DARI BOP RESPONSE
# BOP = "Buying Online Page" — halaman detail produk Morrisons
# ══════════════════════════════════════════════════════════════════════════
def parse_bop_description(data):
    """
    Parse semua description-related fields dari BOP response.
    Return: {"product_description1": "<p>...</p>", "product_description2": ..., ...}
    
    BOP response structure (Morrisons v5):
    {
      "product": {
        "productId": "...",
        "retailerProductId": "...",
        "name": "...",
        "description": "...",           ← main description
        "marketingDescription": "...",  ← marketing copy
        "productInformation": {...},    ← detailed info sections
        "nutritionInformation": {...},  ← nutrition table
        "allergyInformation": "...",    ← allergy text
        "storageInformation": "...",    ← storage instructions
        "ingredients": "...",          ← ingredients list
        "legalDescription": "..."       ← legal text
      }
    }
    """
    if not data or not isinstance(data, dict):
        return {}

    # Unwrap product jika ada
    product = data.get("product") or data

    descriptions = []

    def wrap_html(text):
        """Pastikan text dibungkus HTML tag sesuai spec client."""
        text = str(text).strip()
        if not text:
            return ""
        if re.search(r'<[a-zA-Z]', text):
            return text   # Sudah HTML
        return f"<p>{text}</p>"

    # ── 1. Description utama ──────────────────────────────────────
    for field in ["description", "longDescription", "marketingDescription", "productDescription"]:
        val = product.get(field, "")
        if val and str(val).strip():
            descriptions.append(wrap_html(val))

    # ── 2. Product Information sections ──────────────────────────
    prod_info = product.get("productInformation") or {}
    if isinstance(prod_info, dict) and prod_info:
        # Build HTML dari sections
        html_parts = []
        for key, val in prod_info.items():
            if val and str(val).strip():
                label = key.replace("_", " ").replace("-", " ").title()
                html_parts.append(f"<p><strong>{label}:</strong> {val}</p>")
        if html_parts:
            descriptions.append("".join(html_parts))
    elif isinstance(prod_info, str) and prod_info.strip():
        descriptions.append(wrap_html(prod_info))

    # ── 3. Ingredients ───────────────────────────────────────────
    ingredients = product.get("ingredients") or product.get("ingredientsList") or ""
    if ingredients and str(ingredients).strip():
        descriptions.append(f"<p><strong>Ingredients:</strong> {ingredients}</p>")

    # ── 4. Nutrition Table ───────────────────────────────────────
    nutrition = product.get("nutritionInformation") or product.get("nutritionalInfo") or {}
    if isinstance(nutrition, dict) and nutrition:
        rows = "".join(
            f"<tr><td><strong>{k}</strong></td><td>{v}</td></tr>"
            for k, v in nutrition.items() if v
        )
        if rows:
            descriptions.append(
                f"<table><thead><tr><th>Nutrient</th><th>Per Serving</th></tr></thead>"
                f"<tbody>{rows}</tbody></table>"
            )
    elif isinstance(nutrition, str) and nutrition.strip():
        descriptions.append(f"<p><strong>Nutrition:</strong> {nutrition}</p>")

    # ── 5. Allergy Information ───────────────────────────────────
    allergy = (
        product.get("allergyInformation") or
        product.get("allergenInfo") or
        product.get("allergens") or ""
    )
    if allergy and str(allergy).strip():
        descriptions.append(f"<p><strong>Allergy Information:</strong> {allergy}</p>")

    # ── 6. Storage ───────────────────────────────────────────────
    storage = (
        product.get("storageInformation") or
        product.get("storageInfo") or
        product.get("storage") or ""
    )
    if storage and str(storage).strip():
        descriptions.append(f"<p><strong>Storage:</strong> {storage}</p>")

    # ── 7. Legal ─────────────────────────────────────────────────
    legal = product.get("legalDescription") or product.get("legal") or ""
    if legal and str(legal).strip():
        descriptions.append(f"<p><strong>Legal:</strong> {legal}</p>")

    # Map ke kolom output
    result = {}
    for i, desc in enumerate(descriptions[:10], 1):
        if desc.strip():
            result[f"product_description{i}"] = desc

    return result


# ══════════════════════════════════════════════════════════════════════════
# STEP 4: DETECT KOLOM DI GOOGLE SHEETS
# ══════════════════════════════════════════════════════════════════════════
def get_sheets_mapping(ws):
    """
    Return:
    - col_map: {col_name → col_index 1-based}
    - id_to_row: {shop_product_id → row_number 1-based}
    """
    print("  Baca header Google Sheets...")
    headers = ws.row_values(1)
    col_map = {}
    for i, h in enumerate(headers, 1):
        if h.startswith("product_description"):
            col_map[h] = i

    print(f"  Kolom description: {len(col_map)} kolom ditemukan")

    # Cari kolom shop_product_id
    pid_col = next((i+1 for i, h in enumerate(headers) if h == "shop_product_id"), 7)
    print(f"  Kolom shop_product_id: kolom {pid_col}")

    print("  Baca semua product IDs dari Sheets...")
    all_ids   = ws.col_values(pid_col)
    id_to_row = {}
    for i, pid in enumerate(all_ids[1:], 2):   # Skip header
        if pid:
            id_to_row[str(pid).strip()] = i
    print(f"  Mapping {len(id_to_row)} produk ✓")

    return col_map, id_to_row


# ══════════════════════════════════════════════════════════════════════════
# STEP 5: BATCH UPDATE SHEETS — hanya kolom description
# ══════════════════════════════════════════════════════════════════════════
def batch_update_sheets(ws, updates, col_map):
    """
    updates: list of (row_num, desc_dict)
    Hanya update kolom product_description1..10
    """
    if not updates or not col_map:
        return

    cells = []
    for row_num, desc_dict in updates:
        for col_name, col_idx in col_map.items():
            val = str(desc_dict.get(col_name, "") or "")
            cells.append(gspread.Cell(row=row_num, col=col_idx, value=val))

    if cells:
        try:
            ws.update_cells(cells, value_input_option="USER_ENTERED")
        except gspread.exceptions.APIError as e:
            print(f"  [WARN] Sheets API error: {e}")
            time.sleep(10)
            ws.update_cells(cells, value_input_option="USER_ENTERED")


# ══════════════════════════════════════════════════════════════════════════
# MAIN ASYNC RUNNER
# ══════════════════════════════════════════════════════════════════════════
async def run(resume=False):
    # ── Load CSV ────────────────────────────────────────────────────
    if not os.path.exists(INPUT_CSV):
        print(f"ERROR: {INPUT_CSV} tidak ada. Jalankan scraper utama dulu.")
        return

    print(f"Membaca {INPUT_CSV}...")
    df = pd.read_csv(INPUT_CSV, dtype=str).fillna("")
    print(f"Total produk: {len(df)}")

    # Filter yang description masih kosong
    needs_desc = df["product_description1"].str.strip() == ""
    df_todo    = df[needs_desc].copy().reset_index(drop=True)
    print(f"Perlu fetch description: {len(df_todo)}")

    if len(df_todo) == 0:
        print("Semua produk sudah punya description!")
        return

    # ── Load progress (resume mode) ──────────────────────────────
    done_ids = set()
    if resume and os.path.exists(PROGRESS_FILE):
        with open(PROGRESS_FILE) as f:
            prog = json.load(f)
        done_ids = set(prog.get("done_ids", []))
        print(f"Resume: {len(done_ids)} produk sudah diproses sebelumnya")
        df_todo = df_todo[~df_todo["shop_product_id"].isin(done_ids)].reset_index(drop=True)
        print(f"Sisa yang perlu diproses: {len(df_todo)}")

    # ── Step 1: Build UUID map ────────────────────────────────────
    uuid_map = build_uuid_map()

    # Cek coverage
    covered = sum(1 for pid in df_todo["shop_product_id"] if str(pid) in uuid_map)
    print(f"\nUUID coverage: {covered}/{len(df_todo)} produk punya UUID ✓")

    if covered == 0:
        print("ERROR: Tidak ada UUID yang match! Cek apakah retailerProductId di CSV sama dengan yang di API.")
        return

    # ── Setup Google Sheets ──────────────────────────────────────
    print("\nKoneksi Google Sheets...")
    scopes = ["https://spreadsheets.google.com/feeds", "https://www.googleapis.com/auth/drive"]
    creds  = Credentials.from_service_account_file(CREDENTIALS_FILE, scopes=scopes)
    gc     = gspread.authorize(creds)
    ws     = gc.open_by_key(SPREADSHEET_ID).sheet1
    col_map, id_to_row = get_sheets_mapping(ws)

    # ── Async fetch BOP ──────────────────────────────────────────
    semaphore    = asyncio.Semaphore(CONCURRENT)
    total        = len(df_todo)
    processed    = 0
    success      = 0
    failed       = 0
    no_uuid      = 0
    sheets_batch = []
    csv_updates  = {}

    start_time = time.time()

    print(f"\nFetch BOP descriptions ({CONCURRENT} concurrent)...")
    print("=" * 60)

    connector = aiohttp.TCPConnector(limit=CONCURRENT + 5, ssl=False)
    async with aiohttp.ClientSession(connector=connector) as session:

        BATCH = 50
        rows  = df_todo.to_dict("records")

        for batch_start in range(0, len(rows), BATCH):
            batch = rows[batch_start: batch_start + BATCH]

            # Resolve UUID untuk setiap produk dalam batch
            tasks = []
            valid_rows = []
            for row in batch:
                rid  = str(row["shop_product_id"])
                uuid = uuid_map.get(rid)
                if uuid:
                    tasks.append(fetch_bop(session, uuid, rid, semaphore))
                    valid_rows.append(row)
                else:
                    no_uuid += 1
                    processed += 1

            # Fire concurrent
            if tasks:
                results = await asyncio.gather(*tasks, return_exceptions=True)

                for row, result in zip(valid_rows, results):
                    rid = str(row["shop_product_id"])
                    processed += 1

                    if isinstance(result, Exception) or result is None:
                        result = {}
                        failed += 1
                    elif result:
                        success += 1

                    done_ids.add(rid)

                    if result:
                        csv_updates[rid] = result
                        if rid in id_to_row:
                            sheets_batch.append((id_to_row[rid], result))

            # ── Progress ──────────────────────────────────────────
            elapsed   = time.time() - start_time
            speed     = processed / elapsed if elapsed > 0 else 0.01
            remaining = (total - processed) / speed
            pct       = processed / total * 100

            print(f"  [{processed}/{total}] {pct:.1f}% | "
                  f"✓{success} ✗{failed} ∅{no_uuid} | "
                  f"{speed:.1f}/s | ETA {remaining/60:.0f}m",
                  flush=True)

            # ── Checkpoint ────────────────────────────────────────
            if (processed % CHECKPOINT_EVERY == 0) or (batch_start + BATCH >= len(rows)):
                print(f"\n  CHECKPOINT...")

                # Update CSV in-memory
                for rid, desc in csv_updates.items():
                    idx = df.index[df["shop_product_id"] == rid]
                    if len(idx) > 0:
                        for col, val in desc.items():
                            if col in df.columns:
                                df.at[idx[0], col] = val

                df.to_csv(OUTPUT_CSV, index=False, encoding="utf-8-sig")
                print(f"  CSV saved ({len(df)} baris)")

                # Update Sheets
                if sheets_batch:
                    batch_update_sheets(ws, sheets_batch, col_map)
                    print(f"  Sheets updated ({len(sheets_batch)} baris)")
                    sheets_batch = []

                # Save progress
                with open(PROGRESS_FILE, "w") as f:
                    json.dump({"done_ids": list(done_ids)}, f)
                print(f"  Progress saved ({len(done_ids)} done)\n")

                csv_updates = {}

            await asyncio.sleep(0.2)

    # ── Final summary ────────────────────────────────────────────
    elapsed_total = time.time() - start_time
    print("=" * 60)
    print(f"SELESAI!")
    print(f"  Berhasil dapat description : {success}")
    print(f"  Gagal/timeout              : {failed}")
    print(f"  Tidak ada UUID             : {no_uuid}")
    print(f"  Waktu total                : {elapsed_total/60:.1f} menit")
    print(f"  Output                     : {OUTPUT_CSV}")

    if os.path.exists(PROGRESS_FILE) and processed >= total:
        os.remove(PROGRESS_FILE)


# ══════════════════════════════════════════════════════════════════════════
# DEBUG MODE
# ══════════════════════════════════════════════════════════════════════════
async def debug_run():
    print("=== DEBUG: Test UUID map + BOP fetch ===\n")

    if not os.path.exists(INPUT_CSV):
        print(f"ERROR: {INPUT_CSV} tidak ada")
        return

    df = pd.read_csv(INPUT_CSV, dtype=str).fillna("")
    sample_ids = df[df["product_description1"].str.strip() == ""]["shop_product_id"].head(5).tolist()
    print(f"Sample retailerProductId yang akan dicoba: {sample_ids}\n")

    # Build UUID map (hanya Food Cupboard untuk debug)
    print("Fetch UUID map dari Food Cupboard...")
    sess = requests.Session()
    sess.headers.update({
        "accept": "application/json; charset=utf-8",
        "accept-language": "en-GB",
        "user-agent": random.choice(USER_AGENTS),
        "ecom-request-source": "web",
        "ecom-request-source-version": "2.0.0-2026-03-27-08h11m51s-ccaa7920",
        "referer": "https://groceries.morrisons.com/",
    })
    try:
        sess.get("https://groceries.morrisons.com/", timeout=10)
    except Exception:
        pass

    # Ambil 1 page listing untuk dapat UUID
    resp = sess.get(
        "https://groceries.morrisons.com/api/webproductpagews/v6/product-pages",
        params={
            "categoryId": "c2fe6663-6cbf-4ed5-86f1-c306d0360dfb",
            "tag": "web,category-item",
            "maxPageSize": 96,
            "maxProductsToDecorate": 96,
            "includeAdditionalPageInfo": "true",
            "sortOptionId": "favorite",
        },
        timeout=20
    )

    if resp.status_code != 200:
        print(f"ERROR listing: HTTP {resp.status_code}")
        return

    uuid_map = {}
    data = resp.json()
    for group in (data.get("productGroups") or []):
        for item in (group.get("decoratedProducts") or []):
            rid = str(item.get("retailerProductId",""))
            uid = str(item.get("productId",""))
            if rid and uid:
                uuid_map[rid] = uid

    print(f"UUID dari listing page 1: {len(uuid_map)} produk\n")

    # Cek apakah sample_ids ada di uuid_map
    found_pairs = [(rid, uuid_map[rid]) for rid in sample_ids if rid in uuid_map]
    if not found_pairs:
        print("WARN: Sample IDs tidak ada di page 1 listing")
        print("Ambil UUID dari produk apapun yang ada...")
        found_pairs = list(uuid_map.items())[:3]

    # Test BOP dengan UUID
    semaphore = asyncio.Semaphore(3)
    connector = aiohttp.TCPConnector(ssl=False)
    async with aiohttp.ClientSession(connector=connector) as session:
        for rid, uuid in found_pairs[:3]:
            name = df[df["shop_product_id"]==rid]["Name"].values
            name = name[0][:50] if len(name)>0 else "?"
            print(f"Testing: retailerProductId={rid}")
            print(f"         productId UUID    ={uuid}")
            print(f"         Name              ={name}")

            result = await fetch_bop(session, uuid, rid, semaphore)

            if result:
                print(f"  ✓ Description fields: {len(result)}")
                for k, v in list(result.items())[:2]:
                    print(f"    {k}: {v[:120]}...")
            else:
                print(f"  ✗ Tidak ada description")
                print(f"  → Cek: https://groceries.morrisons.com/products/{rid}")
            print()

    print("=== DEBUG SELESAI ===")
    if found_pairs:
        print("Jika ada description di atas → jalankan full run:")
        print("  python morrisons_fetch_descriptions_v2.py")


# ══════════════════════════════════════════════════════════════════════════
# ENTRY POINT
# ══════════════════════════════════════════════════════════════════════════
if __name__ == "__main__":
    mode = sys.argv[1] if len(sys.argv) > 1 else "run"

    if mode == "debug":
        asyncio.run(debug_run())
    elif mode == "resume":
        asyncio.run(run(resume=True))
    else:
        asyncio.run(run(resume=False))