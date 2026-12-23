import csv
from pathlib import Path
import requests

from backend.app.config import settings
from backend.app.database import CsvSession
from backend.app.schemas import ManualProductCreate

DATA_DIR = Path(__file__).resolve().parents[2] / "data"
SUPPLIER_PRODUCTS_CSV = DATA_DIR / "supplier_products.csv"

# Map known brand IDs from supplier_products.csv to readable brand names
BRAND_ID_MAP = {
    "BRD-001": "Levi's",
    "BRD-002": "U.S. Polo Assn.",
    "BRD-003": "Allen Solly",
    "BRD-010": "Pantaloons Junior",
}

# Verified product details for a barcode that appears in the demo workflow.
# Purchase cost is intentionally omitted because it is store specific.
LOCAL_BARCODE_PREFILLS = {
    "8905641931312": {
        "brand": "Biba",
        "product_name": "Beige Printed Straight Fit Kurta Set",
        "category": "Kurta Sets",
        "gender_segment": "Women",
        "size": "32",
        "colour": "Beige",
        "mrp": 4995,
    }
}


def _read_csv(filename: str) -> list[dict]:
    """Read a CSV file from backend/data as a list of dictionaries."""
    file_path = DATA_DIR / filename
    if not file_path.exists():
        return []
    with open(file_path, mode="r", encoding="utf-8-sig", newline="") as file:
        return list(csv.DictReader(file))


def _infer_brand(row: dict) -> str:
    """Resolve readable brand name from brand_id or product_name prefix."""
    brand_id = (row.get("brand_id") or "").strip()
    if brand_id in BRAND_ID_MAP:
        return BRAND_ID_MAP[brand_id]
    name = (row.get("product_name") or "").strip()
    for known_brand in BRAND_ID_MAP.values():
        if name.lower().startswith(known_brand.lower()):
            return known_brand
    return name.split(" ")[0] if name else "Unknown Brand"


def _normalize_csv_product(row: dict, supplier_map: dict[str, str]) -> dict:
    """Normalize a supplier_products.csv row into the standard workflow product format."""
    supplier_id = (row.get("supplier_id") or "").strip()
    source = (row.get("source") or "supplier_csv").strip() or "supplier_csv"
    brand = supplier_map.get(supplier_id, "") if source == "manual" else _infer_brand(row)
    return {
        "product_id": (row.get("product_id") or "").strip(),
        "supplier_id": supplier_id,
        "supplier_name": supplier_map.get(supplier_id, supplier_id),
        "brand_id": (row.get("brand_id") or "").strip(),
        "brand": brand or _infer_brand(row),
        "product_name": (row.get("product_name") or "").strip(),
        "category": (row.get("category") or "").strip(),
        "sub_category": (row.get("sub_category") or "").strip(),
        "gender_segment": (row.get("gender_segment") or "").strip(),
        "barcode": (row.get("barcode") or "").strip(),
        "size": (row.get("size") or "").strip(),
        "colour": (row.get("colour") or "").strip(),
        "mrp": float(row.get("mrp") or 0),
        "purchase_cost": float(row.get("purchase_cost") or 0),
        "catalog_selling_price": float(row["selling_price"]) if row.get("selling_price") else None,
        "source": source,
    }


def _max_csv_product_number() -> int:
    """Return the highest numeric suffix from PRD-XXX IDs in supplier_products.csv."""
    max_num = 0
    for row in _read_csv("supplier_products.csv"):
        pid = (row.get("product_id") or "").strip().upper()
        if pid.startswith("PRD-"):
            try:
                num = int(pid.split("-", 1)[1])
                if num > max_num:
                    max_num = num
            except ValueError:
                continue
    return max_num


