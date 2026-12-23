from typing import Literal
from pydantic import BaseModel, Field, model_validator


class ManualProductCreate(BaseModel):
    """Validated payload for manual product entry when a barcode is not in CSV."""

    barcode: str = Field(..., min_length=1, max_length=64)
    brand: str = Field(..., min_length=1, max_length=120)
    product_name: str = Field(..., min_length=1, max_length=255)
    category: str = Field(..., min_length=1, max_length=120)
    sub_category: str = ""
    gender_segment: str = Field(..., min_length=1, max_length=64)
    size: str = Field(default="", max_length=64)
    colour: str = Field(..., min_length=1, max_length=64)
    mrp: float = Field(..., gt=0)
    purchase_cost: float = Field(..., gt=0)

    @model_validator(mode="after")
    def validate_cost_vs_mrp(self):
        if self.purchase_cost > self.mrp:
            raise ValueError("Purchase cost cannot exceed MRP.")
        self.barcode = self.barcode.strip()
        self.brand = self.brand.strip()
        self.product_name = self.product_name.strip()
        return self


class WorkflowAnalyzeRequest(BaseModel):
    """Request to run the LangGraph pricing workflow for a barcode."""

    barcode: str = Field(..., min_length=1, max_length=64)
    manual_product: ManualProductCreate | None = None
    discovery_mode: Literal["universal", "retailer_connectors"] = "retailer_connectors"

    @model_validator(mode="after")
    def validate_barcodes(self):
        self.barcode = self.barcode.strip()
        if not self.barcode:
            raise ValueError("barcode must not be blank.")
        if (
            self.manual_product is not None
            and self.barcode != self.manual_product.barcode
        ):
            raise ValueError("Top-level barcode must match manual_product.barcode.")
        return self


class ManagerDecisionRequest(BaseModel):
    """Human-in-the-loop manager decision on a pricing recommendation."""

    decision: Literal["APPROVE", "REJECT", "MODIFY"]
    modified_price: float | None = Field(default=None, gt=0)
    manager_notes: str = Field(default="", max_length=500)
    override_constraints: bool = False

    @model_validator(mode="after")
    def validate_modified_price(self):
        self.manager_notes = self.manager_notes.strip()
        if self.decision == "MODIFY" and self.modified_price is None:
            raise ValueError("modified_price is required when decision is MODIFY.")
        return self


class UniversalCompareProduct(BaseModel):
    """
    Flexible product payload for multi-website barcode price comparison.
    Works even when MRP, purchase cost, or optional attributes are unavailable.
    """

    barcode: str = Field(default="", max_length=64)
    brand: str = Field(default="", max_length=120)
    product_name: str = Field(default="", max_length=255)
    category: str = Field(default="", max_length=120)
    sub_category: str = Field(default="", max_length=120)
    gender_segment: str = Field(default="", max_length=64)
    size: str = Field(default="", max_length=64)
    colour: str = Field(default="", max_length=64)
    mrp: float | None = Field(default=None, gt=0)
    purchase_cost: float | None = Field(default=None, gt=0)
    description: str = Field(default="", max_length=500)


class CompareRequest(BaseModel):
    """Request for universal barcode price discovery & comparison."""

    barcode: str = Field(default="", max_length=64)
    product: UniversalCompareProduct | None = None
    discovery_mode: Literal["universal", "retailer_connectors"] = "retailer_connectors"
    provider: str | None = Field(default=None, max_length=32)
    max_results: int = Field(default=10, ge=1, le=20)

    @model_validator(mode="after")
    def validate_target(self):
        self.barcode = self.barcode.strip()
        if self.product is not None:
            self.product.product_name = self.product.product_name.strip()
            if not self.product.barcode and self.barcode:
                self.product.barcode = self.barcode
        has_name = bool(self.product and self.product.product_name)
        if not self.barcode and not has_name:
            raise ValueError(
                "Provide a barcode or product_name to compare prices across websites."
            )
        return self


class ProductSellingPriceUpdate(BaseModel):
    """Request to update the selling price of an existing product in supplier_products.csv."""

    barcode: str = Field(default="", max_length=64)
    product_id: str = Field(default="", max_length=64)
    selling_price: float = Field(..., gt=0)

    @model_validator(mode="after")
    def validate_identifier(self):
        self.barcode = self.barcode.strip()
        self.product_id = self.product_id.strip()
        if not self.barcode and not self.product_id:
            raise ValueError("Provide a barcode or product_id.")
        return self
