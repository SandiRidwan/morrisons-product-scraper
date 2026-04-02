"""
MORRISONS — RAW BOP INSPECTOR + HTML SCRAPER FALLBACK
Jalankan: python morrisons_bop_inspector.py
Akan print FULL raw JSON dari BOP + scrape HTML product page.
"""
import requests, json, random, time, re

USER_AGENTS = [
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36",
]

sess = requests.Session()
sess.headers.update({
    "accept": "application/json; charset=utf-8",
    "accept-language": "en-GB",
    "user-agent": random.choice(USER_AGENTS),
    "ecom-request-source": "web",
    "ecom-request-source-version": "2.0.0-2026-03-27-08h11m51s-ccaa7920",
    "referer": "https://groceries.morrisons.com/",
    "sec-fetch-dest": "empty",
    "sec-fetch-mode": "cors",
    "sec-fetch-site": "same-origin",
})

print("Init session...")
sess.get("https://groceries.morrisons.com/", timeout=15)
sess.get("https://groceries.morrisons.com/cookie-consent", timeout=10)
print(f"Cookies: {list(sess.cookies.keys())}\n")

UUID        = "a7765fb9-4992-45df-b32c-c30f071e8417"   # Lotus Biscoff
RETAILER_ID = "110910081"

# ── TEST 1: Print FULL raw BOP response ─────────────────────────────
print("=" * 60)
print("TEST 1: FULL RAW BOP RESPONSE")
print("=" * 60)

resp = sess.get(
    "https://groceries.morrisons.com/api/webproductpagews/v5/products/bop",
    params={"retailerProductId": UUID},
    timeout=20
)
print(f"Status: {resp.status_code}")
print(f"Content-Type: {resp.headers.get('content-type','')}")

if resp.status_code == 200:
    raw = resp.json()
    # Simpan full response
    with open("bop_full_response.json", "w", encoding="utf-8") as f:
        json.dump(raw, f, indent=2, ensure_ascii=False)
    print("Full response saved: bop_full_response.json")
    print()
    
    # Print semua keys secara rekursif
    def print_keys(obj, prefix="", depth=0):
        if depth > 4:
            return
        if isinstance(obj, dict):
            for k, v in obj.items():
                val_preview = ""
                if isinstance(v, str) and v:
                    val_preview = f" = {repr(v[:100])}"
                elif isinstance(v, (int, float, bool)):
                    val_preview = f" = {v}"
                elif isinstance(v, list):
                    val_preview = f" [{len(v)} items]"
                elif isinstance(v, dict):
                    val_preview = f" {{...{len(v)} keys}}"
                print(f"  {'  '*depth}{prefix}{k}{val_preview}")
                if isinstance(v, (dict, list)) and v:
                    print_keys(v, "", depth+1)
        elif isinstance(obj, list) and obj:
            print_keys(obj[0], "[0].", depth)
    
    print("=== FULL KEY TREE ===")
    print_keys(raw)
else:
    print(f"Response: {resp.text[:500]}")

time.sleep(2)

# ── TEST 2: Coba Playwright scrape HTML product page ────────────────
print()
print("=" * 60)
print("TEST 2: SCRAPE HTML PRODUCT PAGE (untuk description)")
print("=" * 60)

