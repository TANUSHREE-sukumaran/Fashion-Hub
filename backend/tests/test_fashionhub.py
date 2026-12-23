import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from backend.app.database import Base, get_db
from backend.app.main import app
from backend.app.services.pricing_engine import analyze_pricing, recalculate_for_price
from backend.app.services.recommendation_agent import run_pricing_recommendation_agent
from mcp_server.matching import (
    MIN_RELEVANCE_SCORE,
    build_search_query,
    filter_and_rank_matches,
    filter_and_rank_matches_with_diagnostics,
    score_match,
)


@pytest.fixture(autouse=True)
def _isolate_llm_keys(monkeypatch):
    """Keep tests offline-safe regardless of API keys present in root .env."""
    from backend.app.config import settings

    monkeypatch.setattr(settings, "OPENAI_API_KEY", "")
    monkeypatch.setattr(settings, "GROQ_API_KEY", "")
    monkeypatch.setattr(settings, "GROQ_API_KEY_ALT", "")
    monkeypatch.setattr(settings, "GEMINI_API_KEY", "")
    monkeypatch.setattr(settings, "GEMINI_API_KEY_ALT", "")
    monkeypatch.setattr(settings, "UPCITEMDB_API_KEY", "")
    monkeypatch.setattr(settings, "BARCODELOOKUP_API_KEY", "")
    monkeypatch.setattr(settings, "GO_UPC_API_KEY", "")
    monkeypatch.setattr(settings, "EAN_SEARCH_TOKEN", "")
    monkeypatch.setattr(settings, "AMAZON_CREATORS_CLIENT_ID", "")
    monkeypatch.setattr(settings, "AMAZON_CREATORS_CLIENT_SECRET", "")
    monkeypatch.setattr(settings, "AMAZON_CREATORS_PARTNER_TAG", "")
    monkeypatch.setattr(settings, "AMAZON_CREATORS_TOKEN_URL", "")
    monkeypatch.setattr(settings, "AJIO_DATA_PROVIDER", "")
    monkeypatch.setattr(settings, "AJIO_SEARCH_API_URL", "")
    monkeypatch.setattr(settings, "AJIO_API_KEY", "")
    monkeypatch.setattr(settings, "AJIO_FEED_URL", "")
    monkeypatch.setattr(settings, "GOOGLE_SEARCH_PROVIDER", "")
    monkeypatch.setattr(settings, "SERPER_API_KEY", "")
    monkeypatch.setattr(settings, "SERPAPI_API_KEY", "")
    monkeypatch.setattr(settings, "GOOGLE_CSE_API_KEY", "")
    monkeypatch.setattr(settings, "GOOGLE_CSE_CX", "")
    for var in ("GOOGLE_SEARCH_PROVIDER", "SERPER_API_KEY", "SERPAPI_API_KEY", "GOOGLE_CSE_API_KEY", "GOOGLE_CSE_CX"):
        monkeypatch.delenv(var, raising=False)

    def _clear_amazon_token_cache(): pass

    _clear_amazon_token_cache()


@pytest.fixture()
def client(tmp_path, monkeypatch):
    """Provide an isolated TestClient backed by a temporary SQLite database and CSV."""
    import shutil
    from backend.app.services import product_lookup

    temp_csv = tmp_path / "supplier_products.csv"
    if product_lookup.SUPPLIER_PRODUCTS_CSV.exists():
        shutil.copyfile(product_lookup.SUPPLIER_PRODUCTS_CSV, temp_csv)
    monkeypatch.setattr(product_lookup, "SUPPLIER_PRODUCTS_CSV", temp_csv)

    db_file = tmp_path / "test_fashionhub.db"
    engine = create_engine(
        f"sqlite:///{db_file}",
        connect_args={"check_same_thread": False},
    )
    TestingSessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    Base.metadata.create_all(bind=engine)

    def override_get_db():
        db = TestingSessionLocal()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override_get_db
    with TestClient(app) as test_client:
        yield test_client
    app.dependency_overrides.clear()
    engine.dispose()


def test_existing_core_endpoints(client):
    assert client.get("/").status_code == 200
    health = client.get("/health")
    assert health.status_code == 200
    assert health.json()["status"] == "healthy"

    suppliers = client.get("/suppliers/")
    assert suppliers.status_code == 200
    assert len(suppliers.json()) == 11

    products = client.get("/suppliers/products")
    assert products.status_code == 200
    assert len(products.json()) == 50

    barcode_resp = client.get("/suppliers/barcode/5401268881786")
    assert barcode_resp.status_code == 200
    assert barcode_resp.json()["product_id"] == "PRD-001"

    verify_resp = client.get("/suppliers/verify/5401268881786")
    assert verify_resp.status_code == 200
    assert verify_resp.json()["verification_status"] == "VERIFIED"


def test_lookup_existing_and_unknown_barcodes(client, monkeypatch):
    # Existing CSV barcode
    existing = client.get("/pricing/lookup/5401268881786")
    assert existing.status_code == 200
    data = existing.json()
    assert data["found"] is True
    assert data["requires_manual_entry"] is False
    assert data["product"]["brand"] == "Levi's"

    # Unknown barcode with unavailable external lookup -> must NOT reject barcode
    monkeypatch.setattr(
        "backend.app.services.product_lookup.lookup_external_barcode",
        lambda barcode: {
            "found": False,
            "provider": "MockExternal",
            "message": "Not found externally; manual entry allowed.",
        },
    )
    unknown = client.get("/pricing/lookup/9990001112223")
    assert unknown.status_code == 200
    unk_data = unknown.json()
    assert unk_data["found"] is False
    assert unk_data["requires_manual_entry"] is True
    assert unk_data["prefill"]["barcode"] == "9990001112223"


def test_manual_product_validation_and_persistence(client):
    # Purchase cost > MRP should fail validation
    bad_payload = {
        "barcode": "9990001112223",
        "brand": "Zara",
        "product_name": "Zara Linen Casual Shirt",
        "category": "Shirts",
        "gender_segment": "Men",
        "size": "L",
        "colour": "Beige",
        "mrp": 1500,
        "purchase_cost": 1800,
    }
    assert client.post("/pricing/manual-product", json=bad_payload).status_code == 422

    # Valid manual product entry
    good_payload = {**bad_payload, "mrp": 2499, "purchase_cost": 1300}
    resp = client.post("/pricing/manual-product", json=good_payload)
    assert resp.status_code == 200
    assert resp.json()["product"]["barcode"] == "9990001112223"

    # Subsequent lookup retrieves saved manual product
    lookup = client.get("/pricing/lookup/9990001112223")
    assert lookup.status_code == 200
    assert lookup.json()["found"] is True
    assert lookup.json()["product"]["brand"] == "Zara"

    # Saved manual products endpoint returns normalized catalog entries
    manual_list = client.get("/pricing/manual-products")
    assert manual_list.status_code == 200
    manual_items = manual_list.json()
    assert len(manual_items) == 1
    assert manual_items[0]["barcode"] == "9990001112223"
    assert manual_items[0]["source"] == "manual"
    assert manual_items[0]["supplier_name"] == "Manual / External Entry"




