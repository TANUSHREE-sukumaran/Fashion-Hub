import logging
import requests

from backend.app.config import settings

logger = logging.getLogger(__name__)


def _format_deterministic_explanation(
    product: dict,
    competitor_data: dict,
    analysis: dict,
) -> tuple[str, str]:
    """
    Build a clear, grounded retail pricing explanation using only Python-calculated values.
    """
    avg_comp = analysis.get("average_competitor_price")
    sell_price = analysis["selling_price"]
    mrp = analysis.get("mrp")
    cost = analysis["purchase_cost"]
    profit = analysis["profit"]
    margin = analysis["profit_margin_pct"]
    discount = analysis.get("discount_pct")
    match_count = analysis.get("competitor_count", 0)

    if avg_comp is not None:
        comp_summary = (
            f"Across {match_count} matching competitor listing(s), the average market "
            f"price is ₹{avg_comp:.2f}. The recommended price of ₹{sell_price:.2f} "
            f"is positioned competitively against the market average."
        )
    else:
        comp_summary = (
            "No live competitor prices could be retrieved (marketplaces were blocked or "
            "returned no exact match). No synthetic competitor prices were used."
        )

    mrp_phrase = f"MRP ₹{mrp:.2f}" if mrp is not None else "MRP unavailable"
    discount_phrase = (
        f" ({discount:.2f}% discount off MRP)" if discount is not None else ""
    )
    reason = (
        f"For {product.get('product_name') or product.get('barcode') or 'this product'} "
        f"({mrp_phrase}, purchase cost ₹{cost:.2f}), "
        f"Python price analysis recommends selling at ₹{sell_price:.2f}"
        f"{discount_phrase}. This yields an expected profit of "
        f"₹{profit:.2f} ({margin:.2f}% margin) while satisfying cost and minimum-margin rules."
    )
    return comp_summary, reason


def _build_explanation_prompt(
    product: dict,
    competitor_data: dict,
    analysis: dict,
) -> str:
    """Construct an explanation-only prompt anchored to Python-calculated figures."""
    mrp_val = analysis.get("mrp")
    discount_val = analysis.get("discount_pct")
    mrp_text = f"₹{mrp_val}" if mrp_val is not None else "Not available"
    discount_text = f"{discount_val}%" if discount_val is not None else "Not available"
    return (
        "You are FashionHub's Pricing Recommendation Agent. "
        "Explain the retail pricing recommendation in 3 concise sentences using ONLY "
        "the exact numbers below. Do NOT invent or alter any number.\n\n"
        f"Product: {product.get('product_name')} (Brand: {product.get('brand')})\n"
        f"MRP: {mrp_text}\n"
        f"Purchase Cost: ₹{analysis['purchase_cost']}\n"
        f"Average Competitor Price: {analysis.get('average_competitor_price')}\n"
        f"Competitor Match Count: {analysis.get('competitor_count')}\n"
        f"Recommended Selling Price: ₹{analysis['selling_price']}\n"
        f"Suggested Discount %: {discount_text}\n"
        f"Expected Profit: ₹{analysis['profit']}\n"
        f"Expected Margin %: {analysis['profit_margin_pct']}%\n"
        f"Competitor Summary: {competitor_data.get('summary')}\n"
    )


def _invoke_groq(prompt: str, api_key: str, model_name: str, timeout: int) -> tuple[str | None, str]:
    """Call Groq Chat Completions API safely without logging secrets."""
    try:
        resp = requests.post(
            "https://api.groq.com/openai/v1/chat/completions",
            headers={
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
            },
            json={
                "model": model_name,
                "messages": [{"role": "user", "content": prompt}],
                "temperature": 0.2,
            },
            timeout=timeout,
        )
    except requests.Timeout:
        logger.warning("Groq model '%s' request timed out after %ss.", model_name, timeout)
        return None, "timeout"
    except requests.RequestException as exc:
        logger.warning("Groq model '%s' request failed (%s).", model_name, type(exc).__name__)
        return None, "request_error"

    if not resp.ok:
        logger.warning("Groq model '%s' returned HTTP %s.", model_name, resp.status_code)
        return None, f"http_{resp.status_code}"

    try:
        text = resp.json()["choices"][0]["message"]["content"].strip()
    except (ValueError, KeyError, IndexError, TypeError):
        logger.warning("Groq model '%s' returned malformed JSON payload.", model_name)
        return None, "malformed_response"

    if not text:
        logger.warning("Groq model '%s' returned empty explanation text.", model_name)
        return None, "empty_response"

    return text, "ok"


