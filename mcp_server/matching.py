from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import json
import re
from urllib.parse import urlparse
from urllib.robotparser import RobotFileParser

from bs4 import BeautifulSoup
import requests

# Default minimum relevance score required for a candidate to qualify
MIN_RELEVANCE_SCORE = 0.65

# Common fashion brand aliases to avoid false negatives during matching
BRAND_ALIASES = {
    "levis": ["levi's", "levis", "levi strauss"],
    "uspa": ["u.s. polo assn.", "us polo assn", "u s polo assn", "uspa"],
    "allen solly": ["allen solly"],
    "pantaloons junior": ["pantaloons junior", "pantaloons"],
    "van heusen": ["van heusen"],
    "louis philippe": ["louis philippe"],
    "peter england": ["peter england"],
    "jack & jones": ["jack & jones", "jack and jones"],
    "vero moda": ["vero moda"],
    "only": ["only"],
}

# Only pure filler words belong here; keep fabric, fit, and style descriptors as attributes
STOPWORDS = {
    "for", "and", "with", "the", "of", "in", "on", "to", "a", "an", "by",
}

# Generic garment category words (never sufficient by themselves when product has attributes)
GENERIC_CATEGORY_TERMS = {
    "shirt", "shirts", "tshirt", "tshirts", "tee", "tees",
    "top", "tops", "jean", "jeans", "trouser", "trousers",
    "pant", "pants", "dress", "dresses", "kurta", "kurtas",
    "jacket", "jackets", "hoodie", "hoodies", "sweater", "sweaters",
    "shorts", "skirt", "skirts", "belt", "belts", "shoe", "shoes",
    "apparel", "clothing", "wear",
}

# Distinctive fabric/garment-defining attributes that must not be dropped when requested
KEY_STYLE_ATTRIBUTES = {
    "denim", "linen", "chambray", "corduroy", "flannel", "oxford",
    "polo", "chino", "chinos", "jogger", "joggers", "cargo", "cargos",
    "formal", "casual",
}

# Colour groups for exact matching and sensible shade equivalence
COLOUR_SHADE_GROUPS = {
    "indigo": {"indigo", "navy", "blue", "cobalt"},
    "blue": {"blue", "navy", "indigo", "cobalt", "sky", "azure"},
    "navy": {"navy", "indigo", "blue"},
    "white": {"white", "ivory", "cream", "offwhite", "ecru"},
    "black": {"black", "charcoal", "jet"},
    "grey": {"grey", "gray", "charcoal", "silver", "ash"},
    "gray": {"grey", "gray", "charcoal", "silver", "ash"},
    "red": {"red", "maroon", "burgundy", "crimson", "wine"},
    "maroon": {"maroon", "burgundy", "wine", "red"},
    "green": {"green", "olive", "mint", "emerald", "sage"},
    "olive": {"olive", "green", "khaki"},
    "brown": {"brown", "tan", "khaki", "beige", "camel", "coffee"},
    "beige": {"beige", "tan", "khaki", "cream", "brown"},
    "yellow": {"yellow", "mustard", "gold"},
    "pink": {"pink", "rose", "coral", "peach", "magenta"},
    "purple": {"purple", "lavender", "violet", "plum"},
    "orange": {"orange", "rust", "coral", "peach"},
}

KNOWN_COLOUR_TOKENS = set().union(*COLOUR_SHADE_GROUPS.values())
COLOUR_MODIFIERS = {"light", "medium", "dark", "deep", "pale", "bright", "pastel"}

# Whole-word gender groups
MALE_GENDER_TOKENS = {"men", "man", "mens", "male", "gentlemen"}
FEMALE_GENDER_TOKENS = {"women", "woman", "womens", "female", "ladies"}
BOYS_GENDER_TOKENS = {"boy", "boys"}
GIRLS_GENDER_TOKENS = {"girl", "girls"}
KIDS_GENDER_TOKENS = {"kid", "kids", "junior", "children", "child"}

INVARIANT_PLURALS = {"jeans", "shorts", "trousers", "pants", "chinos", "joggers", "cargos"}

GTIN_FIELD_NAMES = (
    "gtin",
    "gtin8",
    "gtin12",
    "gtin13",
    "gtin14",
    "ean",
    "ean13",
    "upc",
    "upc12",
)


def normalize_gtin(raw_value: object) -> str | None:
    """
    Validate and normalize a GS1 GTIN-8/12/13/14 barcode string into canonical
    14-digit GTIN-14 form using strict length and GS1 Modulo-10 check-digit validation.
    Never strips leading zeros blindly and returns None for invalid/malformed inputs.
    """
    if raw_value is None or isinstance(raw_value, bool):
        return None
    text = re.sub(r"\s+", "", str(raw_value).strip())
    if not re.fullmatch(r"\d{8}|\d{12}|\d{13}|\d{14}", text):
        return None
    if int(text) == 0:
        return None

    gtin14 = text.zfill(14)
    weighted_sum = sum(
        int(ch) * (3 if idx % 2 == 0 else 1) for idx, ch in enumerate(gtin14[:13])
    )
    expected_check = (10 - (weighted_sum % 10)) % 10
    if int(gtin14[13]) != expected_check:
        return None
    return gtin14


