"""
╔══════════════════════════════════════════════════════════════════════════╗
║  MORRISONS — PLAYWRIGHT DESCRIPTION SCRAPER                            ║
║                                                                          ║
║  CONFIRMED: description hanya ada di HTML DOM halaman produk            ║
║  Tidak ada di API manapun (v5 BOP, v6 products, alternatives)          ║
║                                                                          ║
║  STRATEGI:                                                               ║
║  - Buka tiap halaman produk dengan Playwright                           ║
║  - Extract dari DOM: description, ingredients, nutrition, allergen      ║
║  - 5 browser paralel → ~15.000 produk dalam 4-6 jam                    ║
║  - Checkpoint tiap 200 produk → aman kalau terputus                    ║
║                                                                          ║
║  INSTALL: pip install playwright pandas gspread google-auth             ║
║           playwright install chromium                                   ║
║  DEBUG:   python morrisons_playwright_desc.py debug                    ║
║  RUN:     python morrisons_playwright_desc.py                           ║
║  RESUME:  python morrisons_playwright_desc.py resume                   ║
╚══════════════════════════════════════════════════════════════════════════╝
"""

import asyncio, json, re, os, sys, time, random
import pandas as pd
import gspread
from google.oauth2.service_account import Credentials
from datetime import datetime
from playwright.async_api import async_playwright, TimeoutError as PWTimeout

# ══════════════════════════════════════════════════════════════════════════
# KONFIGURASI
# ══════════════════════════════════════════════════════════════════════════
SPREADSHEET_ID    = "YOUR_SPREADSHEET_ID_HERE"
CREDENTIALS_FILE  = "YOUR.json"
INPUT_CSV         = "morrisons_products.csv"
OUTPUT_CSV        = "morrisons_products.csv"
PROGRESS_FILE     = "playwright_desc_progress.json"

BROWSERS          = 5      # Browser paralel — mulai dari 3, naik ke 5 kalau stabil
TIMEOUT_MS        = 25000  # Timeout per halaman (ms)
CHECKPOINT_EVERY  = 200    # Simpan progress tiap N produk

USER_AGENTS = [
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/121.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36",
]

# ══════════════════════════════════════════════════════════════════════════
# DOM SELECTORS — urutan prioritas dari paling spesifik ke paling umum
# Berdasarkan Morrisons React app pattern (data-test attributes)
# ══════════════════════════════════════════════════════════════════════════
DESCRIPTION_SELECTORS = [
    # Primary: data-test attributes yang spesifik Morrisons
    '[data-test="bop-description"]',
    '[data-test="product-description"]',
    '[data-test="product-detail"]',
    '[data-test="product-information"]',
    '[data-test="product-details"]',
    # Accordion / expandable sections (Morrisons pakai ini untuk ingredients dll)
    '[data-test="expandable-text"]',
    '[data-test="expandable-content"]',
    # Tab panels
    '[role="tabpanel"]',
    # Class-based fallback
    '[class*="bopDescription"]',
    '[class*="BopDescription"]',
    '[class*="ProductDescription"]',
    '[class*="productDescription"]',
    '[class*="product-description"]',
    '[class*="ProductDetail"]',
    '[class*="productDetail"]',
    '[class*="product-detail"]',
]

INGREDIENTS_SELECTORS = [
    '[data-test="ingredients"]',
    '[data-test="bop-ingredients"]',
    '[class*="Ingredients"]',
    '[class*="ingredients"]',
]

NUTRITION_SELECTORS = [
    '[data-test="nutrition-info"]',
    '[data-test="nutrition"]',
    '[data-test="nutritional-info"]',
    '[data-test="bop-nutrition"]',
    '[class*="Nutrition"]',
    '[class*="nutrition"]',
    'table[class*="nutrition"]',
]

ALLERGEN_SELECTORS = [
    '[data-test="allergens"]',
    '[data-test="allergy-info"]',
    '[data-test="bop-allergens"]',
    '[class*="Allergen"]',
    '[class*="allergen"]',
]

STORAGE_SELECTORS = [
    '[data-test="storage"]',
    '[data-test="storage-info"]',
    '[data-test="bop-storage"]',
    '[class*="Storage"]',
    '[class*="storage"]',
]


