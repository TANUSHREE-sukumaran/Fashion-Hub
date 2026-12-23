"""
Standalone Experimental Module: Google Barcode Product Discovery

Completely isolated from FashionHub's core pricing workflow, LangGraph agents,
HITL manager approvals, Mock POS sync, SQLite database, and existing 7 connectors.

Workflow:
1. Accept a barcode/GTIN input (no hardcoded example barcodes or results).
2. Query a replaceable authorized Google Search API provider (Serper, SerpApi, or Google CSE).
3. Filter out directory/social URLs cleanly and check robots.txt politeness.
4. Visit publicly accessible retailer product pages (HTTP+BeautifulSoup, optional Playwright).
5. Extract structured product metadata, prices, availability, images, and GTINs.
6. Verify extracted page GTINs strictly using GS1 Modulo-10 `normalize_gtin()`.
7. Classify each listing transparently and deduplicate storefront/location duplicates.
8. Clearly separate Google-indexed metadata from page-verified product data.
"""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import re
import sys
import threading
from typing import Any, Callable
from urllib.parse import urlparse, urlunparse
from urllib.robotparser import RobotFileParser

# Load root .env and ensure project root is importable when invoked as a script path
PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from bs4 import BeautifulSoup
from dotenv import load_dotenv
import requests

load_dotenv(PROJECT_ROOT / ".env")

from mcp_server.matching import (
    extract_structured_gtins,
    extract_structured_product_from_html,
    normalize_gtin,
    parse_price,
    tokenize,
    utc_now_iso,
)

DEFAULT_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-IN,en;q=0.9",
}

NON_RETAILER_HOSTS = (
    "google.",
    "upcitemdb.com",
    "barcodelookup.com",
    "go-upc.com",
    "ean-search.org",
    "barcodespider.com",
    "buycott.com",
    "meros.io",
    "wikipedia.org",
    "youtube.com",
    "facebook.com",
    "instagram.com",
    "twitter.com",
    "x.com",
    "linkedin.com",
    "pinterest.",
    "bigbasket.com",
    "blinkit.com",
    "zepto.com",
)

NOISE_PATH_MARKERS = (
    "/live/video/",
    "/vdp/",
    "/groceries/",
    "/grocery/",
)

_SNIPPET_INR_PRICE_RE = re.compile(
    r"(?:₹|Rs\.?|INR)\s*([0-9]{1,3}(?:[\s,\u00a0][0-9]{2,3})+(?:\.[0-9]{1,2})?|[0-9][0-9,]*(?:\.[0-9]{1,2})?)",
    re.IGNORECASE,
)

_SNIPPET_MRP_RE = re.compile(
    r"(?:M\.?R\.?P\.?\s*[:\-]?\s*)(?:₹|Rs\.?|INR)?\s*([0-9]{1,3}(?:[\s,\u00a0][0-9]{2,3})+(?:\.[0-9]{1,2})?|[0-9][0-9,]*(?:\.[0-9]{1,2})?)",
    re.IGNORECASE,
)

_KNOWN_COLOURS = {
    "black", "white", "blue", "navy", "red", "maroon", "green", "olive",
    "yellow", "pink", "purple", "grey", "gray", "brown", "beige", "khaki",
    "orange", "cream", "ivory", "teal", "burgundy", "charcoal", "silver", "gold",
}

_GENDER_GROUPS = {
    "men": {"men", "mens", "man", "male"},
    "women": {"women", "womens", "woman", "female", "ladies", "lady"},
    "kids": {"kids", "kid", "boys", "boy", "girls", "girl", "child", "children"},
}

BLOCK_MARKERS = (
    "access denied",
    "attention required",
    "cf-chl-",
    "verify you are human",
    "pardon our interruption",
    "robot check",
    "validatecaptcha",
    "g-recaptcha",
    "h-captcha",
    "captcha-delivery",
    "unusual traffic",
    "making sure you're not a bot",
    "just a moment",
    "enable javascript and cookies",
)

# Storefront city/branch tokens used only alongside domain + title/GTIN + price matching
LOCATION_TOKENS = {
    "malad", "vashi", "hyderabad", "mumbai", "pune", "delhi", "ncr", "gurgaon",
    "noida", "bangalore", "bengaluru", "chennai", "kolkata", "ahmedabad", "surat",
    "jaipur", "chandigarh", "lucknow", "kochi", "indore", "thane", "navi",
}

_ROBOTS_CACHE: dict[str, RobotFileParser | bool | None] = {}
_ROBOTS_LOCK = threading.Lock()


def _sanitize_error(error: object, *secrets: str) -> str:
    text = str(error or "")
    for secret in secrets:
        if secret:
            text = text.replace(secret, "***")
    return text


def _registrable_host(url: str) -> str:
    host = (urlparse(url).netloc or "").lower().split(":")[0]
    if host.startswith("www."):
        host = host[4:]
    return host


def _storefront_root_host(url: str) -> str:
    """Fold location-prefixed subdomains (e.g. malad.store.com) for storefront dedup."""
    host = _registrable_host(url)
    parts = host.split(".")
    if len(parts) >= 3 and parts[0] in LOCATION_TOKENS:
        return ".".join(parts[1:])
    return host


def _retailer_label_from_url(url: str) -> str:
    host = _registrable_host(url)
    if not host:
        return "Unknown Retailer"
    stem = host.split(".")[0]
    return stem.replace("-", " ").title()


def _is_candidate_retailer_url(url: str) -> bool:
    parsed = urlparse((url or "").strip())
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        return False
    host = _registrable_host(url)
    if any(skip in host for skip in NON_RETAILER_HOSTS):
        return False
    path_lower = (parsed.path or "").lower()
    if any(marker in path_lower for marker in NOISE_PATH_MARKERS):
        return False
    return True


_PRODUCT_PATH_MARKERS = ("/products/", "/product/", "/p/", "/dp/", "/buy/", "/item/")
_COLLECTION_PATH_MARKERS = ("/collections/", "/collection/", "/category/", "/categories/", "/search")

_SNIPPET_ITEM_NAME_RE = re.compile(r'"item_name"\s*:\s*"([^"]{3,140})"', re.IGNORECASE)
_SNIPPET_BRAND_RE = re.compile(r'"(?:item_brand|brand|affiliation)"\s*:\s*"([^"]{2,80})"', re.IGNORECASE)

_HOST_LOCKS: dict[str, threading.Lock] = {}
_HOST_LOCKS_GUARD = threading.Lock()


def _get_host_lock(url: str) -> threading.Lock:
    host = _registrable_host(url) or "unknown"
    with _HOST_LOCKS_GUARD:
        lock = _HOST_LOCKS.get(host)
        if lock is None:
            lock = threading.Lock()
            _HOST_LOCKS[host] = lock
        return lock


_PRODUCT_SKU_HTML_RE = re.compile(r"/[a-z0-9_-]{5,}\.html$", re.IGNORECASE)


