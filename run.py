import argparse
import hashlib
import os
import re
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Optional, Tuple
from urllib.parse import urljoin, urlparse
from urllib.robotparser import RobotFileParser

import requests
from bs4 import BeautifulSoup, Tag
from dotenv import load_dotenv

from schema import ConferenceOutput, EventInfo, NameMethod, SponsorRecord
from scorer import compute_confidence, compute_sponsor_value, normalise_tier

load_dotenv()

USER_AGENT = os.getenv("USER_AGENT", "IdentycaTrialBot/1.0 (+https://identyca.io)")
DELAY = max(1.0, float(os.getenv("REQUEST_DELAY_SECONDS", "1.2")))
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "").strip()

GENERIC_ALT_WORDS = {"logo", "sponsor", "image", "img", "partner", "exhibitor", "banner", "icon"}
SPONSOR_KEYWORDS = ("sponsor", "partner", "exhibitor", "supporter")


class PoliteFetcher:
    def __init__(self, user_agent: str, delay: float):
        self.session = requests.Session()
        self.session.headers.update({"User-Agent": user_agent})
        self.delay = delay
        self.last_req = 0.0
        self.robots_cache: Dict[str, RobotFileParser] = {}

    def allowed(self, url: str) -> bool:
        parsed = urlparse(url)
        base = f"{parsed.scheme}://{parsed.netloc}"
        if base not in self.robots_cache:
            rp = RobotFileParser()
            try:
                r = self.session.get(f"{base}/robots.txt", timeout=10)
                if r.status_code == 200:
                    rp.parse(r.text.splitlines())
                elif r.status_code in (401, 403):
                    rp.disallow_all = True
                else:
                    rp.allow_all = True
            except Exception:
                rp.allow_all = True
            self.robots_cache[base] = rp
        return self.robots_cache[base].can_fetch(USER_AGENT, url)

    def get(self, url: str) -> Optional[requests.Response]:
        if not self.allowed(url):
            print(f"[WARN] Blocked by robots.txt: {url}")
            return None
        elapsed = time.time() - self.last_req
        if elapsed < self.delay:
            time.sleep(self.delay - elapsed)
        resp = self.session.get(url, timeout=20)
        self.last_req = time.time()
        resp.raise_for_status()
        return resp


def slugify(text: str) -> str:
    clean = re.sub(r"[^a-zA-Z0-9]+", "-", text.lower()).strip("-")
    return clean[:60] or "unknown-sponsor"


def clean_company_name(raw: str) -> str:
    raw = re.sub(r"%20", " ", raw)
    raw = re.sub(
        r"\b(logo|sponsor|partner|exhibitor|icon|banner|scaled|rgb|cmyk|high\s*res|"
        r"full\s*color|full\s*version|transparent|master|primary|composition|"
        r"description|final|update|resized|stacked|negative|eps|pvc|sm|tm)\b",
        "",
        raw,
        flags=re.I,
    )
    raw = re.sub(r"[-_]+", " ", raw)
    raw = re.sub(r"\b202[0-9]\b", "", raw)
    return re.sub(r"\s+", " ", raw).strip(" -_|0123456789")


def is_likely_decorative_banner(
    name: str, method: NameMethod, website: Optional[str], tier_raw: Optional[str]
) -> bool:
    non_sponsor_tokens = (
        "footer", "header", "banner", "form", "button", "cta", "resizeimage", "placeholder",
        "headshot", "portrait", "exterior", "lounge", "screenshot", "expand all",
        "project manager", "director", "사진", "증명",
    )
    if any(tok in name.lower() for tok in non_sponsor_tokens):
        return True
    if method == "filename" and not website and not tier_raw:
        return True
    return False


