import json
from datetime import datetime, timedelta, timezone
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException

from backend.app.config import settings
from backend.app.database import CsvSession, get_db
from backend.app.models import MockPOSRecord, PricingWorkflow
from backend.app.schemas import (
    CompareRequest,
    ManagerDecisionRequest,
    ManualProductCreate,
    ProductSellingPriceUpdate,
    WorkflowAnalyzeRequest,
)
from backend.app.services.competitor_agent import run_competitor_research_agent
from backend.app.services.pos_integration import push_approved_price_to_pos
from backend.app.services.pricing_engine import (
    DEFAULT_MIN_MARGIN_PCT,
    _positive_float_or_none,
    analyze_compare_pricing,
    recalculate_for_price,
)
from backend.app.services.recommendation_agent import run_pricing_recommendation_agent
from backend.app.services.product_lookup import (
    _normalize_csv_product,
    upsert_supplier_product_pricing,
    _read_csv,
    lookup_product_by_barcode,
    save_manual_product,
)
from backend.app.services.workflow import pricing_graph

router = APIRouter(prefix="/pricing", tags=["Pricing Workflow"])


def _serialize_workflow(wf: PricingWorkflow) -> dict:
    """Convert a PricingWorkflow ORM row into a clean JSON response dictionary."""
    return {
        "id": wf.id,
        "thread_id": wf.thread_id,
        "barcode": wf.barcode,
        "product_source": wf.product_source,
        "product": json.loads(wf.product_json),
        "competitor_data": json.loads(wf.competitor_results_json),
        "analysis": json.loads(wf.analysis_json),
        "recommendation": json.loads(wf.recommendation_json),
        "status": wf.status,
        "recommended_price": wf.recommended_price,
        "final_selling_price": wf.final_selling_price,
        "final_profit": wf.final_profit,
        "final_margin_pct": wf.final_margin_pct,
        "final_discount_pct": wf.final_discount_pct,
        "manager_notes": wf.manager_notes,
        "pos_synced": wf.pos_synced,
        "pos_reference_id": wf.pos_reference_id,
        "created_at": wf.created_at.isoformat() if wf.created_at else None,
        "updated_at": wf.updated_at.isoformat() if wf.updated_at else None,
    }


def _serialize_pos_record(rec: MockPOSRecord) -> dict:
    """Serialize a MockPOSRecord row."""
    return {
        "id": rec.id,
        "workflow_id": rec.workflow_id,
        "barcode": rec.barcode,
        "product_name": rec.product_name,
        "approved_selling_price": rec.approved_selling_price,
        "mrp": rec.mrp,
        "discount_pct": rec.discount_pct,
        "pos_reference_id": rec.pos_reference_id,
        "sync_status": rec.sync_status,
        "integration_mode": rec.integration_mode,
        "note": rec.note,
        "synced_at": rec.synced_at.isoformat() if rec.synced_at else None,
    }


