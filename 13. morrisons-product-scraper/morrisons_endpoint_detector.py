"""
╔══════════════════════════════════════════════════════════════════╗
║   MORRISONS.COM — ENDPOINT DETECTOR (Advanced)                  ║
║   Mendeteksi semua API endpoint produk secara otomatis          ║
║   Cara pakai: python morrisons_endpoint_detector.py             ║
╚══════════════════════════════════════════════════════════════════╝

Yang dilakukan script ini:
  1. Buka Morrisons di browser headless (Playwright)
  2. Intercept SEMUA request HTTP (XHR, Fetch, GraphQL, dsb)
  3. Filter yang berkaitan dengan produk/kategori
  4. Simpan temuan ke endpoint_report.json + endpoint_report.txt
  5. Print ringkasan langsung di terminal
"""

import asyncio
import json
import re
import time
from datetime import datetime
from urllib.parse import urlparse, parse_qs
from playwright.async_api import async_playwright


# ──────────────────────────────────────────────
# KONFIGURASI
# ──────────────────────────────────────────────
TARGET_URLS = [
    "https://groceries.morrisons.com/browse/food-cupboard",
    "https://groceries.morrisons.com/browse/drinks",
    "https://groceries.morrisons.com/products/214697011",  # Contoh produk
]

# Kata kunci yang menandakan endpoint produk
PRODUCT_KEYWORDS = [
    "product", "products", "item", "items", "catalogue", "catalog",
    "grocery", "groceries", "sku", "listing", "search", "browse",
    "category", "categories", "api", "graphql", "v1", "v2", "v3",
    "feed", "inventory", "stock", "availability",
]

# Request types yang menarik (bukan gambar/font/css)
INTERESTING_TYPES = {"xhr", "fetch", "websocket", "other"}

# Domain yang relevan (ignore CDN gambar dll)
RELEVANT_DOMAINS = [
    "morrisons.com",
    "api.morrisons",
    "groceries.morrisons",
]


# ──────────────────────────────────────────────
# HELPER FUNCTIONS
# ──────────────────────────────────────────────
def is_relevant_url(url: str) -> bool:
    """Cek apakah URL ini kemungkinan endpoint produk."""
    url_lower = url.lower()
    # Harus dari domain Morrisons
    if "morrisons" not in url_lower:
        return False
    # Harus ada kata kunci produk
    for kw in PRODUCT_KEYWORDS:
        if kw in url_lower:
            return True
    # Atau berupa API call (ada /api/ atau /v1/ dsb)
    if re.search(r'/(api|v\d|graphql|query|gql)/', url_lower):
        return True
    return False


def classify_endpoint(url: str, method: str, body: str = "") -> str:
    """Klasifikasi jenis endpoint."""
    url_lower = url.lower()
    if "graphql" in url_lower or "gql" in url_lower:
        return "GraphQL"
    if "/search" in url_lower:
        return "Search API"
    if "/product" in url_lower and method == "GET":
        return "Product Detail API"
    if "/browse" in url_lower or "/categor" in url_lower:
        return "Category API"
    if "/basket" in url_lower or "/cart" in url_lower:
        return "Basket API"
    if body and ("query" in body or "mutation" in body):
        return "GraphQL (via POST)"
    return "API (unknown type)"


def extract_headers_of_interest(headers: dict) -> dict:
    """Ambil header penting saja (auth, api key, content-type)."""
    important_keys = [
        "authorization", "x-api-key", "x-client-id", "x-request-id",
        "content-type", "accept", "x-newrelic-id", "x-session-id",
        "cookie", "x-csrf-token", "x-correlation-id",
    ]
    return {
        k: v for k, v in headers.items()
        if k.lower() in important_keys
    }