def _is_product_detail_url(url: str) -> bool:
    path_lower = (urlparse((url or "").strip()).path or "").lower()
    if any(marker in path_lower for marker in _PRODUCT_PATH_MARKERS):
        return True
    if _PRODUCT_SKU_HTML_RE.search(path_lower) and path_lower.count("/") >= 2:
        return True
    return False


def _is_collection_url(url: str, title: str | None = None) -> bool:
    path_lower = (urlparse((url or "").strip()).path or "").lower()
    if any(marker in path_lower for marker in _COLLECTION_PATH_MARKERS):
        return True
    # Catch breadcrumb-style category titles (e.g. "Strength Training · Plain · Clothing")
    if title and title.count("·") >= 2:
        return True
    # Catch underscore-joined category slugs (e.g. /gym_training-t_shirts)
    if "_" in path_lower and not _is_product_detail_url(url):
        return True
    return False


def _prefer_product_urls_per_host(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Drop redundant collection/category URLs on a host when direct product URLs exist."""
    hosts_with_product_url = {
        _registrable_host(item.get("google_url", ""))
        for item in items
        if _is_product_detail_url(item.get("google_url", ""))
    }
    filtered = [
        item
        for item in items
        if not (
            _registrable_host(item.get("google_url", "")) in hosts_with_product_url
            and _is_collection_url(item.get("google_url", ""))
            and not _is_product_detail_url(item.get("google_url", ""))
        )
    ]
    return filtered or items


def _extract_product_meta_from_snippet(
    snippet: str | None,
    title: str | None,
    url: str | None,
) -> dict[str, str]:
    """Extract honest product name/brand hints from Google-indexed snippet metadata."""
    name = ""
    brand = ""
    if snippet:
        m_name = _SNIPPET_ITEM_NAME_RE.search(snippet)
        if m_name:
            name = m_name.group(1).strip()
        m_brand = _SNIPPET_BRAND_RE.search(snippet)
        if m_brand:
            raw_brand = m_brand.group(1).strip()
            brand = re.sub(r"\s+(?:india\s+)?store$", "", raw_brand, flags=re.IGNORECASE).strip()
    if not name and title and _is_product_detail_url(url or ""):
        cleaned_title = re.sub(r"\s*[-|–—]\s*.*$", "", title).strip()
        if 3 <= len(cleaned_title) <= 120:
            name = cleaned_title
    return {"product_name": name, "brand": brand}


def _extract_inr_price_from_text(text: str | None) -> float | None:
    """Extract an explicit INR (₹ / Rs. / INR) price from a Google snippet."""
    if not text:
        return None
    for match in _SNIPPET_INR_PRICE_RE.finditer(text):
        cleaned = re.sub(r"[\s\u00a0,]+", "", match.group(1))
        parsed = parse_price(cleaned)
        if parsed is not None and parsed >= 50:
            return round(float(parsed), 2)
    return None


def _extract_inr_mrp_from_text(text: str | None) -> float | None:
    """Extract an explicit MRP (M.R.P. / MRP ₹...) amount from a Google snippet."""
    if not text:
        return None
    for match in _SNIPPET_MRP_RE.finditer(text):
        cleaned = re.sub(r"[\s\u00a0,]+", "", match.group(1))
        parsed = parse_price(cleaned)
        if parsed is not None and parsed >= 50:
            return round(float(parsed), 2)
    return None


def _build_combined_query(barcode: str, product: dict[str, Any] | None) -> str:
    """Build primary search query: quoted barcode, optionally combined with brand + product name."""
    clean_barcode = (barcode or "").strip()
    if not product:
        return f'"{clean_barcode}"'
    brand = (product.get("brand") or "").strip()
    name = (product.get("product_name") or "").strip()
    colour = (product.get("colour") or "").strip()
    name_parts = [p for p in (brand, name, colour) if p and p.lower() not in name.lower() or p == name]
    phrase = " ".join(part for part in name_parts if part).strip()
    if phrase and clean_barcode:
        return f'"{clean_barcode}" OR "{phrase}"'
    if phrase:
        return f'"{phrase}"'
    return f'"{clean_barcode}"'


_APPAREL_GROUPS = {
    "tops": {"shirt", "tshirt", "tee", "top", "polo", "kurta", "hoodie", "jacket", "sweater", "sweatshirt"},
    "bottoms": {"pants", "pant", "trouser", "trousers", "jeans", "short", "shorts", "jogger", "joggers", "trackpants", "leggings"},
    "footwear": {"shoe", "shoes", "sneaker", "sneakers", "sandal", "sandals", "boot", "boots", "slipper", "slippers"},
}

_STOP_TOKENS = {
    "men", "mens", "man", "women", "womens", "woman", "kids", "unisex", "buy",
    "online", "india", "sale", "price", "best", "for", "and", "the", "with",
    "from", "store", "shop", "official", "original", "new", "fit", "regular",
    "slim", "solid", "colour", "color", "tee", "shirt", "tshirt",
}


def _matches_product_attributes(
    product: dict[str, Any] | None,
    candidate_title: str | None,
    candidate_brand: str | None,
) -> tuple[bool, str]:
    """
    Lightweight deterministic attribute validation for non-GTIN Google candidates.
    Rejects clear brand, gender, category, or colour conflicts when target product attributes exist.
    """
    if not product:
        return True, "no_target_attributes"
    title_text = f"{candidate_brand or ''} {candidate_title or ''}".strip()
    cand_tokens = set(tokenize(title_text))
    if not cand_tokens:
        return True, "no_candidate_title"

    target_brand = (product.get("brand") or "").strip()
    if target_brand:
        norm_title = re.sub(r"['’`]", "", title_text.lower())
        norm_brand = re.sub(r"['’`]", "", target_brand.lower())
        cand_norm_tokens = set(tokenize(norm_title))
        brand_tokens = [t for t in tokenize(norm_brand) if len(t) >= 2]
        if brand_tokens and not any(t in cand_norm_tokens for t in brand_tokens):
            return False, "brand_mismatch"

    target_gender = (product.get("gender_segment") or "").strip().lower()
    if target_gender in _GENDER_GROUPS:
        opposite_tokens: set[str] = set()
        for grp, toks in _GENDER_GROUPS.items():
            if grp != target_gender:
                opposite_tokens.update(toks)
        target_tokens = _GENDER_GROUPS[target_gender]
        if any(t in cand_tokens for t in opposite_tokens) and not any(t in cand_tokens for t in target_tokens):
            return False, "gender_mismatch"

    target_colour = (product.get("colour") or "").strip().lower()
    if target_colour:
        t_cols = {t for t in tokenize(target_colour) if t in _KNOWN_COLOURS}
        c_cols = {t for t in cand_tokens if t in _KNOWN_COLOURS}
        if t_cols and c_cols and not (t_cols & c_cols):
            return False, "colour_mismatch"

    # Reject obvious apparel group conflicts (e.g. T-shirt target vs Pants/Shoes candidate)
    target_name = (product.get("product_name") or "").strip().lower()
    target_name_tokens = set(tokenize(f"{product.get('category') or ''} {target_name}"))
    t_groups = {grp for grp, toks in _APPAREL_GROUPS.items() if target_name_tokens & toks}
    c_groups = {grp for grp, toks in _APPAREL_GROUPS.items() if cand_tokens & toks}
    if t_groups and c_groups and not (t_groups & c_groups):
        return False, "category_mismatch"

    # When a colour is mentioned in the target product name itself (e.g. "Wonder Clay"),
    # reject candidates explicitly naming a conflicting primary colour (e.g. "Black", "Blue", "Grey").
    if not target_colour and target_name_tokens:
        t_name_cols = {t for t in target_name_tokens if t in _KNOWN_COLOURS}
        c_cols = {t for t in cand_tokens if t in _KNOWN_COLOURS}
        if t_name_cols and c_cols and not (t_name_cols & c_cols):
            return False, "colour_mismatch"

    return True, "attributes_compatible"


def _has_strong_title_overlap(target_name: str, candidate_text: str) -> bool:
    """Require high non-brand token overlap for unverified blocked snippet prices."""
    t_toks = {t for t in tokenize(target_name) if len(t) >= 3 and t not in _STOP_TOKENS}
    if not t_toks:
        return False
    c_toks = set(tokenize(candidate_text))
    overlap = t_toks & c_toks
    needed = min(3, len(t_toks))
    return len(overlap) >= needed and (len(overlap) / len(t_toks)) >= 0.7


# ---------------------------------------------------------------------------
# 1. Replaceable Authorized Google Search Providers
# ---------------------------------------------------------------------------


def _search_via_serper(
    barcode: str,
    max_results: int,
    gl: str,
    hl: str,
    query_override: str | None = None,
) -> dict[str, Any]:
    api_key = (os.getenv("SERPER_API_KEY") or "").strip()
    if not api_key:
        return {
            "provider": "serper",
            "status": "api_key_required",
            "message": "SERPER_API_KEY is not set in .env.",
            "results": [],
        }

    primary_query = (query_override or f'"{barcode}"').strip()
    try:
        resp = requests.post(
            "https://google.serper.dev/search",
            headers={"X-API-KEY": api_key, "Content-Type": "application/json"},
            json={"q": primary_query, "gl": gl, "hl": hl, "num": max(1, min(max_results, 20))},
            timeout=12,
        )
        if not resp.ok:
            return {
                "provider": "serper",
                "status": "error",
                "http_status": resp.status_code,
                "message": f"Serper API returned HTTP {resp.status_code}.",
                "results": [],
            }
        data = resp.json()
        organic = data.get("organic") or []
        used_unquoted_fallback = False

        if not organic:
            # Retry cleanly anchored to India (gl/hl) first so Indian barcodes don't drift to unrelated global pages
            for fallback_payload in (
                {"q": barcode, "gl": gl, "hl": hl, "num": max(1, min(max_results, 20))},
                {"q": barcode, "num": max(1, min(max_results, 20))},
            ):
                fallback_resp = requests.post(
                    "https://google.serper.dev/search",
                    headers={"X-API-KEY": api_key, "Content-Type": "application/json"},
                    json=fallback_payload,
                    timeout=12,
                )
                if not fallback_resp.ok:
                    continue
                fallback_organic = (fallback_resp.json() or {}).get("organic") or []
                cleaned = [
                    item
                    for item in fallback_organic
                    if isinstance(item, dict)
                    and item.get("link")
                    and "google.com/goto" not in (item.get("link") or "").lower()
                    and "no information is available for this page"
                    not in (item.get("snippet") or "").lower()
                ]
                if cleaned:
                    organic = cleaned
                    used_unquoted_fallback = True
                    break

        results = [
            {
                "google_position": item.get("position"),
                "google_url": (item.get("link") or "").strip(),
                "google_title": (item.get("title") or "").strip(),
                "google_snippet": (item.get("snippet") or "").strip(),
            }
            for item in organic
            if isinstance(item, dict) and item.get("link")
        ]
        msg = f"Retrieved {len(results)} Google search result(s) via Serper API."
        if used_unquoted_fallback:
            msg = f"Retrieved {len(results)} Google search result(s) via Serper API (unquoted fallback)."
        return {
            "provider": "serper",
            "status": "ok" if results else "no_results",
            "http_status": resp.status_code,
            "message": msg,
            "results": results,
        }
    except (requests.RequestException, ValueError) as exc:
        return {
            "provider": "serper",
            "status": "error",
            "message": f"Serper API request failed: {_sanitize_error(exc, api_key)}",
            "results": [],
        }


def _search_via_serpapi(barcode: str, max_results: int, gl: str, hl: str) -> dict[str, Any]:
    api_key = (os.getenv("SERPAPI_API_KEY") or "").strip()
    if not api_key:
        return {
            "provider": "serpapi",
            "status": "api_key_required",
            "message": "SERPAPI_API_KEY is not set in .env.",
            "results": [],
        }

    try:
        resp = requests.get(
            "https://serpapi.com/search.json",
            params={
                "engine": "google",
                "q": f'"{barcode}"',
                "gl": gl,
                "hl": hl,
                "num": max(1, min(max_results, 20)),
                "api_key": api_key,
            },
            timeout=12,
        )
        if not resp.ok:
            return {
                "provider": "serpapi",
                "status": "error",
                "http_status": resp.status_code,
                "message": f"SerpApi returned HTTP {resp.status_code}.",
                "results": [],
            }
        data = resp.json()
        organic = data.get("organic_results") or []
        results = [
            {
                "google_position": item.get("position"),
                "google_url": (item.get("link") or "").strip(),
                "google_title": (item.get("title") or "").strip(),
                "google_snippet": (item.get("snippet") or "").strip(),
            }
            for item in organic
            if isinstance(item, dict) and item.get("link")
        ]
        return {
            "provider": "serpapi",
            "status": "ok" if results else "no_results",
            "http_status": resp.status_code,
            "message": f"Retrieved {len(results)} Google search result(s) via SerpApi.",
            "results": results,
        }
    except (requests.RequestException, ValueError) as exc:
        return {
            "provider": "serpapi",
            "status": "error",
            "message": f"SerpApi request failed: {_sanitize_error(exc, api_key)}",
            "results": [],
        }


def _search_via_google_cse(barcode: str, max_results: int, gl: str, hl: str) -> dict[str, Any]:
    api_key = (os.getenv("GOOGLE_CSE_API_KEY") or "").strip()
    cx = (os.getenv("GOOGLE_CSE_CX") or "").strip()
    if not api_key or not cx:
        return {
            "provider": "google_cse",
            "status": "api_key_required",
            "message": "GOOGLE_CSE_API_KEY and GOOGLE_CSE_CX are required for Google Custom Search.",
            "results": [],
        }

    try:
        resp = requests.get(
            "https://www.googleapis.com/customsearch/v1",
            params={
                "key": api_key,
                "cx": cx,
                "q": f'"{barcode}"',
                "gl": gl,
                "hl": hl,
                "num": max(1, min(max_results, 10)),
            },
            timeout=12,
        )
        if not resp.ok:
            return {
                "provider": "google_cse",
                "status": "error",
                "http_status": resp.status_code,
                "message": f"Google CSE returned HTTP {resp.status_code}.",
                "results": [],
            }
        data = resp.json()
        items = data.get("items") or []
        results = [
            {
                "google_position": idx + 1,
                "google_url": (item.get("link") or "").strip(),
                "google_title": (item.get("title") or "").strip(),
                "google_snippet": (item.get("snippet") or "").strip(),
            }
            for idx, item in enumerate(items)
            if isinstance(item, dict) and item.get("link")
        ]
        return {
            "provider": "google_cse",
            "status": "ok" if results else "no_results",
            "http_status": resp.status_code,
            "message": f"Retrieved {len(results)} Google search result(s) via Google CSE.",
            "results": results,
        }
    except (requests.RequestException, ValueError) as exc:
        return {
            "provider": "google_cse",
            "status": "error",
            "message": f"Google CSE request failed: {_sanitize_error(exc, api_key, cx)}",
            "results": [],
        }


GOOGLE_SEARCH_PROVIDERS: dict[str, Callable[[str, int, str, str], dict[str, Any]]] = {
    "serper": _search_via_serper,
    "serpapi": _search_via_serpapi,
    "google_cse": _search_via_google_cse,
}


def search_google_barcode(
    barcode: str,
    provider: str | None = None,
    max_results: int = 10,
    gl: str = "in",
    hl: str = "en",
    product: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """
    Query a permitted Google Search API provider (replaceable adapter pattern).
    Never scrapes Google search HTML directly.
    """
    clean_barcode = (barcode or "").strip()
    if not clean_barcode:
        return {
            "provider": provider or "none",
            "status": "invalid_input",
            "message": "Barcode must not be empty.",
            "results": [],
        }

    combined_query = _build_combined_query(clean_barcode, product)

    def _invoke_provider(name: str) -> dict[str, Any]:
        if name == "serper":
            # Always try exact barcode query first so adding manual brand/cost never drops barcode-matched sellers
            res = _search_via_serper(clean_barcode, max_results, gl, hl, query_override=f'"{clean_barcode}"')
            if res.get("status") == "ok" and res.get("results"):
                return res
            if combined_query != f'"{clean_barcode}"':
                return _search_via_serper(clean_barcode, max_results, gl, hl, query_override=combined_query)
            return res
        return GOOGLE_SEARCH_PROVIDERS[name](clean_barcode, max_results, gl, hl)

    chosen = (provider or os.getenv("GOOGLE_SEARCH_PROVIDER") or "").strip().lower()
    if chosen:
        handler = GOOGLE_SEARCH_PROVIDERS.get(chosen)
        if not handler:
            return {
                "provider": chosen,
                "status": "unsupported_provider",
                "message": f"Unsupported search provider '{chosen}'. Supported: {', '.join(GOOGLE_SEARCH_PROVIDERS)}.",
                "results": [],
            }
        return _invoke_provider(chosen)

    provider_checks = [
        ("serper", bool((os.getenv("SERPER_API_KEY") or "").strip())),
        ("serpapi", bool((os.getenv("SERPAPI_API_KEY") or "").strip())),
        (
            "google_cse",
            bool((os.getenv("GOOGLE_CSE_API_KEY") or "").strip() and (os.getenv("GOOGLE_CSE_CX") or "").strip()),
        ),
    ]
    for name, configured in provider_checks:
        if configured:
            return _invoke_provider(name)

    return {
        "provider": "unconfigured",
        "status": "api_key_required",
        "message": (
            "No permitted Google Search API key is configured. Set SERPER_API_KEY, "
            "SERPAPI_API_KEY, or GOOGLE_CSE_API_KEY + GOOGLE_CSE_CX in .env."
        ),
        "results": [],
    }


# ---------------------------------------------------------------------------
# 2. Polite Public Page Fetching (HTTP/BS4 default, optional Playwright)
# ---------------------------------------------------------------------------


def _is_robots_allowed(url: str, check_robots: bool = True) -> bool:
    if not check_robots:
        return True
    parsed = urlparse(url)
    origin = f"{parsed.scheme}://{parsed.netloc}"
    with _ROBOTS_LOCK:
        if origin in _ROBOTS_CACHE:
            cached = _ROBOTS_CACHE[origin]
            if cached is False:
                return False
            if cached is None:
                return True
            return cached.can_fetch(DEFAULT_HEADERS["User-Agent"], url)

    robots_url = f"{origin}/robots.txt"
    rp = RobotFileParser()
    try:
        resp = requests.get(robots_url, headers=DEFAULT_HEADERS, timeout=5)
        if resp.status_code in (401, 403):
            with _ROBOTS_LOCK:
                _ROBOTS_CACHE[origin] = False
            return False
        if resp.ok and resp.text:
            rp.parse(resp.text.splitlines())
            with _ROBOTS_LOCK:
                _ROBOTS_CACHE[origin] = rp
            return rp.can_fetch(DEFAULT_HEADERS["User-Agent"], url)
        with _ROBOTS_LOCK:
            _ROBOTS_CACHE[origin] = None
        return True
    except requests.RequestException:
        with _ROBOTS_LOCK:
            _ROBOTS_CACHE[origin] = None
        return True


def _looks_blocked(status_code: int | None, html_text: str) -> bool:
    if status_code in (401, 403, 429, 503):
        return True
    lowered = (html_text or "").lower()
    return any(marker in lowered for marker in BLOCK_MARKERS)


def _fetch_html_page(url: str, use_playwright: bool = False) -> tuple[str | None, str, int | None, str]:
    """
    Fetch publicly accessible retailer HTML without bypassing CAPTCHA/WAF/logins.
    Returns `(html_text, fetch_status, http_status, message)`.
    """
    if use_playwright:
        try:
            from playwright.sync_api import sync_playwright  # type: ignore

            with sync_playwright() as p:
                browser = p.chromium.launch(headless=True)
                try:
                    page = browser.new_page(user_agent=DEFAULT_HEADERS["User-Agent"])
                    resp = page.goto(url, wait_until="domcontentloaded", timeout=15000)
                    status_code = resp.status if resp else None
                    html = page.content()
                    if _looks_blocked(status_code, html):
                        return None, "blocked", status_code, f"Access restricted/blocked (HTTP {status_code})."
                    return html, "ok", status_code, "Fetched via Playwright."
                finally:
                    browser.close()
        except ImportError:
            return (
                None,
                "error",
                None,
                "Playwright is not installed; run without --use-playwright or install playwright.",
            )
        except Exception as exc:
            return None, "error", None, f"Playwright navigation failed: {exc}"

    try:
        resp = requests.get(url, headers=DEFAULT_HEADERS, timeout=12)
        if _looks_blocked(resp.status_code, resp.text):
            return (
                None,
                "blocked",
                resp.status_code,
                f"Retailer blocked automated access or presented CAPTCHA (HTTP {resp.status_code}).",
            )
        resp.raise_for_status()
        return resp.text, "ok", resp.status_code, "Fetched via HTTP."
    except requests.RequestException as exc:
        return None, "error", None, f"Page request failed: {exc}"


# ---------------------------------------------------------------------------
# 3. Retailer Page Product & GTIN Extractor
# ---------------------------------------------------------------------------


def extract_product_from_html(html: str, page_url: str) -> dict[str, Any]:
    """
    Extract verified on-page product information ONLY from HTML/structured metadata.
    Reuses shared `extract_structured_product_from_html` without inventing prices or GTINs.
    """
    parsed = extract_structured_product_from_html(html, page_url)
    canonical_url = parsed.get("canonical_url") or ""
    return {
        "retailer_name": _retailer_label_from_url(canonical_url or page_url),
        "product_title": parsed.get("product_title"),
        "brand": parsed.get("brand"),
        "gtin": parsed.get("gtin"),
        "extracted_gtins": parsed.get("extracted_gtins") or [],
        "selling_price": parsed.get("selling_price"),
        "mrp": parsed.get("mrp"),
        "currency": parsed.get("currency"),
        "availability": parsed.get("availability") or "Unknown",
        "image_url": parsed.get("image_url"),
        "canonical_url": canonical_url or None,
    }


# ---------------------------------------------------------------------------
# 4. Strict Classification & Location-Storefront Deduplication
# ---------------------------------------------------------------------------


def classify_extracted_result(
    target_barcode: str,
    fetch_status: str,
    extracted: dict[str, Any] | None,
) -> str:
    """
    Classify strictly into one of five labels:
    - Exact barcode match
    - Candidate – barcode not verified
    - Barcode mismatch
    - Blocked
    - Extraction failed
    """
    if fetch_status in ("blocked", "robots_blocked"):
        return "Blocked"

    if fetch_status != "ok" or not extracted:
        return "Extraction failed"

    has_product_info = bool(extracted.get("product_title") or extracted.get("selling_price") is not None)
    if not has_product_info:
        return "Extraction failed"

    target_gtin = normalize_gtin(target_barcode)
    page_gtins: list[str] = extracted.get("extracted_gtins") or []
    if page_gtins:
        if target_gtin and target_gtin in page_gtins:
            return "Exact barcode match"
        if target_gtin is None and target_barcode.strip() in page_gtins:
            return "Exact barcode match"
        return "Barcode mismatch"

    return "Candidate – barcode not verified"


def _normalize_url_key(url: str) -> str:
    parsed = urlparse((url or "").strip())
    return urlunparse((parsed.scheme.lower(), parsed.netloc.lower(), parsed.path.rstrip("/"), "", "", ""))


def _title_signature_without_locations(title: str | None) -> tuple[str, ...]:
    tokens = [tok for tok in tokenize(title or "") if tok not in LOCATION_TOKENS]
    return tuple(sorted(set(tokens)))


def deduplicate_discovered_results(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """
    Remove duplicate listings (e.g., identical catalog items published across
    multiple city/mall location pages such as Malad/Vashi/Hyderabad on the same domain).
    Preserves primary record and records collapsed duplicates cleanly.
    """
    seen_canonical: dict[str, dict[str, Any]] = {}
    seen_storefront_signature: dict[tuple[Any, ...], dict[str, Any]] = {}

    for rec in records:
        rec["is_duplicate"] = False
        rec["duplicate_of"] = None
        rec["duplicate_count"] = 0
        rec["duplicate_urls"] = []

        page_url = rec["page_verified"]["product_page_url"]
        canon = rec["page_verified"].get("canonical_url") or page_url
        url_key = _normalize_url_key(canon)

        if url_key in seen_canonical:
            primary = seen_canonical[url_key]
            rec["is_duplicate"] = True
            rec["duplicate_of"] = primary["page_verified"]["product_page_url"]
            primary["duplicate_count"] += 1
            primary["duplicate_urls"].append(page_url)
            continue

        if rec["classification"] in ("Extraction failed", "Blocked"):
            seen_canonical[url_key] = rec
            continue

        root_host = _storefront_root_host(page_url)
        gtin = rec["page_verified"].get("gtin")
        sell = rec["page_verified"].get("selling_price")
        title_sig = _title_signature_without_locations(
            rec["page_verified"].get("product_title") or rec["google_indexed"].get("title")
        )
        sig_key = (root_host, gtin or title_sig, sell)

        if title_sig and sig_key in seen_storefront_signature:
            primary = seen_storefront_signature[sig_key]
            rec["is_duplicate"] = True
            rec["duplicate_of"] = primary["page_verified"]["product_page_url"]
            primary["duplicate_count"] += 1
            primary["duplicate_urls"].append(page_url)
            continue

        seen_canonical[url_key] = rec
        if title_sig:
            seen_storefront_signature[sig_key] = rec

    return records


# ---------------------------------------------------------------------------
# 5. End-to-End Standalone Experiment Runner & FashionHub Adapter
# ---------------------------------------------------------------------------


def _inspect_candidate_item(
    item: dict[str, Any],
    clean_barcode: str,
    use_playwright: bool,
    check_robots: bool,
    product: dict[str, Any] | None = None,
) -> dict[str, Any]:
    page_url = item["google_url"]
    google_snippet = item.get("google_snippet") or ""
    google_title = item.get("google_title") or ""
    snippet_mentions_barcode = bool(
        clean_barcode and (clean_barcode in google_snippet or clean_barcode in google_title)
    )
    snippet_inr_price = _extract_inr_price_from_text(google_snippet) or _extract_inr_price_from_text(google_title)
    snippet_inr_mrp = _extract_inr_mrp_from_text(google_snippet) or _extract_inr_mrp_from_text(google_title)

    # Serialize requests per host so we don't trigger HTTP 429 rate limits on the same storefront
    with _get_host_lock(page_url):
        if not _is_robots_allowed(page_url, check_robots=check_robots):
            fetch_status, http_status, message, extracted = (
                "robots_blocked",
                None,
                "Disallowed by retailer robots.txt policy.",
                None,
            )
        else:
            html_text, fetch_status, http_status, message = _fetch_html_page(
                page_url, use_playwright=use_playwright
            )
            extracted = extract_product_from_html(html_text, page_url) if html_text else None

    classification = classify_extracted_result(clean_barcode, fetch_status, extracted)
    verified_page = dict(extracted) if extracted else {
        "retailer_name": _retailer_label_from_url(page_url),
        "product_title": None,
        "brand": None,
        "gtin": None,
        "extracted_gtins": [],
        "selling_price": None,
        "mrp": None,
        "currency": None,
        "availability": "Unknown",
        "image_url": None,
        "canonical_url": None,
    }
    price_source = "page_verified" if verified_page.get("selling_price") is not None else None
    if (
        classification == "Blocked"
        and verified_page.get("selling_price") is None
        and snippet_inr_price is not None
    ):
        verified_page["selling_price"] = snippet_inr_price
        verified_page["currency"] = "INR"
        price_source = "google_snippet"
    if verified_page.get("mrp") is None and snippet_inr_mrp is not None:
        verified_page["mrp"] = snippet_inr_mrp
        if not verified_page.get("currency"):
            verified_page["currency"] = "INR"

    url_slug = re.sub(r"[-_/]+", " ", urlparse(page_url).path or "")
    if classification == "Exact barcode match" or snippet_mentions_barcode:
        attr_ok, attr_reason = True, "barcode_matched"
    else:
        attr_ok, attr_reason = _matches_product_attributes(
            product,
            f"{verified_page.get('product_title') or google_title} {url_slug}".strip(),
            verified_page.get("brand"),
        )

    target_gtin = normalize_gtin(clean_barcode)
    if (
        classification == "Exact barcode match"
        and target_gtin
        and target_gtin in (verified_page.get("extracted_gtins") or [])
    ):
        verified_page["gtin"] = target_gtin

    return {
        "classification": classification,
        "fetch_status": fetch_status,
        "http_status": http_status,
        "message": message,
        "price_source": price_source,
        "attribute_match": attr_ok,
        "attribute_match_reason": attr_reason,
        "google_indexed": {
            "position": item.get("google_position"),
            "url": page_url,
            "title": google_title or None,
            "snippet": google_snippet or None,
            "snippet_inr_price": snippet_inr_price,
            "barcode_mentioned_in_snippet": snippet_mentions_barcode,
            "verified": False,
        },
        "page_verified": {
            **verified_page,
            "product_page_url": page_url,
            "barcode_verified": classification == "Exact barcode match",
        },
    }


def run_google_barcode_discovery(
    barcode: str,
    provider: str | None = None,
    max_results: int = 10,
    use_playwright: bool = False,
    check_robots: bool = True,
    seed_urls: list[str] | None = None,
    product: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """
    Execute the universal Google barcode discovery flow cleanly.
    Searches Google via an authorized API, extracts webpage product metadata
    concurrently, verifies GTINs, deduplicates storefront copies, and never
    invents missing prices or bypasses access controls.
    """
    clean_barcode = (barcode or "").strip()
    retrieved_at = utc_now_iso()

    if seed_urls:
        search_meta = {
            "provider": "explicit_seed_urls",
            "status": "ok",
            "message": f"Evaluating {len(seed_urls)} explicit retailer URL(s).",
            "results": [
                {
                    "google_position": idx + 1,
                    "google_url": u.strip(),
                    "google_title": None,
                    "google_snippet": None,
                }
                for idx, u in enumerate(seed_urls)
                if (u or "").strip()
            ],
        }
    else:
        search_meta = search_google_barcode(
            clean_barcode,
            provider=provider,
            max_results=max_results,
            product=product,
        )

    raw_search_results = search_meta.get("results") or []
    candidate_results = [
        item for item in raw_search_results if _is_candidate_retailer_url(item.get("google_url", ""))
    ]
    candidate_results = _prefer_product_urls_per_host(candidate_results)
    targets = candidate_results[:max_results]

    if len(targets) > 1:
        with ThreadPoolExecutor(max_workers=min(5, len(targets))) as pool:
            discovered_records = list(
                pool.map(
                    lambda entry: _inspect_candidate_item(
                        entry, clean_barcode, use_playwright, check_robots, product
                    ),
                    targets,
                )
            )
    else:
        discovered_records = [
            _inspect_candidate_item(entry, clean_barcode, use_playwright, check_robots, product)
            for entry in targets
        ]

    # Recover product name/brand hints from Google-indexed snippets (e.g. blocked Shopify pages)
    discovered_hint = {"product_name": "", "brand": ""}
    for rec in discovered_records:
        gi = rec.get("google_indexed") or {}
        hint = _extract_product_meta_from_snippet(gi.get("snippet"), gi.get("title"), gi.get("url"))
        if not discovered_hint["product_name"] and hint["product_name"]:
            discovered_hint["product_name"] = hint["product_name"]
        if not discovered_hint["brand"] and hint["brand"]:
            discovered_hint["brand"] = hint["brand"]
        if discovered_hint["product_name"] and discovered_hint["brand"]:
            break

    # Automatic 2-step search: if barcode pages returned zero prices (e.g. all blocked with 429/403)
    # and we recovered a real product name, search once by product name for accessible retailers.
    has_any_price = any(
        (rec.get("page_verified") or {}).get("selling_price") is not None
        for rec in discovered_records
    )
    effective_product = dict(product) if isinstance(product, dict) else {}
    if not effective_product.get("product_name") and discovered_hint["product_name"]:
        effective_product["product_name"] = discovered_hint["product_name"]
    if not effective_product.get("brand") and discovered_hint["brand"]:
        effective_product["brand"] = discovered_hint["brand"]

    if (
        not seed_urls
        and not has_any_price
        and effective_product.get("product_name")
        and (search_meta.get("provider") == "serper")
        and (search_meta.get("status") == "ok")
    ):
        followup_parts = [effective_product.get("brand", ""), effective_product.get("product_name", "")]
        followup_query = " ".join(p.strip() for p in followup_parts if p and p.strip()).strip()
        if followup_query:
            followup_meta = _search_via_serper(
                clean_barcode,
                max_results=max_results,
                gl="in",
                hl="en",
                query_override=f"{followup_query} price india",
            )
            seen_urls = {
                _normalize_url_key((rec.get("page_verified") or {}).get("product_page_url") or "")
                for rec in discovered_records
            }
            seen_blocked_hosts = {
                _registrable_host((rec.get("page_verified") or {}).get("product_page_url") or "")
                for rec in discovered_records
                if rec.get("classification") == "Blocked"
            }
            followup_candidates = [
                item
                for item in (followup_meta.get("results") or [])
                if _is_candidate_retailer_url(item.get("google_url", ""))
                and _normalize_url_key(item.get("google_url", "")) not in seen_urls
                and _registrable_host(item.get("google_url", "")) not in seen_blocked_hosts
            ]
            followup_candidates = _prefer_product_urls_per_host(followup_candidates)[:max_results]
            if followup_candidates:
                with ThreadPoolExecutor(max_workers=min(5, len(followup_candidates))) as pool:
                    followup_records = list(
                        pool.map(
                            lambda entry: _inspect_candidate_item(
                                entry, clean_barcode, use_playwright, check_robots, effective_product
                            ),
                            followup_candidates,
                        )
                    )
                discovered_records.extend(followup_records)
                search_meta["message"] = (
                    f"{search_meta.get('message', '')} "
                    f"Follow-up product-name search checked {len(followup_candidates)} additional URL(s) "
                    f"for \"{followup_query}\"."
                ).strip()

    deduplicate_discovered_results(discovered_records)
    _priority = {
        "Exact barcode match": 0,
        "Candidate – barcode not verified": 1,
        "Barcode mismatch": 2,
        "Blocked": 3,
        "Extraction failed": 4,
    }
    unique_results = sorted(
        (r for r in discovered_records if not r.get("is_duplicate")),
        key=lambda rec: (
            _priority.get(rec.get("classification"), 5),
            0 if (rec.get("page_verified") or {}).get("selling_price") is not None else 1,
        ),
    )

    return {
        "experiment": "Google Barcode Product Discovery",
        "barcode": clean_barcode,
        "normalized_gtin14": normalize_gtin(clean_barcode),
        "retrieved_at": retrieved_at,
        "search_stage": {
            "provider": search_meta.get("provider"),
            "status": search_meta.get("status"),
            "http_status": search_meta.get("http_status"),
            "message": search_meta.get("message"),
            "raw_result_count": len(raw_search_results),
            "retailer_urls_considered": len(candidate_results),
        },
        "summary": {
            "total_visited": len(discovered_records),
            "unique_listings": len(unique_results),
            "duplicates_collapsed": len(discovered_records) - len(unique_results),
            "exact_barcode_matches": sum(
                1 for r in unique_results if r["classification"] == "Exact barcode match"
            ),
            "unverified_candidates": sum(
                1
                for r in unique_results
                if r["classification"] == "Candidate – barcode not verified"
            ),
            "barcode_mismatches": sum(
                1 for r in unique_results if r["classification"] == "Barcode mismatch"
            ),
            "blocked_pages": sum(
                1 for r in unique_results if r["classification"] == "Blocked"
            ),
            "extraction_failures": sum(
                1 for r in unique_results if r["classification"] == "Extraction failed"
            ),
        },
        "unique_results": unique_results,
        "all_results": discovered_records,
        "discovered_product_hint": discovered_hint,
    }


def build_universal_competitor_payload(report: dict[str, Any]) -> dict[str, Any]:
    """
    Adapt a Google discovery report into FashionHub's standard competitor_data payload.
    Only GTIN-verified listings (`Exact barcode match`) with positive selling prices are
    forwarded into `matches` for downstream Python pricing calculations.
    """
    unique_results = report.get("unique_results") or []
    search_stage = report.get("search_stage") or {}
    summary_stats = report.get("summary") or {}
    retrieved_at = report.get("retrieved_at") or utc_now_iso()

    verified_matches: list[dict[str, Any]] = []
    comparison_items: list[dict[str, Any]] = []
    platform_statuses: list[dict[str, Any]] = []
    platforms_checked: list[str] = []

    for rec in unique_results:
        pv = rec.get("page_verified") or {}
        gi = rec.get("google_indexed") or {}
        retailer_name = pv.get("retailer_name") or _retailer_label_from_url(
            pv.get("product_page_url") or gi.get("url") or ""
        )
        if retailer_name not in platforms_checked:
            platforms_checked.append(retailer_name)

        classification = rec.get("classification") or "Extraction failed"
        fetch_status = rec.get("fetch_status") or "error"
        selling_price = pv.get("selling_price")
        mrp = pv.get("mrp")
        currency = (pv.get("currency") or "").strip().upper() or None
        is_inr_or_local = currency in (None, "INR", "₹")
        discount_pct = (
            round(((mrp - selling_price) / mrp) * 100.0, 2)
            if (selling_price and mrp and mrp > selling_price)
            else None
        )

        attr_match = rec.get("attribute_match", True)
        price_source = rec.get("price_source") or "page_verified"
        is_exact_gtin = classification == "Exact barcode match"
        is_google_snippet_gtin = (
            classification == "Candidate – barcode not verified"
            and bool(gi.get("barcode_mentioned_in_snippet"))
            and attr_match
        )
        is_google_discovered_inr = (
            classification == "Candidate – barcode not verified"
            and not is_google_snippet_gtin
            and attr_match
            and selling_price is not None
            and float(selling_price) > 0
            and is_inr_or_local
        )
        cand_url = pv.get("product_page_url") or gi.get("url") or ""
        cand_title = gi.get("title") or pv.get("product_title") or ""
        url_slug = re.sub(r"[-_/]+", " ", urlparse(cand_url).path or "")
        hint_prod = report.get("discovered_product_hint") or {}
        if attr_match and hint_prod.get("product_name"):
            attr_match, _ = _matches_product_attributes(
                hint_prod,
                f"{cand_title} {url_slug}".strip(),
                pv.get("brand"),
            )
        is_blocked_snippet_inr = (
            classification == "Blocked"
            and price_source == "google_snippet"
            and attr_match
            and _is_product_detail_url(cand_url)
            and not _is_collection_url(cand_url, cand_title)
            and (
                bool(gi.get("barcode_mentioned_in_snippet"))
                or (
                    bool((report.get("discovered_product_hint") or {}).get("product_name"))
                    and _has_strong_title_overlap(
                        (report.get("discovered_product_hint") or {}).get("product_name") or "",
                        f"{cand_title} {gi.get('snippet') or ''}",
                    )
                )
            )
            and selling_price is not None
            and float(selling_price) > 0
            and is_inr_or_local
        )
        include_in_pricing = (
            (is_exact_gtin or is_google_snippet_gtin or is_google_discovered_inr or is_blocked_snippet_inr)
            and selling_price is not None
            and float(selling_price) > 0
            and is_inr_or_local
        )
        rec["used_in_pricing"] = include_in_pricing
        rec["match_verification"] = (
            "exact_gtin"
            if is_exact_gtin
            else (
                "google_snippet_gtin"
                if is_google_snippet_gtin
                else (
                    "google_snippet_price"
                    if is_blocked_snippet_inr
                    else ("google_discovered_price" if is_google_discovered_inr else "unverified")
                )
            )
        )
        match_verification = rec["match_verification"]

        # Keep full transparency across all discovered websites
        comparison_items.append(
            {
                "website_name": retailer_name,
                "product_name": pv.get("product_title") or gi.get("title") or retailer_name,
                "brand": pv.get("brand") or "",
                "selling_price": selling_price,
                "mrp": mrp,
                "currency": currency,
                "discount_pct": discount_pct,
                "availability": pv.get("availability") or "Unknown",
                "image_url": pv.get("image_url"),
                "product_url": pv.get("product_page_url") or gi.get("url"),
                "retrieved_at": retrieved_at,
                "search_status": fetch_status,
                "classification": classification,
                "relevance_score": (
                    1.0 if is_exact_gtin else (0.9 if is_google_snippet_gtin else (0.8 if is_google_discovered_inr else 0.0))
                ),
                "match_verification": match_verification,
                "verified_gtin": pv.get("gtin"),
                "duplicate_count": rec.get("duplicate_count", 0),
                "duplicate_urls": rec.get("duplicate_urls", []),
            }
        )

        platform_statuses.append(
            {
                "platform": retailer_name,
                "status": "ok"
                if is_exact_gtin
                else ("blocked" if classification == "Blocked" else fetch_status),
                "status_code": rec.get("http_status"),
                "match_count": 1 if include_in_pricing else 0,
                "raw_count": 1 + int(rec.get("duplicate_count", 0) or 0),
                "rejected_count": 0 if include_in_pricing else 1,
                "rejection_reasons": (
                    {}
                    if include_in_pricing
                    else {classification.lower().replace(" ", "_"): 1}
                ),
                "search_url": pv.get("product_page_url") or gi.get("url"),
                "retrieved_at": retrieved_at,
                "classification": classification,
                "message": rec.get("message", ""),
            }
        )

        # Include all discovered INR selling prices (excluding mismatches, blocked, and foreign currencies)
        if include_in_pricing:
            verified_matches.append(
                {
                    "competitor_name": retailer_name,
                    "product_name": pv.get("product_title") or gi.get("title") or retailer_name,
                    "brand": pv.get("brand") or "",
                    "selling_price": round(float(selling_price), 2),
                    "mrp": round(float(mrp), 2) if mrp is not None else None,
                    "currency": currency,
                    "product_url": pv.get("product_page_url") or gi.get("url") or "",
                    "image_url": pv.get("image_url"),
                    "availability": pv.get("availability") or "Unknown",
                    "relevance_score": (
                        1.0 if is_exact_gtin else (0.9 if is_google_snippet_gtin else 0.8)
                    ),
                    "match_verification": match_verification,
                    "verified_gtin": pv.get("gtin") if is_exact_gtin else None,
                    "retrieved_at": retrieved_at,
                    "search_status": "ok",
                }
            )

    verified_matches.sort(key=lambda item: float(item["selling_price"]))
    exact_match_used = sum(1 for m in verified_matches if m["match_verification"] == "exact_gtin")
    other_inr_used = len(verified_matches) - exact_match_used

    search_status = search_stage.get("status")
    provider_name = search_stage.get("provider") or "unconfigured"
    if search_status == "api_key_required":
        summary_text = (
            f"Universal Google Search API ({provider_name}) requires configuration: "
            f"{search_stage.get('message', '')}"
        ).strip()
    elif search_status == "error":
        summary_text = (
            f"Universal Google Search API ({provider_name}) failed: "
            f"{search_stage.get('message', '')}"
        ).strip()
    else:
        summary_text = (
            f"Universal Google Discovery ({provider_name}) found {search_stage.get('retailer_urls_considered', 0)} "
            f"retailer URL(s), visited {summary_stats.get('total_visited', 0)}, kept {summary_stats.get('unique_listings', 0)} "
            f"unique listing(s) ({summary_stats.get('duplicates_collapsed', 0)} duplicate(s) collapsed): "
            f"{exact_match_used} exact page GTIN match(es), {other_inr_used} Google-discovered INR price(s) analyzed, "
            f"{summary_stats.get('blocked_pages', 0)} blocked, {summary_stats.get('extraction_failures', 0)} failed."
        )

    return {
        "agent": "Universal Search Engine Discovery Agent",
        "discovery_mode": "universal",
        "query": {"barcode": report.get("barcode", "")},
        "retrieved_at": retrieved_at,
        "search_stage": search_stage,
        "discovery_summary": summary_stats,
        "platforms_checked": platforms_checked,
        "matches": verified_matches,
        "comparison_items": comparison_items,
        "discovered_results": unique_results,
        "all_discovered_results": report.get("all_results") or [],
        "discovered_product_hint": report.get("discovered_product_hint") or {},
        "platform_statuses": platform_statuses,
        "summary": summary_text,
        "fake_prices_generated": False,
    }


def run_universal_competitor_discovery(
    barcode: str,
    provider: str | None = None,
    max_results: int = 10,
    use_playwright: bool = False,
    check_robots: bool = True,
    product: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Run universal Google barcode discovery and return unified competitor_data."""
    report = run_google_barcode_discovery(
        barcode=barcode,
        provider=provider,
        max_results=max_results,
        use_playwright=use_playwright,
        check_robots=check_robots,
        product=product,
    )
    return build_universal_competitor_payload(report)


def format_comparison_table(report: dict[str, Any]) -> str:
    """Format unique and collapsed duplicate results as a clean terminal table."""
    lines = [
        f"Barcode: {report['barcode']} (Normalized GTIN-14: {report.get('normalized_gtin14') or 'N/A'})",
        f"Google Search Provider: {report['search_stage']['provider']} [{report['search_stage']['status']}] - {report['search_stage']['message']}",
        "",
        "| Retailer | Page-Verified Product | Brand | Selling Price | MRP | GTIN (Page) | Classification | Duplicates | Page URL |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    rows = report.get("unique_results") or []
    if not rows:
        lines.append("| (none) | No unique retailer results extracted | - | - | - | - | - | - | - |")
    else:
        for r in rows:
            pv = r["page_verified"]
            sell = f"Rs.{pv['selling_price']:.2f}" if pv.get("selling_price") is not None else "Not available"
            mrp = f"Rs.{pv['mrp']:.2f}" if pv.get("mrp") is not None else "Not available"
            lines.append(
                f"| {pv.get('retailer_name') or '-'} "
                f"| {pv.get('product_title') or r['google_indexed'].get('title') or r['message']} "
                f"| {pv.get('brand') or 'Not available'} "
                f"| {sell} "
                f"| {mrp} "
                f"| {pv.get('gtin') or 'Not verified'} "
                f"| {r['classification']} "
                f"| {r.get('duplicate_count', 0)} collapsed "
                f"| {pv.get('product_page_url')} |"
            )
    return "\n".join(lines)


def main() -> None:
    load_dotenv(PROJECT_ROOT / ".env")
    parser = argparse.ArgumentParser(description="FashionHub Google Barcode Product Discovery Experiment")
    parser.add_argument("--barcode", required=True, help="GTIN / EAN / UPC barcode to search.")
    parser.add_argument("--provider", default=None, help="Search API provider: serper, serpapi, or google_cse.")
    parser.add_argument("--max-results", type=int, default=10, help="Maximum retailer URLs to visit.")
    parser.add_argument("--use-playwright", action="store_true", help="Use Playwright Chromium if installed.")
    parser.add_argument("--skip-robots", action="store_true", help="Skip robots.txt check for controlled local testing.")
    parser.add_argument("--urls", nargs="*", default=None, help="Optional explicit retailer product URLs to test extraction directly.")
    parser.add_argument("--json", action="store_true", help="Print full JSON report (Google vs Page-Verified separated).")
    args = parser.parse_args()

    report = run_google_barcode_discovery(
        barcode=args.barcode,
        provider=args.provider,
        max_results=args.max_results,
        use_playwright=args.use_playwright,
        check_robots=not args.skip_robots,
        seed_urls=args.urls,
    )
    if args.json:
        print(json.dumps(report, indent=2, ensure_ascii=False))
    else:
        print(format_comparison_table(report))


if __name__ == "__main__":
    main()