def extract_structured_gtins(source: object) -> list[str]:
    """
    Extract normalized valid GTIN-14 values strictly from structured GTIN/UPC/EAN fields.
    Never treats free-text product titles, URLs, or descriptions as GTINs.
    """
    if not isinstance(source, dict):
        return []

    found: list[str] = []
    raw_list = source.get("gtins")
    values: list[object] = list(raw_list) if isinstance(raw_list, (list, tuple, set)) else []
    for field in GTIN_FIELD_NAMES:
        if field in source:
            values.append(source.get(field))

    codes = source.get("codes")
    if isinstance(codes, dict):
        for field in GTIN_FIELD_NAMES:
            if field in codes:
                values.append(codes.get(field))

    for val in values:
        if isinstance(val, (list, tuple, set)):
            for sub in val:
                norm = normalize_gtin(sub)
                if norm and norm not in found:
                    found.append(norm)
        else:
            norm = normalize_gtin(val)
            if norm and norm not in found:
                found.append(norm)
    return found


def normalize_text(value: str) -> str:
    """Lowercase text and collapse punctuation/spaces for reliable token comparison."""
    if not value:
        return ""
    cleaned = re.sub(r"[^a-z0-9\s]", " ", value.lower())
    return re.sub(r"\s+", " ", cleaned).strip()


def tokenize(value: str) -> list[str]:
    """Split normalized text into whole-word tokens."""
    norm = normalize_text(value)
    return norm.split() if norm else []


def _expand_category_variants(category: str) -> set[str]:
    """Return singular/plural whole-word forms for a category string."""
    tokens = tokenize(category)
    variants = set()
    for tok in tokens:
        variants.add(tok)
        if tok not in INVARIANT_PLURALS:
            if tok.endswith("es") and len(tok) > 4:
                variants.add(tok[:-2])
            elif tok.endswith("s") and len(tok) > 3:
                variants.add(tok[:-1])
            else:
                variants.add(f"{tok}s")
    return variants


def expand_brand_variants(brand: str) -> list[str]:
    """Return normalized brand string plus known aliases."""
    norm = normalize_text(brand)
    if not norm:
        return []
    for variants in BRAND_ALIASES.values():
        norm_variants = [normalize_text(v) for v in variants]
        if norm in norm_variants:
            return norm_variants
    return [norm]


def _has_contiguous_tokens(tokens: list[str], phrase_tokens: list[str]) -> bool:
    """Return True if phrase_tokens appear as an exact contiguous whole-word slice."""
    if not phrase_tokens or len(phrase_tokens) > len(tokens):
        return False
    span = len(phrase_tokens)
    return any(
        tokens[i : i + span] == phrase_tokens
        for i in range(len(tokens) - span + 1)
    )


def _extract_target_colours(target_colour: str, target_product_name: str) -> list[str]:
    """Extract base colour tokens from target_colour or fallback to product name."""
    raw_tokens = tokenize(target_colour)
    colours = [t for t in raw_tokens if t in KNOWN_COLOUR_TOKENS]
    if not colours and raw_tokens:
        colours = [t for t in raw_tokens if t not in COLOUR_MODIFIERS]
    if not colours:
        colours = [t for t in tokenize(target_product_name) if t in KNOWN_COLOUR_TOKENS]
    return colours


def _classify_gender(tokens: set[str]) -> str | None:
    """Map whole-word gender tokens to canonical bucket ('men', 'women', 'boys', 'girls', 'kids')."""
    if tokens & FEMALE_GENDER_TOKENS:
        return "women"
    if tokens & MALE_GENDER_TOKENS:
        return "men"
    if tokens & GIRLS_GENDER_TOKENS:
        return "girls"
    if tokens & BOYS_GENDER_TOKENS:
        return "boys"
    if tokens & KIDS_GENDER_TOKENS:
        return "kids"
    return None


def _gender_conflict(target_gender_bucket: str | None, candidate_tokens: set[str]) -> bool:
    """Detect explicit whole-word gender mismatches (e.g., women's item in men's search)."""
    if not target_gender_bucket:
        return False

    has_female = bool(candidate_tokens & FEMALE_GENDER_TOKENS)
    has_male = bool(candidate_tokens & MALE_GENDER_TOKENS)
    has_girls = bool(candidate_tokens & GIRLS_GENDER_TOKENS)
    has_boys = bool(candidate_tokens & BOYS_GENDER_TOKENS)
    has_kids = bool(candidate_tokens & KIDS_GENDER_TOKENS)

    if target_gender_bucket == "men":
        return has_female or has_girls or has_boys or has_kids
    if target_gender_bucket == "women":
        return has_male or has_girls or has_boys or has_kids
    if target_gender_bucket == "boys":
        return has_female or has_girls or has_male
    if target_gender_bucket == "girls":
        return has_male or has_boys or has_female
    if target_gender_bucket == "kids":
        return has_male or has_female
    return False