@router.get("/dashboard-summary")
def get_dashboard_summary(db: CsvSession = Depends(get_db)):
    """Provide live summary counts and pricing averages for the Retail Pricing dashboard."""
    suppliers_count = len(_read_csv("suppliers.csv"))
    csv_products_count = len(_read_csv("supplier_products.csv"))
    manual_count = sum(1 for row in _read_csv("supplier_products.csv") if (row.get("source") or "").strip().lower() == "manual")

    rows = db.query(
        PricingWorkflow.status,
        PricingWorkflow.recommended_price,
        PricingWorkflow.final_profit,
        PricingWorkflow.final_margin_pct,
        PricingWorkflow.final_discount_pct,
    ).all()

    today = datetime.now(timezone.utc).date()
    activity_start = today - timedelta(days=6)
    workflow_dates = db.query(PricingWorkflow.created_at, PricingWorkflow.product_json).all()
    daily_counts: dict[str, int] = {}
    daily_suppliers: dict[str, set[str]] = {}
    for created_at, product_json in workflow_dates:
        if not created_at:
            continue
        day = created_at.date().isoformat()
        if activity_start.isoformat() <= day <= today.isoformat():
            daily_counts[day] = daily_counts.get(day, 0) + 1
            try:
                product = json.loads(product_json or "{}")
            except (TypeError, json.JSONDecodeError):
                product = {}
            supplier_name = str(product.get("supplier_name") or "").strip()
            if supplier_name.lower() in {"manual / external entry", "manual", "unknown supplier"}:
                supplier_name = ""
            supplier = supplier_name or str(product.get("brand") or "").strip()
            if supplier:
                daily_suppliers.setdefault(day, set()).add(supplier)
    workflow_activity = [
        {
            "day": (activity_start + timedelta(days=offset)).isoformat(),
            "count": daily_counts.get((activity_start + timedelta(days=offset)).isoformat(), 0),
            "suppliers": sorted(daily_suppliers.get((activity_start + timedelta(days=offset)).isoformat(), set())),
        }
        for offset in range(7)
    ]

    total_workflows = len(rows)
    pending_count = sum(1 for r in rows if r.status == "PENDING_APPROVAL")
    approved_only_count = sum(1 for r in rows if r.status == "APPROVED")
    modified_approved_count = sum(
        1 for r in rows if r.status == "MODIFIED_AND_APPROVED"
    )
    rejected_count = sum(1 for r in rows if r.status == "REJECTED")
    pos_synced_count = db.query(MockPOSRecord).count()

    rec_prices = [
        float(r.recommended_price) for r in rows if r.recommended_price is not None
    ]
    profits = [float(r.final_profit) for r in rows if r.final_profit is not None]
    discounts = [
        float(r.final_discount_pct) for r in rows if r.final_discount_pct is not None
    ]
    all_margins = [
        float(r.final_margin_pct) for r in rows if r.final_margin_pct is not None
    ]
    # Exclude legacy/abnormal margin values outside 0-100% without mutating records
    valid_margins = [m for m in all_margins if 0.0 <= m <= 100.0]
    excluded_margin_count = len(all_margins) - len(valid_margins)

    def _safe_avg(values: list[float]) -> float | None:
        return round(sum(values) / len(values), 2) if values else None

    google_search_configured = bool(
        (settings.SERPER_API_KEY or "").strip()
        or (settings.SERPAPI_API_KEY or "").strip()
        or (
            (settings.GOOGLE_CSE_API_KEY or "").strip()
            and (settings.GOOGLE_CSE_CX or "").strip()
        )
    )

    return {
        "total_suppliers": suppliers_count,
        "total_products": csv_products_count,
        "manual_products": manual_count,
        "total_workflows": total_workflows,
        "pending_approvals": pending_count,
        "approved_workflows": approved_only_count + modified_approved_count,
        "approved_only_workflows": approved_only_count,
        "modified_and_approved_workflows": modified_approved_count,
        "rejected_workflows": rejected_count,
        "pos_synced_count": pos_synced_count,
        "google_search_configured": google_search_configured,
        "pricing_summary": {
            "workflow_count": total_workflows,
            "recommended_price_count": len(rec_prices),
            "profit_count": len(profits),
            "discount_count": len(discounts),
            "valid_margin_count": len(valid_margins),
            "excluded_margin_count": excluded_margin_count,
            "average_recommended_price": _safe_avg(rec_prices),
            "average_profit": _safe_avg(profits),
            "average_valid_margin_pct": _safe_avg(valid_margins),
            "average_discount_pct": _safe_avg(discounts),
            "workflow_activity": workflow_activity,
        },
    }


@router.get("/lookup/{barcode}")
def lookup_barcode(
    barcode: str,
    try_external: bool = True,
    db: CsvSession = Depends(get_db),
):
    """
    Phase 3 & 4: Identify a product from supplier_products.csv, saved manual catalog,
    or external barcode lookup. Unknown barcodes are never rejected.
    """
    return lookup_product_by_barcode(db, barcode=barcode, try_external=try_external)


