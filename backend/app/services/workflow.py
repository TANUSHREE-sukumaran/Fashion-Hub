from typing import TypedDict
from langgraph.checkpoint.memory import MemorySaver
from langgraph.graph import END, START, StateGraph

from backend.app.services.competitor_agent import run_competitor_research_agent
from backend.app.services.pricing_engine import (
    DEFAULT_MIN_MARGIN_PCT,
    analyze_pricing,
    recalculate_for_price,
)
from backend.app.services.recommendation_agent import run_pricing_recommendation_agent


class PricingWorkflowState(TypedDict, total=False):
    """Shared state passed across the FashionHub LangGraph workflow."""

    barcode: str
    product: dict
    discovery_mode: str
    competitor_data: dict
    analysis: dict
    recommendation: dict
    approval_status: str  # PENDING_APPROVAL | APPROVED | MODIFIED_AND_APPROVED | REJECTED
    final_selling_price: float
    manager_notes: str
    pos_status: str


def node_product_identification(state: PricingWorkflowState) -> dict:
    """Step 1: Confirm identified product payload enters the graph."""
    product = state.get("product")
    if not product:
        raise ValueError("Product details are required before starting pricing workflow.")
    return {"product": product}


def node_competitor_research_agent(state: PricingWorkflowState) -> dict:
    """Step 2 (AI Agent 1): Search competitor websites via FashionHub MCP server."""
    discovery_mode = (state.get("discovery_mode") or "").strip().lower()
    if discovery_mode == "retailer_connectors":
        competitor_data = run_competitor_research_agent(
            state["product"],
            discovery_mode="retailer_connectors",
        )
    elif discovery_mode == "universal":
        competitor_data = run_competitor_research_agent(
            state["product"],
            discovery_mode="universal",
        )
    else:
        # Default delegates to run_competitor_research_agent (universal mode in production)
        competitor_data = run_competitor_research_agent(state["product"])
    return {"competitor_data": competitor_data}


def node_price_analysis_engine(state: PricingWorkflowState) -> dict:
    """Step 3: Run deterministic Python price analysis engine."""
    matches = state.get("competitor_data", {}).get("matches", [])
    analysis = analyze_pricing(state["product"], matches)
    return {
        "analysis": analysis,
        "final_selling_price": analysis["selling_price"],
    }


def node_pricing_recommendation_agent(state: PricingWorkflowState) -> dict:
    """Step 4 (AI Agent 2): Explain Python pricing analysis results."""
    recommendation = run_pricing_recommendation_agent(
        product=state["product"],
        competitor_data=state["competitor_data"],
        analysis=state["analysis"],
    )
    return {
        "recommendation": recommendation,
        "approval_status": "PENDING_APPROVAL",
    }


def node_manager_approval(state: PricingWorkflowState) -> dict:
    """
    Step 5 (Human-in-the-Loop): Process manager decision after graph resume.
    Recalculates Python metrics if manager modified the price.
    """
    status = state.get("approval_status", "PENDING_APPROVAL")
    analysis = dict(state["analysis"])

    if status == "MODIFIED_AND_APPROVED" and state.get("final_selling_price"):
        min_margin_pct = float(
            analysis.get("constraints", {}).get("min_margin_pct", DEFAULT_MIN_MARGIN_PCT)
        )
        updated = recalculate_for_price(
            mrp=analysis["mrp"],
            purchase_cost=analysis["purchase_cost"],
            selling_price=state["final_selling_price"],
            average_competitor_price=analysis.get("average_competitor_price"),
            min_margin_pct=min_margin_pct,
        )
        if not updated["constraints"]["constraints_passed"]:
            raise ValueError(" ".join(updated["constraints"]["warnings"]))
        analysis.update(updated)

    return {
        "analysis": analysis,
        "approval_status": status,
    }


def route_after_manager_approval(state: PricingWorkflowState) -> str:
    """Only approved or modified-and-approved prices proceed to POS integration."""
    status = state.get("approval_status")
    if status in ("APPROVED", "MODIFIED_AND_APPROVED"):
        return "pos_integration"
    return END


def node_pos_integration(state: PricingWorkflowState) -> dict:
    """Step 6: Mark workflow ready for mock POS integration."""
    return {"pos_status": "READY_FOR_MOCK_POS_SYNC"}


def build_pricing_graph():
    """
    Build the LangGraph StateGraph coordinating the two AI agents
    (Competitor Research Agent and Pricing Recommendation Agent),
    Python Price Analysis Engine, Human-in-the-Loop approval, and POS handoff.
    """
    builder = StateGraph(PricingWorkflowState)

    builder.add_node("product_identification", node_product_identification)
    builder.add_node("competitor_research_agent", node_competitor_research_agent)
    builder.add_node("price_analysis_engine", node_price_analysis_engine)
    builder.add_node("pricing_recommendation_agent", node_pricing_recommendation_agent)
    builder.add_node("manager_approval", node_manager_approval)
    builder.add_node("pos_integration", node_pos_integration)

    builder.add_edge(START, "product_identification")
    builder.add_edge("product_identification", "competitor_research_agent")
    builder.add_edge("competitor_research_agent", "price_analysis_engine")
    builder.add_edge("price_analysis_engine", "pricing_recommendation_agent")
    builder.add_edge("pricing_recommendation_agent", "manager_approval")
    builder.add_conditional_edges(
        "manager_approval",
        route_after_manager_approval,
        {"pos_integration": "pos_integration", END: END},
    )
    builder.add_edge("pos_integration", END)

    memory = MemorySaver()
    return builder.compile(
        checkpointer=memory,
        interrupt_before=["manager_approval"],
    )


# Shared compiled LangGraph instance
pricing_graph = build_pricing_graph()