# ══════════════════════════════════════════════════════════════════════════
# EXTRACT DESCRIPTION DARI SATU HALAMAN
# ══════════════════════════════════════════════════════════════════════════
async def extract_description_from_page(page):
    """
    Extract semua description fields dari DOM halaman produk.
    Return: dict {"product_description1": "<html>...", ...}
    """
    descriptions = []

    async def try_selectors(selectors, label=""):
        """Coba semua selector, return html dari yang pertama match."""
        for sel in selectors:
            try:
                els = await page.query_selector_all(sel)
                for el in els:
                    html = await el.inner_html()
                    html = html.strip()
                    if len(html) > 15:  # Ignore empty/tiny elements
                        # Wrap dengan label jika ada
                        if label:
                            return f"<div class='{label}'>{html}</div>"
                        return html
            except Exception:
                continue
        return ""

    async def try_selectors_all(selectors, label=""):
        """Ambil HTML dari SEMUA element yang match."""
        results = []
        for sel in selectors:
            try:
                els = await page.query_selector_all(sel)
                for el in els:
                    html = await el.inner_html()
                    html = html.strip()
                    if html and len(html) > 15:
                        if html not in results:  # Dedup
                            results.append(html)
            except Exception:
                continue
        return results

    # ── 1. Schema.org JSON-LD — paling reliable ─────────────────────
    # Morrisons inject Product schema di setiap halaman produk
    try:
        schemas = await page.query_selector_all('script[type="application/ld+json"]')
        for s in schemas:
            txt = await s.inner_text()
            try:
                obj = json.loads(txt)
                if obj.get("@type") == "Product":
                    desc = obj.get("description","").strip()
                    if desc:
                        descriptions.append(f"<p>{desc}</p>")
                    break
            except Exception:
                pass
    except Exception:
        pass

    # ── 2. Main description block ─────────────────────────────────────
    main_desc = await try_selectors(DESCRIPTION_SELECTORS)
    if main_desc and main_desc not in descriptions:
        descriptions.append(main_desc)

    # ── 3. Ingredients ────────────────────────────────────────────────
    ingr = await try_selectors(INGREDIENTS_SELECTORS, "ingredients")
    if ingr and ingr not in descriptions:
        descriptions.append(ingr)

    # ── 4. Nutrition ──────────────────────────────────────────────────
    nutr = await try_selectors(NUTRITION_SELECTORS, "nutrition")
    if nutr and nutr not in descriptions:
        descriptions.append(nutr)

    # ── 5. Allergens ──────────────────────────────────────────────────
    allg = await try_selectors(ALLERGEN_SELECTORS, "allergens")
    if allg and allg not in descriptions:
        descriptions.append(allg)

    # ── 6. Storage ────────────────────────────────────────────────────
    stor = await try_selectors(STORAGE_SELECTORS, "storage")
    if stor and stor not in descriptions:
        descriptions.append(stor)

    # ── 7. Fallback: cari accordion/expandable sections ───────────────
    if not descriptions:
        try:
            # Klik semua accordion untuk expand dulu
            accordion_buttons = await page.query_selector_all(
                'button[aria-expanded="false"], [class*="accordion"] button, [class*="Accordion"] button'
            )
            for btn in accordion_buttons[:10]:
                try:
                    await btn.click()
                    await asyncio.sleep(0.3)
                except Exception:
                    pass

            # Coba ambil semua text setelah expand
            panels = await try_selectors_all(['[aria-expanded="true"] + *', '[class*="panel"]', '[class*="Panel"]'])
            for p_html in panels[:5]:
                if p_html and p_html not in descriptions:
                    descriptions.append(p_html)
        except Exception:
            pass

    # ── 8. Last resort: ambil dari main content area ──────────────────
    if not descriptions:
        try:
            # Coba ambil semua p tag yang cukup panjang (>50 chars)
            paras = await page.query_selector_all("main p")
            long_paras = []
            for para in paras:
                txt = (await para.inner_text()).strip()
                if len(txt) > 50:
                    html = await para.inner_html()
                    long_paras.append(f"<p>{html}</p>")
            if long_paras:
                descriptions.append("".join(long_paras[:5]))
        except Exception:
            pass

    # ── Map ke product_description1..10 ──────────────────────────────
    result = {}
    for i, desc in enumerate(descriptions[:10], 1):
        clean = desc.strip()
        if clean:
            # Pastikan ada HTML tag (spec client)
            if not re.search(r'<[a-zA-Z]', clean):
                clean = f"<p>{clean}</p>"
            result[f"product_description{i}"] = clean

    return result