@router.patch("/products/selling-price")
def update_product_selling_price(
    payload: ProductSellingPriceUpdate,
    db: CsvSession = Depends(get_db),
):
    """Update an existing product's selling price in supplier_products.csv (and any synced POS record)."""
    identifier = payload.barcode or payload.product_id
    lookup = lookup_product_by_barcode(db, barcode=identifier, try_external=False)
    if not lookup.get("found") or not lookup.get("product"):
        raise HTTPException(
            status_code=404,
            detail="Product not found for this barcode or product ID.",
        )

    product = lookup["product"]
    new_price = round(float(payload.selling_price), 2)
    try:
        upsert_supplier_product_pricing(product, new_price)
    except PermissionError:
        raise HTTPException(
            status_code=409,
            detail="supplier_products.csv is locked by another program (e.g., Excel). Please close it and try again.",
        )

    product_barcode = str(product.get("barcode") or "").strip()
    if product_barcode:
        pos_records = (
            db.query(MockPOSRecord)
            .filter(MockPOSRecord.barcode == product_barcode)
            .all()
        )
        for rec in pos_records:
            rec.approved_selling_price = new_price
            if rec.mrp and rec.mrp > 0:
                rec.discount_pct = round(((rec.mrp - new_price) / rec.mrp) * 100.0, 2)
        if pos_records:
            db.commit()

    refreshed = lookup_product_by_barcode(db, barcode=identifier, try_external=False)
    return {
        "message": f"Selling price updated to ₹{new_price:.2f} for {product.get('product_id') or product_barcode}.",
        "selling_price": new_price,
        "product": refreshed.get("product") or {**product, "catalog_selling_price": new_price},
    }


@router.get("/manual-products")
def list_manual_products(db: CsvSession = Depends(get_db)):
    """List saved manual products ordered by most recent first."""
    supplier_map = {
        (row.get("supplier_id") or "").strip(): (row.get("supplier_name") or "").strip()
        for row in _read_csv("suppliers.csv")
    }
    records = [row for row in _read_csv("supplier_products.csv") if (row.get("source") or "").strip().lower() == "manual"]
    records.sort(key=lambda row: int((row.get("product_id") or "PRD-0").split("-")[-1]), reverse=True)
    return [_normalize_csv_product(row, supplier_map) for row in records]


@router.post("/manual-product")
def create_manual_product(
    payload: ManualProductCreate,
    db: CsvSession = Depends(get_db),
):
    """Save or update manually entered product details for an unknown barcode."""
    product = save_manual_product(payload, source="manual")
    return {"message": "Manual product saved successfully.", "product": product}