def _clean_category_leaf(category: str) -> str:
    """Extract the most specific category term from breadcrumb paths like 'Apparel > Shirts & Tops'."""
    if not category:
        return ""
    leaf = category.split(">")[-1].strip() if ">" in category else category.strip()
    return re.sub(r"\s+", " ", leaf.replace("&", " ")).strip()


def build_search_query(
    product_name: str,
    brand: str = "",
    category: str = "",
    gender: str = "",
    colour: str = "",
    barcode: str = "",
) -> str:
    """
    Build a concise competitor search query from product attributes
    without duplicating brand, gender, colour, or singular/plural category words.
    Falls back to `barcode` if no descriptive attributes are available.
    """
    raw_base = (product_name or "").strip()
    base = re.sub(r"\([^)]*\)", " ", raw_base)
    base = re.sub(r"\b\d+\s*pack\b", " ", base, flags=re.IGNORECASE)
    base = re.sub(r"\s+", " ", base).strip() or raw_base
    base_tokens = tokenize(base)
    base_token_set = set(base_tokens)

    parts = []
    if brand:
        brand_variants = expand_brand_variants(brand)
        already_has_brand = any(
            _has_contiguous_tokens(base_tokens, v.split())
            for v in brand_variants
        )
        if not already_has_brand:
            parts.append(brand.strip())

    if base:
        parts.append(base)

    if gender:
        gender_tokens = set(tokenize(gender))
        if not (gender_tokens & base_token_set):
            parts.append(gender.strip())

    if colour:
        colour_tokens = set(tokenize(colour))
        if not (colour_tokens <= base_token_set):
            parts.append(colour.strip())

    clean_category = _clean_category_leaf(category)
    if clean_category:
        cat_variants = _expand_category_variants(clean_category)
        # Skip appending e.g. "Shirts" when "Shirt" is already in product_name
        if not (cat_variants & base_token_set):
            parts.append(clean_category)

    query = " ".join(parts).strip()
    if not query and barcode:
        return barcode.strip()
    return query


def parse_price(raw_value) -> float | None:
    """Safely parse a numeric INR price from strings like '₹1,499' or numbers."""
    if raw_value is None or isinstance(raw_value, bool):
        return None
    if isinstance(raw_value, (int, float)):
        val = float(raw_value)
        return round(val, 2) if val > 0 else None

    text = str(raw_value).replace(",", "").strip()
    match = re.search(r"(\d+(?:\.\d{1,2})?)", text)
    if not match:
        return None
    val = float(match.group(1))
    return round(val, 2) if val > 0 else None