# ══════════════════════════════════════════════════════════════════════════
# SCRAPE SATU PRODUK
# ══════════════════════════════════════════════════════════════════════════
async def scrape_product(context, product_url, retailer_id, semaphore):
    """
    Buka halaman produk, extract description.
    Return: (retailer_id, desc_dict) atau (retailer_id, {}) jika gagal.
    """
    async with semaphore:
        page = await context.new_page()
        try:
            # Block resources yang tidak perlu (speed up)
            await page.route(
                "**/*",
                lambda route: route.abort()
                if route.request.resource_type in ("image", "media", "font", "stylesheet")
                else route.continue_()
            )

            await page.goto(
                product_url,
                wait_until="domcontentloaded",  # Lebih cepat dari networkidle
                timeout=TIMEOUT_MS
            )

            # Tunggu sebentar untuk JS render
            await asyncio.sleep(random.uniform(1.0, 2.5))

            # Coba tunggu elemen spesifik dulu
            try:
                await page.wait_for_selector(
                    '[data-test="bop-description"], [data-test="product-description"], main',
                    timeout=8000
                )
            except PWTimeout:
                pass  # Lanjut tetap extract

            desc = await extract_description_from_page(page)
            return retailer_id, desc

        except PWTimeout:
            return retailer_id, {}
        except Exception as e:
            if "net::ERR" in str(e) or "Target closed" in str(e):
                return retailer_id, {}
            return retailer_id, {}
        finally:
            await page.close()


# ══════════════════════════════════════════════════════════════════════════
# GOOGLE SHEETS: UPDATE HANYA KOLOM DESCRIPTION
# ══════════════════════════════════════════════════════════════════════════
def update_sheets_desc(ws, updates, col_map, id_to_row):
    """
    updates: list of (retailer_id, desc_dict)
    Hanya update kolom product_description1..10
    """
    cells = []
    for rid, desc_dict in updates:
        row_num = id_to_row.get(str(rid))
        if not row_num or not desc_dict:
            continue
        for col_name, col_idx in col_map.items():
            val = str(desc_dict.get(col_name, "") or "")
            cells.append(gspread.Cell(row=row_num, col=col_idx, value=val))

    if not cells:
        return

    try:
        ws.update_cells(cells, value_input_option="USER_ENTERED")
        print(f"  Sheets updated: {len(updates)} produk")
    except gspread.exceptions.APIError as e:
        print(f"  [WARN] Sheets error: {e} — retry in 15s")
        time.sleep(15)
        ws.update_cells(cells, value_input_option="USER_ENTERED")


