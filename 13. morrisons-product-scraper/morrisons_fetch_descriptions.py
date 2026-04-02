"""
╔══════════════════════════════════════════════════════════════════════════╗
║  MORRISONS — DESCRIPTION FETCHER                                        ║
║  Baca CSV hasil scraping → fetch description per produk → update Sheets ║
║                                                                          ║
║  STRATEGI untuk 15.000+ produk:                                         ║
║  1. Baca morrisons_products.csv yang sudah ada                          ║
║  2. Filter baris yang product_description1 masih kosong                 ║
║  3. Fetch detail API secara async (10 concurrent) → jauh lebih cepat   ║
║  4. Parse HTML description dari response                                 ║
║  5. Update CSV + Google Sheets kolom description saja (bukan re-upload) ║
║                                                                          ║
║  ESTIMASI WAKTU:                                                         ║
║  - 15.000 produk × 0.5s avg = ~2 jam (10 concurrent workers)           ║
║  - Checkpoint tiap 500 produk → aman kalau terputus di tengah           ║
║                                                                          ║
║  INSTALL: pip install requests pandas gspread google-auth aiohttp       ║
║  RUN:     python morrisons_fetch_descriptions.py                        ║
║  RESUME:  python morrisons_fetch_descriptions.py resume                 ║
╚══════════════════════════════════════════════════════════════════════════╝
"""

import asyncio
import aiohttp
import pandas as pd
import gspread
import json
import time
import random
import re
import os
import sys
from datetime import datetime, timezone
from google.oauth2.service_account import Credentials

# ══════════════════════════════════════════════════════════════════════════
# KONFIGURASI
# ══════════════════════════════════════════════════════════════════════════
SPREADSHEET_ID    = "PASTE_SPREADSHEET_ID_DISINI"   # ← sama dengan scraper utama
CREDENTIALS_FILE  = "credentials.json"

INPUT_CSV         = "morrisons_products.csv"         # CSV dari scraper v3
OUTPUT_CSV        = "morrisons_products.csv"         # Overwrite in-place
PROGRESS_FILE     = "desc_fetch_progress.json"       # Resume checkpoint

CONCURRENT        = 10     # Request paralel sekaligus — aman untuk Morrisons
DELAY_BETWEEN     = 0.3    # Detik antar batch (lebih kecil karena async)
CHECKPOINT_EVERY  = 500    # Simpan progress tiap N produk
RETRY_MAX         = 3      # Max retry per produk jika gagal

# Kolom description di Google Sheets (1-indexed)
# Sesuaikan jika kolom berbeda — lihat header row di Sheets
DESC_COLS = {
    "product_description1":  28,   # Kolom AB (adjust sesuai sheet kamu)
    "product_description2":  29,
    "product_description3":  30,
    "product_description4":  31,
    "product_description5":  32,
    "product_description6":  33,
    "product_description7":  34,
    "product_description8":  35,
    "product_description9":  36,
    "product_description10": 37,
}

USER_AGENTS = [
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36",
]


# ══════════════════════════════════════════════════════════════════════════
# STEP 1: CARI KOLOM DESCRIPTION DI SHEET SECARA OTOMATIS
# ══════════════════════════════════════════════════════════════════════════
def detect_desc_columns(ws):
    """
    Baca header row Google Sheet → temukan posisi kolom product_description1..10
    Return: dict {col_name: col_index_1based}
    """
    headers = ws.row_values(1)
    col_map = {}
    for i, h in enumerate(headers, 1):
        if h.startswith("product_description"):
            col_map[h] = i
    return col_map


