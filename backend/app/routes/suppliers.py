
import csv
from pathlib import Path

from fastapi import APIRouter, HTTPException

router = APIRouter(prefix="/suppliers", tags=["Suppliers"])

DATA_DIR = Path(__file__).resolve().parents[2] / "data"


def read_csv(filename):
    file_path = DATA_DIR / filename

    if not file_path.exists():
        raise HTTPException(
            status_code=404,
            detail=f"{filename} not found"
        )

    with open(file_path, mode="r", encoding="utf-8-sig", newline="") as file:
        return list(csv.DictReader(file))


@router.get("/")
def get_suppliers():
    return read_csv("suppliers.csv")


@router.get("/products")
def get_supplier_products():
    return [
        product for product in read_csv("supplier_products.csv")
        if (product.get("source") or "supplier_csv").strip().lower() != "manual"
    ]


@router.get("/barcode/{barcode}")
def get_product_by_barcode(barcode: str):
    products = read_csv("supplier_products.csv")

    for product in products:
        if product["barcode"].strip() == barcode.strip():
            return product

    raise HTTPException(
        status_code=404,
        detail="Product not found for this barcode"
    )

@router.get("/verify/{barcode}")
def verify_product(barcode: str):
    products = read_csv("supplier_products.csv")

    for product in products:
        if product["barcode"].strip() == barcode.strip():

            errors = []

            required_fields = [
                "product_id",
                "supplier_id",
                "brand_id",
                "product_name",
                "category",
                "barcode"
            ]

            for field in required_fields:
                if not product[field].strip():
                    errors.append(f"{field} is missing")

            try:
                mrp = float(product["mrp"])
                purchase_cost = float(product["purchase_cost"])

                if mrp <= 0:
                    errors.append("MRP must be greater than zero")

                if purchase_cost <= 0:
                    errors.append("Purchase cost must be greater than zero")

                if purchase_cost > mrp:
                    errors.append("Purchase cost cannot exceed MRP")

            except ValueError:
                errors.append("Invalid MRP or purchase cost")

            return {
                "product": product,
                "verification_status": "VERIFIED" if not errors else "NEEDS_REVIEW",
                "errors": errors
            }

    raise HTTPException(
        status_code=404,
        detail="Product not found for this barcode"
    )