# ══════════════════════════════════════════════════════════════════════════
# MAIN RUNNER
# ══════════════════════════════════════════════════════════════════════════
async def run(resume=False):
    # ── Load CSV ────────────────────────────────────────────────────
    if not os.path.exists(INPUT_CSV):
        print(f"ERROR: {INPUT_CSV} tidak ditemukan. Jalankan scraper utama dulu.")
        return

    print(f"Membaca {INPUT_CSV}...")
    df = pd.read_csv(INPUT_CSV, dtype=str).fillna("")
    print(f"Total produk: {len(df)}")

    # Filter yang belum ada description
    needs = df["product_description1"].str.strip() == ""
    df_todo = df[needs].copy().reset_index(drop=True)
    print(f"Perlu description: {len(df_todo)}")

    if len(df_todo) == 0:
        print("Semua produk sudah punya description!")
        return

    # ── Load progress ────────────────────────────────────────────────
    done_ids = set()
    if resume and os.path.exists(PROGRESS_FILE):
        with open(PROGRESS_FILE, encoding="utf-8") as f:
            done_ids = set(json.load(f).get("done_ids", []))
        df_todo = df_todo[~df_todo["shop_product_id"].isin(done_ids)].reset_index(drop=True)
        print(f"Resume: {len(done_ids)} sudah done, sisa {len(df_todo)}")

    # ── Setup Google Sheets ──────────────────────────────────────────
    print("Koneksi Google Sheets...")
    scopes = ["https://spreadsheets.google.com/feeds", "https://www.googleapis.com/auth/drive"]
    creds  = Credentials.from_service_account_file(CREDENTIALS_FILE, scopes=scopes)
    gc     = gspread.authorize(creds)
    ws     = gc.open_by_key(SPREADSHEET_ID).sheet1

    # Detect kolom description
    headers = ws.row_values(1)
    col_map = {h: i+1 for i, h in enumerate(headers) if h.startswith("product_description")}
    print(f"  Kolom description: {len(col_map)} kolom")

    # Mapping product_id → row number
    pid_col = next((i+1 for i, h in enumerate(headers) if h == "shop_product_id"), 7)
    all_ids = ws.col_values(pid_col)
    id_to_row = {str(pid).strip(): i+2 for i, pid in enumerate(all_ids[1:]) if pid}
    print(f"  Mapping: {len(id_to_row)} produk")

    # ── Async Playwright scraping ────────────────────────────────────
    total      = len(df_todo)
    processed  = 0
    success    = 0
    failed     = 0
    batch_buf  = []   # Buffer untuk batch Sheets update
    desc_cache = {}   # pid → desc_dict untuk update CSV

    start_time = time.time()

    print(f"\nMulai Playwright scraping...")
    print(f"  Browsers: {BROWSERS} paralel")
    print(f"  Total: {total} produk")
    print(f"  Estimasi: {total * 3 / BROWSERS / 3600:.1f} jam")
    print("=" * 60)

    semaphore = asyncio.Semaphore(BROWSERS)

    async with async_playwright() as pw:
        browser = await pw.chromium.launch(
            headless=True,
            args=[
                "--disable-blink-features=AutomationControlled",
                "--no-sandbox",
                "--disable-setuid-sandbox",
                "--disable-dev-shm-usage",
                "--disable-gpu",
            ]
        )

        # Buat BROWSERS contexts dengan UA berbeda
        contexts = []
        for i in range(BROWSERS):
            ctx = await browser.new_context(
                user_agent=USER_AGENTS[i % len(USER_AGENTS)],
                locale="en-GB",
                timezone_id="Europe/London",
                viewport={"width": 1280, "height": 720},
            )
            await ctx.add_init_script("Object.defineProperty(navigator,'webdriver',{get:()=>undefined})")
            # Init cookies
            await ctx.add_cookies([{
                "name": "OptanonConsent",
                "value": "isGpcEnabled=0&datestamp=Mon+Mar+30+2026",
                "domain": ".groceries.morrisons.com",
                "path": "/",
            }])
            contexts.append(ctx)

        rows  = df_todo.to_dict("records")
        BATCH = BROWSERS * 4  # Proses BROWSERS*4 sekaligus per iterasi

        for batch_start in range(0, len(rows), BATCH):
            batch = rows[batch_start: batch_start + BATCH]

            # Assign context secara round-robin
            tasks = []
            for j, row in enumerate(batch):
                rid  = str(row["shop_product_id"])
                url  = str(row.get("Product_URL","") or
                          f"https://groceries.morrisons.com/products/{rid}")
                ctx  = contexts[j % len(contexts)]
                tasks.append(scrape_product(ctx, url, rid, semaphore))

            results = await asyncio.gather(*tasks, return_exceptions=True)

            for row, result in zip(batch, results):
                rid = str(row["shop_product_id"])
                processed += 1
                done_ids.add(rid)

                if isinstance(result, Exception) or result is None:
                    failed += 1
                    continue

                _, desc = result
                if desc:
                    success += 1
                    desc_cache[rid] = desc
                    batch_buf.append((rid, desc))
                else:
                    failed += 1

            # Progress
            elapsed   = time.time() - start_time
            speed     = processed / elapsed if elapsed > 0 else 0.01
            remaining = (total - processed) / speed
            pct       = processed / total * 100
            rate_desc = success / processed * 100 if processed > 0 else 0

            print(
                f"  [{processed}/{total}] {pct:.0f}% | "
                f"✓{success} ({rate_desc:.0f}%) ✗{failed} | "
                f"{speed:.1f}/s | ETA {remaining/3600:.1f}h",
                flush=True
            )

            # Checkpoint
            if processed % CHECKPOINT_EVERY == 0 or batch_start + BATCH >= len(rows):
                print(f"\n  CHECKPOINT...")

                # Update CSV
                for pid, desc in desc_cache.items():
                    idx = df.index[df["shop_product_id"] == pid]
                    if len(idx) > 0:
                        for col, val in desc.items():
                            if col in df.columns:
                                df.at[idx[0], col] = val

                df.to_csv(OUTPUT_CSV, index=False, encoding="utf-8-sig")
                print(f"  CSV saved ({len(df)} rows)")

                # Update Sheets
                if batch_buf:
                    update_sheets_desc(ws, batch_buf, col_map, id_to_row)
                    batch_buf = []

                # Save progress
                with open(PROGRESS_FILE, "w", encoding="utf-8") as f:
                    json.dump({"done_ids": list(done_ids)}, f)
                print(f"  Progress saved ({len(done_ids)} done)\n")

                desc_cache = {}

        for ctx in contexts:
            await ctx.close()
        await browser.close()

    # ── Summary ──────────────────────────────────────────────────────
    elapsed_total = time.time() - start_time
    print("=" * 60)
    print(f"SELESAI!")
    print(f"  Total diproses  : {processed}")
    print(f"  Dapat desc      : {success} ({success/processed*100:.0f}%)")
    print(f"  Tidak ada desc  : {failed}")
    print(f"  Waktu total     : {elapsed_total/3600:.1f} jam")

    if os.path.exists(PROGRESS_FILE) and processed >= total:
        os.remove(PROGRESS_FILE)