# ══════════════════════════════════════════════════════════════════════════
# STEP 2: FETCH DETAIL 1 PRODUK — ASYNC
# Endpoint: GET /api/webproductpagews/v5/products/bop?retailerProductId={id}
# ══════════════════════════════════════════════════════════════════════════
async def fetch_detail(session, retailer_product_id, semaphore):
    """
    Fetch product detail dari API Morrisons.
    Return: dict dengan field description, atau None jika gagal.
    """
    url    = "https://groceries.morrisons.com/api/webproductpagews/v5/products/bop"
    params = {"retailerProductId": retailer_product_id}

    headers = {
        "accept":               "application/json; charset=utf-8",
        "accept-language":      "en-GB",
        "user-agent":           random.choice(USER_AGENTS),
        "referer":              f"https://groceries.morrisons.com/products/{retailer_product_id}",
        "ecom-request-source":  "web",
        "ecom-request-source-version": "2.0.0-2026-03-27-08h11m51s-ccaa7920",
        "sec-fetch-dest":       "empty",
        "sec-fetch-mode":       "cors",
        "sec-fetch-site":       "same-origin",
    }

    async with semaphore:
        for attempt in range(RETRY_MAX):
            try:
                async with session.get(url, params=params, headers=headers, timeout=aiohttp.ClientTimeout(total=20)) as resp:
                    if resp.status == 200:
                        data = await resp.json(content_type=None)
                        return parse_description(data, retailer_product_id)
                    elif resp.status == 404:
                        return {}   # Produk tidak ada di detail API — skip
                    elif resp.status == 429:
                        wait = (2 ** attempt) * 5
                        print(f"\n  [429] Rate limited, tunggu {wait}s...")
                        await asyncio.sleep(wait)
                    else:
                        await asyncio.sleep(1 * (attempt + 1))
            except asyncio.TimeoutError:
                await asyncio.sleep(2 * (attempt + 1))
            except Exception as e:
                await asyncio.sleep(1)

        return {}  # Gagal semua retry


# ══════════════════════════════════════════════════════════════════════════
# STEP 3: PARSE DESCRIPTION DARI DETAIL RESPONSE
# Morrisons v5 product detail response structure:
# {
#   "product": {
#     "description": "...",
#     "productInformation": {...},
#     "nutritionInformation": {...},
#     "allergyInformation": "...",
#     "storageInformation": "...",
#     ...
#   }
# }
# ══════════════════════════════════════════════════════════════════════════
def parse_description(data, pid):
    """
    Extract semua description fields dari detail API response.
    Return: dict {product_description1: "...", product_description2: "...", ...}
    """
    if not isinstance(data, dict):
        return {}

    # Response bisa wrapped dalam "product" atau langsung di root
    product = data.get("product") or data

    descriptions = []

    # ── Field-field yang berisi description di Morrisons API ────────

    # 1. Description utama
    for field in ["description", "longDescription", "productDescription", "marketingDescription"]:
        val = product.get(field) or ""
        if val and str(val).strip():
            d = str(val).strip()
            if not re.search(r'<[a-zA-Z]', d):
                d = f"<p>{d}</p>"
            descriptions.append(d)

    # 2. Product Information (sering berisi info lebih detail)
    prod_info = product.get("productInformation") or {}
    if isinstance(prod_info, dict):
        for key, val in prod_info.items():
            if val and str(val).strip():
                label = key.replace("_", " ").title()
                d = str(val).strip()
                if not re.search(r'<[a-zA-Z]', d):
                    d = f"<p><strong>{label}:</strong> {d}</p>"
                descriptions.append(d)
    elif isinstance(prod_info, str) and prod_info.strip():
        d = prod_info.strip()
        if not re.search(r'<[a-zA-Z]', d):
            d = f"<p>{d}</p>"
        descriptions.append(d)

    # 3. Ingredients
    ingredients = product.get("ingredients") or product.get("ingredientsList") or ""
    if ingredients and str(ingredients).strip():
        descriptions.append(f"<p><strong>Ingredients:</strong> {ingredients}</p>")

    # 4. Nutrition Information
    nutrition = product.get("nutritionInformation") or product.get("nutritionalInfo") or ""
    if isinstance(nutrition, dict):
        # Build HTML table dari nutrition dict
        rows = ""
        for k, v in nutrition.items():
            if v:
                rows += f"<tr><td>{k}</td><td>{v}</td></tr>"
        if rows:
            descriptions.append(f"<table><thead><tr><th>Nutrient</th><th>Value</th></tr></thead><tbody>{rows}</tbody></table>")
    elif isinstance(nutrition, str) and nutrition.strip():
        descriptions.append(f"<p><strong>Nutrition:</strong> {nutrition}</p>")

    # 5. Allergy Information
    allergy = product.get("allergyInformation") or product.get("allergenInfo") or product.get("allergens") or ""
    if allergy and str(allergy).strip():
        descriptions.append(f"<p><strong>Allergy Information:</strong> {allergy}</p>")

    # 6. Storage Information
    storage = product.get("storageInformation") or product.get("storageInfo") or product.get("storage") or ""
    if storage and str(storage).strip():
        descriptions.append(f"<p><strong>Storage:</strong> {storage}</p>")

    # 7. Legal / Disclaimer
    legal = product.get("legalDescription") or product.get("legal") or ""
    if legal and str(legal).strip():
        descriptions.append(f"<p><strong>Legal:</strong> {legal}</p>")

    # 8. Net Contents / Pack Info
    net = product.get("netContents") or product.get("netWeight") or ""
    if net and str(net).strip():
        descriptions.append(f"<p><strong>Net Contents:</strong> {net}</p>")

    # Map ke kolom product_description1..10
    result = {}
    for i, desc in enumerate(descriptions[:10], 1):
        result[f"product_description{i}"] = desc

    return result


