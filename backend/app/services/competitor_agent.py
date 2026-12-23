import asyncio
import json
import sys
from pathlib import Path

from mcp.client.session import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client

from backend.app.config import settings
from experiments.google_barcode_discovery import run_universal_competitor_discovery

PROJECT_ROOT = Path(__file__).resolve().parents[3]


async def _invoke_mcp_tool_stdio(tool_name: str, arguments: dict) -> dict:
    """Invoke a named tool on the FashionHub MCP server over stdio."""
    server_params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "mcp_server.server"],
        cwd=str(PROJECT_ROOT),
    )

    async with stdio_client(server_params) as (read_stream, write_stream):
        async with ClientSession(read_stream, write_stream) as session:
            await session.initialize()
            result = await session.call_tool(tool_name, arguments=arguments)

            for content in result.content:
                text = getattr(content, "text", None)
                if text:
                    return json.loads(text)

    raise RuntimeError("MCP server returned empty response.")


async def _call_mcp_server_stdio(
    product_name: str,
    brand: str,
    category: str,
    gender: str,
    colour: str,
    barcode: str = "",
    include_all_retailers: bool = False,
) -> dict:
    """Invoke competitor search or 7-site comparison tool on the FashionHub MCP server over stdio."""
    tool_name = (
        "compare_barcode_prices"
        if include_all_retailers
        else "search_competitor_products"
    )
    arguments = {
        "product_name": product_name,
        "brand": brand,
        "category": category,
        "gender": gender,
        "colour": colour,
    }
    if barcode or include_all_retailers:
        arguments["barcode"] = barcode

    return await _invoke_mcp_tool_stdio(tool_name, arguments)


def _run_universal_discovery_agent(
    barcode: str,
    provider: str | None = None,
    max_results: int | None = None,
    product: dict | None = None,
) -> dict:
    """
    Universal Search-Engine Discovery Agent (independent of hardcoded 7 retailer connectors).
    Invokes the MCP `discover_products_universal` tool over stdio with safe in-process fallback.
    """
    clean_barcode = (barcode or "").strip()
    limit = max_results or settings.UNIVERSAL_DISCOVERY_MAX_RESULTS
    chosen_provider = (provider or settings.GOOGLE_SEARCH_PROVIDER or "").strip()
    product_ctx = product if isinstance(product, dict) else None

    if not clean_barcode:
        return {
            "agent": "Universal Search Engine Discovery Agent",
            "discovery_mode": "universal",
            "transport": "skipped_empty_barcode",
            "query": {"barcode": ""},
            "search_stage": {
                "provider": chosen_provider or "unconfigured",
                "status": "invalid_input",
                "message": "A barcode/GTIN is required for universal search engine discovery.",
                "raw_result_count": 0,
                "retailer_urls_considered": 0,
            },
            "discovery_summary": {
                "total_visited": 0,
                "unique_listings": 0,
                "duplicates_collapsed": 0,
                "exact_barcode_matches": 0,
                "unverified_candidates": 0,
                "barcode_mismatches": 0,
                "blocked_pages": 0,
                "extraction_failures": 0,
            },
            "platforms_checked": [],
            "matches": [],
            "comparison_items": [],
            "discovered_results": [],
            "all_discovered_results": [],
            "platform_statuses": [],
            "summary": "Enter a barcode/GTIN to run universal search engine discovery.",
            "fake_prices_generated": False,
        }

    transport_used = "mcp_stdio"
    tool_args = {
        "barcode": clean_barcode,
        "provider": chosen_provider,
        "max_results": limit,
    }
    if product_ctx:
        tool_args.update(
            {
                "product_name": (product_ctx.get("product_name") or "").strip(),
                "brand": (product_ctx.get("brand") or "").strip(),
                "category": (product_ctx.get("category") or "").strip(),
                "gender": (product_ctx.get("gender_segment") or "").strip(),
                "colour": (product_ctx.get("colour") or "").strip(),
                "size": (product_ctx.get("size") or "").strip(),
            }
        )
    try:
        mcp_result = asyncio.run(
            asyncio.wait_for(
                _invoke_mcp_tool_stdio(
                    "discover_products_universal",
                    tool_args,
                ),
                timeout=settings.MCP_TIMEOUT_SECONDS,
            )
        )
    except Exception as mcp_error:
        transport_used = f"mcp_direct_fallback ({mcp_error})"
        try:
            mcp_result = run_universal_competitor_discovery(
                barcode=clean_barcode,
                provider=chosen_provider or None,
                max_results=limit,
                product=product_ctx,
            )
        except TypeError:
            mcp_result = run_universal_competitor_discovery(
                barcode=clean_barcode,
                provider=chosen_provider or None,
                max_results=limit,
            )

    mcp_result["transport"] = transport_used
    mcp_result.setdefault("discovery_mode", "universal")
    mcp_result.setdefault("agent", "Universal Search Engine Discovery Agent")
    return mcp_result


def run_competitor_research_agent(
    product: dict,
    include_all_retailers: bool = False,
    discovery_mode: str = "universal",
    provider: str | None = None,
    max_results: int | None = None,
) -> dict:
    """
    Agent 1: Competitor Research Agent.
    Uses Universal Google Barcode Discovery via the FashionHub MCP server
    (`discover_products_universal`) with safe in-process fallback.
    """
    return _run_universal_discovery_agent(
        barcode=(product.get("barcode") or "").strip(),
        provider=provider,
        max_results=max_results,
        product=product,
    )
