import json
from datetime import datetime, timezone

from backend.app.database import CsvSession
from backend.app.models import MockPOSRecord, PricingWorkflow


def push_approved_price_to_pos(db: CsvSession, workflow: PricingWorkflow) -> MockPOSRecord:
    """Write an approved workflow's POS sync result to pos_sync_logs.csv."""
    if workflow.status not in ("APPROVED", "MODIFIED_AND_APPROVED"):
        raise ValueError(
            f"Only approved prices can proceed to POS integration. Current status: {workflow.status}"
        )

    existing = (
        db.query(MockPOSRecord)
        .filter(MockPOSRecord.workflow_id == workflow.id)
        .first()
    )
    if existing:
        workflow.pos_synced = True
        workflow.pos_reference_id = existing.pos_reference_id
        db.commit()
        return existing

    product = json.loads(workflow.product_json or "{}")
    analysis = json.loads(workflow.analysis_json or "{}")
    pos_ref = f"MOCK-POS-{workflow.id:04d}"
    record = MockPOSRecord(
        workflow_id=workflow.id,
        barcode=workflow.barcode,
        product_name=product.get("product_name", "Unknown Product"),
        approved_selling_price=workflow.final_selling_price,
        mrp=float(analysis.get("mrp", 0) or 0),
        discount_pct=workflow.final_discount_pct,
        pos_reference_id=pos_ref,
        sync_status="SYNCED_MOCK",
        integration_mode="MOCK_POS_DEMO",
        note=(
            "Mock POS integration for demonstration. Real POS API is not connected; "
            "existing POS remains the system of record."
        ),
        synced_at=datetime.now(timezone.utc),
    )
    db.add(record)
    workflow.pos_synced = True
    workflow.pos_reference_id = pos_ref
    db.commit()
    return record
