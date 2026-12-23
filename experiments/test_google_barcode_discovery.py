"""Isolated automated tests for the Google Barcode Product Discovery experiment."""

import requests as req_lib

from experiments.google_barcode_discovery import (
    _ROBOTS_CACHE,
    _is_robots_allowed,
    build_universal_competitor_payload,
    format_comparison_table,
    run_google_barcode_discovery,
    search_google_barcode,
)


def test_replaceable_google_search_providers_and_secret_masking(monkeypatch):
    _ROBOTS_CACHE.clear()
    for var in ("SERPER_API_KEY", "SERPAPI_API_KEY", "GOOGLE_CSE_API_KEY", "GOOGLE_CSE_CX", "GOOGLE_SEARCH_PROVIDER"):
        monkeypatch.delenv(var, raising=False)

    # 1. No provider configured -> does NOT scrape Google HTML, reports api_key_required cleanly
    unconf = search_google_barcode("5401268881786")
    assert unconf["status"] == "api_key_required"
    assert unconf["results"] == []

    class FakeResp:
        def __init__(self, status_code=200, payload=None):
            self.status_code = status_code
            self.ok = 200 <= status_code < 300
            self._payload = payload or {}

        def json(self):
            return self._payload

    # 2. Serper provider
    monkeypatch.setenv("SERPER_API_KEY", "secret-serper-123")
    monkeypatch.setattr(
        req_lib,
        "post",
        lambda url, headers=None, json=None, timeout=None: FakeResp(
            200,
            {
                "organic": [
                    {
                        "position": 1,
                        "link": "https://www.pantaloons.com/p/levis-shirt-1",
                        "title": "Pantaloons - White Solid Shirt",
                        "snippet": "Barcode 5401268881786 Price Rs 3599",
                    }
                ]
            },
        ),
    )
    res_serper = search_google_barcode("5401268881786", provider="serper")
    assert res_serper["provider"] == "serper"
    assert res_serper["status"] == "ok"
    assert res_serper["results"][0]["google_url"] == "https://www.pantaloons.com/p/levis-shirt-1"

    # 3. SerpApi provider + secret sanitization on exception
    monkeypatch.setenv("SERPAPI_API_KEY", "secret-serpapi-999")

    def fake_get_serpapi_err(*a, **kw):
        raise req_lib.Timeout("Timeout calling serpapi key=secret-serpapi-999")

    monkeypatch.setattr(req_lib, "get", fake_get_serpapi_err)
    res_serpapi_err = search_google_barcode("5401268881786", provider="serpapi")
    assert res_serpapi_err["status"] == "error"
    assert "secret-serpapi-999" not in res_serpapi_err["message"]


