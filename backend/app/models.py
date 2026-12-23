from __future__ import annotations


class CsvField:
    """Model field descriptor that also builds filters for the CSV query layer."""

    def __init__(self, default=None):
        self.default = default
        self.name = ""
        self.model = None

    def __set_name__(self, owner, name):
        self.name = name
        self.model = owner

    def __get__(self, instance, owner):
        if instance is None:
            return self
        return instance.__dict__.get(self.name, self.default)

    def __set__(self, instance, value):
        instance.__dict__[self.name] = value

    def _condition(self, operation, expected):
        return lambda row: operation(getattr(row, self.name), expected)

    def __eq__(self, expected):
        return self._condition(lambda actual, value: actual == value, expected)

    def __gt__(self, expected):
        return self._condition(lambda actual, value: actual is not None and actual > value, expected)

    def in_(self, values):
        values = tuple(values)
        return self._condition(lambda actual, expected: actual in expected, values)

    def isnot(self, expected):
        return self._condition(lambda actual, value: actual is not value, expected)

    def desc(self):
        return CsvOrder(self, reverse=True)


class CsvOrder:
    def __init__(self, field: CsvField, reverse: bool = False):
        self.field = field
        self.reverse = reverse


class CsvModel:
    _fields: tuple[str, ...] = ()

    def __init__(self, **values):
        for name in self._fields:
            field = getattr(type(self), name)
            setattr(self, name, values[name] if name in values else field.default)


class PricingWorkflow(CsvModel):
    _fields = (
        "id", "thread_id", "barcode", "product_source", "product_json",
        "competitor_results_json", "analysis_json", "recommendation_json",
        "status", "recommended_price", "final_selling_price", "final_profit",
        "final_margin_pct", "final_discount_pct", "manager_notes", "pos_synced",
        "pos_reference_id", "created_at", "updated_at",
    )

    id = CsvField()
    thread_id = CsvField()
    barcode = CsvField()
    product_source = CsvField()
    product_json = CsvField()
    competitor_results_json = CsvField()
    analysis_json = CsvField()
    recommendation_json = CsvField()
    status = CsvField("PENDING_APPROVAL")
    recommended_price = CsvField()
    final_selling_price = CsvField()
    final_profit = CsvField()
    final_margin_pct = CsvField()
    final_discount_pct = CsvField()
    manager_notes = CsvField("")
    pos_synced = CsvField(False)
    pos_reference_id = CsvField("")
    created_at = CsvField()
    updated_at = CsvField()


class MockPOSRecord(CsvModel):
    _fields = (
        "id", "workflow_id", "barcode", "product_name", "approved_selling_price",
        "mrp", "discount_pct", "pos_reference_id", "sync_status",
        "integration_mode", "note", "synced_at",
    )

    id = CsvField()
    workflow_id = CsvField()
    barcode = CsvField()
    product_name = CsvField()
    approved_selling_price = CsvField()
    mrp = CsvField()
    discount_pct = CsvField()
    pos_reference_id = CsvField()
    sync_status = CsvField("SYNCED_MOCK")
    integration_mode = CsvField("MOCK_POS_DEMO")
    note = CsvField("")
    synced_at = CsvField()