def test_python_price_analysis_and_recommendation_agent():
    product = {
        "product_name": "Levi's White Solid Slim Fit Shirt",
        "brand": "Levi's",
        "mrp": 2199,
        "purchase_cost": 1209,
    }
    competitors = [
        {"competitor_name": "Myntra", "selling_price": 1899.0},
        {"competitor_name": "AJIO", "selling_price": 1999.0},
    ]

    analysis = analyze_pricing(product, competitors)
    assert analysis["average_competitor_price"] == 1949.0
    assert analysis["selling_price"] <= 2199.0
    assert analysis["selling_price"] > 1209.0
    assert analysis["profit"] == round(analysis["selling_price"] - 1209.0, 2)
    assert analysis["constraints"]["constraints_passed"] is True

    # Fallback when no competitor prices exist
    no_comp = analyze_pricing(product, [])
    assert no_comp["average_competitor_price"] is None
    assert no_comp["pricing_strategy"] == "cost_and_mrp_baseline"
    assert no_comp["constraints"]["within_mrp"] is True

    # Recommendation agent must anchor exactly to Python numbers
    rec = run_pricing_recommendation_agent(
        product,
        {"summary": "Mock summary"},
        analysis,
    )
    assert rec["recommended_selling_price"] == analysis["selling_price"]
    assert rec["expected_profit"] == analysis["profit"]
    assert rec["expected_margin_pct"] == analysis["profit_margin_pct"]
    assert rec["suggested_discount_pct"] == analysis["discount_pct"]


def test_full_langgraph_hitl_and_mock_pos_workflow(client, monkeypatch):
    # Mock MCP competitor research inside workflow for deterministic end-to-end test
    monkeypatch.setattr(
        "backend.app.services.workflow.run_competitor_research_agent",
        lambda product: {
            "agent": "Competitor Research Agent",
            "transport": "mocked_mcp_test",
            "platforms_checked": ["Myntra", "AJIO", "Amazon India", "Flipkart"],
            "matches": [
                {
                    "competitor_name": "Myntra",
                    "product_name": product["product_name"],
                    "brand": product["brand"],
                    "selling_price": 1899.0,
                    "product_url": "https://www.myntra.com/example",
                    "relevance_score": 0.9,
                },
                {
                    "competitor_name": "AJIO",
                    "product_name": product["product_name"],
                    "brand": product["brand"],
                    "selling_price": 1999.0,
                    "product_url": "https://www.ajio.com/example",
                    "relevance_score": 0.85,
                },
            ],
            "platform_statuses": [
                {"platform": "Myntra", "status": "ok", "match_count": 1},
                {"platform": "AJIO", "status": "ok", "match_count": 1},
                {"platform": "Amazon India", "status": "blocked", "match_count": 0},
                {"platform": "Flipkart", "status": "blocked", "match_count": 0},
            ],
            "summary": "Found 2 verified listings.",
        },
    )

    # 1. Analyze existing CSV barcode -> pauses at PENDING_APPROVAL
    analyze_resp = client.post("/pricing/analyze", json={"barcode": "5401268881786"})
    assert analyze_resp.status_code == 200
    wf = analyze_resp.json()
    assert wf["status"] == "PENDING_APPROVAL"
    assert wf["analysis"]["average_competitor_price"] == 1949.0

    # 2. Cannot push to POS before approval
    premature_pos = client.post(f"/pricing/workflows/{wf['id']}/pos-sync")
    assert premature_pos.status_code == 400

    # 3. Manager modifies price above MRP -> rejected with 400
    bad_mod = client.post(
        f"/pricing/workflows/{wf['id']}/decision",
        json={"decision": "MODIFY", "modified_price": 2500},
    )
    assert bad_mod.status_code == 400

    # 4. Manager modifies price validly -> MODIFIED_AND_APPROVED
    mod_resp = client.post(
        f"/pricing/workflows/{wf['id']}/decision",
        json={
            "decision": "MODIFY",
            "modified_price": 1850,
            "manager_notes": "Competitive weekend markdown",
        },
    )
    assert mod_resp.status_code == 200
    mod_wf = mod_resp.json()
    assert mod_wf["status"] == "MODIFIED_AND_APPROVED"
    assert mod_wf["final_selling_price"] == 1850.0
    assert mod_wf["final_profit"] == 641.0

    # 5. Approved price syncs to Mock POS
    pos_resp = client.post(f"/pricing/workflows/{wf['id']}/pos-sync")
    assert pos_resp.status_code == 200
    assert pos_resp.json()["pos_record"]["integration_mode"] == "MOCK_POS_DEMO"
    assert pos_resp.json()["workflow"]["pos_synced"] is True

    # 6. Rejected workflow cannot sync to Mock POS
    wf2 = client.post(
        "/pricing/analyze",
        json={
            "barcode": "8887776665554",
            "manual_product": {
                "barcode": "8887776665554",
                "brand": "Allen Solly",
                "product_name": "Allen Solly Casual Linen Top",
                "category": "Tops",
                "gender_segment": "Women",
                "size": "S",
                "colour": "White",
                "mrp": 1999,
                "purchase_cost": 1000,
            },
        },
    ).json()
    rej_resp = client.post(
        f"/pricing/workflows/{wf2['id']}/decision",
        json={"decision": "REJECT", "manager_notes": "Hold for season launch"},
    )
    assert rej_resp.status_code == 200
    assert rej_resp.json()["status"] == "REJECTED"
    assert client.post(f"/pricing/workflows/{wf2['id']}/pos-sync").status_code == 400