def _invoke_gemini(prompt: str, api_key: str, model_name: str, timeout: int) -> tuple[str | None, str]:
    """
    Call Gemini generateContent API safely.
    Never logs request URLs or exception messages that could embed `?key=...`.
    """
    url = (
        "https://generativelanguage.googleapis.com/v1beta/models/"
        f"{model_name}:generateContent?key={api_key}"
    )
    try:
        resp = requests.post(
            url,
            json={"contents": [{"parts": [{"text": prompt}]}]},
            timeout=timeout,
        )
    except requests.Timeout:
        logger.warning("Gemini model '%s' request timed out after %ss.", model_name, timeout)
        return None, "timeout"
    except requests.RequestException as exc:
        logger.warning("Gemini model '%s' request failed (%s).", model_name, type(exc).__name__)
        return None, "request_error"

    if not resp.ok:
        logger.warning("Gemini model '%s' returned HTTP %s.", model_name, resp.status_code)
        return None, f"http_{resp.status_code}"

    try:
        text = resp.json()["candidates"][0]["content"]["parts"][0]["text"].strip()
    except (ValueError, KeyError, IndexError, TypeError):
        logger.warning("Gemini model '%s' returned malformed JSON payload.", model_name)
        return None, "malformed_response"

    if not text:
        logger.warning("Gemini model '%s' returned empty explanation text.", model_name)
        return None, "empty_response"

    return text, "ok"


def _call_llm_explanation(
    product: dict,
    competitor_data: dict,
    analysis: dict,
) -> tuple[tuple[str, str, str, str, str] | None, list[dict]]:
    """
    Try configured LLM providers in strict priority order:
    1. Groq primary (llama-3.3-70b-versatile)
    2. Groq alternate (llama-3.1-8b-instant)
    3. Gemini primary (gemini-2.0-flash)
    4. Gemini alternate (gemini-2.0-flash-lite)

    Returns ((comp_summary, reason, ai_mode, provider, model_used) | None, attempts).
    """
    prompt = _build_explanation_prompt(product, competitor_data, analysis)
    timeout = getattr(settings, "LLM_TIMEOUT_SECONDS", 15)
    attempts: list[dict] = []

    groq_primary_model = settings.GROQ_MODEL or settings.LLM_MODEL or "llama-3.3-70b-versatile"
    groq_alt_model = settings.GROQ_MODEL_ALT or "llama-3.1-8b-instant"
    gemini_primary_model = settings.GEMINI_MODEL or "gemini-2.0-flash"
    gemini_alt_model = settings.GEMINI_MODEL_ALT or "gemini-2.0-flash-lite"

    provider_chain = [
        ("groq", "groq", settings.GROQ_API_KEY, groq_primary_model, _invoke_groq),
        (
            "groq",
            "groq_fallback",
            settings.GROQ_API_KEY_ALT or settings.GROQ_API_KEY,
            groq_alt_model,
            _invoke_groq,
        ),
        ("gemini", "gemini", settings.GEMINI_API_KEY, gemini_primary_model, _invoke_gemini),
        (
            "gemini",
            "gemini_fallback",
            settings.GEMINI_API_KEY_ALT or settings.GEMINI_API_KEY,
            gemini_alt_model,
            _invoke_gemini,
        ),
    ]

    seen_attempts: set[tuple[str, str, str]] = set()
    comp_summary, _ = _format_deterministic_explanation(
        product, competitor_data, analysis
    )

    for provider, mode_label, api_key, model_name, invoker in provider_chain:
        if not api_key or not model_name:
            continue
        dedup_key = (provider, api_key, model_name)
        if dedup_key in seen_attempts:
            continue
        seen_attempts.add(dedup_key)

        text, status = invoker(prompt, api_key, model_name, timeout)
        attempts.append(
            {
                "provider": provider,
                "mode": mode_label,
                "model": model_name,
                "status": status,
            }
        )
        if text is not None:
            return (comp_summary, text, mode_label, provider, model_name), attempts

    return None, attempts


def run_pricing_recommendation_agent(
    product: dict,
    competitor_data: dict,
    analysis: dict,
) -> dict:
    """
    Agent 2: Pricing Recommendation Agent.
    Receives Python Price Analysis Engine outputs and produces a transparent
    recommendation. All numbers remain anchored strictly to Python calculations.
    """
    llm_result, attempts = _call_llm_explanation(product, competitor_data, analysis)
    if llm_result is not None:
        comp_summary, reason, ai_mode, provider, model_used = llm_result
    else:
        comp_summary, reason = _format_deterministic_explanation(
            product, competitor_data, analysis
        )
        ai_mode = "deterministic_fallback"
        provider = "deterministic"
        model_used = "python_template"

    return {
        "agent": "Pricing Recommendation Agent",
        "ai_mode": ai_mode,
        "provider": provider,
        "model_used": model_used,
        "provider_attempts": attempts,
        "recommended_selling_price": analysis["selling_price"],
        "suggested_discount_pct": analysis["discount_pct"],
        "expected_profit": analysis["profit"],
        "expected_margin_pct": analysis["profit_margin_pct"],
        "competitor_price_comparison": comp_summary,
        "reason": reason,
    }