def format_curl(method, url, headers, body=""):
    """Generate perintah curl dari request yang ditemukan."""
    parts = [f"curl -X {method} '{url}'"]
    for k, v in headers.items():
        # Potong cookie yang panjang
        val = v[:120] + "..." if len(v) > 120 else v
        parts.append(f"  -H '{k}: {val}'")
    if body and body.strip():
        body_snippet = body[:500].replace("'", '"')
        parts.append(f"  -d '{body_snippet}'")
    return " \\\n".join(parts)


# ──────────────────────────────────────────────
# CORE: Intercept semua request
# ──────────────────────────────────────────────
async def detect_endpoints():
    found_endpoints = {}  # url → detail dict (dedup by url)
    all_requests_count = 0

    print("=" * 60)
    print("  MORRISONS ENDPOINT DETECTOR — START")
    print(f"  {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
    print("=" * 60)

    async with async_playwright() as p:
        browser = await p.chromium.launch(
            headless=True,
            args=[
                "--disable-blink-features=AutomationControlled",
                "--no-sandbox",
                "--disable-setuid-sandbox",
            ]
        )

        context = await browser.new_context(
            user_agent=(
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/122.0.0.0 Safari/537.36"
            ),
            viewport={"width": 1440, "height": 900},
            locale="en-GB",
            timezone_id="Europe/London",
            # Aktifkan recording response body
            record_har_path="morrisons_har.har",  # HAR file bonus!
        )

        # Stealth: sembunyikan tanda bot
        await context.add_init_script("""
            Object.defineProperty(navigator, 'webdriver', {get: () => undefined});
            window.chrome = {runtime: {}};
            Object.defineProperty(navigator, 'plugins', {get: () => [1,2,3]});
        """)

        page = await context.new_page()

        # ── INTERCEPT SEMUA REQUEST ──────────────────────
        async def on_request(request):
            nonlocal all_requests_count
            all_requests_count += 1

            url = request.url
            method = request.method
            resource_type = request.resource_type

            # Filter: hanya XHR/Fetch dan URL relevan
            if resource_type not in INTERESTING_TYPES:
                return
            if not is_relevant_url(url):
                return

            try:
                headers = dict(request.headers)
                body = ""
                try:
                    body = request.post_data or ""
                except:
                    pass

                interesting_headers = extract_headers_of_interest(headers)
                endpoint_type = classify_endpoint(url, method, body)

                endpoint_key = f"{method}:{url}"
                if endpoint_key not in found_endpoints:
                    found_endpoints[endpoint_key] = {
                        "url": url,
                        "method": method,
                        "type": endpoint_type,
                        "resource_type": resource_type,
                        "headers": interesting_headers,
                        "body": body[:2000] if body else "",  # max 2000 char
                        "curl": format_curl(method, url, interesting_headers, body),
                        "found_at": "",  # diisi saat response
                        "response_status": None,
                        "response_content_type": None,
                        "response_preview": "",
                    }
                    print(f"\n  [NEW] {endpoint_type}")
                    print(f"        {method} {url[:100]}")
                    if interesting_headers.get("x-api-key"):
                        print(f"        x-api-key: {interesting_headers['x-api-key'][:40]}...")
                    if interesting_headers.get("authorization"):
                        print(f"        auth: {interesting_headers['authorization'][:40]}...")

            except Exception as e:
                pass

        # ── INTERCEPT RESPONSE (ambil status + preview body) ──
        async def on_response(response):
            url = response.url
            method = response.request.method
            endpoint_key = f"{method}:{url}"

            if endpoint_key not in found_endpoints:
                return

            try:
                status = response.status
                content_type = response.headers.get("content-type", "")
                found_endpoints[endpoint_key]["response_status"] = status
                found_endpoints[endpoint_key]["response_content_type"] = content_type

                # Ambil preview response body (JSON saja)
                if "json" in content_type or "javascript" in content_type:
                    try:
                        body_bytes = await response.body()
                        body_text = body_bytes.decode("utf-8", errors="replace")
                        found_endpoints[endpoint_key]["response_preview"] = body_text[:3000]

                        # Deteksi field produk di response
                        if any(kw in body_text.lower() for kw in ["price", "product", "name", "sku", "image"]):
                            found_endpoints[endpoint_key]["contains_product_data"] = True
                            print(f"  ★ PRODUCT DATA FOUND! Status {status} — {url[:80]}")
                        else:
                            found_endpoints[endpoint_key]["contains_product_data"] = False
                    except:
                        pass

            except Exception:
                pass

        page.on("request", on_request)
        page.on("response", on_response)

        # ── VISIT SEMUA TARGET URL ───────────────────────
        for target_url in TARGET_URLS:
            print(f"\n{'─'*60}")
            print(f"  Membuka: {target_url}")
            print(f"{'─'*60}")

            try:
                await page.goto(target_url, wait_until="networkidle", timeout=60000)
            except Exception as e:
                print(f"  Timeout/error: {e} — lanjut ke URL berikutnya")

            # Scroll ke bawah untuk trigger lazy-load requests
            print("  Scroll halaman untuk trigger lebih banyak request...")
            for _ in range(5):
                await page.evaluate("window.scrollBy(0, 800)")
                await asyncio.sleep(1.0)

            # Simulasi klik produk pertama untuk trigger product API
            try:
                first_product = await page.query_selector(
                    'a[href*="/products/"], [data-test="product-tile"] a'
                )
                if first_product:
                    href = await first_product.get_attribute("href")
                    print(f"  Klik produk pertama: {href}")
                    await first_product.click()
                    await asyncio.sleep(3)
                    await page.go_back()
                    await asyncio.sleep(2)
            except Exception as e:
                print(f"  Tidak bisa klik produk: {e}")

            # Tunggu semua request selesai
            await asyncio.sleep(3)
            found_endpoints[list(found_endpoints.keys())[-1] if found_endpoints else ""]["found_at"] = target_url if found_endpoints else ""

        await context.close()
        await browser.close()

    # ──────────────────────────────────────────────
    # GENERATE LAPORAN
    # ──────────────────────────────────────────────
    endpoints_list = list(found_endpoints.values())

    # Sort: yang ada product data duluan
    endpoints_list.sort(
        key=lambda x: (
            not x.get("contains_product_data", False),
            x["type"],
        )
    )

    print("\n" + "=" * 60)
    print("  HASIL DETEKSI ENDPOINT")
    print("=" * 60)
    print(f"  Total request dimonitor : {all_requests_count}")
    print(f"  Endpoint relevan        : {len(endpoints_list)}")
    product_endpoints = [e for e in endpoints_list if e.get("contains_product_data")]
    print(f"  Endpoint ADA PRODUCT    : {len(product_endpoints)}")

    if product_endpoints:
        print("\n  ★★ ENDPOINT UTAMA YANG BERISI DATA PRODUK ★★")
        for ep in product_endpoints:
            print(f"\n  [{ep['type']}]")
            print(f"  {ep['method']} {ep['url']}")
            print(f"  Status: {ep['response_status']}")
            print(f"  Content-Type: {ep['response_content_type']}")

    # Simpan JSON
    report_json = {
        "generated_at": datetime.now().isoformat(),
        "total_requests_monitored": all_requests_count,
        "total_relevant_endpoints": len(endpoints_list),
        "product_endpoints_count": len(product_endpoints),
        "endpoints": endpoints_list,
    }

    with open("endpoint_report.json", "w", encoding="utf-8") as f:
        json.dump(report_json, f, indent=2, ensure_ascii=False)

    # Simpan TXT ringkasan + curl commands
    with open("endpoint_report.txt", "w", encoding="utf-8") as f:
        f.write("MORRISONS ENDPOINT DETECTOR — LAPORAN\n")
        f.write(f"Generated: {datetime.now().isoformat()}\n")
        f.write("=" * 80 + "\n\n")

        f.write(f"Total request dimonitor : {all_requests_count}\n")
        f.write(f"Endpoint relevan        : {len(endpoints_list)}\n")
        f.write(f"Endpoint ada product    : {len(product_endpoints)}\n\n")

        f.write("=" * 80 + "\n")
        f.write("ENDPOINT YANG BERISI DATA PRODUK (PRIORITAS)\n")
        f.write("=" * 80 + "\n\n")

        for ep in product_endpoints:
            f.write(f"[{ep['type']}]\n")
            f.write(f"URL    : {ep['url']}\n")
            f.write(f"Method : {ep['method']}\n")
            f.write(f"Status : {ep['response_status']}\n")
            f.write(f"C-Type : {ep['response_content_type']}\n")
            if ep.get("headers"):
                f.write(f"Headers penting:\n")
                for k, v in ep["headers"].items():
                    f.write(f"  {k}: {v[:100]}\n")
            if ep.get("body"):
                f.write(f"Request Body:\n  {ep['body'][:500]}\n")
            f.write(f"\nCURL COMMAND:\n{ep['curl']}\n")
            f.write(f"\nRESPONSE PREVIEW (3000 char pertama):\n")
            f.write(ep.get("response_preview", "")[:1500])
            f.write("\n" + "─" * 80 + "\n\n")

        f.write("=" * 80 + "\n")
        f.write("SEMUA ENDPOINT LAINNYA\n")
        f.write("=" * 80 + "\n\n")

        other_eps = [e for e in endpoints_list if not e.get("contains_product_data")]
        for ep in other_eps:
            f.write(f"[{ep['type']}] {ep['method']} {ep['url']}\n")
            f.write(f"  Status: {ep['response_status']}\n\n")

    print("\n" + "=" * 60)
    print("  FILE OUTPUT:")
    print("  endpoint_report.json  — detail lengkap semua endpoint")
    print("  endpoint_report.txt   — ringkasan + curl commands")
    print("  morrisons_har.har     — HAR file (buka di Chrome DevTools)")
    print("=" * 60)
    print("\n  SELESAI!")

    return report_json


# ──────────────────────────────────────────────
# BONUS: Fungsi parse HAR file manual
# (Jalankan setelah script utama, jika mau analisis lebih dalam)
# ──────────────────────────────────────────────
def parse_har_for_products(har_file="morrisons_har.har"):
    """
    Analisis file HAR yang dihasilkan untuk menemukan
    endpoint produk yang mungkin terlewat.
    Jalankan dengan: python -c "from morrisons_endpoint_detector import parse_har_for_products; parse_har_for_products()"
    """
    try:
        with open(har_file, "r", encoding="utf-8") as f:
            har = json.load(f)
    except FileNotFoundError:
        print(f"File {har_file} tidak ditemukan. Jalankan script utama dulu.")
        return

    entries = har.get("log", {}).get("entries", [])
    print(f"\nTotal entry di HAR: {len(entries)}")
    print("Mencari entry yang berisi data produk...\n")

    for entry in entries:
        url = entry["request"]["url"]
        method = entry["request"]["method"]
        status = entry["response"]["status"]
        content_type = entry["response"]["content"].get("mimeType", "")
        response_text = entry["response"]["content"].get("text", "")

        if not is_relevant_url(url):
            continue
        if "json" not in content_type:
            continue
        if not any(kw in response_text.lower() for kw in ["price", "product", "name", "image"]):
            continue

        print(f"[HAR] {method} {url}")
        print(f"      Status: {status} | {content_type}")
        print(f"      Preview: {response_text[:300]}")
        print()


# ──────────────────────────────────────────────
# ENTRY POINT
# ──────────────────────────────────────────────
if __name__ == "__main__":
    print("""
╔══════════════════════════════════════════════════════════╗
║  PASTIKAN SUDAH INSTALL:                                ║
║  pip install playwright                                 ║
║  playwright install chromium                            ║
╚══════════════════════════════════════════════════════════╝
""")
    asyncio.run(detect_endpoints())