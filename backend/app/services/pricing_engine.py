from statistics import mean

DEFAULT_MIN_MARGIN_PCT = 10.0


def recalculate_for_price(
    mrp: float,
    purchase_cost: float,
    selling_price: float,
    average_competitor_price: float | None = None,
    min_margin_pct: float = DEFAULT_MIN_MARGIN_PCT,
) -> dict:
    """
    Pure Python financial calculations for a given selling price.
    All numeric metrics (profit, margin %, discount %, constraints) are computed here.
    """
    mrp_val = round(float(mrp), 2)
    cost_val = round(float(purchase_cost), 2)
    sell_val = round(float(selling_price), 2)

    profit = round(sell_val - cost_val, 2)
    raw_margin_pct = (profit / sell_val) * 100 if sell_val > 0 else 0.0
    profit_margin_pct = round(raw_margin_pct, 2)
    discount_pct = round(((mrp_val - sell_val) / mrp_val) * 100, 2) if mrp_val > 0 else 0.0
    min_valid_selling_price = (
        round(cost_val / (1.0 - (min_margin_pct / 100.0)), 2)
        if min_margin_pct < 100
        else cost_val
    )

    within_mrp = sell_val <= mrp_val
    above_cost = sell_val > cost_val
    meets_min_margin = above_cost and (
        raw_margin_pct >= min_margin_pct or sell_val >= min_valid_selling_price
    )

    warnings = []
    if not within_mrp:
        warnings.append(
            f"Selling price (₹{sell_val:.2f}) cannot exceed MRP (₹{mrp_val:.2f})."
        )
    if not above_cost:
        warnings.append(
            f"Selling price (₹{sell_val:.2f}) must exceed purchase cost (₹{cost_val:.2f})."
        )
    if not meets_min_margin:
        warnings.append(
            f"Selling price (₹{sell_val:.2f}) gives {profit_margin_pct:.2f}% margin, "
            f"which is below the minimum {min_margin_pct:.2f}% margin requirement "
            f"(minimum valid selling price: ₹{min_valid_selling_price:.2f})."
        )

    competitor_diff = (
        round(sell_val - average_competitor_price, 2)
        if average_competitor_price is not None
        else None
    )

    return {
        "mrp": mrp_val,
        "purchase_cost": cost_val,
        "selling_price": sell_val,
        "profit": profit,
        "profit_margin_pct": profit_margin_pct,
        "discount_pct": discount_pct,
        "average_competitor_price": average_competitor_price,
        "competitor_price_difference": competitor_diff,
        "constraints": {
            "within_mrp": within_mrp,
            "above_cost": above_cost,
            "meets_min_margin": meets_min_margin,
            "min_margin_pct": min_margin_pct,
            "min_valid_selling_price": min_valid_selling_price,
            "constraints_passed": within_mrp and above_cost and meets_min_margin,
            "warnings": warnings,
        },
    }


def analyze_pricing(
    product: dict,
    competitor_matches: list[dict],
    min_margin_pct: float = DEFAULT_MIN_MARGIN_PCT,
) -> dict:
    """
    Phase 6 Python Price Analysis Engine.
    Computes average competitor price, constrained recommended selling price,
    expected profit, margin %, and discount % strictly in Python.
    """
    mrp = float(product.get("mrp") or 0)
    purchase_cost = float(product.get("purchase_cost") or 0)

    if mrp <= 0 or purchase_cost <= 0:
        raise ValueError("Both MRP and purchase_cost must be positive numbers.")

    # Extract only valid positive competitor prices
    valid_prices = [
        round(float(item["selling_price"]), 2)
        for item in competitor_matches
        if item.get("selling_price") is not None and float(item["selling_price"]) > 0
    ]

    avg_comp_price = round(mean(valid_prices), 2) if valid_prices else None
    min_comp_price = min(valid_prices) if valid_prices else None
    max_comp_price = max(valid_prices) if valid_prices else None

    # Minimum selling price needed to preserve min_margin_pct
    cost_floor = round(purchase_cost / (1.0 - (min_margin_pct / 100.0)), 2)

    if avg_comp_price is not None:
        # Target slightly below market average (2% sharper) while respecting cost floor and MRP
        market_target = round(avg_comp_price * 0.98, 2)
        recommended_price = min(mrp, max(cost_floor, market_target))
        pricing_strategy = "competitor_benchmarked"
    else:
        # No live competitor prices available: target 10% off MRP if it keeps healthy margin
        baseline_discount_price = round(mrp * 0.90, 2)
        recommended_price = min(mrp, max(cost_floor, baseline_discount_price))
        pricing_strategy = "cost_and_mrp_baseline"

    # Never exceed MRP even if cost_floor > MRP
    if recommended_price > mrp:
        recommended_price = mrp

    metrics = recalculate_for_price(
        mrp=mrp,
        purchase_cost=purchase_cost,
        selling_price=recommended_price,
        average_competitor_price=avg_comp_price,
        min_margin_pct=min_margin_pct,
    )

    metrics["competitor_count"] = len(valid_prices)
    metrics["min_competitor_price"] = min_comp_price
    metrics["max_competitor_price"] = max_comp_price
    metrics["cost_floor_price"] = cost_floor
    metrics["pricing_strategy"] = pricing_strategy
    return metrics


