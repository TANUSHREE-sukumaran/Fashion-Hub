from mcp.server import MCPServer

from experiments.google_barcode_discovery import run_universal_competitor_discovery

# Create FashionHub MCP server (Universal Google Barcode Discovery)
mcp = MCPServer("FashionHub Competitor Research Server")


@mcp.tool()
def test_connection() -> str:
    """Check whether the FashionHub MCP server is running."""
    return "FashionHub MCP Server is working successfully!"


@mcp.tool()
def lookup_barcode(barcode: str) -> dict:
    """
    Identify a product by GTIN/EAN/UPC barcode.
    Searches supplier_products.csv first, then saved manual products,
    and falls back to external barcode identification.
    """
    from backend.app.database import SessionLocal
    from backend.app.services.product_lookup import lookup_product_by_barcode

    db = SessionLocal()
    try:
        return lookup_product_by_barcode(db, barcode, try_external=True)
    finally:
        db.close()


@mcp.tool()
def discover_products_universal(
    barcode: str,
    provider: str = "",
    max_results: int = 10,
    product_name: str = "",
    brand: str = "",
    category: str = "",
    gender: str = "",
    colour: str = "",
    size: str = "",
) -> dict:
    """
    Universal search-engine-based product discovery using an authorized Google Search API,
    common webpage extractor, strict GTIN verification, and location deduplication.
    """
    product_ctx = None
    if any((product_name, brand, category, gender, colour, size)):
        product_ctx = {
            "barcode": barcode,
            "product_name": product_name,
            "brand": brand,
            "category": category,
            "gender_segment": gender,
            "colour": colour,
            "size": size,
        }
    return run_universal_competitor_discovery(
        barcode=barcode,
        provider=provider or None,
        max_results=max_results,
        product=product_ctx,
    )


if __name__ == "__main__":
    mcp.run()