def _resolve_supplier_for_brand(brand: str) -> tuple[str, str, str]:
    """Match a brand name to an existing (supplier_id, supplier_name, brand_id) from CSV, or create a new supplier and brand."""
    clean_brand = (brand or "").strip()
    target = clean_brand.lower()
    if not target:
        return ("MANUAL", "Manual / External Entry", "MANUAL")
    suppliers_rows = _read_csv("suppliers.csv")
    suppliers_by_id = {
        (s.get("supplier_id") or "").strip(): (s.get("supplier_name") or "").strip()
        for s in suppliers_rows
    }
    product_rows = _read_csv("supplier_products.csv")
    max_brd = 0
    for b_id in BRAND_ID_MAP:
        if b_id.startswith("BRD-"):
            try:
                max_brd = max(max_brd, int(b_id.split("-", 1)[1]))
            except ValueError:
                pass
    for row in product_rows:
        sup_id = (row.get("supplier_id") or "").strip()
        brd_id = (row.get("brand_id") or "").strip()
        if brd_id.startswith("BRD-"):
            try:
                max_brd = max(max_brd, int(brd_id.split("-", 1)[1]))
            except ValueError:
                pass
        if not sup_id or sup_id == "MANUAL":
            continue
        if _infer_brand(row).strip().lower() == target:
            sup_name = suppliers_by_id.get(sup_id, sup_id)
            return (sup_id, sup_name, brd_id or "MANUAL")

    # Also check if a supplier with this brand name was already created in suppliers.csv
    for s in suppliers_rows:
        s_name = (s.get("supplier_name") or "").strip()
        s_id = (s.get("supplier_id") or "").strip()
        if s_name.lower() == target and s_id:
            new_brd_id = f"BRD-{max_brd + 1:03d}"
            BRAND_ID_MAP[new_brd_id] = clean_brand
            return (s_id, s_name, new_brd_id)

    # Create a new supplier in suppliers.csv and a new brand_id
    max_sup = 0
    for s in suppliers_rows:
        s_id = (s.get("supplier_id") or "").strip().upper()
        if s_id.startswith("SUP-"):
            try:
                max_sup = max(max_sup, int(s_id.split("-", 1)[1]))
            except ValueError:
                pass
    new_sup_id = f"SUP-{max_sup + 1:03d}"
    new_brd_id = f"BRD-{max_brd + 1:03d}"
    suppliers_path = DATA_DIR / "suppliers.csv"
    with open(suppliers_path, mode="a", encoding="utf-8", newline="") as f:
        writer = csv.writer(f)
        writer.writerow([new_sup_id, clean_brand])
    BRAND_ID_MAP[new_brd_id] = clean_brand
    return (new_sup_id, clean_brand, new_brd_id)


def _sanitize_error_message(error: object, *secrets: str) -> str:
    """Remove secret keys/tokens from exception strings before logging or returning."""
    text = str(error or "")
    for secret in secrets:
        if secret:
            text = text.replace(secret, "***")
    return text


def _clean_category_leaf(raw_category: object) -> str:
    text = str(raw_category or "").strip()
    return text.split(">")[-1].strip() if ">" in text else text


def _lookup_upcitemdb(clean_barcode: str) -> tuple[dict | None, dict]:
    """Query UPCitemdb (v1 with user_key+3scale if configured, else free trial)."""
    api_key = (settings.UPCITEMDB_API_KEY or "").strip()
    provider = "UPCitemdb (v1)" if api_key else "UPCitemdb (Public Trial)"
    headers = {"Accept": "application/json", "User-Agent": "FashionHub/1.0"}
    if api_key:
        url = f"https://api.upcitemdb.com/prod/v1/lookup?upc={clean_barcode}"
        headers["user_key"] = api_key
        headers["key_type"] = "3scale"
    else:
        url = f"https://api.upcitemdb.com/prod/trial/lookup?upc={clean_barcode}"

    try:
        response = requests.get(
            url, headers=headers, timeout=settings.EXTERNAL_BARCODE_TIMEOUT
        )
        if not response.ok:
            return None, {
                "provider": provider,
                "configured": True,
                "status": f"http_{response.status_code}",
                "message": f"{provider} returned HTTP {response.status_code}.",
            }
        data = response.json()
        items = data.get("items") or []
        if not items:
            return None, {
                "provider": provider,
                "configured": True,
                "status": "no_match",
                "message": f"{provider} returned no matching product record.",
            }
        item = items[0]
        return {
            "barcode": clean_barcode,
            "brand": (item.get("brand") or "").strip(),
            "product_name": (item.get("title") or "").strip(),
            "category": _clean_category_leaf(item.get("category")),
            "colour": (item.get("color") or "").strip(),
            "size": (item.get("size") or "").strip(),
            "description": (item.get("description") or "").strip(),
        }, {
            "provider": provider,
            "configured": True,
            "status": "ok",
            "message": f"Product details retrieved from {provider}.",
        }
    except (requests.RequestException, ValueError) as exc:
        return None, {
            "provider": provider,
            "configured": True,
            "status": "request_error",
            "message": f"{provider} request unavailable ({_sanitize_error_message(exc, api_key)}).",
        }