def evaluate_match(
    candidate_name: str,
    candidate_brand: str,
    target_product_name: str,
    target_brand: str = "",
    target_category: str = "",
    target_gender: str = "",
    target_colour: str = "",
    min_score: float = MIN_RELEVANCE_SCORE,
) -> tuple[bool, float, str]:
    """
    Evaluate whether a competitor listing matches the target product using
    whole-word token matching, attribute separation, and colour/gender conflict checks.
    Returns (is_relevant, relevance_score, reason).
    """
    cand_name_tokens = tokenize(candidate_name)
    cand_brand_tokens = tokenize(candidate_brand)
    if not cand_name_tokens:
        return False, 0.0, "missing_title"

    combined_tokens = cand_brand_tokens + cand_name_tokens
    combined_set = set(combined_tokens)

    # 1. Brand gate (whole-word / contiguous token sequence)
    brand_variants = expand_brand_variants(target_brand)
    brand_matched = False
    if brand_variants:
        brand_matched = any(
            _has_contiguous_tokens(combined_tokens, v.split())
            for v in brand_variants
        )
        if not brand_matched:
            return False, 0.0, "brand_mismatch"

    brand_token_set = set()
    for v in brand_variants:
        brand_token_set.update(v.split())

    # 2. Gender gate & match (whole-word only: "men" never matches "women")
    target_gender_tokens = set(tokenize(target_gender))
    target_gender_bucket = _classify_gender(target_gender_tokens or set(tokenize(target_product_name)))
    if _gender_conflict(target_gender_bucket, combined_set):
        return False, 0.0, "gender_mismatch"

    candidate_gender_bucket = _classify_gender(combined_set)
    gender_matched = False
    gender_unknown = candidate_gender_bucket is None
    if target_gender_bucket:
        bucket_map = {
            "men": MALE_GENDER_TOKENS,
            "women": FEMALE_GENDER_TOKENS,
            "boys": BOYS_GENDER_TOKENS,
            "girls": GIRLS_GENDER_TOKENS,
            "kids": KIDS_GENDER_TOKENS,
        }
        gender_matched = bool(combined_set & bucket_map[target_gender_bucket])

    # 3. Colour conflict detection & shade equivalence
    target_colours = _extract_target_colours(target_colour, target_product_name)
    candidate_colours = combined_set & KNOWN_COLOUR_TOKENS
    colour_unknown = len(candidate_colours) == 0
    colour_score_factor = 0.0

    if target_colours:
        allowed_shades = set()
        for col in target_colours:
            allowed_shades.update(COLOUR_SHADE_GROUPS.get(col, {col}))

        # Reject when candidate explicitly states another colour with no shade overlap
        if candidate_colours and not (candidate_colours & allowed_shades):
            return False, 0.0, "colour_mismatch"

        if candidate_colours & set(target_colours):
            colour_score_factor = 1.0
        elif candidate_colours & allowed_shades:
            colour_score_factor = 0.7
        elif colour_unknown:
            # Missing colour in candidate title is treated as unknown (neutral), not a conflict
            colour_score_factor = 0.5

    # 4. Separate generic category terms from distinctive product attributes
    clean_target_category = _clean_category_leaf(target_category)
    category_variants = _expand_category_variants(clean_target_category)
    target_name_tokens = tokenize(target_product_name)
    inferred_cat_terms = {
        tok for tok in target_name_tokens if tok in GENERIC_CATEGORY_TERMS
    }
    all_cat_terms = category_variants | inferred_cat_terms
    for tok in list(inferred_cat_terms):
        all_cat_terms.update(_expand_category_variants(tok))
    if "polo" in target_name_tokens or "polo" in category_variants:
        all_cat_terms.update({"tshirt", "tshirts", "tee", "tees", "shirt", "shirts"})

    category_matched = True
    if all_cat_terms:
        category_matched = bool(combined_set & all_cat_terms)
        if not category_matched:
            return False, 0.0, "category_mismatch"

    # Distinctive attributes exclude brand, stopwords, gender tokens, and generic category words.
    # Colour tokens are scored in step 3 unless the product has no other non-colour attributes
    # (prevents generic brand+category matches when colour is the sole product differentiator).
    gender_all = (
        MALE_GENDER_TOKENS
        | FEMALE_GENDER_TOKENS
        | BOYS_GENDER_TOKENS
        | GIRLS_GENDER_TOKENS
        | KIDS_GENDER_TOKENS
    )
    non_colour_attributes = {
        tok
        for tok in target_name_tokens
        if len(tok) > 1
        and tok not in STOPWORDS
        and tok not in brand_token_set
        and tok not in all_cat_terms
        and tok not in gender_all
        and tok not in KNOWN_COLOUR_TOKENS
    }
    attribute_tokens = non_colour_attributes or (
        set(target_colours) if target_colours else set()
    )

    # Key fabric/style descriptors (e.g. denim, linen, polo, slim) must appear if requested
    required_style_tokens = attribute_tokens & KEY_STYLE_ATTRIBUTES
    if required_style_tokens and not (required_style_tokens <= combined_set):
        return False, 0.0, "missing_required_attribute"

    attr_overlap = 0.0
    if attribute_tokens:
        for tok in attribute_tokens:
            if tok in combined_set:
                attr_overlap += 1.0
            elif tok in target_colours:
                shades = COLOUR_SHADE_GROUPS.get(tok, {tok})
                if candidate_colours & shades:
                    attr_overlap += 0.7

        # A category-only match (zero attribute matches) must never qualify
        if attr_overlap == 0.0:
            return False, 0.0, "no_attribute_match"

        attr_ratio = attr_overlap / len(attribute_tokens)
    else:
        attr_ratio = 1.0

    # 5. Explainable weighted score normalized to active target fields
    earned = 0.0
    possible = 0.0

    if brand_variants:
        possible += 0.30
        if brand_matched:
            earned += 0.30

    if all_cat_terms:
        possible += 0.15
        if category_matched:
            earned += 0.15

    if attribute_tokens:
        possible += 0.35
        earned += 0.35 * attr_ratio

    if target_gender_bucket:
        possible += 0.10
        if gender_matched:
            earned += 0.10
        elif gender_unknown:
            # Missing gender in candidate is unknown (neutral), ranking below explicit matches
            earned += 0.05

    if target_colours:
        possible += 0.10
        earned += 0.10 * colour_score_factor

    score = round(earned / possible, 3) if possible > 0 else 0.0
    if score < min_score:
        return False, score, "below_min_score"

    return True, score, "matched"


def score_match(
    candidate_name: str,
    candidate_brand: str,
    target_product_name: str,
    target_brand: str = "",
    target_category: str = "",
    target_gender: str = "",
    target_colour: str = "",
    min_score: float = MIN_RELEVANCE_SCORE,
) -> tuple[bool, float]:
    """
    Evaluate whether a competitor listing matches the target product.
    Returns (is_relevant, relevance_score).
    """
    ok, score, _ = evaluate_match(
        candidate_name=candidate_name,
        candidate_brand=candidate_brand,
        target_product_name=target_product_name,
        target_brand=target_brand,
        target_category=target_category,
        target_gender=target_gender,
        target_colour=target_colour,
        min_score=min_score,
    )
    return ok, score