def test_modify_decision_enforces_cost_margin_and_mrp_constraints(client, monkeypatch):
    """
    Regression test: MODIFY must reject prices below purchase cost, below 15% minimum margin,
    or above MRP without silently replacing the price or approving the workflow.
    """
    monkeypatch.setattr(
        "backend.app.services.workflow.run_competitor_research_agent",
        lambda product: {
            "agent": "Competitor Research Agent",
            "transport": "mocked_mcp_test",
            "platforms_checked": ["Myntra", "AJIO"],
            "matches": [],
            "platform_statuses": [],
            "summary": "No live matches.",
        },
    )

    wf = client.post(
        "/pricing/analyze",
        json={
            "barcode": "7770001112223",
            "manual_product": {
                "barcode": "7770001112223",
                "brand": "Levi's",
                "product_name": "Levi's Indigo Denim Shirt",
                "category": "Shirts",
                "gender_segment": "Men",
                "size": "L",
                "colour": "Indigo",
                "mrp": 2499,
                "purchase_cost": 1250,
            },
        },
    ).json()
    assert wf["status"] == "PENDING_APPROVAL"
    assert wf["analysis"]["cost_floor_price"] == 1470.59

    # 1. Invalid price ₹5 (below purchase cost ₹1,250 and below 15% margin ₹1,470.59)
    low_resp = client.post(
        f"/pricing/workflows/{wf['id']}/decision",
        json={"decision": "MODIFY", "modified_price": 5},
    )
    assert low_resp.status_code == 400
    assert "1250.00" in low_resp.json()["detail"]
    assert "1470.59" in low_resp.json()["detail"]

    # Workflow must remain PENDING_APPROVAL and blocked from POS sync
    current = client.get(f"/pricing/workflows/{wf['id']}").json()
    assert current["status"] == "PENDING_APPROVAL"
    assert current["final_selling_price"] == wf["recommended_price"]
    assert client.post(f"/pricing/workflows/{wf['id']}/pos-sync").status_code == 400

    # 2. Price at purchase cost (₹1,250 -> 0% margin) or 1 paisa below ₹1,470.59 must fail
    for invalid_price in (1250, 1400, 1470.58, 2500):
        bad = client.post(
            f"/pricing/workflows/{wf['id']}/decision",
            json={"decision": "MODIFY", "modified_price": invalid_price},
        )
        assert bad.status_code == 400

    # 3. Exact minimum valid selling price (₹1,470.59) must succeed and recalculate metrics
    ok_resp = client.post(
        f"/pricing/workflows/{wf['id']}/decision",
        json={
            "decision": "MODIFY",
            "modified_price": 1470.59,
            "manager_notes": "Minimum 15% margin floor",
        },
    )
    assert ok_resp.status_code == 200
    ok_wf = ok_resp.json()
    assert ok_wf["status"] == "MODIFIED_AND_APPROVED"
    assert ok_wf["final_selling_price"] == 1470.59
    assert ok_wf["final_profit"] == 220.59
    assert ok_wf["final_margin_pct"] == 15.0
    assert ok_wf["final_discount_pct"] == 41.15

    # 4. Valid modified-and-approved workflow can sync to Mock POS
    pos_resp = client.post(f"/pricing/workflows/{wf['id']}/pos-sync")
    assert pos_resp.status_code == 200
    assert pos_resp.json()["workflow"]["pos_synced"] is True

    # 5. Standard APPROVE workflow remains preserved
    wf_app = client.post("/pricing/analyze", json={"barcode": "5401268881786"}).json()
    app_resp = client.post(
        f"/pricing/workflows/{wf_app['id']}/decision",
        json={"decision": "APPROVE", "manager_notes": "Approved as recommended"},
    )
    assert app_resp.status_code == 200
    assert app_resp.json()["status"] == "APPROVED"


def test_task_6b_pos_idempotency_finalized_guard_and_constraint_override(client, monkeypatch):
    """
    Phase 13 Task 6B regression tests:
    1. WorkflowAnalyzeRequest rejects blank barcode and mismatched manual_product.barcode (422).
    2. Finalized workflows reject subsequent decisions with HTTP 400.
    3. Duplicate POST /pos-sync is idempotent and handles IntegrityError race safely.
    4. APPROVE blocks failed constraints by default (400), allowing only explicit override + notes.
    """
    from sqlalchemy.exc import IntegrityError
    from backend.app.database import get_db
    from backend.app.models import MockPOSRecord, PricingWorkflow
    from backend.app.services.pos_integration import push_approved_price_to_pos

    monkeypatch.setattr(
        "backend.app.services.workflow.run_competitor_research_agent",
        lambda product: {
            "agent": "Competitor Research Agent",
            "transport": "mocked_mcp_test",
            "platforms_checked": ["Myntra"],
            "matches": [],
            "platform_statuses": [],
            "summary": "No live matches.",
        },
    )

    # 1. Blank barcode & mismatched manual_product.barcode -> HTTP 422
    assert client.post("/pricing/analyze", json={"barcode": "   "}).status_code == 422
    mismatch_resp = client.post(
        "/pricing/analyze",
        json={
            "barcode": "1112223334445",
            "manual_product": {
                "barcode": "9998887776665",
                "brand": "TestBrand",
                "product_name": "TestBrand Shirt",
                "category": "Shirts",
                "gender_segment": "Men",
                "colour": "Blue",
                "mrp": 1999,
                "purchase_cost": 1000,
            },
        },
    )
    assert mismatch_resp.status_code == 422

    # 2. Finalized workflow rejects subsequent manager decision (400)
    wf_ok = client.post("/pricing/analyze", json={"barcode": "5401268881786"}).json()
    assert wf_ok["status"] == "PENDING_APPROVAL"
    first_dec = client.post(
        f"/pricing/workflows/{wf_ok['id']}/decision",
        json={"decision": "APPROVE", "manager_notes": "Approved cleanly"},
    )
    assert first_dec.status_code == 200
    second_dec = client.post(
        f"/pricing/workflows/{wf_ok['id']}/decision",
        json={"decision": "REJECT", "manager_notes": "Should be rejected"},
    )
    assert second_dec.status_code == 400
    assert "already finalized" in second_dec.json()["detail"]

    # 3. Duplicate POS sync idempotency
    pos_1 = client.post(f"/pricing/workflows/{wf_ok['id']}/pos-sync")
    pos_2 = client.post(f"/pricing/workflows/{wf_ok['id']}/pos-sync")
    assert pos_1.status_code == 200
    assert pos_2.status_code == 200
    assert pos_1.json()["pos_record"]["pos_reference_id"] == pos_2.json()["pos_record"]["pos_reference_id"]
    records = client.get("/pricing/pos-records").json()
    wf_records = [r for r in records if r["workflow_id"] == wf_ok["id"]]
    assert len(wf_records) == 1

    # 3b. Direct IntegrityError race-recovery test in push_approved_price_to_pos()
    db_gen = app.dependency_overrides[get_db]()
    db = next(db_gen)
    try:
        wf_row = db.query(PricingWorkflow).filter(PricingWorkflow.id == wf_ok["id"]).first()
        wf_row.pos_synced = False
        wf_row.pos_reference_id = ""
        db.commit()

        # Simulate concurrent race: first .first() misses, commit() raises IntegrityError,
        # then post-rollback lookup finds the committed MockPOSRecord.
        orig_commit = db.commit
        commit_calls = {"count": 0}
        orig_query = db.query
        query_calls = {"count": 0}

        class _MissFirstQuery:
            def __init__(self, real_q):
                self._real_q = real_q

            def filter(self, *args, **kwargs):
                return self

            def first(self):
                query_calls["count"] += 1
                if query_calls["count"] == 1:
                    return None
                return orig_query(MockPOSRecord).filter(MockPOSRecord.workflow_id == wf_ok["id"]).first()

        def fake_query(model):
            if model is MockPOSRecord:
                return _MissFirstQuery(orig_query(model))
            return orig_query(model)

        def fake_commit():
            commit_calls["count"] += 1
            if commit_calls["count"] == 1:
                raise IntegrityError("INSERT", {}, Exception("UNIQUE constraint failed"))
            return orig_commit()

        monkeypatch.setattr(db, "query", fake_query)
        monkeypatch.setattr(db, "commit", fake_commit)
        recovered = push_approved_price_to_pos(db, wf_row)
        assert recovered.pos_reference_id == pos_1.json()["pos_record"]["pos_reference_id"]
        assert wf_row.pos_synced is True
    finally:
        db.close()

    # 4. Option B: constraints_passed == False requires override_constraints=True + non-empty manager_notes
    wf_tight = client.post(
        "/pricing/analyze",
        json={
            "barcode": "9991112223334",
            "manual_product": {
                "barcode": "9991112223334",
                "brand": "TightCost",
                "product_name": "TightCost Cotton Shirt",
                "category": "Shirts",
                "gender_segment": "Men",
                "colour": "White",
                "mrp": 1000,
                "purchase_cost": 900,
            },
        },
    ).json()
    assert wf_tight["analysis"]["constraints"]["constraints_passed"] is False

    # Blind APPROVE -> blocked (400)
    blind_app = client.post(
        f"/pricing/workflows/{wf_tight['id']}/decision",
        json={"decision": "APPROVE", "manager_notes": ""},
    )
    assert blind_app.status_code == 400

    # override_constraints=True without manager_notes -> blocked (400)
    no_notes_app = client.post(
        f"/pricing/workflows/{wf_tight['id']}/decision",
        json={"decision": "APPROVE", "override_constraints": True, "manager_notes": "   "},
    )
    assert no_notes_app.status_code == 400

    # Explicit override + manager justification note -> allowed (200)
    override_app = client.post(
        f"/pricing/workflows/{wf_tight['id']}/decision",
        json={
            "decision": "APPROVE",
            "override_constraints": True,
            "manager_notes": "Clearance SKU approved below 15% margin floor",
        },
    )
    assert override_app.status_code == 200
    assert override_app.json()["status"] == "APPROVED"
    assert override_app.json()["manager_notes"] == "Clearance SKU approved below 15% margin floor"