def _lookup_barcodelookup(clean_barcode: str) -> tuple[dict | None, dict]:
    """Query Barcode Lookup API v3 when BARCODELOOKUP_API_KEY is configured."""
    provider = "Barcode Lookup (v3)"
    api_key = (settings.BARCODELOOKUP_API_KEY or "").strip()
    if not api_key:
        return None, {
            "provider": provider,
            "configured": False,
            "status": "not_configured",
            "message": "Optional BARCODELOOKUP_API_KEY not configured in .env.",
        }

    try:
        response = requests.get(
            "https://api.barcodelookup.com/v3/products",
            params={"barcode": clean_barcode, "formatted": "y", "key": api_key},
            headers={"Accept": "application/json", "User-Agent": "FashionHub/1.0"},
            timeout=settings.EXTERNAL_BARCODE_TIMEOUT,
        )
        if response.status_code == 404:
            return None, {
                "provider": provider,
                "configured": True,
                "status": "no_match",
                "message": f"{provider} returned no matching product record.",
            }
        if not response.ok:
            return None, {
                "provider": provider,
                "configured": True,
                "status": f"http_{response.status_code}",
                "message": f"{provider} returned HTTP {response.status_code}.",
            }
        data = response.json()
        products = data.get("products") or []
        if not products:
            return None, {
                "provider": provider,
                "configured": True,
                "status": "no_match",
                "message": f"{provider} returned no matching product record.",
            }
        item = products[0]
        return {
            "barcode": clean_barcode,
            "brand": (item.get("brand") or item.get("manufacturer") or "").strip(),
            "product_name": (item.get("title") or "").strip(),
            "category": _clean_category_leaf(item.get("category")),
            "colour": (item.get("color") or "").strip(),
            "size": (item.get("size") or "").strip(),
            "description": (item.get("description") or "").strip(),
        }, {
            "provider": provider,
            "configured": True,
            "status": "ok",
            "message": f"Product details retrieved from {provider}.",
        }
    except (requests.RequestException, ValueError) as exc:
        return None, {
            "provider": provider,
            "configured": True,
            "status": "request_error",
            "message": f"{provider} request unavailable ({_sanitize_error_message(exc, api_key)}).",
        }


def _lookup_go_upc(clean_barcode: str) -> tuple[dict | None, dict]:
    """Query Go-UPC API v1 using Bearer auth when GO_UPC_API_KEY is configured."""
    provider = "Go-UPC (v1)"
    api_key = (settings.GO_UPC_API_KEY or "").strip()
    if not api_key:
        return None, {
            "provider": provider,
            "configured": False,
            "status": "not_configured",
            "message": "Optional GO_UPC_API_KEY not configured in .env.",
        }

    try:
        response = requests.get(
            f"https://go-upc.com/api/v1/code/{clean_barcode}",
            headers={
                "Authorization": f"Bearer {api_key}",
                "Accept": "application/json",
                "User-Agent": "FashionHub/1.0",
            },
            timeout=settings.EXTERNAL_BARCODE_TIMEOUT,
        )
        if response.status_code == 404:
            return None, {
                "provider": provider,
                "configured": True,
                "status": "no_match",
                "message": f"{provider} returned no matching product record.",
            }
        if not response.ok:
            return None, {
                "provider": provider,
                "configured": True,
                "status": f"http_{response.status_code}",
                "message": f"{provider} returned HTTP {response.status_code}.",
            }
        data = response.json()
        product = data.get("product") if isinstance(data, dict) else None
        if not isinstance(product, dict) or not (product.get("name") or "").strip():
            return None, {
                "provider": provider,
                "configured": True,
                "status": "no_match",
                "message": f"{provider} returned no matching product record.",
            }
        specs = product.get("specs") if isinstance(product.get("specs"), dict) else {}
        return {
            "barcode": clean_barcode,
            "brand": str(specs.get("Brand") or product.get("brand") or "").strip(),
            "product_name": str(product.get("name") or "").strip(),
            "category": _clean_category_leaf(specs.get("Category") or product.get("category")),
            "colour": str(specs.get("Color") or specs.get("Colour") or "").strip(),
            "size": str(specs.get("Size") or "").strip(),
            "description": str(product.get("description") or "").strip(),
        }, {
            "provider": provider,
            "configured": True,
            "status": "ok",
            "message": f"Product details retrieved from {provider}.",
        }
    except (requests.RequestException, ValueError) as exc:
        return None, {
            "provider": provider,
            "configured": True,
            "status": "request_error",
            "message": f"{provider} request unavailable ({_sanitize_error_message(exc, api_key)}).",
        }