def filter_and_rank_matches_with_diagnostics(
    candidates: list[dict],
    target_product_name: str = "",
    target_brand: str = "",
    target_category: str = "",
    target_gender: str = "",
    target_colour: str = "",
    target_barcode: str = "",
    limit: int = 5,
    min_score: float = MIN_RELEVANCE_SCORE,
) -> tuple[list[dict], dict]:
    """
    Filter, deduplicate, and rank competitor items while tracking raw, matched,
    and rejected candidate counts plus per-reason rejection breakdown.
    Preserves the 6-field match output structure.
    During barcode-only searches (`target_product_name` empty), requires verified
    structured GTIN equality and rejects plain text/title mentions safely.
    """
    seen = set()
    relevant = []
    rejection_reasons: dict[str, int] = {}
    normalized_target_gtin = normalize_gtin(target_barcode)
    has_descriptive_target = bool(
        (target_product_name or "").strip()
        or (target_brand or "").strip()
        or (target_category or "").strip()
        or (target_colour or "").strip()
    )

    def record_rejection(reason: str) -> None:
        rejection_reasons[reason] = rejection_reasons.get(reason, 0) + 1

    for item in candidates:
        price = parse_price(item.get("selling_price"))
        name = (item.get("product_name") or "").strip()
        brand = (item.get("brand") or "").strip()
        url = (item.get("product_url") or "").strip()
        competitor = (item.get("competitor_name") or "").strip()

        if not name:
            record_rejection("missing_title")
            continue
        if price is None:
            record_rejection("missing_price")
            continue

        dedup_key = (competitor.lower(), url.lower(), name.lower())
        if dedup_key in seen:
            record_rejection("duplicate")
            continue
        seen.add(dedup_key)

        cand_gtins = extract_structured_gtins(item)
        gtin_matched = bool(normalized_target_gtin and normalized_target_gtin in cand_gtins)

        if not has_descriptive_target:
            if not gtin_matched:
                record_rejection("unverified_barcode_no_gtin")
                continue
            score = 1.0
        else:
            ok, score, reason = evaluate_match(
                candidate_name=name,
                candidate_brand=brand,
                target_product_name=target_product_name,
                target_brand=target_brand,
                target_category=target_category,
                target_gender=target_gender,
                target_colour=target_colour,
                min_score=min_score,
            )
            if gtin_matched:
                score = 1.0
            elif not ok:
                record_rejection(reason)
                continue

        relevant.append(
            {
                "competitor_name": competitor,
                "product_name": name,
                "brand": brand or target_brand,
                "selling_price": price,
                "product_url": url,
                "relevance_score": score,
            }
        )

    relevant.sort(key=lambda x: x["relevance_score"], reverse=True)
    final_matches = relevant[:limit]

    truncated = len(relevant) - len(final_matches)
    if truncated > 0:
        rejection_reasons["truncated_by_limit"] = (
            rejection_reasons.get("truncated_by_limit", 0) + truncated
        )

    raw_count = len(candidates)
    matched_count = len(final_matches)
    diagnostics = {
        "raw_count": raw_count,
        "matched_count": matched_count,
        "rejected_count": raw_count - matched_count,
        "rejection_reasons": rejection_reasons,
    }
    return final_matches, diagnostics


def filter_and_rank_matches(
    candidates: list[dict],
    target_product_name: str,
    target_brand: str = "",
    target_category: str = "",
    target_gender: str = "",
    target_colour: str = "",
    limit: int = 5,
    min_score: float = MIN_RELEVANCE_SCORE,
) -> list[dict]:
    """
    Keep only relevant, deduplicated competitor items with valid prices
    meeting `min_score`, sorted from highest relevance score to lowest.
    """
    matches, _ = filter_and_rank_matches_with_diagnostics(
        candidates=candidates,
        target_product_name=target_product_name,
        target_brand=target_brand,
        target_category=target_category,
        target_gender=target_gender,
        target_colour=target_colour,
        limit=limit,
        min_score=min_score,
    )
    return matches


def utc_now_iso() -> str:
    """Return current UTC timestamp in ISO-8601 format."""
    return datetime.now(timezone.utc).isoformat()


def _normalize_schema_availability(raw: object) -> str:
    text = str(raw or "").strip()
    if not text:
        return "Unknown"
    lowered = text.lower()
    if "outofstock" in lowered or "out_of_stock" in lowered or "out of stock" in lowered or "sold out" in lowered:
        return "Out of Stock"
    if "instock" in lowered or "in_stock" in lowered or "in stock" in lowered:
        return "In Stock"
    return text