def test_matching_indigo_denim_and_conflict_detection():
    """
    Phase 1 matching improvements:
    - Whole-word token matching (no 'men' inside 'women')
    - Distinctive attributes required (category-only 'shirt' cannot match denim shirt)
    - Colour and gender conflict rejection + sensible shade equivalents
    - Clean search query construction without duplicate singular/plural category words
    """
    # Query builder must not append 'Shirts' when 'Shirt' is already in product_name
    query = build_search_query(
        product_name="Levi's Indigo Denim Shirt",
        brand="Levi's",
        category="Shirts",
        gender="Men",
        colour="Indigo",
    )
    assert query == "Levi's Indigo Denim Shirt Men"

    candidates = [
        # Valid exact Indigo Denim Shirt
        {
            "competitor_name": "Myntra",
            "product_name": "Levi's Men Indigo Denim Casual Shirt",
            "brand": "Levi's",
            "selling_price": "₹2,199",
            "product_url": "https://www.myntra.com/shirts/levis/exact-indigo-denim",
        },
        # Valid shade equivalent (Blue Denim Shirt)
        {
            "competitor_name": "AJIO",
            "product_name": "Levi's Men Blue Denim Shirt",
            "brand": "Levi's",
            "selling_price": "₹2,099",
            "product_url": "https://www.ajio.com/p/levis-blue-denim",
        },
        # Ordinary Levi's cotton shirt without denim attribute -> MUST REJECT
        {
            "competitor_name": "Flipkart",
            "product_name": "Levi's Men Cotton Casual Shirt",
            "brand": "Levi's",
            "selling_price": "₹1,099",
            "product_url": "https://www.flipkart.com/p/levis-cotton-shirt",
        },
        # Wrong colour (white / black instead of indigo) -> MUST REJECT
        {
            "competitor_name": "Myntra",
            "product_name": "Levi's Men White Denim Shirt",
            "brand": "Levi's",
            "selling_price": "₹1,799",
            "product_url": "https://www.myntra.com/shirts/levis/white-denim",
        },
        {
            "competitor_name": "Amazon India",
            "product_name": "Levi's Men Black Denim Shirt",
            "brand": "Levi's",
            "selling_price": "₹1,699",
            "product_url": "https://www.amazon.in/dp/levis-black-denim",
        },
        # Women's shirt for men's search -> MUST REJECT (no 'men' inside 'women')
        {
            "competitor_name": "Myntra",
            "product_name": "Levi's Women Indigo Denim Shirt",
            "brand": "Levi's",
            "selling_price": "₹1,999",
            "product_url": "https://www.myntra.com/shirts/levis/women-indigo",
        },
        # Correct brand & attributes, wrong product type (Jeans instead of Shirt) -> MUST REJECT
        {
            "competitor_name": "Flipkart",
            "product_name": "Levi's Men Indigo Denim Jeans",
            "brand": "Levi's",
            "selling_price": "₹2,399",
            "product_url": "https://www.flipkart.com/p/levis-indigo-jeans",
        },
    ]

    matches = filter_and_rank_matches(
        candidates,
        target_product_name="Levi's Indigo Denim Shirt",
        target_brand="Levi's",
        target_category="Shirts",
        target_gender="Men",
        target_colour="Indigo",
    )

    urls = {m["product_url"] for m in matches}
    assert urls == {
        "https://www.myntra.com/shirts/levis/exact-indigo-denim",
        "https://www.ajio.com/p/levis-blue-denim",
    }
    assert matches[0]["product_url"] == "https://www.myntra.com/shirts/levis/exact-indigo-denim"
    assert matches[0]["relevance_score"] >= MIN_RELEVANCE_SCORE

    # Men's shirt for a women's search -> MUST REJECT
    ok_women, _ = score_match(
        candidate_name="Allen Solly Men White Formal Top",
        candidate_brand="Allen Solly",
        target_product_name="Allen Solly White Formal Top",
        target_brand="Allen Solly",
        target_category="Tops",
        target_gender="Women",
        target_colour="White",
    )
    assert ok_women is False

    # Valid white slim-fit shirt matching white slim-fit search
    white_matches = filter_and_rank_matches(
        [
            {
                "competitor_name": "Myntra",
                "product_name": "Levi's Men White Solid Slim Fit Shirt",
                "brand": "Levi's",
                "selling_price": "₹1,849",
                "product_url": "https://www.myntra.com/shirts/levis/white-slim",
            },
            {
                "competitor_name": "Myntra",
                "product_name": "Levi's Men Shirt",  # category-only match -> MUST REJECT
                "brand": "Levi's",
                "selling_price": "₹999",
                "product_url": "https://www.myntra.com/shirts/levis/generic",
            },
        ],
        target_product_name="Levi's White Solid Slim Fit Shirt",
        target_brand="Levi's",
        target_category="Shirts",
        target_gender="Men",
        target_colour="White",
    )
    assert len(white_matches) == 1
    assert white_matches[0]["product_url"] == "https://www.myntra.com/shirts/levis/white-slim"

    # Empty and low-relevance / missing-price candidates return []
    assert filter_and_rank_matches([], "Levi's Indigo Denim Shirt", "Levi's") == []
    low_rel = filter_and_rank_matches(
        [
            {
                "competitor_name": "Myntra",
                "product_name": "Levi's Classic Shirt",
                "brand": "Levi's",
                "selling_price": "₹1,299",
                "product_url": "https://www.myntra.com/shirts/levis/low",
            },
            {
                "competitor_name": "Myntra",
                "product_name": "Levi's Indigo Denim Shirt",
                "brand": "Levi's",
                "selling_price": None,
                "product_url": "https://www.myntra.com/shirts/levis/no-price",
            },
        ],
        target_product_name="Levi's Indigo Denim Shirt",
        target_brand="Levi's",
        target_category="Shirts",
        target_gender="Men",
        target_colour="Indigo",
    )
    assert low_rel == []