# ══════════════════════════════════════════════════════════════════════════
# DEBUG MODE — Test 3 produk pertama, tampilkan semua yang ditemukan
# ══════════════════════════════════════════════════════════════════════════
async def debug():
    print("=== DEBUG MODE — Test 3 produk ===\n")

    if not os.path.exists(INPUT_CSV):
        print(f"ERROR: {INPUT_CSV} tidak ada")
        return

    df   = pd.read_csv(INPUT_CSV, dtype=str).fillna("")
    todo = df[df["product_description1"].str.strip()==""].head(3)

    semaphore = asyncio.Semaphore(1)

    async with async_playwright() as pw:
        browser = await pw.chromium.launch(
            headless=False,  # Tampilkan browser untuk debug
            args=["--disable-blink-features=AutomationControlled"]
        )
        ctx = await browser.new_context(
            user_agent=USER_AGENTS[0],
            locale="en-GB",
        )
        await ctx.add_init_script("Object.defineProperty(navigator,'webdriver',{get:()=>undefined})")

        for _, row in todo.iterrows():
            rid  = str(row["shop_product_id"])
            url  = str(row.get("Product_URL","") or
                      f"https://groceries.morrisons.com/products/{rid}")
            name = str(row.get("Name",""))[:50]

            print(f"Testing: {rid} — {name}")
            print(f"  URL: {url}")

            _, desc = await scrape_product(ctx, url, rid, semaphore)

            if desc:
                print(f"  ✓ {len(desc)} description fields ditemukan:")
                for k, v in desc.items():
                    print(f"    {k}: {v[:120]}...")
            else:
                print(f"  ✗ Tidak ada description")
                print(f"  → Halaman mungkin perlu login atau selector berubah")

            print()

        await ctx.close()
        await browser.close()

    print("=== DEBUG SELESAI ===")
    if True:
        print("\nJika ✓ ada description → jalankan full run:")
        print("  python morrisons_playwright_desc.py")
        print("\nJika ✗ semua kosong → upload screenshot atau HTML ke sini untuk analisis")


# ══════════════════════════════════════════════════════════════════════════
# ENTRY POINT
# ══════════════════════════════════════════════════════════════════════════
if __name__ == "__main__":
    mode = sys.argv[1] if len(sys.argv) > 1 else "run"
    if mode == "debug":
        asyncio.run(debug())
    elif mode == "resume":
        asyncio.run(run(resume=True))
    else:
        asyncio.run(run())