def _run_price_comparison_flow(
    payload: CompareRequest,
    db: CsvSession,
    discovery_mode_override: str | None = None,
) -> dict:
    """
    Shared handler for `/pricing/compare` and `/pricing/discover`:
    - `retailer_connectors`: existing 7-website connector comparison (backward compatible)
    - `universal`: Google Search API -> dynamic URL discovery -> webpage extraction ->
      GTIN verification -> location deduplication -> Python pricing engine -> Groq/Gemini AI.
    Does not create or alter SQLite workflow records.
    """
    mode = (discovery_mode_override or payload.discovery_mode or "retailer_connectors").strip().lower()
    barcode = payload.barcode
    user_product = payload.product.model_dump() if payload.product is not None else {}

    identification = {
        "found": False,
        "status": "manual_input",
        "source": "manual_input",
        "provider": None,
        "provider_attempts": [],
        "message": "Using user-entered product details.",
    }
    resolved_product: dict | None = None

    if barcode:
        lookup = lookup_product_by_barcode(db, barcode=barcode, try_external=True)
        if lookup.get("found"):
            resolved_product = dict(lookup["product"])
            for field in ("brand", "product_name", "category", "gender_segment", "colour", "size"):
                if user_product.get(field):
                    resolved_product[field] = str(user_product[field]).strip()
            identification = {
                "found": True,
                "status": "found",
                "source": lookup.get("source") or resolved_product.get("source", "catalog"),
                "provider": "FashionHub Catalog",
                "provider_attempts": [],
                "message": lookup.get("message", "Product found in catalog."),
            }
        else:
            ext = lookup.get("external_lookup") or {}
            if ext.get("found"):
                prefill = ext.get("prefill") or {}
                resolved_product = {
                    "barcode": barcode,
                    "brand": (user_product.get("brand") or prefill.get("brand") or "").strip(),
                    "product_name": (
                        user_product.get("product_name")
                        or prefill.get("product_name")
                        or ""
                    ).strip(),
                    "category": (user_product.get("category") or prefill.get("category") or "").strip(),
                    "sub_category": (user_product.get("sub_category") or "").strip(),
                    "gender_segment": (user_product.get("gender_segment") or "").strip(),
                    "size": (user_product.get("size") or prefill.get("size") or "").strip(),
                    "colour": (user_product.get("colour") or prefill.get("colour") or "").strip(),
                    "mrp": user_product.get("mrp"),
                    "purchase_cost": user_product.get("purchase_cost"),
                    "description": (
                        user_product.get("description")
                        or prefill.get("description")
                        or ""
                    ).strip(),
                    "source": "external_barcode",
                }
                identification = {
                    "found": True,
                    "status": "found",
                    "source": "external_barcode",
                    "provider": ext.get("provider"),
                    "provider_attempts": ext.get("provider_attempts", []),
                    "message": (
                        f"Identified via {ext.get('provider') or 'external lookup'}. "
                        "Price comparison does not require MRP or purchase cost."
                    ),
                }
            elif user_product.get("product_name"):
                resolved_product = {
                    "barcode": barcode,
                    "brand": (user_product.get("brand") or "").strip(),
                    "product_name": user_product["product_name"].strip(),
                    "category": (user_product.get("category") or "").strip(),
                    "sub_category": (user_product.get("sub_category") or "").strip(),
                    "gender_segment": (user_product.get("gender_segment") or "").strip(),
                    "size": (user_product.get("size") or "").strip(),
                    "colour": (user_product.get("colour") or "").strip(),
                    "mrp": user_product.get("mrp"),
                    "purchase_cost": user_product.get("purchase_cost"),
                    "description": (user_product.get("description") or "").strip(),
                    "source": "manual_compare",
                }
                identification = {
                    "found": False,
                    "status": "manual_fallback",
                    "source": "manual_compare",
                    "provider": ext.get("provider"),
                    "provider_attempts": ext.get("provider_attempts", []),
                    "message": (
                        "Barcode was not identified in catalog or external providers; "
                        "searching with user-supplied product details."
                    ),
                }
            else:
                resolved_product = {
                    "barcode": barcode,
                    "brand": (user_product.get("brand") or "").strip(),
                    "product_name": "",
                    "category": (user_product.get("category") or "").strip(),
                    "sub_category": (user_product.get("sub_category") or "").strip(),
                    "gender_segment": (user_product.get("gender_segment") or "").strip(),
                    "size": (user_product.get("size") or "").strip(),
                    "colour": (user_product.get("colour") or "").strip(),
                    "mrp": user_product.get("mrp"),
                    "purchase_cost": user_product.get("purchase_cost"),
                    "description": (user_product.get("description") or "").strip(),
                    "source": "universal_barcode_search" if mode == "universal" else "direct_barcode_search",
                }
                identification = {
                    "found": False,
                    "status": "not_found",
                    "source": "barcode_unidentified",
                    "provider": ext.get("provider"),
                    "provider_attempts": ext.get("provider_attempts", []),
                    "message": ext.get("message") or (
                        "Barcode not found in catalog or external registries; "
                        "proceeding with universal search engine discovery."
                        if mode == "universal"
                        else "Barcode not found in catalog or external registries; proceeding with direct retailer barcode searches."
                    ),
                }
    else:
        resolved_product = {
            "barcode": (user_product.get("barcode") or "").strip(),
            "brand": (user_product.get("brand") or "").strip(),
            "product_name": user_product["product_name"].strip(),
            "category": (user_product.get("category") or "").strip(),
            "sub_category": (user_product.get("sub_category") or "").strip(),
            "gender_segment": (user_product.get("gender_segment") or "").strip(),
            "size": (user_product.get("size") or "").strip(),
            "colour": (user_product.get("colour") or "").strip(),
            "mrp": user_product.get("mrp"),
            "purchase_cost": user_product.get("purchase_cost"),
            "description": (user_product.get("description") or "").strip(),
            "source": "manual_compare",
        }

    if mode == "universal":
        competitor_data = run_competitor_research_agent(
            resolved_product,
            discovery_mode="universal",
            provider=payload.provider,
            max_results=payload.max_results,
        )
    else:
        competitor_data = run_competitor_research_agent(
            resolved_product,
            include_all_retailers=True,
        )

    comparison_items = competitor_data.get("comparison_items", [])
    verified_matches = competitor_data.get("matches", [])

    # Enrich unknown barcode metadata cleanly when universal discovery found a GTIN-verified page
    # or recovered product name/brand hints from Google-indexed snippet metadata
    if mode == "universal" and not resolved_product.get("product_name"):
        exact_page_candidates = [
            rec.get("page_verified") or {}
            for rec in (competitor_data.get("discovered_results") or [])
            if rec.get("classification") == "Exact barcode match"
            and (rec.get("page_verified") or {}).get("product_title")
        ]
        hint = competitor_data.get("discovered_product_hint") or {}
        source_cand = (
            verified_matches[0]
            if verified_matches
            else (exact_page_candidates[0] if exact_page_candidates else (hint if hint.get("product_name") else None))
        )
        if source_cand:
            resolved_product["product_name"] = (
                source_cand.get("product_name")
                or source_cand.get("product_title")
                or ""
            )
            if not resolved_product.get("brand") and source_cand.get("brand"):
                resolved_product["brand"] = source_cand["brand"]

    # Auto-fill fetched MRP for unknown barcodes when an INR match/page reports it.
    # Purchase cost is NEVER inferred or auto-filled — it must be entered manually.
    if mode == "universal" and not _positive_float_or_none(resolved_product.get("mrp")):
        fetched_mrp = None
        for m in verified_matches:
            cand_mrp = _positive_float_or_none(m.get("mrp"))
            if cand_mrp is not None:
                fetched_mrp = cand_mrp
                break
        if fetched_mrp is None:
            for rec in (competitor_data.get("discovered_results") or []):
                pv = rec.get("page_verified") or {}
                cur = (pv.get("currency") or "").strip().upper()
                if cur in ("", "INR", "₹") and rec.get("attribute_match", True):
                    cand_mrp = _positive_float_or_none(pv.get("mrp"))
                    if cand_mrp is not None:
                        fetched_mrp = cand_mrp
                        break
        if fetched_mrp is not None:
            resolved_product["mrp"] = fetched_mrp
            resolved_product["mrp_same_as_selling_price"] = False

    manual_fallback_recommended = bool(
        not identification["found"]
        and not resolved_product.get("product_name")
        and len(comparison_items) == 0
    )

    # Read-only lookup of existing FashionHub selling price (never fabricates or mutates DB)
    existing_selling_price = _positive_float_or_none(
        resolved_product.get("selling_price") or resolved_product.get("current_selling_price")
    )
    existing_selling_price_source = "catalogue" if existing_selling_price is not None else None
    clean_barcode = (resolved_product.get("barcode") or barcode or "").strip()
    if existing_selling_price is None and clean_barcode:
        pos_row = (
            db.query(MockPOSRecord)
            .filter(MockPOSRecord.barcode == clean_barcode)
            .order_by(MockPOSRecord.id.desc())
            .first()
        )
        if pos_row and pos_row.approved_selling_price and pos_row.approved_selling_price > 0:
            existing_selling_price = round(float(pos_row.approved_selling_price), 2)
            existing_selling_price_source = "pos_record"
        else:
            approved_wf = (
                db.query(PricingWorkflow)
                .filter(
                    PricingWorkflow.barcode == clean_barcode,
                    PricingWorkflow.status.in_(("APPROVED", "MODIFIED_AND_APPROVED")),
                )
                .order_by(PricingWorkflow.id.desc())
                .first()
            )
            if approved_wf and approved_wf.final_selling_price and approved_wf.final_selling_price > 0:
                existing_selling_price = round(float(approved_wf.final_selling_price), 2)
                existing_selling_price_source = "approved_workflow"

    existing_product_pricing = {
        "existing_selling_price": existing_selling_price,
        "existing_selling_price_source": existing_selling_price_source,
        "mrp": _positive_float_or_none(resolved_product.get("mrp")),
        "purchase_cost": _positive_float_or_none(resolved_product.get("purchase_cost")),
    }

    # Deterministic Python pricing calculation & grounded Groq/Gemini explanation
    pricing_bundle = analyze_compare_pricing(
        resolved_product,
        verified_matches,
    )
    analysis = pricing_bundle["analysis"]
    if pricing_bundle["status"] in ("ready", "partial_missing_mrp") and analysis is not None:
        rec_payload = run_pricing_recommendation_agent(
            resolved_product,
            competitor_data,
            analysis,
        )
        ai_recommendation = {
            "status": pricing_bundle["status"],
            "missing_fields": pricing_bundle["missing_fields"],
            "status_message": pricing_bundle["status_message"],
            "provider": rec_payload["provider"],
            "ai_mode": rec_payload["ai_mode"],
            "model_used": rec_payload["model_used"],
            "provider_attempts": rec_payload.get("provider_attempts", []),
            "recommended_selling_price": rec_payload["recommended_selling_price"],
            "recommended_discount_pct": rec_payload["suggested_discount_pct"],
            "expected_profit": rec_payload["expected_profit"],
            "expected_margin_pct": rec_payload["expected_margin_pct"],
            "min_valid_selling_price": pricing_bundle["min_valid_selling_price"],
            "min_margin_pct": pricing_bundle["min_margin_pct"],
            "pricing_strategy": analysis.get("pricing_strategy"),
            "constraints": analysis.get("constraints"),
            "competitor_price_comparison": rec_payload["competitor_price_comparison"],
            "reason": rec_payload["reason"],
        }
    else:
        ai_recommendation = {
            "status": "insufficient_data",
            "missing_fields": pricing_bundle["missing_fields"],
            "status_message": pricing_bundle["status_message"],
            "provider": None,
            "ai_mode": "not_generated",
            "model_used": None,
            "provider_attempts": [],
            "recommended_selling_price": None,
            "recommended_discount_pct": None,
            "expected_profit": None,
            "expected_margin_pct": None,
            "min_valid_selling_price": pricing_bundle["min_valid_selling_price"],
            "min_margin_pct": pricing_bundle["min_margin_pct"],
            "pricing_strategy": None,
            "constraints": None,
            "competitor_price_comparison": None,
            "reason": pricing_bundle["status_message"],
        }

    return {
        "barcode": clean_barcode,
        "discovery_mode": competitor_data.get("discovery_mode", mode),
        "identification": identification,
        "product": resolved_product,
        "existing_product_pricing": existing_product_pricing,
        "competitor_price_summary": pricing_bundle["competitor_price_summary"],
        "pricing_analysis": analysis,
        "ai_recommendation": ai_recommendation,
        "agent": competitor_data.get("agent"),
        "transport": competitor_data.get("transport"),
        "retrieved_at": competitor_data.get("retrieved_at"),
        "search_stage": competitor_data.get("search_stage"),
        "discovery_summary": competitor_data.get("discovery_summary"),
        "platforms_checked": competitor_data.get("platforms_checked", []),
        "platform_statuses": competitor_data.get("platform_statuses", []),
        "comparison_items": comparison_items,
        "discovered_results": competitor_data.get("discovered_results", []),
        "all_discovered_results": competitor_data.get("all_discovered_results", []),
        "matches": verified_matches,
        "summary": competitor_data.get("summary", ""),
        "manual_fallback_recommended": manual_fallback_recommended,
        "fake_prices_generated": False,
    }