def test_matching_missing_candidate_metadata_phase_1_1():
    """
    Phase 1.1: Missing gender/colour in candidate title is treated as unknown,
    not a conflict, while explicit conflicts and missing mandatory attributes still fail.
    """
    target_kwargs = dict(
        target_product_name="Levi's Indigo Denim Shirt",
        target_brand="Levi's",
        target_category="Shirts",
        target_gender="Men",
        target_colour="Indigo",
    )

    # 1. Legitimate short-titled candidate missing both gender and colour -> ACCEPTED
    ok_short, score_short = score_match(
        candidate_name="Levi's Denim Shirt",
        candidate_brand="Levi's",
        **target_kwargs,
    )
    assert ok_short is True
    assert score_short >= MIN_RELEVANCE_SCORE

    # Explicit metadata matches still rank above partial/unknown metadata
    ok_exact, score_exact = score_match(
        candidate_name="Levi's Men's Indigo Denim Shirt",
        candidate_brand="Levi's",
        **target_kwargs,
    )
    assert ok_exact is True
    assert score_exact > score_short

    # 2. Explicit gender conflict with missing colour -> REJECTED
    ok_women, _ = score_match(
        candidate_name="Levi's Women's Denim Shirt",
        candidate_brand="Levi's",
        **target_kwargs,
    )
    assert ok_women is False

    # 3. Explicit colour conflict with missing gender -> REJECTED
    ok_white, _ = score_match(
        candidate_name="Levi's White Denim Shirt",
        candidate_brand="Levi's",
        **target_kwargs,
    )
    assert ok_white is False

    # 4. Missing mandatory denim attribute -> REJECTED
    ok_cotton, _ = score_match(
        candidate_name="Levi's Cotton Shirt",
        candidate_brand="Levi's",
        **target_kwargs,
    )
    assert ok_cotton is False

    # 5. Category-only / generic brand+category match must never pass
    ok_generic, _ = score_match(
        candidate_name="Levi's Shirt",
        candidate_brand="Levi's",
        **target_kwargs,
    )
    assert ok_generic is False

    ok_colour_only_generic, _ = score_match(
        candidate_name="Levi's Shirt",
        candidate_brand="Levi's",
        target_product_name="Levi's White Shirt",
        target_brand="Levi's",
        target_category="Shirts",
        target_gender="Men",
        target_colour="White",
    )
    assert ok_colour_only_generic is False
















def test_recommendation_agent_provider_priority_and_fallback(monkeypatch, caplog):
    """
    Verify strict recommendation provider priority:
    1. Groq primary (llama-3.3-70b-versatile)
    2. Groq alternate (llama-3.1-8b-instant)
    3. Gemini primary (gemini-2.0-flash)
    4. Gemini alternate (gemini-2.0-flash-lite)
    5. deterministic_fallback
    Also verifies Python numbers remain unchanged and API keys are never logged/exposed.
    """
    import logging
    import requests as req_lib
    from backend.app.config import settings

    product = {
        "product_name": "Levi's White Solid Slim Fit Shirt",
        "brand": "Levi's",
        "mrp": 2199.0,
        "purchase_cost": 1209.0,
    }
    analysis = analyze_pricing(
        product,
        [{"competitor_name": "Myntra", "selling_price": 1899.0}],
    )

    class FakeResp:
        def __init__(self, ok=True, status_code=200, payload=None):
            self.ok = ok
            self.status_code = status_code
            self._payload = payload or {}

        def json(self):
            return self._payload

    monkeypatch.setattr(settings, "GROQ_API_KEY", "secret-groq-primary")
    monkeypatch.setattr(settings, "GROQ_API_KEY_ALT", "secret-groq-alt")
    monkeypatch.setattr(settings, "GEMINI_API_KEY", "secret-gemini-primary")
    monkeypatch.setattr(settings, "GEMINI_API_KEY_ALT", "secret-gemini-alt")
    monkeypatch.setattr(settings, "LLM_MODEL", "llama-3.3-70b-versatile")
    monkeypatch.setattr(settings, "GROQ_MODEL", "llama-3.3-70b-versatile")
    monkeypatch.setattr(settings, "GROQ_MODEL_ALT", "llama-3.1-8b-instant")
    monkeypatch.setattr(settings, "GEMINI_MODEL", "gemini-2.0-flash")
    monkeypatch.setattr(settings, "GEMINI_MODEL_ALT", "gemini-2.0-flash-lite")

    # 1. Groq primary succeeds
    calls = []

    def post_groq_primary(url, headers=None, json=None, timeout=None):
        calls.append((url, (json or {}).get("model")))
        return FakeResp(True, 200, {"choices": [{"message": {"content": "Groq primary explanation."}}]})

    monkeypatch.setattr("backend.app.services.recommendation_agent.requests.post", post_groq_primary)
    r1 = run_pricing_recommendation_agent(product, {"summary": "Found 1 match."}, analysis)
    assert calls == [("https://api.groq.com/openai/v1/chat/completions", "llama-3.3-70b-versatile")]
    assert r1["ai_mode"] == "groq"
    assert r1["provider"] == "groq"
    assert r1["model_used"] == "llama-3.3-70b-versatile"
    assert r1["recommended_selling_price"] == analysis["selling_price"]

    # 2. Groq primary fails (HTTP 429) -> Groq alternate succeeds
    calls.clear()

    def post_groq_alt(url, headers=None, json=None, timeout=None):
        model = (json or {}).get("model")
        calls.append((url, model))
        if model == "llama-3.3-70b-versatile":
            return FakeResp(False, 429)
        return FakeResp(True, 200, {"choices": [{"message": {"content": "Groq alt explanation."}}]})

    monkeypatch.setattr("backend.app.services.recommendation_agent.requests.post", post_groq_alt)
    r2 = run_pricing_recommendation_agent(product, {"summary": "Found 1 match."}, analysis)
    assert [m for _, m in calls] == ["llama-3.3-70b-versatile", "llama-3.1-8b-instant"]
    assert r2["ai_mode"] == "groq_fallback"
    assert r2["provider"] == "groq"
    assert r2["model_used"] == "llama-3.1-8b-instant"

    # 3. Both Groq attempts fail -> Gemini primary succeeds
    calls.clear()

    def post_gemini_primary(url, headers=None, json=None, timeout=None):
        if "groq.com" in url:
            calls.append(("groq", (json or {}).get("model")))
            raise req_lib.Timeout("Groq timed out")
        calls.append(("gemini", url.split("/models/")[1].split(":")[0]))
        return FakeResp(True, 200, {"candidates": [{"content": {"parts": [{"text": "Gemini primary explanation."}]}}]})

    monkeypatch.setattr("backend.app.services.recommendation_agent.requests.post", post_gemini_primary)
    r3 = run_pricing_recommendation_agent(product, {"summary": "Found 1 match."}, analysis)
    assert calls == [
        ("groq", "llama-3.3-70b-versatile"),
        ("groq", "llama-3.1-8b-instant"),
        ("gemini", "gemini-2.0-flash"),
    ]
    assert r3["ai_mode"] == "gemini"
    assert r3["provider"] == "gemini"
    assert r3["model_used"] == "gemini-2.0-flash"

    # 4. Groq fails + Gemini primary fails -> Gemini alternate succeeds
    calls.clear()

    def post_gemini_alt(url, headers=None, json=None, timeout=None):
        if "groq.com" in url:
            return FakeResp(False, 503)
        if "gemini-2.0-flash:" in url:
            return FakeResp(False, 401)
        return FakeResp(True, 200, {"candidates": [{"content": {"parts": [{"text": "Gemini alt explanation."}]}}]})

    monkeypatch.setattr("backend.app.services.recommendation_agent.requests.post", post_gemini_alt)
    r4 = run_pricing_recommendation_agent(product, {"summary": "Found 1 match."}, analysis)
    assert r4["ai_mode"] == "gemini_fallback"
    assert r4["provider"] == "gemini"
    assert r4["model_used"] == "gemini-2.0-flash-lite"

    # 5. Total failure across all 4 attempts -> deterministic_fallback + no secret leakage
    def post_all_fail(url, headers=None, json=None, timeout=None):
        if "groq.com" in url and (json or {}).get("model") == "llama-3.3-70b-versatile":
            raise req_lib.Timeout("timed out")
        if "groq.com" in url:
            return FakeResp(True, 200, {"unexpected": "schema"})
        if "gemini-2.0-flash:" in url:
            raise req_lib.ConnectionError(f"Connection failed for {url}")
        return FakeResp(False, 500)

    monkeypatch.setattr("backend.app.services.recommendation_agent.requests.post", post_all_fail)
    with caplog.at_level(logging.WARNING):
        r5 = run_pricing_recommendation_agent(product, {"summary": "Found 1 match."}, analysis)

    assert r5["ai_mode"] == "deterministic_fallback"
    assert r5["provider"] == "deterministic"
    assert r5["model_used"] == "python_template"
    assert r5["recommended_selling_price"] == analysis["selling_price"]
    assert r5["expected_profit"] == analysis["profit"]
    assert r5["expected_margin_pct"] == analysis["profit_margin_pct"]
    assert r5["suggested_discount_pct"] == analysis["discount_pct"]
    assert [a["status"] for a in r5["provider_attempts"]] == [
        "timeout",
        "malformed_response",
        "request_error",
        "http_500",
    ]

    # Ensure zero API key secrets appear in logs or metadata
    combined_text = caplog.text + str(r5)
    for secret in (
        "secret-groq-primary",
        "secret-groq-alt",
        "secret-gemini-primary",
        "secret-gemini-alt",
    ):
        assert secret not in combined_text