def test_discovery_extraction_gtin_classification_and_location_dedup(monkeypatch):
    """
    Verify:
    - Exact barcode match (Pantaloons page with structured GTIN 5401268881786)
    - Storefront location deduplication (3 Inorbit location URLs collapsed into 1 unique listing)
    - Google snippet vs page verification separation
    - Barcode mismatch and Blocked/Extraction failed reporting
    """
    _ROBOTS_CACHE.clear()
    monkeypatch.setenv("SERPER_API_KEY", "serper-test-key")
    monkeypatch.delenv("SERPAPI_API_KEY", raising=False)
    monkeypatch.delenv("GOOGLE_CSE_API_KEY", raising=False)

    class FakeResp:
        def __init__(self, status_code=200, payload=None, text=""):
            self.status_code = status_code
            self.ok = 200 <= status_code < 300
            self._payload = payload or {}
            self.text = text

        def json(self):
            return self._payload

        def raise_for_status(self):
            if not self.ok:
                raise req_lib.HTTPError(f"HTTP {self.status_code}")

    def fake_serper_post(url, headers=None, json=None, timeout=None):
        return FakeResp(
            200,
            {
                "organic": [
                    {
                        "position": 1,
                        "link": "https://www.pantaloons.com/p/levis-white-shirt",
                        "title": "Pantaloons - White Solid Casual Full Sleeves Shirt",
                        "snippet": "5401268881786 Rs.3,599",
                    },
                    {
                        "position": 2,
                        "link": "https://inorbitonline.com/malad/product/levis-white-shirt",
                        "title": "Inorbit Online Malad - White Solid Casual Shirt",
                        "snippet": "5401268881786 Rs.3,599",
                    },
                    {
                        "position": 3,
                        "link": "https://inorbitonline.com/vashi/product/levis-white-shirt",
                        "title": "Inorbit Online Vashi - White Solid Casual Shirt",
                        "snippet": "5401268881786 Rs.3,599",
                    },
                    {
                        "position": 4,
                        "link": "https://inorbitonline.com/hyderabad/product/levis-white-shirt",
                        "title": "Inorbit Online Hyderabad - White Solid Casual Shirt",
                        "snippet": "5401268881786 Rs.3,599",
                    },
                    {
                        "position": 5,
                        "link": "https://www.otherstore.in/p/different-shirt",
                        "title": "Different Brand Shirt",
                        "snippet": "5401268881786",
                    },
                    {
                        "position": 6,
                        "link": "https://www.blockedretailer.in/p/shirt",
                        "title": "Blocked Retailer Shirt",
                        "snippet": "5401268881786",
                    },
                    {
                        "position": 7,
                        "link": "https://www.upcitemdb.com/upc/5401268881786",
                        "title": "UPCitemdb",
                        "snippet": "5401268881786",
                    },
                ]
            },
        )

    pantaloons_html = """
    <html><body>
      <script type="application/ld+json">
      {
        "@context": "https://schema.org",
        "@type": "Product",
        "name": "Levi's White Solid Casual Full Sleeves Shirt",
        "brand": {"@type": "Brand", "name": "Levi's"},
        "gtin13": "5401268881786",
        "image": "https://img.pantaloons.com/shirt.jpg",
        "offers": {
          "@type": "Offer",
          "price": 3599,
          "highPrice": 3999,
          "availability": "https://schema.org/InStock"
        }
      }
      </script>
    </body></html>
    """
    # Inorbit page has meta tags + omits structured GTIN -> classified as NOT verified despite Google snippet
    inorbit_html = """
    <html><head>
      <meta property="og:title" content="Levi's White Solid Casual Full Sleeves Shirt" />
      <meta property="product:brand" content="Levi's" />
      <meta property="product:price:amount" content="3599" />
      <meta property="og:image" content="https://inorbitonline.com/img/shirt.jpg" />
    </head><body><p>Available in store pickup</p></body></html>
    """
    mismatch_html = """
    <html><body>
      <script type="application/ld+json">
      {
        "@type": "Product",
        "name": "Different Casual Shirt",
        "brand": "Other",
        "gtin13": "0786665531720",
        "offers": {"@type": "Offer", "price": 1499}
      }
      </script>
    </body></html>
    """

    def fake_get(url, headers=None, timeout=None):
        if url.endswith("/robots.txt"):
            return FakeResp(404, text="Not Found")
        if "pantaloons.com" in url:
            return FakeResp(200, text=pantaloons_html)
        if "inorbitonline.com" in url:
            return FakeResp(200, text=inorbit_html)
        if "otherstore.in" in url:
            return FakeResp(200, text=mismatch_html)
        if "blockedretailer.in" in url:
            return FakeResp(403, text="Access Denied")
        raise AssertionError(f"Unexpected URL: {url}")

    monkeypatch.setattr(req_lib, "post", fake_serper_post)
    monkeypatch.setattr(req_lib, "get", fake_get)

    report = run_google_barcode_discovery("5401268881786", provider="serper")

    assert report["search_stage"]["raw_result_count"] == 7
    assert report["search_stage"]["retailer_urls_considered"] == 6
    assert report["summary"]["total_visited"] == 6
    assert report["summary"]["duplicates_collapsed"] == 2
    assert report["summary"]["unique_listings"] == 4
    assert report["summary"]["exact_barcode_matches"] == 1
    assert report["summary"]["unverified_candidates"] == 1
    assert report["summary"]["barcode_mismatches"] == 1
    assert report["summary"]["blocked_pages"] == 1
    assert report["summary"]["extraction_failures"] == 0

    pant = report["unique_results"][0]
    assert pant["classification"] == "Exact barcode match"
    assert pant["page_verified"]["selling_price"] == 3599.0
    assert pant["page_verified"]["mrp"] == 3999.0
    assert pant["page_verified"]["gtin"] == "05401268881786"
    assert pant["page_verified"]["barcode_verified"] is True

    inorbit = report["unique_results"][1]
    assert inorbit["classification"] == "Candidate – barcode not verified"
    assert inorbit["page_verified"]["brand"] == "Levi's"
    assert inorbit["google_indexed"]["barcode_mentioned_in_snippet"] is True
    assert inorbit["page_verified"]["barcode_verified"] is False
    assert inorbit["duplicate_count"] == 2
    assert len(inorbit["duplicate_urls"]) == 2

    blocked = report["unique_results"][3]
    assert blocked["classification"] == "Blocked"
    assert blocked["fetch_status"] == "blocked"

    table = format_comparison_table(report)
    assert "Exact barcode match" in table
    assert "Candidate – barcode not verified" in table
    assert "Blocked" in table

    # Universal adapter keeps ALL discovered listings visible and passes page-verified
    # GTIN matches plus exact-quoted Google-snippet GTIN INR matches into pricing math
    payload = build_universal_competitor_payload(report)
    assert payload["discovery_mode"] == "universal"
    assert len(payload["comparison_items"]) == 4
    assert len(payload["matches"]) == 2
    by_name = {m["competitor_name"]: m for m in payload["matches"]}
    assert by_name["Pantaloons"]["match_verification"] == "exact_gtin"
    assert by_name["Pantaloons"]["selling_price"] == 3599.0
    assert by_name["Pantaloons"]["verified_gtin"] == "05401268881786"
    assert by_name["Inorbitonline"]["match_verification"] == "google_snippet_gtin"
    assert by_name["Inorbitonline"]["selling_price"] == 3599.0
    assert by_name["Inorbitonline"]["verified_gtin"] is None