@router.post("/discover")
def discover_universal_barcode_prices(
    payload: CompareRequest,
    db: CsvSession = Depends(get_db),
):
    """
    Universal search-engine-based barcode product discovery and comparison.
    Searches Google via an authorized API, visits discovered product pages,
    extracts real webpage attributes/prices, verifies GTINs, removes duplicate
    storefront listings, and feeds verified prices into Python pricing & Groq/Gemini.
    """
    return _run_price_comparison_flow(payload, db, discovery_mode_override="universal")


@router.post("/compare", deprecated=True)
def compare_prices_across_websites(
    payload: CompareRequest,
    db: CsvSession = Depends(get_db),
):
    """
    Deprecated: use `POST /pricing/discover` for universal Google barcode discovery.
    Preserved temporarily for backward-compatible API consumers and legacy tests.
    """
    return _run_price_comparison_flow(payload, db)


@router.post("/analyze")
def run_pricing_analysis_workflow(
    payload: WorkflowAnalyzeRequest,
    db: CsvSession = Depends(get_db),
):
    """
    Run the LangGraph workflow (Product Identification -> Competitor Research Agent ->
    Python Price Analysis Engine -> Pricing Recommendation Agent) and pause for
    Human-in-the-Loop Manager Approval.
    """
    if payload.manual_product is not None:
        from backend.app.services.product_lookup import _resolve_supplier_for_brand
        mp = payload.manual_product
        sup_id, sup_name, brd_id = _resolve_supplier_for_brand(mp.brand)
        product = {
            "product_id": "PENDING",
            "supplier_id": sup_id,
            "supplier_name": sup_name,
            "brand_id": brd_id,
            "brand": mp.brand.strip(),
            "product_name": mp.product_name.strip(),
            "category": mp.category.strip(),
            "sub_category": (mp.sub_category or "").strip(),
            "gender_segment": mp.gender_segment.strip(),
            "barcode": mp.barcode.strip(),
            "size": (mp.size or "").strip(),
            "colour": (mp.colour or "").strip(),
            "mrp": float(mp.mrp),
            "purchase_cost": float(mp.purchase_cost),
            "source": "manual",
        }
    else:
        lookup = lookup_product_by_barcode(db, barcode=payload.barcode, try_external=False)
        if not lookup["found"]:
            raise HTTPException(
                status_code=404,
                detail="Barcode not found in catalog. Submit manual product details to continue.",
            )
        product = lookup["product"]

    thread_id = f"wf-{uuid4().hex[:12]}"
    config = {"configurable": {"thread_id": thread_id}}

    # LangGraph pauses before `manager_approval` (HITL)
    graph_input = {"barcode": product["barcode"], "product": product}
    if (payload.discovery_mode or "retailer_connectors").strip().lower() == "universal":
        graph_input["discovery_mode"] = "universal"

    graph_state = pricing_graph.invoke(
        graph_input,
        config=config,
    )

    analysis = graph_state["analysis"]
    competitor_data = graph_state["competitor_data"]
    recommendation = graph_state["recommendation"]

    wf = PricingWorkflow(
        thread_id=thread_id,
        barcode=product["barcode"],
        product_source=product.get("source", "unknown"),
        product_json=json.dumps(product),
        competitor_results_json=json.dumps(competitor_data),
        analysis_json=json.dumps(analysis),
        recommendation_json=json.dumps(recommendation),
        status="PENDING_APPROVAL",
        recommended_price=analysis["selling_price"],
        final_selling_price=analysis["selling_price"],
        final_profit=analysis["profit"],
        final_margin_pct=analysis["profit_margin_pct"],
        final_discount_pct=analysis["discount_pct"],
        manager_notes="",
        pos_synced=False,
    )
    db.add(wf)
    db.commit()
    db.refresh(wf)

    return _serialize_workflow(wf)