def test_compare_existing_pricing_and_ai_recommendation(client, monkeypatch):
    """
    Verify /pricing/compare enrichment:
    1. Existing selling price (or None when unsynced), MRP, and purchase cost.
    2. Competitor lowest / average / highest price summary.
    3. Deterministic Python calculations + Groq primary -> Gemini fallback explanation.
    4. Insufficient pricing data when purchase_cost is missing (no fabricated values, no LLM call).
    5. Partial recommendation when purchase_cost is present without MRP (discount stays None).
    6. Zero PricingWorkflow / ManualProduct mutations during Quick Compare.
    """
    from backend.app.config import settings
    from backend.app.models import ManualProduct, MockPOSRecord, PricingWorkflow
    from backend.app.database import get_db

    # Ensure temporary test DB starts empty
    db_gen = app.dependency_overrides[get_db]()
    db = next(db_gen)
    wf_before = db.query(PricingWorkflow).count()
    man_before = db.query(ManualProduct).count()

    def fake_agent(product, include_all_retailers=False):
        return {
            "agent": "Competitor Research Agent",
            "transport": "mcp_direct_test",
            "retrieved_at": "2026-12-18T12:00:00+00:00",
            "platforms_checked": [
                "Amazon India", "Flipkart", "Myntra", "AJIO",
                "Tata CLiQ", "Nykaa Fashion", "Reliance Trends",
            ],
            "matches": [
                {
                    "competitor_name": "Myntra",
                    "product_name": product.get("product_name") or "Shirt",
                    "brand": product.get("brand") or "",
                    "selling_price": 1849.0,
                    "product_url": "https://www.myntra.com/p/1",
                    "relevance_score": 0.91,
                },
                {
                    "competitor_name": "Flipkart",
                    "product_name": product.get("product_name") or "Shirt",
                    "brand": product.get("brand") or "",
                    "selling_price": 1949.0,
                    "product_url": "https://www.flipkart.com/p/2",
                    "relevance_score": 0.89,
                },
            ],
            "comparison_items": [
                {
                    "website_name": "Myntra",
                    "product_name": product.get("product_name") or "Shirt",
                    "brand": product.get("brand") or "",
                    "image_url": "",
                    "product_url": "https://www.myntra.com/p/1",
                    "selling_price": 1849.0,
                    "mrp": 2199.0,
                    "discount_pct": 15.92,
                    "availability": "In Stock",
                    "relevance_score": 0.91,
                    "match_verification": "attribute_match",
                    "verified_gtin": None,
                    "retrieved_at": "2026-12-18T12:00:00+00:00",
                    "search_status": "ok",
                },
                {
                    "website_name": "Flipkart",
                    "product_name": product.get("product_name") or "Shirt",
                    "brand": product.get("brand") or "",
                    "image_url": "",
                    "product_url": "https://www.flipkart.com/p/2",
                    "selling_price": 1949.0,
                    "mrp": None,
                    "discount_pct": None,
                    "availability": "In Stock",
                    "relevance_score": 0.89,
                    "match_verification": "attribute_match",
                    "verified_gtin": None,
                    "retrieved_at": "2026-12-18T12:00:00+00:00",
                    "search_status": "ok",
                },
            ],
            "platform_statuses": [],
            "summary": "Found 2 matches.",
        }

    monkeypatch.setattr("backend.app.routes.pricing.run_competitor_research_agent", fake_agent)

    # Configure Groq primary -> Gemini fallback
    monkeypatch.setattr(settings, "GROQ_API_KEY", "test-groq")
    monkeypatch.setattr(settings, "GEMINI_API_KEY", "test-gemini")
    monkeypatch.setattr(settings, "GROQ_MODEL", "llama-3.3-70b-versatile")
    monkeypatch.setattr(settings, "GROQ_MODEL_ALT", "llama-3.1-8b-instant")
    monkeypatch.setattr(settings, "GEMINI_MODEL", "gemini-2.0-flash")

    class FakeLLMResp:
        def __init__(self, ok=True, status_code=200, payload=None):
            self.ok = ok
            self.status_code = status_code
            self._payload = payload or {}

        def json(self):
            return self._payload

    llm_calls = []

    def fake_llm_post(url, headers=None, json=None, timeout=None):
        llm_calls.append(url)
        if "groq.com" in url:
            return FakeLLMResp(False, 503)  # force Gemini fallback
        return FakeLLMResp(
            True,
            200,
            {"candidates": [{"content": {"parts": [{"text": "Gemini recommendation summary."}]}}]},
        )

    monkeypatch.setattr("backend.app.services.recommendation_agent.requests.post", fake_llm_post)

    # 1. CSV product without prior POS sync -> existing_selling_price is None + full Python/AI rec
    r1 = client.post("/pricing/compare", json={"barcode": "5401268881786"})
    assert r1.status_code == 200
    d1 = r1.json()
    assert d1["existing_product_pricing"]["existing_selling_price"] is None
    assert d1["existing_product_pricing"]["mrp"] == 2199.0
    assert d1["existing_product_pricing"]["purchase_cost"] == 1209.0
    assert d1["competitor_price_summary"] == {
        "competitor_count": 2,
        "lowest_price": 1849.0,
        "average_price": 1899.0,
        "highest_price": 1949.0,
    }
    rec1 = d1["ai_recommendation"]
    assert rec1["status"] == "ready"
    assert rec1["provider"] == "gemini"
    assert rec1["ai_mode"] == "gemini"
    assert rec1["recommended_selling_price"] == 1861.02
    assert rec1["min_valid_selling_price"] == 1422.35
    assert rec1["expected_profit"] == 652.02
    assert rec1["expected_margin_pct"] == 35.04
    assert rec1["recommended_discount_pct"] == 15.37
    assert rec1["reason"] == "Gemini recommendation summary."

    # 2. When MockPOSRecord exists in DB for barcode -> existing_selling_price surfaces honestly
    db.add(
        MockPOSRecord(
            workflow_id=999,
            barcode="5401268881786",
            product_name="Levi's White Solid Slim Fit Shirt",
            approved_selling_price=1999.0,
            mrp=2199.0,
            discount_pct=9.1,
            pos_reference_id="MOCK-POS-0999",
        )
    )
    db.commit()
    r1b = client.post("/pricing/compare", json={"barcode": "5401268881786"})
    assert r1b.status_code == 200
    assert r1b.json()["existing_product_pricing"]["existing_selling_price"] == 1999.0
    assert r1b.json()["existing_product_pricing"]["existing_selling_price_source"] == "pos_record"

    # 3. Missing purchase cost -> still returns competitor summary, refuses profit calc & skips LLM
    llm_calls.clear()
    monkeypatch.setattr(
        "backend.app.routes.pricing.lookup_product_by_barcode",
        lambda db_s, barcode, try_external=True: {
            "found": False,
            "external_lookup": {"found": False, "provider": None, "provider_attempts": []},
        },
    )
    r2 = client.post(
        "/pricing/compare",
        json={
            "barcode": "9990001112223",
            "product": {"product_name": "U.S. Polo Assn. Navy Polo T-Shirt", "mrp": 1999.0},
        },
    )
    assert r2.status_code == 200
    d2 = r2.json()
    assert llm_calls == []  # LLM never called to invent missing financial numbers
    assert d2["competitor_price_summary"]["average_price"] == 1899.0
    assert d2["ai_recommendation"]["status"] == "insufficient_data"
    assert d2["ai_recommendation"]["missing_fields"] == ["purchase_cost"]
    assert d2["ai_recommendation"]["recommended_selling_price"] is None
    assert d2["ai_recommendation"]["expected_profit"] is None
    assert d2["ai_recommendation"]["min_valid_selling_price"] is None

    # 4. Purchase cost present without MRP -> partial recommendation without inventing MRP or discount
    r3 = client.post(
        "/pricing/compare",
        json={
            "barcode": "9990001112223",
            "product": {
                "product_name": "U.S. Polo Assn. Navy Polo T-Shirt",
                "purchase_cost": 1000.0,
            },
        },
    )
    assert r3.status_code == 200
    d3 = r3.json()
    rec3 = d3["ai_recommendation"]
    assert rec3["status"] == "partial_missing_mrp"
    assert rec3["missing_fields"] == ["mrp"]
    assert rec3["min_valid_selling_price"] == 1176.47
    assert rec3["recommended_selling_price"] == 1861.02
    assert rec3["recommended_discount_pct"] is None
    assert rec3["expected_profit"] == 861.02
    assert rec3["expected_margin_pct"] == 46.27

    # Quick Compare must not create workflows or save manual products
    assert db.query(PricingWorkflow).count() == wf_before
    assert db.query(ManualProduct).count() == man_before
    try:
        next(db_gen)
    except StopIteration:
        pass






