"""CSV-backed persistence for workflows and POS sync records."""

import csv
import json
import os
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

from backend.app.models import CsvField, CsvModel, CsvOrder, MockPOSRecord, PricingWorkflow

DATA_DIR = Path(__file__).resolve().parents[1] / "data"
WORKFLOW_FILE = DATA_DIR / "workflow_history.csv"
DECISION_FILE = DATA_DIR / "manager_decisions.csv"
POS_FILE = DATA_DIR / "pos_sync_logs.csv"

TABLES = {
    PricingWorkflow: (WORKFLOW_FILE, PricingWorkflow._fields),
    MockPOSRecord: (POS_FILE, MockPOSRecord._fields),
}
INT_FIELDS = {"id", "workflow_id"}
FLOAT_FIELDS = {
    "recommended_price", "final_selling_price", "final_profit", "final_margin_pct",
    "final_discount_pct", "approved_selling_price", "mrp", "discount_pct",
}
BOOL_FIELDS = {"pos_synced"}
DATETIME_FIELDS = {"created_at", "updated_at", "synced_at"}


def _parse_value(name: str, value: str | None):
    if value is None or value == "":
        return False if name in BOOL_FIELDS else None
    if name in INT_FIELDS:
        return int(value)
    if name in FLOAT_FIELDS:
        return float(value)
    if name in BOOL_FIELDS:
        return value.strip().lower() in {"true", "1", "yes"}
    if name in DATETIME_FIELDS:
        try:
            return datetime.fromisoformat(value)
        except ValueError:
            return value
    return value


def _csv_value(value):
    if isinstance(value, datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return value.isoformat()
    if isinstance(value, bool):
        return "true" if value else "false"
    return "" if value is None else value


def _read_rows(path: Path, model: type[CsvModel]) -> list[CsvModel]:
    if not path.exists():
        return []
    with path.open("r", encoding="utf-8-sig", newline="") as file:
        return [
            model(**{name: _parse_value(name, row.get(name)) for name in model._fields})
            for row in csv.DictReader(file)
        ]


def _write_rows(path: Path, model: type[CsvModel], rows: list[CsvModel]):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=f".{path.stem}-", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as file:
            writer = csv.DictWriter(file, fieldnames=model._fields, extrasaction="ignore")
            writer.writeheader()
            for row in rows:
                writer.writerow({name: _csv_value(getattr(row, name)) for name in model._fields})
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


class CsvQuery:
    def __init__(self, session: "CsvSession", entities):
        self.session = session
        self.entities = entities
        first = entities[0]
        self.model = first if isinstance(first, type) else first.model
        self.conditions = []
        self.order = None
        self.row_limit = None

    def filter(self, *conditions):
        self.conditions.extend(conditions)
        return self

    def order_by(self, order):
        self.order = order
        return self

    def limit(self, amount: int):
        self.row_limit = amount
        return self

    def _rows(self):
        rows = list(self.session._rows[self.model])
        for condition in self.conditions:
            rows = [row for row in rows if condition(row)]
        if isinstance(self.order, CsvOrder):
            rows.sort(
                key=lambda row: getattr(row, self.order.field.name) or 0,
                reverse=self.order.reverse,
            )
        if self.row_limit is not None:
            rows = rows[:self.row_limit]
        return rows

    def all(self):
        rows = self._rows()
        if len(self.entities) == 1 and isinstance(self.entities[0], type):
            return rows
        fields = [entity for entity in self.entities if isinstance(entity, CsvField)]
        return [CsvRow(**{field.name: getattr(row, field.name) for field in fields}) for row in rows]

    def first(self):
        rows = self.all()
        return rows[0] if rows else None

    def count(self):
        return len(self._rows())


class CsvRow(SimpleNamespace):
    def __iter__(self):
        return iter(self.__dict__.values())


class CsvSession:
    """Small session interface used by existing route logic, backed only by CSV files."""

    def __init__(self):
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        self._rows = {model: _read_rows(path, model) for model, (path, _) in TABLES.items()}
        self._original_status = {
            row.id: row.status for row in self._rows[PricingWorkflow] if row.id is not None
        }

    def query(self, *entities):
        return CsvQuery(self, entities)

    def add(self, row: CsvModel):
        model = type(row)
        if model not in self._rows:
            raise TypeError(f"Unsupported CSV model: {model.__name__}")
        if row.id is None:
            row.id = max((item.id or 0 for item in self._rows[model]), default=0) + 1
        now = datetime.now(timezone.utc)
        if isinstance(row, PricingWorkflow):
            row.created_at = row.created_at or now
            row.updated_at = row.updated_at or now
        elif isinstance(row, MockPOSRecord):
            row.synced_at = row.synced_at or now
        self._rows[model].append(row)

    def commit(self):
        now = datetime.now(timezone.utc)
        decisions = []
        for row in self._rows[PricingWorkflow]:
            old_status = self._original_status.get(row.id)
            if old_status is not None and old_status != row.status:
                row.updated_at = now
                if row.status in {"APPROVED", "MODIFIED_AND_APPROVED", "REJECTED"}:
                    decisions.append({
                        "workflow_id": row.id,
                        "decision": {
                            "APPROVED": "APPROVE",
                            "MODIFIED_AND_APPROVED": "MODIFY",
                            "REJECTED": "REJECT",
                        }[row.status],
                        "status": row.status,
                        "recommended_price": row.recommended_price,
                        "final_selling_price": row.final_selling_price,
                        "manager_notes": row.manager_notes or "",
                        "decided_at": now.isoformat(),
                    })

        for model, (path, _) in TABLES.items():
            _write_rows(path, model, self._rows[model])

        if decisions:
            existing = []
            if DECISION_FILE.exists():
                with DECISION_FILE.open("r", encoding="utf-8-sig", newline="") as file:
                    existing = list(csv.DictReader(file))
            fieldnames = (
                "workflow_id", "decision", "status", "recommended_price",
                "final_selling_price", "manager_notes", "decided_at",
            )
            existing.extend(decisions)
            _write_dict_rows(DECISION_FILE, fieldnames, existing)

        self._original_status = {row.id: row.status for row in self._rows[PricingWorkflow]}

    def refresh(self, _row):
        return None

    def rollback(self):
        self.__init__()

    def close(self):
        return None


def _write_dict_rows(path: Path, fieldnames, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=f".{path.stem}-", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as file:
            writer = csv.DictWriter(file, fieldnames=fieldnames, extrasaction="ignore")
            writer.writeheader()
            writer.writerows(rows)
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def get_db():
    session = CsvSession()
    try:
        yield session
    finally:
        session.close()