# ══════════════════════════════════════════════════════════════════════════
# STEP 4: PROGRESS TRACKER — untuk resume jika terputus
# ══════════════════════════════════════════════════════════════════════════
def load_progress():
    if os.path.exists(PROGRESS_FILE):
        with open(PROGRESS_FILE) as f:
            return json.load(f)
    return {"done_ids": [], "last_row": 2}

def save_progress(done_ids, last_row):
    with open(PROGRESS_FILE, "w") as f:
        json.dump({"done_ids": list(done_ids), "last_row": last_row}, f)


# ══════════════════════════════════════════════════════════════════════════
# STEP 5: UPDATE GOOGLE SHEETS — hanya kolom description
# Lebih efisien dari upload ulang semua
# ══════════════════════════════════════════════════════════════════════════
def update_sheets_descriptions(ws, updates_batch, col_map):
    """
    Batch update hanya kolom description di Google Sheets.
    updates_batch: list of (row_number_1based, desc_dict)
    col_map: {col_name: col_index_1based}
    """
    if not updates_batch or not col_map:
        return

    # Build cell update list untuk gspread batch_update
    cell_list = []
    for row_num, desc_dict in updates_batch:
        for col_name, col_idx in col_map.items():
            val = desc_dict.get(col_name, "")
            cell = gspread.Cell(row=row_num, col=col_idx, value=val)
            cell_list.append(cell)

    if cell_list:
        ws.update_cells(cell_list, value_input_option="USER_ENTERED")
        print(f"  Sheets updated: {len(updates_batch)} baris")