def test_universal_discovery_endpoint_and_pricing_handoff(client, monkeypatch):
    """
    Verify ONE universal search-engine discovery workflow via `/pricing/discover`:
    1. Reports api_key_required cleanly when Google Search API credentials are absent.
    2. Runs Google discovery -> webpage extraction -> strict GTIN verification ->
       duplicate storefront collapsing -> Python pricing engine -> recommendation agent.
    3. Works for unknown barcodes without MRP/cost (reports insufficient_data cleanly).
    4. Remains completely independent of SQLite workflow creation (`POST /pricing/discover`).
    """
    import requests as req_lib
    from experiments.google_barcode_discovery import _ROBOTS_CACHE

    _ROBOTS_CACHE.clear()

    # Prevent real subprocess MCP call and ensure fallback runs inside the mocked test process
    async def fail_stdio(*a, **kw):
        raise RuntimeError("offline_unit_test_fallback")

    monkeypatch.setattr(
        "backend.app.services.competitor_agent._invoke_mcp_tool_stdio",
        fail_stdio,
    )
    # Force deterministic offline external barcode lookup
    monkeypatch.setattr(
        "backend.app.services.product_lookup.lookup_external_barcode",
        lambda barcode: {
            "found": False,
            "provider": "none",
            "provider_attempts": [],
            "prefill": {},
            "message": "Offline test external skip",
        },
    )

    # 1. Missing Google Search API key -> clean api_key_required without fake prices
    no_key_resp = client.post("/pricing/discover", json={"barcode": "5401268881786"})
    assert no_key_resp.status_code == 200
    no_key_data = no_key_resp.json()
    assert no_key_data["discovery_mode"] == "universal"
    assert no_key_data["search_stage"]["status"] == "api_key_required"
    assert no_key_data["fake_prices_generated"] is False
    assert no_key_data["matches"] == []

    # 2. Mock Serper response + retailer HTML pages for barcode 5401268881786
    monkeypatch.setenv("SERPER_API_KEY", "unit-serper-secret")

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

    def fake_post(url, headers=None, json=None, timeout=None):
        assert "google.serper.dev" in url
        return FakeResp(
            200,
            {
                "organic": [
                    {
                        "position": 1,
                        "link": "https://www.pantaloons.com/p/levis-white-shirt",
                        "title": "Pantaloons - White Solid Shirt",
                        "snippet": "5401268881786 Rs. 2050",
                    },
                    {
                        "position": 2,
                        "link": "https://inorbitonline.com/malad/levis-white-shirt",
                        "title": "Inorbit Online Malad - White Solid Shirt",
                        "snippet": "5401268881786 Rs. 2099",
                    },
                    {
                        "position": 3,
                        "link": "https://inorbitonline.com/vashi/levis-white-shirt",
                        "title": "Inorbit Online Vashi - White Solid Shirt",
                        "snippet": "5401268881786 Rs. 2099",
                    },
                    {
                        "position": 4,
                        "link": "https://inorbitonline.com/hyderabad/levis-white-shirt",
                        "title": "Inorbit Online Hyderabad - White Solid Shirt",
                        "snippet": "5401268881786 Rs. 2099",
                    },
                    {
                        "position": 5,
                        "link": "https://www.blockedstore.in/p/shirt",
                        "title": "Blocked Store Shirt",
                        "snippet": "5401268881786",
                    },
                ]
            },
        )

    pant_html = """
    <html><body><script type="application/ld+json">
    {
      "@type": "Product",
      "name": "Levi's Men Solid Full Sleeves Casual Shirt",
      "brand": "Levi's",
      "gtin13": "5401268881786",
      "offers": {"@type": "Offer", "price": 2050, "highPrice": 2199, "availability": "https://schema.org/InStock"}
    }
    </script></body></html>
    """
    inorbit_html = """
    <html><head>
      <meta property="og:title" content="Levi's White Solid Shirt" />
      <meta property="product:brand" content="Levi's" />
      <meta property="product:price:amount" content="2099" />
    </head><body></body></html>
    """

    def fake_get(url, headers=None, timeout=None):
        if url.endswith("/robots.txt"):
            return FakeResp(404, text="Not found")
        if "pantaloons.com" in url:
            return FakeResp(200, text=pant_html)
        if "inorbitonline.com" in url:
            return FakeResp(200, text=inorbit_html)
        if "blockedstore.in" in url:
            return FakeResp(403, text="Access Denied")
        raise AssertionError(f"Unexpected GET URL: {url}")

    monkeypatch.setattr(req_lib, "post", fake_post)
    monkeypatch.setattr(req_lib, "get", fake_get)

    disc_resp = client.post("/pricing/discover", json={"barcode": "5401268881786"})
    assert disc_resp.status_code == 200
    data = disc_resp.json()

    assert data["discovery_mode"] == "universal"
    assert data["search_stage"]["status"] == "ok"
    assert data["discovery_summary"]["total_visited"] == 5
    assert data["discovery_summary"]["duplicates_collapsed"] == 2
    assert data["discovery_summary"]["unique_listings"] == 3
    assert data["discovery_summary"]["exact_barcode_matches"] == 1
    assert data["discovery_summary"]["unverified_candidates"] == 1
    assert data["discovery_summary"]["blocked_pages"] == 1

    # Page-verified Pantaloons (₹2050) + Google-snippet GTIN Inorbit (₹2099) feed Python pricing
    assert data["competitor_price_summary"]["competitor_count"] == 2
    assert data["competitor_price_summary"]["average_price"] == 2074.5
    assert data["ai_recommendation"]["status"] == "ready"
    assert data["ai_recommendation"]["recommended_selling_price"] == 2033.01
    assert data["ai_recommendation"]["expected_profit"] == 824.01
    by_site = {m["competitor_name"]: m for m in data["matches"]}
    assert by_site["Pantaloons"]["match_verification"] == "exact_gtin"
    assert by_site["Inorbitonline"]["match_verification"] == "google_snippet_gtin"
    assert client.get("/pricing/workflows").json() == []

    # 3. Unknown barcode without MRP/cost still displays discovered websites cleanly
    _ROBOTS_CACHE.clear()
    unk_resp = client.post("/pricing/compare", json={"barcode": "9990001112223", "discovery_mode": "universal"})
    assert unk_resp.status_code == 200
    unk_data = unk_resp.json()
    assert len(unk_data["discovered_results"]) == 3
    assert unk_data["ai_recommendation"]["status"] == "insufficient_data"