def _collect_jsonld_product_dicts(node: object) -> list[dict]:
    found: list[dict] = []
    if isinstance(node, list):
        for entry in node:
            found.extend(_collect_jsonld_product_dicts(entry))
        return found
    if not isinstance(node, dict):
        return found
    if "@graph" in node:
        found.extend(_collect_jsonld_product_dicts(node["@graph"]))
        return found
    node_type = node.get("@type")
    types = [str(t).lower() for t in (node_type if isinstance(node_type, list) else [node_type]) if t]
    if "product" in types or ("offers" in node and "name" in node):
        found.append(node)
    return found


def extract_structured_product_from_html(html: str, page_url: str = "") -> dict:
    """
    Shared reusable extractor for retailer HTML pages.
    Reads JSON-LD Product/Offer blocks, OpenGraph/Microdata tags, and explicitly
    labelled GS1 GTIN/EAN/UPC values without inventing missing prices or GTINs.
    """
    soup = BeautifulSoup(html or "", "html.parser")
    canonical_el = soup.find("link", attrs={"rel": "canonical"})
    canonical_url = (canonical_el.get("href") or "").strip() if canonical_el else ""

    title = ""
    brand = ""
    selling_price: float | None = None
    mrp: float | None = None
    currency: str | None = None
    availability = "Unknown"
    image_url = ""
    gtins: list[str] = []

    def add_gtins(vals: list[str]) -> None:
        for g in vals:
            if g not in gtins:
                gtins.append(g)

    for script in soup.find_all("script", attrs={"type": "application/ld+json"}):
        raw = (script.string or script.get_text() or "").strip()
        if not raw:
            continue
        try:
            data = json.loads(raw)
        except ValueError:
            continue

        for prod in _collect_jsonld_product_dicts(data):
            if not title:
                title = str(prod.get("name") or "").strip()
            if not brand:
                b_obj = prod.get("brand")
                if isinstance(b_obj, dict):
                    brand = str(b_obj.get("name") or "").strip()
                elif isinstance(b_obj, str):
                    brand = b_obj.strip()
            if not image_url:
                img = prod.get("image")
                if isinstance(img, list) and img:
                    img = img[0]
                if isinstance(img, dict):
                    img = img.get("url") or img.get("src")
                if isinstance(img, str):
                    image_url = img.strip()

            add_gtins(extract_structured_gtins(prod))

            offers = prod.get("offers")
            offer_list = offers if isinstance(offers, list) else ([offers] if isinstance(offers, dict) else [])
            for offer in offer_list:
                if not isinstance(offer, dict):
                    continue
                add_gtins(extract_structured_gtins(offer))
                pt = str(offer.get("priceType") or "").lower()
                if "listprice" in pt or "srp" in pt:
                    if mrp is None:
                        mrp = parse_price(offer.get("price") or offer.get("highPrice"))
                    continue
                if selling_price is None:
                    selling_price = parse_price(offer.get("price") or offer.get("lowPrice"))
                    if selling_price is not None and not currency and offer.get("priceCurrency"):
                        currency = str(offer.get("priceCurrency")).strip().upper() or None
                if not currency and offer.get("priceCurrency"):
                    currency = str(offer.get("priceCurrency")).strip().upper() or None
                if mrp is None:
                    mrp = parse_price(offer.get("highPrice"))
                if availability == "Unknown" and offer.get("availability"):
                    availability = _normalize_schema_availability(offer.get("availability"))

    if not title:
        og_title = soup.find("meta", attrs={"property": "og:title"})
        if og_title and og_title.get("content"):
            title = str(og_title["content"]).strip()
        elif soup.title:
            title = soup.title.get_text(" ", strip=True)

    if not brand:
        for prop in ("product:brand", "og:brand", "brand"):
            meta_b = soup.find("meta", attrs={"property": prop}) or soup.find("meta", attrs={"name": prop})
            if meta_b and meta_b.get("content"):
                brand = str(meta_b["content"]).strip()
                if brand:
                    break
        if not brand:
            brand_tag = soup.find(attrs={"itemprop": "brand"})
            if brand_tag:
                brand = str(brand_tag.get("content") or brand_tag.get_text(" ", strip=True) or "").strip()

    if not image_url:
        og_img = soup.find("meta", attrs={"property": "og:image"})
        if og_img and og_img.get("content"):
            image_url = str(og_img["content"]).strip()

    if selling_price is None:
        for prop in ("product:price:amount", "og:price:amount"):
            meta_p = soup.find("meta", attrs={"property": prop}) or soup.find("meta", attrs={"name": prop})
            if meta_p and meta_p.get("content"):
                selling_price = parse_price(meta_p["content"])
                if selling_price is not None:
                    break
        if selling_price is None:
            price_tag = soup.find(attrs={"itemprop": "price"})
            if price_tag:
                selling_price = parse_price(price_tag.get("content") or price_tag.get_text(" ", strip=True))

    if mrp is None:
        for prop in ("product:original_price:amount", "og:original_price:amount"):
            meta_mrp = soup.find("meta", attrs={"property": prop}) or soup.find("meta", attrs={"name": prop})
            if meta_mrp and meta_mrp.get("content"):
                mrp = parse_price(meta_mrp["content"])
                if mrp is not None:
                    break

    if availability == "Unknown":
        avail_tag = soup.find(attrs={"itemprop": "availability"})
        if avail_tag:
            availability = _normalize_schema_availability(
                avail_tag.get("href") or avail_tag.get("content") or avail_tag.get_text(" ", strip=True)
            )

    for prop in ("gtin", "gtin8", "gtin12", "gtin13", "gtin14", "ean", "upc"):
        for tag in soup.find_all(attrs={"itemprop": prop}):
            val = tag.get("content") or tag.get_text(strip=True)
            norm = normalize_gtin(val)
            if norm:
                add_gtins([norm])
        for meta in soup.find_all("meta", attrs={"property": f"product:{prop}"}):
            norm = normalize_gtin(meta.get("content"))
            if norm:
                add_gtins([norm])

    body_text = soup.get_text(" ", strip=True)
    for match in re.finditer(
        r"(?:gtin(?:1[234]|8)?|ean(?:-?13)?|upc|barcode)\s*[:#-]?\s*(\d{8,14})",
        body_text,
        re.IGNORECASE,
    ):
        norm = normalize_gtin(match.group(1))
        if norm:
            add_gtins([norm])

    if not currency:
        for prop in ("product:price:currency", "og:price:currency", "priceCurrency"):
            meta_cur = (
                soup.find("meta", attrs={"property": prop})
                or soup.find("meta", attrs={"name": prop})
                or soup.find(attrs={"itemprop": prop})
            )
            if meta_cur:
                raw_cur = str(meta_cur.get("content") or meta_cur.get_text(" ", strip=True) or "").strip().upper()
                if raw_cur:
                    currency = raw_cur
                    break

    # Some retailers (e.g. Pantaloons) omit JSON-LD brand and publish it in
    # embedded JSON ("Subbrand") or a PDP brand anchor element (class*="pdp_brand").
    if not brand:
        m_subbrand = re.search(
            r'\\?"(?:Subbrand|subBrand|brandName|BrandName)\\?"\s*:\s*\\?"([^"\\]{2,80})\\?"',
            html,
        )
        if m_subbrand:
            cand_brand = m_subbrand.group(1).strip()
            if cand_brand and cand_brand.upper() != "NULL":
                brand = cand_brand
    if not brand:
        brand_el = soup.find("a", class_=re.compile(r"pdp[_-]brand|product[_-]brand", re.I))
        if brand_el:
            cand_brand = brand_el.get_text(" ", strip=True)
            if cand_brand:
                brand = cand_brand

    # Some retailers (e.g. Pantaloons/ABFRL) store MRP in JSON-LD offers.price
    # and publish the actual discounted price in embedded JSON as "SellingPrice".
    m_sell_json = re.search(
        r'\\?"(?:SellingPrice|selling_price|offerPrice|finalPrice)\\?"\s*:\s*\\?"?([0-9]+(?:\.[0-9]{1,2})?)\\?"?',
        html,
    )
    if m_sell_json:
        embedded_sell = parse_price(m_sell_json.group(1))
        if embedded_sell is not None and embedded_sell > 0:
            if selling_price is not None and embedded_sell < selling_price:
                if mrp is None:
                    mrp = selling_price
                selling_price = embedded_sell
            elif selling_price is None:
                selling_price = embedded_sell

    if mrp is None:
        m_mrp_json = re.search(
            r'\\?"(?:mrp|compareAtPrice|compare_at_price|originalPrice|listPrice|strikePrice)\\?"\s*:\s*\\?"?([0-9]+(?:\.[0-9]{1,2})?)\\?"?',
            html,
            re.IGNORECASE,
        )
        if m_mrp_json:
            cand_mrp = parse_price(m_mrp_json.group(1))
            if cand_mrp is not None and (selling_price is None or cand_mrp >= selling_price):
                mrp = cand_mrp

    if mrp is None:
        page_text = soup.get_text(" ", strip=True)
        m_mrp_text = re.search(
            r'\bM\.?R\.?P\.?\s*:?\s*(?:₹|Rs\.?|INR)?\s*([\d,]+(?:\.\d{1,2})?)',
            page_text,
            re.IGNORECASE,
        )
        if m_mrp_text:
            cand_mrp = parse_price(m_mrp_text.group(1))
            if cand_mrp is not None and (selling_price is None or cand_mrp >= selling_price):
                mrp = cand_mrp

    if mrp is not None and selling_price is not None and mrp < selling_price:
        mrp = None

    return {
        "product_title": title or None,
        "brand": brand or None,
        "gtin": gtins[0] if gtins else None,
        "extracted_gtins": gtins,
        "selling_price": selling_price,
        "mrp": mrp,
        "currency": currency,
        "availability": availability,
        "image_url": image_url or None,
        "canonical_url": canonical_url or None,
        "product_page_url": page_url or None,
    }