try:
    from playwright.sync_api import sync_playwright
    
    PROD_URL = f"https://groceries.morrisons.com/products/lotus-biscoff-smooth-spread-400g/{RETAILER_ID}"
    
    api_calls = []
    
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True, args=["--disable-blink-features=AutomationControlled"])
        context = browser.new_context(
            user_agent=random.choice(USER_AGENTS),
            locale="en-GB",
        )
        await_ctx = context.add_init_script("""
            Object.defineProperty(navigator, 'webdriver', {get: () => undefined});
        """)
        page = context.new_page()
        
        # Intercept API calls
        def on_response(response):
            url = response.url
            if 'webproductpagews' in url or 'product' in url.lower():
                if 'json' in response.headers.get('content-type', ''):
                    try:
                        body = response.body()
                        data = json.loads(body)
                        data_str = json.dumps(data)
                        if any(k in data_str for k in ['detailedDescription', 'fields', 'description', 'ingredients']):
                            api_calls.append({
                                "url": url,
                                "data": data
                            })
                            print(f"  ★ API with description data: {url[:80]}")
                    except:
                        pass
        
        page.on("response", on_response)
        
        print(f"  Opening: {PROD_URL}")
        page.goto(PROD_URL, wait_until="networkidle", timeout=60000)
        page.wait_for_timeout(3000)
        
        # Scrape description dari HTML
        print("  Scraping HTML description fields...")
        
        # Coba berbagai selector untuk description
        selectors = [
            ('[data-test="product-description"]', "product-description"),
            ('[data-test="bop-description"]', "bop-description"),
            ('.bop-description', "bop-description class"),
            ('[class*="description"]', "description class"),
            ('[data-test="product-details"]', "product-details"),
            ('[data-test="product-information"]', "product-information"),
            ('.product-information', "product-information class"),
            ('[class*="productInformation"]', "productInformation class"),
            ('[data-test="ingredients"]', "ingredients"),
            ('[data-test="nutrition"]', "nutrition"),
            ('[data-test="allergens"]', "allergens"),
            ('[data-test="storage"]', "storage"),
            # Accordion / tab panels
            ('[role="tabpanel"]', "tabpanel"),
            ('[data-test="expandable-section"]', "expandable"),
            ('[class*="Accordion"]', "Accordion"),
            ('[class*="accordion"]', "accordion"),
            # Schema.org JSON-LD
            ('script[type="application/ld+json"]', "schema.org"),
        ]
        
        found_any = False
        for selector, label in selectors:
            try:
                els = page.query_selector_all(selector)
                for el in els[:2]:
                    text = el.inner_html() if selector != 'script[type="application/ld+json"]' else el.inner_text()
                    if text and len(text.strip()) > 20:
                        print(f"\n  ✓ [{label}]")
                        print(f"    {text[:300]}")
                        found_any = True
            except:
                pass
        
        if not found_any:
            print("  No description selectors found in HTML")
            print("  Page title:", page.title())
        
        # Print semua API calls yang berisi description
        if api_calls:
            print(f"\n  API calls dengan description data: {len(api_calls)}")
            for call in api_calls:
                print(f"\n  URL: {call['url']}")
                with open(f"api_desc_{len(api_calls)}.json", "w") as f:
                    json.dump(call['data'], f, indent=2, ensure_ascii=False)
                print(f"  Saved: api_desc_{len(api_calls)}.json")
        
        browser.close()

except ImportError:
    print("  Playwright tidak terinstall.")
    print("  Install: pip install playwright && playwright install chromium")
    print()
    print("  FALLBACK: Scrape dengan requests (HTML parsing)")
    
    # Fallback: requests + regex extract dari HTML
    sess.headers.update({
        "accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    })
    resp_html = sess.get(
        f"https://groceries.morrisons.com/products/lotus-biscoff-smooth-spread-400g/{RETAILER_ID}",
        timeout=20
    )
    print(f"  HTML status: {resp_html.status_code}")
    
    if resp_html.status_code == 200:
        html = resp_html.text
        with open("product_page.html", "w", encoding="utf-8") as f:
            f.write(html)
        print("  HTML saved: product_page.html")
        
        # Cari JSON-LD schema
        schema_matches = re.findall(r'<script[^>]*application/ld\+json[^>]*>(.*?)</script>', html, re.DOTALL)
        for s in schema_matches:
            try:
                obj = json.loads(s)
                if obj.get('@type') == 'Product':
                    print(f"\n  Schema.org Product found!")
                    print(f"  description: {obj.get('description','(empty)')[:200]}")
                    print(f"  name: {obj.get('name','')}")
                    with open("schema_product.json", "w") as f:
                        json.dump(obj, f, indent=2)
                    print("  Saved: schema_product.json")
            except:
                pass
        
        # Cari NEXT_DATA
        m = re.search(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', html, re.DOTALL)
        if m:
            try:
                nd = json.loads(m.group(1))
                nd_str = json.dumps(nd)
                if 'description' in nd_str.lower():
                    print("\n  __NEXT_DATA__ has description!")
                    with open("next_data.json", "w") as f:
                        json.dump(nd, f, indent=2)
                    print("  Saved: next_data.json")
            except:
                pass

print("\n=== SELESAI ===")
print("Cek file output yang dihasilkan:")
print("  bop_full_response.json  → semua field BOP")
print("  product_page.html       → HTML halaman produk (jika playwright gagal)")
print("  schema_product.json     → Schema.org JSON-LD dari HTML")