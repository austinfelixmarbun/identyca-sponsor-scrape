from typing import List, Optional, Tuple
from schema import NameMethod, TierNormalised

TIER_BASE_POINTS = {
    "title": 45,
    "platinum": 40,
    "gold": 33,
    "silver": 25,
    "bronze": 18,
    "partner": 20,
    "exhibitor": 15,
    "media": 10,
    "other": 12,
}

METHOD_CONFIDENCE = {
    "alt_text": 0.85,
    "caption": 0.85,
    "link_domain": 0.75,
    "vision": 0.72,
    "ocr": 0.68,
    "filename": 0.55,
    "manual": 1.0,
}

def normalise_tier(tier_raw: Optional[str]) -> TierNormalised:
    if not tier_raw:
        return "other"
    t = tier_raw.lower()
    for key in ["title", "platinum", "gold", "silver", "bronze", "partner", "exhibitor", "media"]:
        if key in t:
            return key
    if "lead" in t or "headline" in t or "principal" in t:
        return "title"
    if "associate" in t or "supporting" in t:
        return "silver"
    return "other"

def compute_confidence(
    name_method: NameMethod,
    has_website: bool,
    has_logo_file: bool,
    has_raw_tier: bool,
) -> float:
    score = METHOD_CONFIDENCE.get(name_method, 0.5)
    if has_website:
        score += 0.08
    if has_logo_file:
        score += 0.05
    if not has_raw_tier:
        score -= 0.07
    return round(max(0.0, min(1.0, score)), 2)

def compute_sponsor_value(
    tier_norm: TierNormalised,
    position_index: int,
    total_sponsors: int,
    has_website: bool,
    has_logo_file: bool,
    appears_multiple_times: bool = False,
) -> Tuple[int, List[str]]:
    reasons: List[str] = []

    tier_pts = TIER_BASE_POINTS.get(tier_norm, 12)
    reasons.append(f"Tier '{tier_norm}' contributes {tier_pts}/45 pts")

    ratio = 1.0 - (position_index / max(total_sponsors, 1))
    prominence_pts = round(5 + ratio * 15)
    reasons.append(f"Top-{position_index + 1} page placement adds {prominence_pts}/20 pts")

    overlap_pts = 15 if appears_multiple_times else 5
    if appears_multiple_times:
        reasons.append("Appears across multiple sections/roles (+15/15 pts)")
    else:
        reasons.append("Single-listing presence (+5/15 pts)")

    completeness_pts = (10 if has_website else 0) + (10 if has_logo_file else 0)
    reasons.append(f"Record completeness (website + logo) adds {completeness_pts}/20 pts")

    total = min(100, tier_pts + prominence_pts + overlap_pts + completeness_pts)
    return total, reasons

    