# ══════════════════════════════════════════════════════════════════════════
# MAIN ASYNC RUNNER
# ══════════════════════════════════════════════════════════════════════════
async def run():
    # ── Load CSV ────────────────────────────────────────────────────
    print(f"Membaca {INPUT_CSV}...")
    if not os.path.exists(INPUT_CSV):
        print(f"ERROR: File {INPUT_CSV} tidak ditemukan!")
        print("Jalankan morrisons_scraper_v3_final.py dulu.")
        return

    df = pd.read_csv(INPUT_CSV, dtype=str).fillna("")
    print(f"Total baris: {len(df)}")

    # ── Filter baris yang description masih kosong ──────────────────
    mask_empty = df["product_description1"].str.strip() == ""
    df_todo    = df[mask_empty].copy()
    df_done    = df[~mask_empty].copy()
    print(f"Sudah ada description: {len(df_done)}")
    print(f"Perlu fetch description: {len(df_todo)}")

    if len(df_todo) == 0:
        print("Semua produk sudah punya description!")
        return

    # ── Load progress (untuk resume) ────────────────────────────────
    progress  = load_progress()
    done_ids  = set(progress["done_ids"])

    # Filter yang belum diproses
    df_todo   = df_todo[~df_todo["shop_product_id"].isin(done_ids)].copy()
    print(f"Belum diproses (setelah resume filter): {len(df_todo)}")
    print()

    # ── Setup Google Sheets ─────────────────────────────────────────
    print("Koneksi ke Google Sheets...")
    SCOPES = [
        "https://spreadsheets.google.com/feeds",
        "https://www.googleapis.com/auth/drive",
    ]
    creds  = Credentials.from_service_account_file(CREDENTIALS_FILE, scopes=SCOPES)
    gc     = gspread.authorize(creds)
    sh     = gc.open_by_key(SPREADSHEET_ID)
    ws     = sh.sheet1

    # Deteksi posisi kolom description secara otomatis
    col_map = detect_desc_columns(ws)
    if not col_map:
        print("ERROR: Tidak bisa temukan kolom product_description di Sheets!")
        print("Pastikan header row sudah ada.")
        return
    print(f"Kolom description ditemukan: {list(col_map.keys())[:3]}... ✓")

    # Buat index: shop_product_id → row number di Sheets (row 1 = header)
    print("Membaca product IDs dari Sheets untuk mapping row...")
    all_ids    = ws.col_values(7)   # Kolom G = shop_product_id (kolom ke-7)
    id_to_row  = {}
    for i, pid in enumerate(all_ids[1:], 2):   # Skip header row
        if pid:
            id_to_row[str(pid).strip()] = i
    print(f"Mapping {len(id_to_row)} produk ke row number ✓")
    print()

    # ── Async fetch dengan semaphore ────────────────────────────────
    semaphore   = asyncio.Semaphore(CONCURRENT)
    total       = len(df_todo)
    processed   = 0
    failed      = 0
    sheets_batch= []   # Buffer untuk batch update Sheets
    desc_updates= {}   # pid → desc_dict (untuk update CSV)

    start_time  = time.time()

    print(f"Mulai fetch {total} descriptions...")
    print(f"Concurrent: {CONCURRENT} | Checkpoint tiap: {CHECKPOINT_EVERY}")
    print("=" * 60)

    connector = aiohttp.TCPConnector(limit=CONCURRENT + 5, ssl=False)
    async with aiohttp.ClientSession(connector=connector) as session:

        # Process dalam batch untuk progress tracking yang baik
        BATCH = 50   # Proses 50 sekaligus lalu checkpoint
        rows  = df_todo.to_dict("records")

        for batch_start in range(0, len(rows), BATCH):
            batch = rows[batch_start: batch_start + BATCH]

            # Fire semua dalam batch ini secara concurrent
            tasks = [
                fetch_detail(session, str(row["shop_product_id"]), semaphore)
                for row in batch
            ]
            results = await asyncio.gather(*tasks, return_exceptions=True)

            for row, result in zip(batch, results):
                pid = str(row["shop_product_id"])
                processed += 1

                if isinstance(result, Exception) or result is None:
                    result = {}
                    failed += 1

                # Update di-memory dict untuk CSV update nanti
                desc_updates[pid] = result
                done_ids.add(pid)

                # Siapkan Sheets update jika ada data
                if result and pid in id_to_row:
                    row_num = id_to_row[pid]
                    sheets_batch.append((row_num, result))

            # ── Progress display ────────────────────────────────────
            elapsed   = time.time() - start_time
            speed     = processed / elapsed if elapsed > 0 else 0
            remaining = (total - processed) / speed if speed > 0 else 0
            pct       = processed / total * 100

            print(f"  [{processed}/{total}] {pct:.1f}% | "
                  f"{speed:.1f} prod/s | "
                  f"ETA: {remaining/60:.1f} menit | "
                  f"failed: {failed}", flush=True)

            # ── Checkpoint: update CSV & Sheets ────────────────────
            if processed % CHECKPOINT_EVERY == 0 or batch_start + BATCH >= len(rows):

                print(f"\n  CHECKPOINT — update CSV & Sheets...")

                # Update CSV
                for pid_u, desc_dict in desc_updates.items():
                    idx = df.index[df["shop_product_id"] == pid_u]
                    if len(idx) > 0:
                        for col, val in desc_dict.items():
                            if col in df.columns:
                                df.at[idx[0], col] = val

                df.to_csv(OUTPUT_CSV, index=False, encoding="utf-8-sig")
                print(f"  CSV saved: {OUTPUT_CSV}")

                # Update Sheets — hanya kolom description
                if sheets_batch:
                    try:
                        update_sheets_descriptions(ws, sheets_batch, col_map)
                        sheets_batch = []
                    except Exception as e:
                        print(f"  [WARN] Sheets update gagal: {e} — akan dicoba lagi nanti")

                # Save progress untuk resume
                save_progress(done_ids, processed)
                print(f"  Progress saved → {PROGRESS_FILE}")
                print()

                # Clear buffer
                desc_updates = {}

            # Small delay antar batch
            await asyncio.sleep(DELAY_BETWEEN)

    # ── Final report ─────────────────────────────────────────────
    elapsed_total = time.time() - start_time
    print("=" * 60)
    print(f"SELESAI!")
    print(f"  Total diproses : {processed}")
    print(f"  Berhasil       : {processed - failed}")
    print(f"  Gagal/kosong   : {failed}")
    print(f"  Waktu total    : {elapsed_total/60:.1f} menit")
    print(f"  File output    : {OUTPUT_CSV}")

    # Hapus progress file setelah selesai
    if os.path.exists(PROGRESS_FILE):
        os.remove(PROGRESS_FILE)
        print(f"  Progress file dihapus (selesai)")


