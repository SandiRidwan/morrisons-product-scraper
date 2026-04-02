"""
MORRISONS — QUICK HTML INSPECTOR
Buka 1 halaman produk, print:
1. Semua API calls yang terjadi (cari yang ada detailedDescription)
2. Semua text/HTML dari elemen yang kemungkinan berisi description
3. Raw HTML dari accordion/tabs product detail

Run: python morrisons_html_inspector.py
"""
import asyncio, json, re
from playwright.async_api import async_playwright

PRODUCT_URL = "https://groceries.morrisons.com/products/lotus-biscoff-smooth-spread-400g/110910081"

async def main():
    api_hits = []

    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=False)  # headless=False agar bisa lihat
        context = await browser.new_context(
            user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36",
            locale="en-GB",
        )
        await context.add_init_script("Object.defineProperty(navigator,'webdriver',{get:()=>undefined})")
        page = await context.new_page()

        # Intercept semua response
        async def on_response(response):
            url = response.url
            ct  = response.headers.get("content-type","")
            if "json" not in ct:
                return
            try:
                body = await response.body()
                text = body.decode("utf-8","replace")
                # Cek apakah ada description-related content
                if any(k in text for k in [
                    "detailedDescription","detailedDesc","description",
                    "ingredients","nutritionInfo","allergen","storageInfo",
                    "productInformation","fields"
                ]):
                    data = json.loads(text)
                    api_hits.append({"url": url, "data": data})
                    print(f"\n  ★ API HIT: {url[:100]}")
                    # Print top-level keys
                    if isinstance(data, dict):
                        print(f"    keys: {list(data.keys())}")
            except Exception:
                pass

        page.on("response", on_response)

        print(f"Opening: {PRODUCT_URL}")
        await page.goto(PRODUCT_URL, wait_until="networkidle", timeout=60000)
        await asyncio.sleep(3)

        # ── Print semua API hits ──────────────────────────────────
        print(f"\n\n{'='*60}")
        print(f"TOTAL API HITS WITH DESCRIPTION DATA: {len(api_hits)}")
        print(f"{'='*60}")

        for hit in api_hits:
            print(f"\nURL: {hit['url']}")
            with open(f"hit_{len(api_hits)}.json","w") as f:
                json.dump(hit["data"], f, indent=2, ensure_ascii=False)
            print(f"Saved: hit_{len(api_hits)}.json")

            # Print field yang relevan
            def find_desc(obj, path=""):
                if isinstance(obj, dict):
                    for k,v in obj.items():
                        if any(x in k.lower() for x in ["description","ingredient","nutrition","allergen","storage","field"]):
                            print(f"  {path}.{k}: {str(v)[:200]}")
                        find_desc(v, f"{path}.{k}")
                elif isinstance(obj, list):
                    for i,v in enumerate(obj[:2]):
                        find_desc(v, f"{path}[{i}]")
            find_desc(hit["data"])

        # ── Scrape HTML selectors ──────────────────────────────────
        print(f"\n\n{'='*60}")
        print("HTML SELECTOR SCAN")
        print(f"{'='*60}")

        # Semua selector yang mungkin berisi description
        selectors = [
            # Data-test attributes (Morrisons pakai ini)
            '[data-test="bop-description"]',
            '[data-test="product-description"]',
            '[data-test="product-detail"]',
            '[data-test="product-information"]',
            '[data-test="ingredients"]',
            '[data-test="nutrition-info"]',
            '[data-test="nutrition"]',
            '[data-test="allergens"]',
            '[data-test="storage"]',
            '[data-test="legal"]',
            '[data-test="expandable-text"]',
            '[data-test="product-details-tab"]',
            # Accordion patterns
            '[class*="Accordion"]',
            '[class*="accordion"]',
            '[class*="expandable"]',
            '[class*="Expandable"]',
            '[class*="ProductDetail"]',
            '[class*="productDetail"]',
            '[class*="bop-details"]',
            '[class*="product-info"]',
            # Tab content
            '[role="tabpanel"]',
            '[class*="tab-content"]',
            '[class*="TabContent"]',
            # Generic description
            '[class*="description"]',
            '[class*="Description"]',
            # Schema.org JSON-LD
            'script[type="application/ld+json"]',
        ]

        for sel in selectors:
            try:
                els = await page.query_selector_all(sel)
                if not els:
                    continue
                for el in els[:2]:
                    if sel.startswith("script"):
                        text = await el.inner_text()
                    else:
                        text = await el.inner_html()
                    text = text.strip()
                    if len(text) < 10:
                        continue
                    print(f"\n  ✓ FOUND [{sel}]")
                    print(f"    {text[:400]}")
            except Exception:
                pass

        # ── Print full page HTML sections ──────────────────────────
        print(f"\n\n{'='*60}")
        print("FULL MAIN CONTENT (pertama 5000 chars)")
        print(f"{'='*60}")
        try:
            main_html = await page.inner_html("main") 
            print(main_html[:5000])
        except Exception:
            body_html = await page.content()
            print(body_html[:5000])

        # Simpan full HTML untuk analisis manual
        full_html = await page.content()
        with open("product_page_full.html","w",encoding="utf-8") as f:
            f.write(full_html)
        print("\nFull HTML saved: product_page_full.html")

        # ── Schema.org JSON-LD ─────────────────────────────────────
        print(f"\n{'='*60}")
        print("SCHEMA.ORG JSON-LD")
        schemas = await page.query_selector_all('script[type="application/ld+json"]')
        for s in schemas:
            txt = await s.inner_text()
            try:
                obj = json.loads(txt)
                if obj.get("@type") == "Product":
                    print(json.dumps(obj, indent=2, ensure_ascii=False)[:1000])
                    with open("schema_product.json","w") as f:
                        json.dump(obj, f, indent=2, ensure_ascii=False)
                    print("Saved: schema_product.json")
            except Exception:
                pass

        await browser.close()

    print(f"\n{'='*60}")
    print("FILES GENERATED:")
    print("  hit_N.json         — raw API responses yang berisi description")
    print("  product_page_full.html — full HTML halaman produk")
    print("  schema_product.json    — Schema.org structured data")
    print(f"{'='*60}")

asyncio.run(main())