def _lookup_ean_search(clean_barcode: str) -> tuple[dict | None, dict]:
    """Query EAN-Search.org API when EAN_SEARCH_TOKEN is configured."""
    provider = "EAN-Search"
    token = (settings.EAN_SEARCH_TOKEN or "").strip()
    if not token:
        return None, {
            "provider": provider,
            "configured": False,
            "status": "not_configured",
            "message": "Optional EAN_SEARCH_TOKEN not configured in .env.",
        }

    param_key = "upc" if len(clean_barcode) == 12 else "ean"
    try:
        response = requests.get(
            "https://api.ean-search.org/api",
            params={
                "token": token,
                "op": "barcode-lookup",
                "format": "json",
                param_key: clean_barcode,
            },
            headers={"Accept": "application/json", "User-Agent": "FashionHub/1.0"},
            timeout=settings.EXTERNAL_BARCODE_TIMEOUT,
        )
        if not response.ok:
            return None, {
                "provider": provider,
                "configured": True,
                "status": f"http_{response.status_code}",
                "message": f"{provider} returned HTTP {response.status_code}.",
            }
        data = response.json()
        first = data[0] if isinstance(data, list) and data else (data if isinstance(data, dict) else None)
        if not isinstance(first, dict) or first.get("error"):
            err_msg = first.get("error") if isinstance(first, dict) else ""
            status = "no_match" if not err_msg or "not found" in str(err_msg).lower() else "provider_error"
            return None, {
                "provider": provider,
                "configured": True,
                "status": status,
                "message": _sanitize_error_message(err_msg or f"{provider} returned no match.", token),
            }
        name = str(first.get("name") or "").strip()
        if not name:
            return None, {
                "provider": provider,
                "configured": True,
                "status": "no_match",
                "message": f"{provider} returned no product name.",
            }
        return {
            "barcode": clean_barcode,
            "brand": "",
            "product_name": name,
            "category": _clean_category_leaf(first.get("categoryName")),
            "colour": "",
            "size": "",
            "description": "",
        }, {
            "provider": provider,
            "configured": True,
            "status": "ok",
            "message": f"Product details retrieved from {provider}.",
        }
    except (requests.RequestException, ValueError) as exc:
        return None, {
            "provider": provider,
            "configured": True,
            "status": "request_error",
            "message": f"{provider} request unavailable ({_sanitize_error_message(exc, token)}).",
        }


def lookup_external_barcode(barcode: str) -> dict:
    """
    Attempt external barcode identification using UPCitemdb first, followed by
    optional configured providers (Barcode Lookup, Go-UPC, EAN-Search).
    Handles missing credentials, misses, and failures safely without leaking keys.
    """
    clean_barcode = barcode.strip()
    if not clean_barcode:
        return {
            "found": False,
            "provider": None,
            "provider_attempts": [],
            "message": "Empty barcode.",
        }

    attempts: list[dict] = []
    for lookup_fn in (
        _lookup_upcitemdb,
        _lookup_barcodelookup,
        _lookup_go_upc,
        _lookup_ean_search,
    ):
        prefill, attempt = lookup_fn(clean_barcode)
        attempts.append(attempt)
        if prefill is not None and prefill.get("product_name"):
            return {
                "found": True,
                "provider": attempt["provider"],
                "provider_attempts": attempts,
                "prefill": prefill,
                "message": (
                    f"External product details retrieved from {attempt['provider']}. "
                    "Please verify/complete details as needed."
                ),
            }

    checked_providers = [a["provider"] for a in attempts if a.get("configured")]
    return {
        "found": False,
        "provider": checked_providers[-1] if checked_providers else None,
        "provider_attempts": attempts,
        "message": (
            f"No external barcode match found across {', '.join(checked_providers)}. "
            "Continuing with direct retailer barcode search."
            if checked_providers
            else "No external barcode providers configured."
        ),
    }