def enrich_candidates_with_page_gtins(
    candidates: list[dict],
    target_barcode: str,
    headers: dict[str, str],
    get_fn=None,
    max_pages: int = 3,
    timeout: int = 6,
) -> list[dict]:
    """
    During barcode-focused searches when search cards lack structured GTINs,
    politely fetch top accessible candidate product pages (respecting blocks/timeouts
    and without bypassing CAPTCHA/WAF) to inspect structured on-page GTIN metadata.
    """
    clean_barcode = (target_barcode or "").strip()
    normalized_target = normalize_gtin(clean_barcode)
    if not clean_barcode or not candidates:
        return candidates

    # Skip network detail fetches if any candidate already carries matching structured GTIN
    if normalized_target and any(normalized_target in extract_structured_gtins(c) for c in candidates):
        return candidates

    http_get = get_fn or requests.get
    targets = [
        cand for cand in candidates
        if (cand.get("product_url") or "").startswith(("http://", "https://"))
        and not extract_structured_gtins(cand)
    ][:max_pages]
    if not targets:
        return candidates

    block_markers = (
        "access denied",
        "attention required",
        "cf-chl-",
        "verify you are human",
        "robot check",
        "validatecaptcha",
        "g-recaptcha",
        "captcha-delivery",
        "making sure you're not a bot",
        "just a moment",
        "enable javascript and cookies",
    )

    def _inspect(cand: dict) -> None:
        url = cand["product_url"]
        try:
            parsed = urlparse(url)
            origin = f"{parsed.scheme}://{parsed.netloc}"
            try:
                rob = http_get(f"{origin}/robots.txt", headers=headers, timeout=3)
                if getattr(rob, "status_code", 200) in (401, 403):
                    return
                if getattr(rob, "ok", False) and getattr(rob, "text", ""):
                    rp = RobotFileParser()
                    rp.parse(rob.text.splitlines())
                    if not rp.can_fetch(headers.get("User-Agent", "*"), url):
                        return
            except requests.RequestException:
                pass

            resp = http_get(url, headers=headers, timeout=timeout)
            status_code = getattr(resp, "status_code", None)
            text = getattr(resp, "text", "") or ""
            if status_code in (401, 403, 429, 503):
                return
            if any(m in text.lower() for m in block_markers):
                return
            extracted = extract_structured_product_from_html(text, url)
            if extracted["extracted_gtins"]:
                cand["gtins"] = extracted["extracted_gtins"]
            if cand.get("mrp") is None and extracted.get("mrp") is not None:
                cand["mrp"] = extracted["mrp"]
            if not cand.get("brand") and extracted.get("brand"):
                cand["brand"] = extracted["brand"]
        except requests.RequestException:
            return

    if len(targets) > 1:
        with ThreadPoolExecutor(max_workers=len(targets)) as pool:
            list(pool.map(_inspect, targets))
    else:
        _inspect(targets[0])

    return candidates