@router.get("/workflows")
def list_workflows(
    status: str | None = None,
    db: CsvSession = Depends(get_db),
):
    """List pricing workflows ordered by most recent first."""
    query = db.query(PricingWorkflow).order_by(PricingWorkflow.id.desc())
    if status:
        query = query.filter(PricingWorkflow.status == status)
    return [_serialize_workflow(wf) for wf in query.all()]


@router.get("/workflows/{workflow_id}")
def get_workflow(workflow_id: int, db: CsvSession = Depends(get_db)):
    """Retrieve a single pricing workflow by ID."""
    wf = db.query(PricingWorkflow).filter(PricingWorkflow.id == workflow_id).first()
    if not wf:
        raise HTTPException(status_code=404, detail="Workflow not found")
    return _serialize_workflow(wf)


@router.post("/workflows/{workflow_id}/decision")
def submit_manager_decision(
    workflow_id: int,
    payload: ManagerDecisionRequest,
    db: CsvSession = Depends(get_db),
):
    """
    Phase 9 Human-in-the-Loop Manager Decision:
    Approve, Reject, or Modify the recommended price.
    When modified, Python recalculates profit, margin %, and discount %.
    """
    wf = db.query(PricingWorkflow).filter(PricingWorkflow.id == workflow_id).first()
    if not wf:
        raise HTTPException(status_code=404, detail="Workflow not found")

    if wf.status != "PENDING_APPROVAL":
        raise HTTPException(
            status_code=400,
            detail=(
                f"Workflow #{workflow_id} is already finalized ({wf.status}) "
                "and cannot accept new manager decisions."
            ),
        )

    analysis = json.loads(wf.analysis_json)

    if payload.decision == "APPROVE":
        constraints = analysis.get("constraints") or {}
        if constraints.get("constraints_passed") is False:
            if not payload.override_constraints or not payload.manager_notes.strip():
                warnings = " ".join(constraints.get("warnings") or [])
                detail_prefix = "Recommendation failed pricing constraints."
                if warnings:
                    detail_prefix = f"{detail_prefix} {warnings}"
                raise HTTPException(
                    status_code=400,
                    detail=(
                        f"{detail_prefix} Set override_constraints=true and provide "
                        "manager justification notes to approve anyway."
                    ),
                )
        new_status = "APPROVED"
        final_price = wf.recommended_price
        updated_analysis = analysis
    elif payload.decision == "MODIFY":
        final_price = round(float(payload.modified_price), 2)
        min_margin_pct = float(
            analysis.get("constraints", {}).get("min_margin_pct", DEFAULT_MIN_MARGIN_PCT)
        )
        updated_analysis = recalculate_for_price(
            mrp=analysis["mrp"],
            purchase_cost=analysis["purchase_cost"],
            selling_price=final_price,
            average_competitor_price=analysis.get("average_competitor_price"),
            min_margin_pct=min_margin_pct,
        )
        constraints = updated_analysis["constraints"]
        if not constraints["constraints_passed"]:
            raise HTTPException(
                status_code=400,
                detail=" ".join(constraints["warnings"]),
            )

        # Preserve competitor summary fields
        updated_analysis["competitor_count"] = analysis.get("competitor_count", 0)
        updated_analysis["min_competitor_price"] = analysis.get("min_competitor_price")
        updated_analysis["max_competitor_price"] = analysis.get("max_competitor_price")
        updated_analysis["cost_floor_price"] = constraints["min_valid_selling_price"]
        updated_analysis["pricing_strategy"] = "manager_modified"
        new_status = "MODIFIED_AND_APPROVED"
    else:
        new_status = "REJECTED"
        final_price = wf.final_selling_price
        updated_analysis = analysis

    if new_status in ("APPROVED", "MODIFIED_AND_APPROVED") and final_price and final_price > 0:
        from backend.app.services.product_lookup import upsert_supplier_product_pricing
        prod_data = json.loads(wf.product_json)
        if wf.product_source == "manual":
            from backend.app.schemas import ManualProductCreate
            saved_prod = save_manual_product(
                ManualProductCreate(
                    barcode=prod_data["barcode"],
                    brand=prod_data["brand"],
                    product_name=prod_data["product_name"],
                    category=prod_data["category"],
                    sub_category=prod_data.get("sub_category") or "",
                    gender_segment=prod_data["gender_segment"],
                    size=prod_data.get("size") or "",
                    colour=prod_data.get("colour") or "",
                    mrp=float(prod_data["mrp"]),
                    purchase_cost=float(prod_data["purchase_cost"]),
                ),
                source="manual",
            )
            wf.product_json = json.dumps(saved_prod)
            prod_data = saved_prod
        upsert_supplier_product_pricing(
            product=prod_data,
            selling_price=float(final_price),
        )

    # Resume LangGraph checkpoint if still active in MemorySaver
    config = {"configurable": {"thread_id": wf.thread_id}}
    try:
        snapshot = pricing_graph.get_state(config)
        if snapshot and snapshot.values:
            pricing_graph.update_state(
                config,
                {
                    "approval_status": new_status,
                    "final_selling_price": final_price,
                    "manager_notes": payload.manager_notes,
                },
            )
            pricing_graph.invoke(None, config=config)
    except Exception:
        pass

    wf.status = new_status
    wf.final_selling_price = final_price
    wf.final_profit = updated_analysis["profit"]
    wf.final_margin_pct = updated_analysis["profit_margin_pct"]
    wf.final_discount_pct = updated_analysis["discount_pct"]
    wf.analysis_json = json.dumps(updated_analysis)
    wf.manager_notes = payload.manager_notes

    db.commit()
    db.refresh(wf)

    if new_status in ("APPROVED", "MODIFIED_AND_APPROVED") and final_price and final_price > 0:
        product_data = json.loads(wf.product_json)
        upsert_supplier_product_pricing(product_data, final_price)
        push_approved_price_to_pos(db, wf)

    return _serialize_workflow(wf)


@router.post("/workflows/{workflow_id}/pos-sync")
def sync_workflow_to_pos(workflow_id: int, db: CsvSession = Depends(get_db)):
    """
    Phase 10 POS Integration (Mock Demonstration):
    Allows only manager-approved prices to sync to the mock POS table.
    """
    wf = db.query(PricingWorkflow).filter(PricingWorkflow.id == workflow_id).first()
    if not wf:
        raise HTTPException(status_code=404, detail="Workflow not found")

    try:
        pos_record = push_approved_price_to_pos(db, wf)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    return {
        "message": "Approved price synced to Mock POS (demonstration mode).",
        "pos_record": _serialize_pos_record(pos_record),
        "workflow": _serialize_workflow(wf),
    }


@router.get("/pos-records")
def list_pos_records(db: CsvSession = Depends(get_db)):
    """List all Mock POS synced records."""
    records = db.query(MockPOSRecord).order_by(MockPOSRecord.id.desc()).all()
    return [_serialize_pos_record(rec) for rec in records]