def _positive_float_or_none(value) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        num = float(value)
    except (TypeError, ValueError):
        return None
    return round(num, 2) if num > 0 else None


def analyze_compare_pricing(
    product: dict,
    competitor_matches: list[dict],
    min_margin_pct: float = DEFAULT_MIN_MARGIN_PCT,
) -> dict:
    """
    Deterministic Python price summary & recommendation math for `/pricing/compare`.
    - Computes live competitor min/avg/max strictly from positive matched prices.
    - Never fabricates MRP or purchase cost when missing.
    - Requires purchase_cost to compute profit, profit margin, and cost floor.
    """
    valid_prices = [
        round(float(item["selling_price"]), 2)
        for item in (competitor_matches or [])
        if item.get("selling_price") is not None and float(item["selling_price"]) > 0
    ]
    avg_comp_price = round(mean(valid_prices), 2) if valid_prices else None
    min_comp_price = min(valid_prices) if valid_prices else None
    max_comp_price = max(valid_prices) if valid_prices else None

    competitor_price_summary = {
        "competitor_count": len(valid_prices),
        "lowest_price": min_comp_price,
        "average_price": avg_comp_price,
        "highest_price": max_comp_price,
    }

    mrp = _positive_float_or_none(product.get("mrp"))
    purchase_cost = _positive_float_or_none(product.get("purchase_cost"))

    if purchase_cost is None:
        missing = ["purchase_cost"]
        if mrp is None:
            missing.append("mrp")
        return {
            "status": "insufficient_data",
            "missing_fields": missing,
            "status_message": (
                f"Purchase cost is unavailable, so profit, profit margin, the {min_margin_pct:g}% "
                "minimum-margin floor price, and a complete profit-based AI pricing "
                "recommendation cannot be generated."
            ),
            "competitor_price_summary": competitor_price_summary,
            "min_margin_pct": min_margin_pct,
            "min_valid_selling_price": None,
            "analysis": None,
        }

    # Both MRP and purchase cost available -> delegate directly to analyze_pricing()
    if mrp is not None:
        analysis = analyze_pricing(product, competitor_matches, min_margin_pct=min_margin_pct)
        return {
            "status": "ready",
            "missing_fields": [],
            "status_message": "Complete profit-based pricing recommendation calculated in Python.",
            "competitor_price_summary": competitor_price_summary,
            "min_margin_pct": min_margin_pct,
            "min_valid_selling_price": analysis["constraints"]["min_valid_selling_price"],
            "analysis": analysis,
        }

    # Purchase cost is present, MRP is missing
    cost_floor = round(purchase_cost / (1.0 - (min_margin_pct / 100.0)), 2)
    if avg_comp_price is not None:
        market_target = round(avg_comp_price * 0.98, 2)
        recommended_price = max(cost_floor, market_target)
        profit = round(recommended_price - purchase_cost, 2)
        raw_margin_pct = (profit / recommended_price) * 100 if recommended_price > 0 else 0.0
        profit_margin_pct = round(raw_margin_pct, 2)
        meets_min = recommended_price > purchase_cost and (
            raw_margin_pct >= min_margin_pct or recommended_price >= cost_floor
        )
        analysis = {
            "mrp": None,
            "purchase_cost": purchase_cost,
            "selling_price": recommended_price,
            "profit": profit,
            "profit_margin_pct": profit_margin_pct,
            "discount_pct": None,
            "average_competitor_price": avg_comp_price,
            "competitor_price_difference": round(recommended_price - avg_comp_price, 2),
            "competitor_count": len(valid_prices),
            "min_competitor_price": min_comp_price,
            "max_competitor_price": max_comp_price,
            "cost_floor_price": cost_floor,
            "pricing_strategy": "competitor_benchmarked_without_mrp",
            "constraints": {
                "within_mrp": None,
                "above_cost": recommended_price > purchase_cost,
                "meets_min_margin": meets_min,
                "min_margin_pct": min_margin_pct,
                "min_valid_selling_price": cost_floor,
                "constraints_passed": meets_min,
                "warnings": (
                    []
                    if meets_min
                    else [
                        f"Selling price (₹{recommended_price:.2f}) falls below the {min_margin_pct:g}% minimum-margin floor (₹{cost_floor:.2f})."
                    ]
                ),
            },
        }
        return {
            "status": "partial_missing_mrp",
            "missing_fields": ["mrp"],
            "status_message": (
                "MRP is unavailable, so recommended discount percentage off MRP cannot "
                "be calculated; selling price, profit, and margin are based on "
                "purchase cost and live competitor prices."
            ),
            "competitor_price_summary": competitor_price_summary,
            "min_margin_pct": min_margin_pct,
            "min_valid_selling_price": cost_floor,
            "analysis": analysis,
        }

    return {
        "status": "insufficient_data",
        "missing_fields": ["mrp", "competitor_prices"],
        "status_message": (
            "MRP and live competitor prices are unavailable, so a complete retail "
            f"selling price recommendation cannot be generated. Minimum {min_margin_pct:g}%-margin "
            "floor is shown from purchase cost."
        ),
        "competitor_price_summary": competitor_price_summary,
        "min_margin_pct": min_margin_pct,
        "min_valid_selling_price": cost_floor,
        "analysis": None,
    }