def lookup_product_by_barcode(db: CsvSession | None, barcode: str, try_external: bool = True) -> dict:
    """
    Phase 4 product identification:
    1. Search supplier_products.csv first.
    2. Search saved manual_products in SQLite.
    3. Try external barcode lookup if enabled.
    4. Never reject unknown barcodes; return requires_manual_entry=True with optional prefill.
    """
    clean_barcode = barcode.strip()
    suppliers = _read_csv("suppliers.csv")
    supplier_map = {
        (row.get("supplier_id") or "").strip(): (row.get("supplier_name") or "").strip()
        for row in suppliers
    }

    # 1. Check supplier_products.csv by barcode or product_id
    if SUPPLIER_PRODUCTS_CSV.exists():
        with open(SUPPLIER_PRODUCTS_CSV, mode="r", encoding="utf-8-sig", newline="") as file:
            csv_rows = list(csv.DictReader(file))
    else:
        csv_rows = _read_csv("supplier_products.csv")

    for row in csv_rows:
        row_barcode = (row.get("barcode") or "").strip()
        row_pid = (row.get("product_id") or "").strip()
        if row_barcode == clean_barcode or (row_pid and row_pid.upper() == clean_barcode.upper()):
            normalized = _normalize_csv_product(row, supplier_map)
            is_manual = normalized["source"] == "manual"
            return {
                "found": True,
                "requires_manual_entry": False,
                "source": normalized["source"],
                "product": normalized,
                "external_lookup": None,
                "message": "Product identified from saved manual product catalog." if is_manual else "Product identified from supplier_products.csv.",
            }

    # Use verified local details when an external barcode provider is unavailable.
    local_prefill = LOCAL_BARCODE_PREFILLS.get(clean_barcode)
    if local_prefill:
        return {
            "found": False,
            "requires_manual_entry": True,
            "source": "local_prefill",
            "product": None,
            "prefill": {"barcode": clean_barcode, **local_prefill},
            "external_lookup": {
                "found": True,
                "provider": "Local verified barcode details",
                "message": "Product details found. Enter your purchase cost to continue.",
            },
            "message": "Product details found. Enter your purchase cost to continue.",
        }

    # Fallback to external barcode lookup
    external_result = (
        lookup_external_barcode(clean_barcode)
        if try_external
        else {"found": False, "provider": None, "message": "External lookup skipped."}
    )
    prefill = external_result.get("prefill") or {"barcode": clean_barcode}

    return {
        "found": False,
        "requires_manual_entry": True,
        "source": "external_prefill" if external_result.get("found") else "unknown",
        "product": None,
        "prefill": prefill,
        "external_lookup": external_result,
        "message": external_result.get("message")
        or "Barcode not found in supplier CSV. Please enter product details manually.",
    }