def test_robots_txt_403_cache_blocks_repeat_urls(monkeypatch):
    """Ensure HTTP 401/403 from robots.txt persists across multiple URLs on the same origin."""
    _ROBOTS_CACHE.clear()

    class FakeResp:
        status_code = 403
        ok = False
        text = "Forbidden"

    monkeypatch.setattr(req_lib, "get", lambda *a, **kw: FakeResp())

    assert _is_robots_allowed("https://restricted-store.in/malad/shirt") is False
    assert _is_robots_allowed("https://restricted-store.in/vashi/shirt") is False


def test_foreign_currency_target_gtin_and_bot_wall_classification(monkeypatch):
    """Ensure bot walls classify as Blocked, matched target GTIN is prioritized, and non-INR stays out of INR math."""
    _ROBOTS_CACHE.clear()

    class FakeResp:
        def __init__(self, status_code=200, text=""):
            self.status_code = status_code
            self.ok = 200 <= status_code < 300
            self.text = text

        def raise_for_status(self):
            pass

    multi_variant_eur_html = """
    <html><body><script type="application/ld+json">
    {
      "@type": "Product",
      "name": "Build Your Brand Heavy Oversize Tee",
      "brand": "Build Your Brand",
      "gtin13": ["04053838758113", "4053838366745"],
      "offers": {"@type": "Offer", "price": 9.31, "priceCurrency": "EUR"}
    }
    </script></body></html>
    """
    bot_wall_html = "<html><head><title>Making sure you're not a bot!</title></head><body>Checking browser...</body></html>"

    def fake_get(url, headers=None, timeout=None):
        if url.endswith("/robots.txt"):
            return FakeResp(404, text="Not Found")
        if "clubmartin.de" in url:
            return FakeResp(200, text=multi_variant_eur_html)
        if "fisto.de" in url:
            return FakeResp(200, text=bot_wall_html)
        raise AssertionError(f"Unexpected URL: {url}")

    monkeypatch.setattr(req_lib, "get", fake_get)

    report = run_google_barcode_discovery(
        "4053838366745",
        seed_urls=[
            "https://www.clubmartin.de/p/by102",
            "https://fisto.de/p/by102",
        ],
    )
    eur_row = report["unique_results"][0]
    bot_row = report["unique_results"][1]

    assert eur_row["classification"] == "Exact barcode match"
    assert eur_row["page_verified"]["gtin"] == "04053838366745"
    assert eur_row["page_verified"]["currency"] == "EUR"
    assert bot_row["classification"] == "Blocked"

    payload = build_universal_competitor_payload(report)
    assert payload["comparison_items"][0]["currency"] == "EUR"
    assert payload["comparison_items"][0]["selling_price"] == 9.31
    assert payload["matches"] == []