def test_universal_langgraph_hitl_and_pos_workflow(client, monkeypatch):
    """
    Verify running the full persisted LangGraph -> Manager Approval -> Mock POS workflow
    using discovery_mode='universal'.
    """
    monkeypatch.setattr(
        "backend.app.services.competitor_agent.run_universal_competitor_discovery",
        lambda barcode, provider=None, max_results=10: {
            "agent": "Universal Search Engine Discovery Agent",
            "discovery_mode": "universal",
            "query": {"barcode": barcode},
            "retrieved_at": "2026-12-18T12:00:00+00:00",
            "search_stage": {
                "provider": "serper",
                "status": "ok",
                "message": "Retrieved 2 URLs.",
                "raw_result_count": 2,
                "retailer_urls_considered": 2,
            },
            "discovery_summary": {
                "total_visited": 2,
                "unique_listings": 2,
                "duplicates_collapsed": 0,
                "exact_barcode_matches": 1,
                "unverified_candidates": 1,
                "barcode_mismatches": 0,
                "blocked_pages": 0,
                "extraction_failures": 0,
            },
            "platforms_checked": ["Pantaloons", "Inorbitonline"],
            "matches": [
                {
                    "competitor_name": "Pantaloons",
                    "product_name": "Levi's Men Solid Full Sleeves Casual Shirt",
                    "brand": "Levi's",
                    "selling_price": 2050.0,
                    "mrp": 2199.0,
                    "product_url": "https://www.pantaloons.com/p/levis-white-shirt",
                    "availability": "In Stock",
                    "relevance_score": 1.0,
                    "match_verification": "exact_gtin",
                    "verified_gtin": "05401268881786",
                    "retrieved_at": "2026-12-18T12:00:00+00:00",
                    "search_status": "ok",
                }
            ],
            "comparison_items": [],
            "discovered_results": [],
            "all_discovered_results": [],
            "platform_statuses": [],
            "summary": "Universal Google Discovery found 1 exact GTIN match.",
            "fake_prices_generated": False,
        },
    )

    async def fail_stdio(*a, **kw):
        raise RuntimeError("offline_unit_test_fallback")

    monkeypatch.setattr(
        "backend.app.services.competitor_agent._invoke_mcp_tool_stdio",
        fail_stdio,
    )

    analyze_resp = client.post(
        "/pricing/analyze",
        json={"barcode": "5401268881786", "discovery_mode": "universal"},
    )
    assert analyze_resp.status_code == 200
    wf = analyze_resp.json()
    assert wf["status"] == "PENDING_APPROVAL"
    assert wf["competitor_data"]["discovery_mode"] == "universal"
    assert wf["analysis"]["average_competitor_price"] == 2050.0
    assert wf["recommended_price"] == 2009.0

    decision_resp = client.post(
        f"/pricing/workflows/{wf['id']}/decision",
        json={"decision": "APPROVE", "manager_notes": "Universal discovery verified"},
    )
    assert decision_resp.status_code == 200
    assert decision_resp.json()["status"] == "APPROVED"

    pos_resp = client.post(f"/pricing/workflows/{wf['id']}/pos-sync")
    assert pos_resp.status_code == 200
    assert pos_resp.json()["workflow"]["pos_synced"] is True
    assert pos_resp.json()["pos_record"]["approved_selling_price"] == 2009.0