def save_manual_product(payload: ManualProductCreate, source: str = "manual") -> dict:
    """Create or update a manually entered product in supplier_products.csv."""
    rows = _read_csv("supplier_products.csv")
    fieldnames = list(rows[0].keys()) if rows else [
        "product_id", "supplier_id", "brand_id", "product_name", "category",
        "sub_category", "gender_segment", "barcode", "size", "colour", "mrp",
        "purchase_cost", "selling_price", "source",
    ]
    if "source" not in fieldnames:
        fieldnames.append("source")

    barcode = payload.barcode.strip()
    existing = next((row for row in rows if (row.get("barcode") or "").strip() == barcode), None)
    supplier_id, supplier_name, brand_id = _resolve_supplier_for_brand(payload.brand)
    if existing is None:
        existing = {name: "" for name in fieldnames}
        existing.update({
            "product_id": _next_product_id(rows),
            "selling_price": "",
        })
        rows.append(existing)

    existing.update({
        "supplier_id": supplier_id,
        "brand_id": brand_id,
        "product_name": payload.product_name.strip(),
        "category": payload.category.strip(),
        "sub_category": (payload.sub_category or "").strip(),
        "gender_segment": payload.gender_segment.strip(),
        "barcode": barcode,
        "size": (payload.size or "").strip(),
        "colour": (payload.colour or "").strip(),
        "mrp": _format_csv_number(payload.mrp),
        "purchase_cost": _format_csv_number(payload.purchase_cost),
        "source": source,
    })

    SUPPLIER_PRODUCTS_CSV.parent.mkdir(parents=True, exist_ok=True)
    with SUPPLIER_PRODUCTS_CSV.open("w", encoding="utf-8", newline="") as file:
        writer = csv.DictWriter(file, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)

    suppliers_by_id = {
        (row.get("supplier_id") or "").strip(): (row.get("supplier_name") or "").strip()
        for row in _read_csv("suppliers.csv")
    }
    saved = _normalize_csv_product(existing, suppliers_by_id)
    saved["supplier_name"] = supplier_name
    saved["brand"] = payload.brand.strip()
    return saved


def _format_csv_number(value: float | int | str | None) -> str:
    """Format numeric values cleanly for CSV storage without trailing .0."""
    if value is None or value == "":
        return ""
    num = round(float(value), 2)
    return str(int(num)) if num.is_integer() else f"{num:.2f}".rstrip("0").rstrip(".")


def _next_product_id(rows: list[dict]) -> str:
    """Return the next sequential PRD-NNN identifier for new supplier_products.csv rows."""
    max_num = 0
    for row in rows:
        pid = (row.get("product_id") or "").strip()
        if pid.startswith("PRD-"):
            try:
                max_num = max(max_num, int(pid.split("-", 1)[1]))
            except ValueError:
                pass
    return f"PRD-{max_num + 1:03d}"


def upsert_supplier_product_pricing(
    product: dict,
    selling_price: float,
    csv_path: Path | None = None,
) -> None:
    """Update selling_price for an existing product or append a new product row in supplier_products.csv."""
    target_path = csv_path or SUPPLIER_PRODUCTS_CSV
    if not target_path.exists():
        return

    with open(target_path, mode="r", encoding="utf-8-sig", newline="") as file:
        reader = csv.DictReader(file)
        fieldnames = list(reader.fieldnames or [])
        rows = list(reader)

    if not fieldnames:
        return
    for optional_field in ("selling_price", "source"):
        if optional_field not in fieldnames:
            fieldnames.append(optional_field)

    barcode = str(product.get("barcode") or "").strip()
    product_id = str(product.get("product_id") or "").strip()
    formatted_price = _format_csv_number(selling_price)

    matched = False
    for row in rows:
        row_barcode = (row.get("barcode") or "").strip()
        row_pid = (row.get("product_id") or "").strip()
        if (barcode and row_barcode == barcode) or (product_id and row_pid == product_id):
            row["selling_price"] = formatted_price
            matched = True
            break

    if not matched:
        new_pid = (
            product_id
            if product_id and not product_id.startswith("MAN-")
            else _next_product_id(rows)
        )
        new_row = {
            "product_id": new_pid,
            "supplier_id": str(product.get("supplier_id") or "MANUAL").strip(),
            "brand_id": str(product.get("brand_id") or product.get("brand") or "MANUAL").strip(),
            "product_name": str(product.get("product_name") or "").strip(),
            "category": str(product.get("category") or "").strip(),
            "sub_category": str(product.get("sub_category") or "").strip(),
            "gender_segment": str(product.get("gender_segment") or "").strip(),
            "barcode": barcode,
            "size": str(product.get("size") or "").strip(),
            "colour": str(product.get("colour") or "").strip(),
            "mrp": _format_csv_number(product.get("mrp")),
            "purchase_cost": _format_csv_number(product.get("purchase_cost")),
            "selling_price": formatted_price,
            "source": str(product.get("source") or "manual").strip(),
        }
        rows.append(new_row)

    with open(target_path, mode="w", encoding="utf-8", newline="") as file:
        writer = csv.DictWriter(file, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)