def identify_with_vision(image_bytes: bytes, mime_type: str) -> Optional[str]:
    if not GEMINI_API_KEY:
        return None
    try:
        from google import genai
        from google.genai import types

        client = genai.Client(api_key=GEMINI_API_KEY)
        resp = client.models.generate_content(
            model="gemini-3.5-flash-lite",
            contents=[
                types.Part.from_bytes(data=image_bytes, mime_type=mime_type),
                "Extract ONLY the company or brand name shown in this sponsor logo. Return just the name, nothing else.",
            ],
        )
        name = (resp.text or "").strip().strip('"').strip("'")
        return name if 1 < len(name) < 80 else None
    except Exception:
        return None


def resolve_sponsor_name(
    alt: str,
    caption: str,
    website: Optional[str],
    logo_url: Optional[str],
    image_bytes: Optional[bytes] = None,
    mime_type: str = "image/png",
) -> Tuple[str, NameMethod]:
    alt_clean = clean_company_name(alt)
    if alt_clean and alt_clean.lower() not in GENERIC_ALT_WORDS and len(alt_clean) > 1:
        return alt_clean, "alt_text"

    cap_clean = clean_company_name(caption)
    if cap_clean and cap_clean.lower() not in GENERIC_ALT_WORDS and len(cap_clean) > 1:
        return cap_clean, "caption"

    if website:
        domain = urlparse(website).netloc.replace("www.", "")
        root = domain.split(".")[0]
        if root and len(root) > 1:
            return root.capitalize(), "link_domain"

    if image_bytes:
        vision_name = identify_with_vision(image_bytes, mime_type)
        if vision_name:
            return vision_name, "vision"

    if logo_url:
        fname = os.path.splitext(os.path.basename(urlparse(logo_url).path))[0]
        fname_clean = clean_company_name(fname)
        is_hex_id = bool(re.fullmatch(r"[0-9a-f]{16,}", fname_clean.replace(" ", ""), re.I))
        if fname_clean and len(fname_clean) > 1 and not is_hex_id:
            return fname_clean.title(), "filename"

    return "Unknown Sponsor", "filename"


def extract_img_src(img: Tag, page_url: str) -> Optional[str]:
    for attr in ("src", "data-src", "data-lazy-src", "data-original"):
        val = img.get(attr)
        if val and not str(val).startswith("data:image/gif"):
            return urljoin(page_url, str(val).strip())
    srcset = img.get("srcset") or img.get("data-srcset")
    if srcset:
        first = str(srcset).split(",")[0].strip().split(" ")[0]
        if first:
            return urljoin(page_url, first)
    return None


def discover_sponsor_pages(start_url: str, soup: BeautifulSoup) -> List[str]:
    pages = [start_url]
    base_domain = urlparse(start_url).netloc
    start_path = urlparse(start_url).path.rstrip("/")
    for a in soup.find_all("a", href=True):
        href = str(a["href"]).strip()
        text = a.get_text(" ", strip=True).lower()
        full_url = urljoin(start_url, href).split("#")[0]
        parsed_full = urlparse(full_url)
        if parsed_full.netloc != base_domain or not parsed_full.path.startswith(start_path):
            continue
        if any(k in href.lower() or k in text for k in SPONSOR_KEYWORDS):
            if full_url not in pages and not full_url.lower().endswith(".pdf"):
                pages.append(full_url)
    return pages[:4]