# ══════════════════════════════════════════════════════════════════════════
# DEBUG: Test 5 produk pertama
# ══════════════════════════════════════════════════════════════════════════
async def debug_run():
    print("=== DEBUG: Test fetch 5 produk ===")

    # Ambil 5 produk dari CSV
    if not os.path.exists(INPUT_CSV):
        print(f"ERROR: {INPUT_CSV} tidak ada")
        return

    df = pd.read_csv(INPUT_CSV, dtype=str).fillna("")
    sample = df[df["product_description1"].str.strip() == ""].head(5)

    if sample.empty:
        print("Semua produk sudah punya description!")
        return

    semaphore = asyncio.Semaphore(3)
    connector = aiohttp.TCPConnector(ssl=False)

    async with aiohttp.ClientSession(connector=connector) as session:
        for _, row in sample.iterrows():
            pid = str(row["shop_product_id"])
            print(f"\nFetching: {pid} ({row['Name'][:50]})")

            result = await fetch_detail(session, pid, semaphore)

            if result:
                print(f"  ✓ Descriptions ditemukan: {len(result)} field")
                for k, v in list(result.items())[:3]:
                    print(f"    {k}: {v[:100]}...")
            else:
                print(f"  ✗ Tidak ada description (endpoint mungkin return 404)")
                print(f"    → Cek manual: https://groceries.morrisons.com/products/{pid}")

    print("\n=== DEBUG SELESAI ===")
    print("Jika ada description → jalankan full run:")
    print("  python morrisons_fetch_descriptions.py")


# ══════════════════════════════════════════════════════════════════════════
# ENTRY POINT
# ══════════════════════════════════════════════════════════════════════════
if __name__ == "__main__":
    mode = sys.argv[1] if len(sys.argv) > 1 else "run"

    if mode == "debug":
        asyncio.run(debug_run())
    elif mode == "resume":
        print("Resume mode — melanjutkan dari checkpoint terakhir")
        asyncio.run(run())
    else:
        asyncio.run(run())