def build_comparison_rows(
    candidates: list[dict],
    matches: list[dict],
    retrieved_at: str | None = None,
    search_status: str = "ok",
    target_barcode: str = "",
) -> list[dict]:
    """
    Build enriched price comparison rows aligned with matched 6-key entries
    without changing the strict 6-key `matches` contract.
    """
    ts = retrieved_at or utc_now_iso()
    normalized_target_gtin = normalize_gtin(target_barcode)
    by_key: dict[tuple[str, str, str], dict] = {}
    for item in candidates:
        key = (
            (item.get("competitor_name") or "").strip().lower(),
            (item.get("product_url") or "").strip().lower(),
            (item.get("product_name") or "").strip().lower(),
        )
        by_key.setdefault(key, item)

    rows: list[dict] = []
    for match in matches:
        key = (
            (match.get("competitor_name") or "").strip().lower(),
            (match.get("product_url") or "").strip().lower(),
            (match.get("product_name") or "").strip().lower(),
        )
        raw = by_key.get(key, {})
        cand_gtins = extract_structured_gtins(raw)
        gtin_matched = bool(normalized_target_gtin and normalized_target_gtin in cand_gtins)
        selling_price = float(match["selling_price"])
        raw_mrp = parse_price(raw.get("mrp"))
        mrp = raw_mrp if raw_mrp is not None and raw_mrp >= selling_price else None
        discount_pct = (
            round(((mrp - selling_price) / mrp) * 100, 2)
            if mrp and mrp > selling_price
            else None
        )
        rows.append(
            {
                "website_name": match["competitor_name"],
                "product_name": match["product_name"],
                "brand": match["brand"],
                "image_url": (raw.get("image_url") or "").strip(),
                "product_url": match["product_url"],
                "selling_price": selling_price,
                "mrp": mrp,
                "discount_pct": discount_pct,
                "availability": (raw.get("availability") or "Available").strip(),
                "relevance_score": match["relevance_score"],
                "match_verification": "exact_gtin" if gtin_matched else "attribute_match",
                "verified_gtin": normalized_target_gtin if gtin_matched else None,
                "retrieved_at": ts,
                "search_status": search_status,
            }
        )
    return rows