def extract_sponsors_from_soup(
    soup: BeautifulSoup, page_url: str, fetcher: PoliteFetcher, logos_dir: Path, warnings: List[str]
) -> List[dict]:
    raw_items = []
    seen_keys = set()
    downloaded_hashes: Dict[str, str] = {}

    for chrome in soup.find_all(["header", "footer", "nav"]):
        chrome.decompose()

    for non_sponsor in soup.find_all(["section", "div"]):
        if not getattr(non_sponsor, "attrs", None):
            continue
        attrs = f"{non_sponsor.get('id', '')} {' '.join(non_sponsor.get('class', []))}".lower()
        if any(bad in attrs for bad in ("speaker", "agenda", "schedule", "venue", "testimonial")):
            if not any(good in attrs for good in SPONSOR_KEYWORDS):
                non_sponsor.decompose()

    root_area = soup.find("main") or soup.body or soup
    sponsor_sections = [
        tag for tag in root_area.find_all(["section", "div"], recursive=True)
        if any(k in f"{tag.get('id', '')} {' '.join(tag.get('class', []))}".lower() for k in SPONSOR_KEYWORDS)
        and not tag.find_parent(
            lambda p: p.name in {"section", "div"}
            and any(k in f"{p.get('id', '')} {' '.join(p.get('class', []))}".lower() for k in SPONSOR_KEYWORDS)
        )
    ]
    containers = sponsor_sections if sponsor_sections else [root_area]

    host_root = urlparse(page_url).netloc.replace("www.", "").split(".")[0].lower()

    for container in containers:
        current_tier: Optional[str] = None
        for el in container.find_all(["h1", "h2", "h3", "h4", "h5", "h6", "strong", "p", "img", "svg", "div"]):
            if el.name in {"h1", "h2", "h3", "h4", "h5", "h6", "strong", "p"}:
                heading_txt = el.get_text(" ", strip=True)
                if len(heading_txt) <= 50 and any(k in heading_txt.lower() for k in (
                    "title", "platinum", "gold", "silver", "bronze",
                    "sponsor", "partner", "exhibitor", "media", "supporter"
                )):
                    current_tier = heading_txt
                continue

            logo_url: Optional[str] = None
            inline_svg: Optional[str] = None
            alt_text = ""

            if el.name == "img":
                logo_url = extract_img_src(el, page_url)
                alt_text = str(el.get("alt") or "")
            elif el.name == "svg":
                inline_svg = str(el)
                title_tag = el.find("title")
                alt_text = title_tag.get_text(strip=True) if title_tag else ""
            elif el.name == "div" and el.get("style") and "background-image" in str(el.get("style")):
                m = re.search(r'url\(["\']?(.*?)["\']?\)', str(el.get("style")))
                if m:
                    logo_url = urljoin(page_url, m.group(1))

            if not logo_url and not inline_svg:
                continue

            if logo_url and any(skip in logo_url.lower() for skip in ("icon", "favicon", "arrow", "close", "menu", "avatar", "blur_", "_dsc")):
                continue

            parent_link = el.find_parent("a", href=True)
            website: Optional[str] = None
            if parent_link:
                href = urljoin(page_url, str(parent_link["href"]))
                if urlparse(href).netloc != urlparse(page_url).netloc:
                    website = href

            caption = ""
            fig = el.find_parent(["figure", "li", "div"])
            if fig:
                cap_el = fig.find(["figcaption", "p", "span"])
                if cap_el and len(cap_el.get_text(strip=True)) < 60:
                    caption = cap_el.get_text(" ", strip=True)

            img_bytes: Optional[bytes] = None
            mime = "image/png"
            ext = ".png"
            if logo_url:
                try:
                    r = fetcher.get(logo_url)
                    if r and r.content:
                        img_bytes = r.content
                        mime = r.headers.get("Content-Type", "image/png").split(";")[0]
                        if "svg" in mime or logo_url.lower().endswith(".svg"):
                            ext = ".svg"
                        elif "jpeg" in mime or "jpg" in mime:
                            ext = ".jpg"
                        elif "webp" in mime:
                            ext = ".webp"
                except Exception as e:
                    warnings.append(f"Failed downloading logo {logo_url}: {e}")
            elif inline_svg:
                img_bytes = inline_svg.encode("utf-8")
                mime = "image/svg+xml"
                ext = ".svg"

            name, method = resolve_sponsor_name(alt_text, caption, website, logo_url, img_bytes, mime)
            is_host_brand = len(name) >= 4 and (host_root in name.lower() or name.lower() in host_root)
            if (
                name == "Unknown Sponsor"
                or is_host_brand
                or is_likely_decorative_banner(name, method, website, current_tier)
                or name.lower() in seen_keys
            ):
                continue
            seen_keys.add(name.lower())

            logo_rel_path: Optional[str] = None
            if img_bytes:
                digest = hashlib.md5(img_bytes).hexdigest()
                if digest in downloaded_hashes:
                    logo_rel_path = downloaded_hashes[digest]
                else:
                    fname = f"{slugify(name)}{ext}"
                    out_path = logos_dir / fname
                    out_path.write_bytes(img_bytes)
                    logo_rel_path = f"logos/{fname}"
                    downloaded_hashes[digest] = logo_rel_path

            raw_items.append({
                "name": name,
                "tier_raw": current_tier,
                "tier_normalised": normalise_tier(current_tier),
                "website": website,
                "logo_source_url": logo_url,
                "logo_file": logo_rel_path,
                "source_page_url": page_url,
                "name_method": method,
            })

    return raw_items


def run_pipeline(url: str, out_dir: Path) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    logos_dir = out_dir / "logos"
    logos_dir.mkdir(parents=True, exist_ok=True)

    fetcher = PoliteFetcher(USER_AGENT, DELAY)
    warnings: List[str] = []

    resp = fetcher.get(url)
    if not resp:
        raise RuntimeError(f"Could not fetch entry URL: {url}")

    root_soup = BeautifulSoup(resp.text, "html.parser")
    event_title = root_soup.title.get_text(strip=True) if root_soup.title else urlparse(url).netloc

    target_pages = discover_sponsor_pages(url.split("#")[0], root_soup)
    all_raw: List[dict] = []

    # 2. Global deduplication across discovered subpages
    global_seen = set()
    for page in target_pages:
        soup = root_soup if page == url.split("#")[0] else None
        if soup is None:
            p_resp = fetcher.get(page)
            if not p_resp:
                continue
            soup = BeautifulSoup(p_resp.text, "html.parser")
        for item in extract_sponsors_from_soup(soup, page, fetcher, logos_dir, warnings):
            key = item["name"].lower()
            if key not in global_seen:
                global_seen.add(key)
                all_raw.append(item)

    name_counts: Dict[str, int] = {}
    for item in all_raw:
        k = item["name"].lower()
        name_counts[k] = name_counts.get(k, 0) + 1

    final_sponsors: List[SponsorRecord] = []
    for idx, item in enumerate(all_raw):
        conf = compute_confidence(
            name_method=item["name_method"],
            has_website=bool(item["website"]),
            has_logo_file=bool(item["logo_file"]),
            has_raw_tier=bool(item["tier_raw"]),
        )
        needs_review = conf < 0.70
        if needs_review:
            warnings.append(f"Low confidence ({conf}) for '{item['name']}' via {item['name_method']} — flagged for human review.")

        val_score, reasons = compute_sponsor_value(
            tier_norm=item["tier_normalised"],
            position_index=idx,
            total_sponsors=len(all_raw),
            has_website=bool(item["website"]),
            has_logo_file=bool(item["logo_file"]),
            appears_multiple_times=name_counts[item["name"].lower()] > 1,
        )

        final_sponsors.append(
            SponsorRecord(
                **item,
                confidence_score=conf,
                needs_review=needs_review,
                sponsor_value_score=val_score,
                score_reasons=reasons,
            )
        )

    output = ConferenceOutput(
        event=EventInfo(
            name=event_title,
            url=url,
            scraped_at=datetime.now(timezone.utc).isoformat(),
        ),
        sponsors=final_sponsors,
        warnings=warnings,
    )

    json_path = out_dir / "sponsors.json"
    json_path.write_text(output.model_dump_json(indent=2), encoding="utf-8")
    print(f"[DONE] Extracted {len(final_sponsors)} sponsors -> {json_path}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Identyca Sponsor Extraction & Scoring CLI")
    parser.add_argument("--url", required=True, help="Conference root or sponsor page URL")
    parser.add_argument("--out", required=True, help="Output directory")
    args = parser.parse_args()
    run_pipeline(args.url, Path(args.out))