#!/usr/bin/env python3
"""Stage 1: Discover candidate businesses and public contact/social signals.

Writes normalized candidate records to data/candidates.json using Python stdlib only.
Supports three modes:
  - --dry-run: deterministic offline fixture data using RFC 2606 .example.com domains
  - --seed-file: ingest CSV or JSON candidates and optionally enrich from homepages
  - live (default): Google Places API v1 when GOOGLE_PLACES_API_KEY is set, otherwise
    OpenStreetMap Nominatim + Overpass API, followed by homepage signal enrichment.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import csv
import html.parser
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_OUT = REPO_ROOT / "data" / "candidates.json"
DEFAULT_NICHE = "HVAC"
DEFAULT_GEOGRAPHY = "St. Louis, MO"
USER_AGENT = "MarketScout/1.0 (demand-first local research; stdlib)"
MAX_HTML_BYTES = 512 * 1024

OVERPASS_ENDPOINTS = (
    "https://overpass-api.de/api/interpreter",
    "https://overpass.kumi.systems/api/interpreter",
    "https://overpass.private.coffee/api/interpreter",
)
NON_BUSINESS_OSM_CLASSES = {
    "highway",
    "boundary",
    "place",
    "waterway",
    "natural",
    "landuse",
    "railway",
}

PHONE_RE = re.compile(r"(?:\+?1[-.\s]?)?\(?\b[2-9]\d{2}\)?[-.\s]?\d{3}[-.\s]?\d{4}\b")
EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
CONTACT_KEYWORDS = ("contact", "get-in-touch", "reach-us", "about")
CAREERS_KEYWORDS = ("career", "careers", "jobs", "hiring", "join-our-team", "employment")
SOCIAL_PATTERNS = {
    "facebook": ("facebook.com/",),
    "instagram": ("instagram.com/",),
    "linkedin": ("linkedin.com/",),
    "yelp": ("yelp.com/",),
}

# Maps common niche tokens to OpenStreetMap tag filters for zero-key live discovery.
OSM_TAG_MAP: dict[str, list[tuple[str, str]]] = {
    "hvac": [("craft", "hvac"), ("shop", "hvac")],
    "plumb": [("craft", "plumber")],
    "electric": [("craft", "electrician")],
    "roof": [("craft", "roofer")],
    "landscap": [("craft", "gardener"), ("craft", "landscaper")],
    "dent": [("amenity", "dentist"), ("healthcare", "dentist")],
    "clinic": [("amenity", "clinic"), ("healthcare", "clinic")],
    "chiropract": [("healthcare", "chiropractor")],
    "vet": [("amenity", "veterinary")],
    "auto": [("shop", "car_repair"), ("amenity", "car_wash")],
    "mechanic": [("shop", "car_repair")],
    "law": [("office", "lawyer")],
    "attorney": [("office", "lawyer")],
    "legal": [("office", "lawyer")],
    "account": [("office", "accountant")],
    "cpa": [("office", "accountant")],
    "insurance": [("office", "insurance")],
    "real estate": [("office", "estate_agent")],
    "salon": [("shop", "hairdresser"), ("shop", "beauty")],
    "spa": [("leisure", "spa"), ("shop", "beauty")],
    "gym": [("leisure", "fitness_centre")],
    "fitness": [("leisure", "fitness_centre")],
    "restaurant": [("amenity", "restaurant")],
    "cafe": [("amenity", "cafe")],
    "bakery": [("shop", "bakery")],
    "clean": [("shop", "dry_cleaning"), ("craft", "cleaning")],
    "pest": [("craft", "pest_control")],
    "locksmith": [("craft", "locksmith")],
}

ST_LOUIS_STREETS = [
    "4120 Manchester Ave, St. Louis, MO 63110",
    "7815 Forsyth Blvd, Clayton, MO 63105",
    "11420 Gravois Rd, St. Louis, MO 63126",
    "2908 Chippewa St, St. Louis, MO 63118",
    "9640 Olive Blvd, Olivette, MO 63132",
    "14210 Ladue Rd, Chesterfield, MO 63017",
]


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def load_dotenv(env_path: Path) -> dict[str, str]:
    """Read key=value pairs from .env without printing secrets."""
    values: dict[str, str] = {}
    if not env_path.is_file():
        return values
    try:
        for raw_line in env_path.read_text(encoding="utf-8").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, val = line.split("=", 1)
            key = key.strip()
            val = val.strip().strip('"').strip("'")
            if key:
                values[key] = val
    except OSError:
        return {}
    return values


def get_config_value(key: str, env_values: dict[str, str]) -> str | None:
    return os.environ.get(key) or env_values.get(key) or None


def normalize_url(url: str | None) -> str | None:
    if not url:
        return None
    cleaned = url.strip()
    if not cleaned:
        return None
    if not re.match(r"^https?://", cleaned, re.IGNORECASE):
        cleaned = "https://" + cleaned
    return cleaned


def slugify(text: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "", text.lower())
    return slug or "business"


def is_st_louis(geography: str) -> bool:
    geo = geography.lower()
    return "st. louis" in geo or "st louis" in geo or "saint louis" in geo


def parse_query_args(
    query: list[str],
    niche_flag: str | None,
    geo_flag: str | None,
) -> tuple[str, str]:
    """Resolve niche and geography from explicit flags and optional positional query."""
    geography = geo_flag.strip() if geo_flag else None
    niche = niche_flag.strip() if niche_flag else None

    raw_query = " ".join(query).strip()
    if raw_query and not niche:
        in_match = re.match(r"^(.*?)\s+in\s+(.+)$", raw_query, re.IGNORECASE)
        if in_match and not geography:
            niche = in_match.group(1).strip()
            geography = in_match.group(2).strip()
        elif not geography and re.search(r",\s*[A-Za-z]{2}\b", raw_query):
            # Single positional city, ST input (e.g. "Austin, TX")
            niche = "local service businesses"
            geography = raw_query
        else:
            niche = raw_query

    return niche or DEFAULT_NICHE, geography or DEFAULT_GEOGRAPHY


class LinkAndTextExtractor(html.parser.HTMLParser):
    """Lightweight stdlib HTML parser for contact links, social URLs, and visible text."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.hrefs: list[tuple[str, str]] = []
        self._current_href: str | None = None
        self._current_anchor_text: list[str] = []
        self._skip_depth = 0
        self.text_parts: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        lower = tag.lower()
        if lower in ("script", "style", "noscript"):
            self._skip_depth += 1
            return
        if lower == "a":
            attr_map = {k.lower(): (v or "") for k, v in attrs}
            href = attr_map.get("href", "").strip()
            if href:
                self._current_href = href
                self._current_anchor_text = []

    def handle_endtag(self, tag: str) -> None:
        lower = tag.lower()
        if lower in ("script", "style", "noscript") and self._skip_depth > 0:
            self._skip_depth -= 1
            return
        if lower == "a" and self._current_href is not None:
            anchor = " ".join(self._current_anchor_text).strip()
            self.hrefs.append((self._current_href, anchor))
            self._current_href = None
            self._current_anchor_text = []

    def handle_data(self, data: str) -> None:
        if self._skip_depth > 0:
            return
        cleaned = data.strip()
        if cleaned:
            self.text_parts.append(cleaned)
            if self._current_href is not None:
                self._current_anchor_text.append(cleaned)


def fetch_html(url: str, timeout: float) -> tuple[str | None, str]:
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": USER_AGENT,
            "Accept": "text/html,application/xhtml+xml;q=0.9,*/*;q=0.8",
        },
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        final_url = resp.geturl()
        raw = resp.read(MAX_HTML_BYTES)
        charset = resp.headers.get_content_charset() or "utf-8"
        try:
            text = raw.decode(charset, errors="replace")
        except LookupError:
            text = raw.decode("utf-8", errors="replace")
        return text, final_url


def enrich_candidate_from_homepage(candidate: dict[str, Any], timeout: float) -> dict[str, Any]:
    """Fetch homepage once to extract public mailto, tel, social, and careers signals."""
    url = candidate.get("url")
    if not url:
        return candidate

    try:
        html_text, final_url = fetch_html(url, timeout=timeout)
    except (urllib.error.URLError, TimeoutError, OSError, ValueError):
        return candidate

    if not html_text:
        return candidate

    parser = LinkAndTextExtractor()
    try:
        parser.feed(html_text)
    except Exception:
        pass

    contact = candidate.setdefault("contact", {})
    social = candidate.setdefault("social_signals", {})
    visible_text = " ".join(parser.text_parts)

    for href, anchor in parser.hrefs:
        lower_href = href.lower()
        lower_anchor = anchor.lower()
        if lower_href.startswith("tel:") and not contact.get("phone"):
            contact["phone"] = urllib.parse.unquote(href[4:].split("?")[0]).strip()
            continue
        if lower_href.startswith("mailto:") and not contact.get("email"):
            candidate_email = urllib.parse.unquote(href[7:].split("?")[0]).strip()
            if EMAIL_RE.fullmatch(candidate_email):
                contact["email"] = candidate_email
            continue

        resolved = urllib.parse.urljoin(final_url, href)
        resolved_lower = resolved.lower()

        for platform, needles in SOCIAL_PATTERNS.items():
            if any(needle in resolved_lower for needle in needles) and not social.get(platform):
                social[platform] = resolved

        if not contact.get("contact_page"):
            if any(k in resolved_lower or k in lower_anchor for k in CONTACT_KEYWORDS):
                if urllib.parse.urlparse(resolved).netloc == urllib.parse.urlparse(final_url).netloc:
                    contact["contact_page"] = resolved

        if not social.get("careers_url"):
            if any(k in resolved_lower or k in lower_anchor for k in CAREERS_KEYWORDS):
                social["careers_url"] = resolved

    if not contact.get("phone"):
        phone_match = PHONE_RE.search(visible_text)
        if phone_match:
            contact["phone"] = phone_match.group(0)

    if not contact.get("email"):
        for email_match in EMAIL_RE.findall(visible_text):
            if not email_match.lower().endswith((".png", ".jpg", ".jpeg", ".gif", ".svg", ".webp")):
                contact["email"] = email_match
                break

    return candidate


def enrich_candidates(
    candidates: list[dict[str, Any]],
    timeout: float,
    workers: int = 5,
) -> list[dict[str, Any]]:
    with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, workers)) as executor:
        return list(executor.map(lambda c: enrich_candidate_from_homepage(c, timeout), candidates))


def build_dry_run_candidates(niche: str, geography: str, limit: int) -> list[dict[str, Any]]:
    """Build 6 deterministic, differentiated RFC 2606 fixture candidates."""
    niche_title = niche.strip().title() if niche.strip().islower() else niche.strip()
    city_label = geography.split(",")[0].strip() or "St. Louis"
    city_slug = slugify(city_label)
    niche_slug = slugify(niche_title)[:10] or "service"

    def addr(index: int, street: str) -> str:
        if is_st_louis(geography):
            return ST_LOUIS_STREETS[index]
        return f"{street}, {geography}"

    fixtures: list[dict[str, Any]] = [
        {
            "id": "cand-01",
            "name": f"Gateway {niche_title} Solutions",
            "url": f"http://gateway-{niche_slug}.example.com",
            "category": niche_title,
            "geography": geography,
            "address": addr(0, "412 Main St"),
            "contact": {
                "phone": "(314) 555-0142",
                "email": f"info@gateway-{niche_slug}.example.com",
                "contact_page": f"http://gateway-{niche_slug}.example.com/contact.html",
            },
            "social_signals": {
                "google_business_profile": True,
                "google_rating": 3.8,
                "review_count": 142,
                "facebook": f"https://facebook.com/gateway-{niche_slug}-{city_slug}",
                "instagram": None,
                "linkedin": f"https://linkedin.com/company/gateway-{niche_slug}",
                "yelp": f"https://yelp.com/biz/gateway-{niche_slug}-{city_slug}",
                "careers_url": f"http://gateway-{niche_slug}.example.com/careers",
                "active_job_posts": 3,
                "review_snippets": [
                    "Left two voicemails and waited over 48 hours for a callback on an urgent request.",
                    "Great crew once they showed up, but there is no online booking and scheduling took three phone calls.",
                ],
                "hiring_snippets": [
                    "Urgently hiring full-time Dispatcher / Office Scheduler",
                    "Customer Service Representative (phone intake & callback coordination)",
                    "Lead Field Technician",
                ],
            },
            "source": "dry-run-fixture",
            "dry_run_profile": {
                "http_status": 200,
                "load_time_ms": 4250,
                "uses_https": False,
                "ssl_valid": False,
                "has_viewport": False,
                "html_bytes": 184200,
                "has_booking_platform": False,
                "booking_platform": None,
                "has_intake_form": False,
                "has_booking_cta": False,
                "has_local_business_schema": False,
                "schema_types": [],
                "title": "Home Page | Welcome",
                "meta_description": "",
                "has_h1": False,
                "has_canonical": False,
                "has_og_tags": False,
                "mentions_geography": False,
                "has_careers_link": True,
            },
        },
        {
            "id": "cand-02",
            "name": f"Midwest Precision {niche_title}",
            "url": f"https://midwest-{niche_slug}.example.com",
            "category": niche_title,
            "geography": geography,
            "address": addr(1, "785 Oak Ave"),
            "contact": {
                "phone": "(314) 555-0188",
                "email": None,
                "contact_page": None,
            },
            "social_signals": {
                "google_business_profile": True,
                "google_rating": 4.0,
                "review_count": 96,
                "facebook": f"https://facebook.com/midwest-{niche_slug}",
                "instagram": f"https://instagram.com/midwest{niche_slug}",
                "linkedin": None,
                "yelp": None,
                "careers_url": f"https://midwest-{niche_slug}.example.com/jobs",
                "active_job_posts": 2,
                "review_snippets": [
                    "Their website form threw an error on my phone, so I had to call back the next morning.",
                    "Pricing quote felt unclear until the final invoice arrived.",
                ],
                "hiring_snippets": [
                    "Front Desk Intake Coordinator needed immediately",
                    "Office Manager / Billing Specialist",
                ],
            },
            "source": "dry-run-fixture",
            "dry_run_profile": {
                "http_status": 503,
                "load_time_ms": 3890,
                "uses_https": True,
                "ssl_valid": True,
                "has_viewport": True,
                "html_bytes": 14200,
                "error_message": "Simulated intermittent 503 Service Unavailable during peak hours",
                "has_booking_platform": False,
                "booking_platform": None,
                "has_intake_form": False,
                "has_booking_cta": False,
                "has_local_business_schema": False,
                "schema_types": [],
                "title": "Service Temporarily Unavailable",
                "meta_description": "",
                "has_h1": True,
                "has_canonical": False,
                "has_og_tags": False,
                "mentions_geography": False,
                "has_careers_link": True,
            },
        },
        {
            "id": "cand-03",
            "name": f"Archway {niche_title} Pros",
            "url": f"https://archway-{niche_slug}.example.com",
            "category": niche_title,
            "geography": geography,
            "address": addr(2, "1140 Market St"),
            "contact": {
                "phone": "(314) 555-0126",
                "email": f"service@archway-{niche_slug}.example.com",
                "contact_page": f"https://archway-{niche_slug}.example.com/contact",
            },
            "social_signals": {
                "google_business_profile": True,
                "google_rating": 4.2,
                "review_count": 78,
                "facebook": f"https://facebook.com/archway-{niche_slug}",
                "instagram": None,
                "linkedin": None,
                "yelp": f"https://yelp.com/biz/archway-{niche_slug}",
                "careers_url": None,
                "active_job_posts": 1,
                "review_snippets": [
                    "Friendly team, but wish I could request an estimate and pick a time slot online instead of playing phone tag.",
                ],
                "hiring_snippets": [
                    "Part-time Receptionist / Appointment Scheduler",
                ],
            },
            "source": "dry-run-fixture",
            "dry_run_profile": {
                "http_status": 200,
                "load_time_ms": 1820,
                "uses_https": True,
                "ssl_valid": True,
                "has_viewport": True,
                "html_bytes": 96500,
                "has_booking_platform": False,
                "booking_platform": None,
                "has_intake_form": False,
                "has_booking_cta": True,
                "has_local_business_schema": False,
                "schema_types": ["WebSite"],
                "title": f"Archway {niche_title} Pros",
                "meta_description": f"Quality {niche_title} service for homes and businesses.",
                "has_h1": True,
                "has_canonical": False,
                "has_og_tags": False,
                "mentions_geography": False,
                "has_careers_link": False,
            },
        },
        {
            "id": "cand-04",
            "name": f"Heartland {niche_title} & Supply",
            "url": f"https://heartland-{niche_slug}.example.com",
            "category": niche_title,
            "geography": geography,
            "address": addr(3, "2908 River Rd"),
            "contact": {
                "phone": "(314) 555-0164",
                "email": f"desk@heartland-{niche_slug}.example.com",
                "contact_page": f"https://heartland-{niche_slug}.example.com/contact",
            },
            "social_signals": {
                "google_business_profile": True,
                "google_rating": 4.3,
                "review_count": 54,
                "facebook": None,
                "instagram": None,
                "linkedin": None,
                "yelp": f"https://yelp.com/biz/heartland-{niche_slug}",
                "careers_url": f"https://heartland-{niche_slug}.example.com/hiring",
                "active_job_posts": 2,
                "review_snippets": [
                    "Had to wait all afternoon because nobody sent a clear arrival window update.",
                ],
                "hiring_snippets": [
                    "Service Coordinator (scheduling and customer updates)",
                    "Apprentice Specialist",
                ],
            },
            "source": "dry-run-fixture",
            "dry_run_profile": {
                "http_status": 200,
                "load_time_ms": 3180,
                "uses_https": True,
                "ssl_valid": True,
                "has_viewport": False,
                "html_bytes": 148000,
                "has_booking_platform": False,
                "booking_platform": None,
                "has_intake_form": True,
                "has_booking_cta": False,
                "has_local_business_schema": False,
                "schema_types": [],
                "title": f"Heartland {niche_title} | {city_label}",
                "meta_description": "",
                "has_h1": True,
                "has_canonical": False,
                "has_og_tags": True,
                "mentions_geography": True,
                "has_careers_link": True,
            },
        },
        {
            "id": "cand-05",
            "name": f"Cornerstone {niche_title} Group",
            "url": f"https://cornerstone-{niche_slug}.example.com",
            "category": niche_title,
            "geography": geography,
            "address": addr(4, "9640 Olive Blvd"),
            "contact": {
                "phone": "(314) 555-0193",
                "email": f"hello@cornerstone-{niche_slug}.example.com",
                "contact_page": f"https://cornerstone-{niche_slug}.example.com/contact",
            },
            "social_signals": {
                "google_business_profile": True,
                "google_rating": 4.5,
                "review_count": 44,
                "facebook": f"https://facebook.com/cornerstone-{niche_slug}",
                "instagram": f"https://instagram.com/cornerstone{niche_slug}",
                "linkedin": f"https://linkedin.com/company/cornerstone-{niche_slug}",
                "yelp": None,
                "careers_url": None,
                "active_job_posts": 0,
                "review_snippets": [
                    "Fast booking, though the written estimate breakdown lacked line-item detail.",
                ],
                "hiring_snippets": [],
            },
            "source": "dry-run-fixture",
            "dry_run_profile": {
                "http_status": 200,
                "load_time_ms": 1190,
                "uses_https": True,
                "ssl_valid": True,
                "has_viewport": True,
                "html_bytes": 62000,
                "has_booking_platform": True,
                "booking_platform": "Calendly",
                "has_intake_form": True,
                "has_booking_cta": True,
                "has_local_business_schema": False,
                "schema_types": ["Organization"],
                "title": f"Cornerstone {niche_title} Group",
                "meta_description": "",
                "has_h1": True,
                "has_canonical": True,
                "has_og_tags": False,
                "mentions_geography": False,
                "has_careers_link": False,
            },
        },
        {
            "id": "cand-06",
            "name": f"Crestview {niche_title} Co.",
            "url": f"https://crestview-{niche_slug}.example.com",
            "category": niche_title,
            "geography": geography,
            "address": addr(5, "14210 Ladue Rd"),
            "contact": {
                "phone": "(314) 555-0175",
                "email": f"support@crestview-{niche_slug}.example.com",
                "contact_page": f"https://crestview-{niche_slug}.example.com/contact",
            },
            "social_signals": {
                "google_business_profile": True,
                "google_rating": 4.8,
                "review_count": 115,
                "facebook": f"https://facebook.com/crestview-{niche_slug}",
                "instagram": f"https://instagram.com/crestview{niche_slug}",
                "linkedin": f"https://linkedin.com/company/crestview-{niche_slug}",
                "yelp": f"https://yelp.com/biz/crestview-{niche_slug}",
                "careers_url": None,
                "active_job_posts": 0,
                "review_snippets": [
                    "Booked online in two minutes and received confirmation texts right away.",
                ],
                "hiring_snippets": [],
            },
            "source": "dry-run-fixture",
            "dry_run_profile": {
                "http_status": 200,
                "load_time_ms": 880,
                "uses_https": True,
                "ssl_valid": True,
                "has_viewport": True,
                "html_bytes": 48500,
                "has_booking_platform": True,
                "booking_platform": "ServiceTitan",
                "has_intake_form": True,
                "has_booking_cta": True,
                "has_local_business_schema": True,
                "schema_types": ["LocalBusiness"],
                "title": f"Crestview {niche_title} Co. | {geography}",
                "meta_description": f"Licensed {niche_title} serving {geography} with online scheduling and transparent pricing.",
                "has_h1": True,
                "has_canonical": True,
                "has_og_tags": True,
                "mentions_geography": True,
                "has_careers_link": False,
            },
        },
    ]

    return fixtures[: max(1, limit)]


def normalize_seed_record(
    raw: dict[str, Any],
    index: int,
    default_niche: str,
    default_geography: str,
) -> dict[str, Any]:
    """Normalize a JSON/CSV seed row to the standard candidate schema."""
    name = str(raw.get("name") or raw.get("company") or f"Candidate {index}").strip()
    url = normalize_url(str(raw.get("url") or raw.get("website") or ""))
    category = str(raw.get("category") or raw.get("niche") or default_niche).strip()
    geography = str(raw.get("geography") or raw.get("city") or default_geography).strip()

    contact_raw = raw.get("contact") if isinstance(raw.get("contact"), dict) else {}
    social_raw = raw.get("social_signals") if isinstance(raw.get("social_signals"), dict) else {}

    def pick_int(value: Any) -> int | None:
        if value in (None, ""):
            return None
        try:
            return int(float(value))
        except (TypeError, ValueError):
            return None

    def pick_float(value: Any) -> float | None:
        if value in (None, ""):
            return None
        try:
            return float(value)
        except (TypeError, ValueError):
            return None

    def pick_list(value: Any) -> list[str]:
        if isinstance(value, list):
            return [str(v).strip() for v in value if str(v).strip()]
        if isinstance(value, str) and value.strip():
            return [part.strip() for part in value.split(";") if part.strip()]
        return []

    candidate: dict[str, Any] = {
        "id": str(raw.get("id") or f"cand-{index:02d}"),
        "name": name,
        "url": url,
        "category": category,
        "geography": geography,
        "address": str(raw.get("address") or "").strip() or None,
        "contact": {
            "phone": contact_raw.get("phone") or (str(raw.get("phone")).strip() if raw.get("phone") else None),
            "email": contact_raw.get("email") or (str(raw.get("email")).strip() if raw.get("email") else None),
            "contact_page": normalize_url(
                contact_raw.get("contact_page") or raw.get("contact_page")
            ),
        },
        "social_signals": {
            "google_business_profile": bool(
                social_raw.get("google_business_profile") or raw.get("google_business_profile")
            ),
            "google_rating": pick_float(social_raw.get("google_rating", raw.get("google_rating"))),
            "review_count": pick_int(social_raw.get("review_count", raw.get("review_count"))),
            "facebook": normalize_url(social_raw.get("facebook") or raw.get("facebook")),
            "instagram": normalize_url(social_raw.get("instagram") or raw.get("instagram")),
            "linkedin": normalize_url(social_raw.get("linkedin") or raw.get("linkedin")),
            "yelp": normalize_url(social_raw.get("yelp") or raw.get("yelp")),
            "careers_url": normalize_url(social_raw.get("careers_url") or raw.get("careers_url")),
            "active_job_posts": pick_int(
                social_raw.get("active_job_posts", raw.get("active_job_posts"))
            )
            or 0,
            "review_snippets": pick_list(
                social_raw.get("review_snippets", raw.get("review_snippets"))
            ),
            "hiring_snippets": pick_list(
                social_raw.get("hiring_snippets", raw.get("hiring_snippets"))
            ),
        },
        "source": str(raw.get("source") or "seed-file"),
    }
    return candidate


def load_seed_file(
    seed_path: Path,
    niche: str,
    geography: str,
    limit: int,
) -> list[dict[str, Any]]:
    if not seed_path.is_file():
        raise FileNotFoundError(f"Seed file not found: {seed_path}")

    suffix = seed_path.suffix.lower()
    rows: list[dict[str, Any]] = []
    if suffix == ".json":
        payload = json.loads(seed_path.read_text(encoding="utf-8"))
        if isinstance(payload, list):
            rows = [r for r in payload if isinstance(r, dict)]
        elif isinstance(payload, dict) and isinstance(payload.get("candidates"), list):
            rows = [r for r in payload["candidates"] if isinstance(r, dict)]
        else:
            raise ValueError("JSON seed file must be a list or an object with a 'candidates' list.")
    elif suffix == ".csv":
        with seed_path.open("r", encoding="utf-8", newline="") as fh:
            reader = csv.DictReader(fh)
            rows = [dict(row) for row in reader]
    else:
        raise ValueError(f"Unsupported seed file format '{suffix}'. Use .json or .csv.")

    return [
        normalize_seed_record(row, idx, niche, geography)
        for idx, row in enumerate(rows[: max(1, limit)], start=1)
    ]


def discover_google_places(
    api_key: str,
    niche: str,
    geography: str,
    limit: int,
    timeout: float,
) -> list[dict[str, Any]]:
    endpoint = "https://places.googleapis.com/v1/places:searchText"
    payload = json.dumps(
        {
            "textQuery": f"{niche} in {geography}",
            "maxResultCount": min(20, max(1, limit)),
        }
    ).encode("utf-8")
    req = urllib.request.Request(
        endpoint,
        data=payload,
        method="POST",
        headers={
            "Content-Type": "application/json",
            "X-Goog-Api-Key": api_key,
            "X-Goog-FieldMask": (
                "places.displayName,places.formattedAddress,places.websiteUri,"
                "places.nationalPhoneNumber,places.primaryTypeDisplayName,"
                "places.rating,places.userRatingCount,places.googleMapsUri"
            ),
            "User-Agent": USER_AGENT,
        },
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        data = json.loads(resp.read().decode("utf-8"))

    candidates: list[dict[str, Any]] = []
    for idx, place in enumerate(data.get("places", [])[:limit], start=1):
        display_name = (place.get("displayName") or {}).get("text") or f"Candidate {idx}"
        category = (place.get("primaryTypeDisplayName") or {}).get("text") or niche
        candidates.append(
            {
                "id": f"cand-{idx:02d}",
                "name": display_name,
                "url": normalize_url(place.get("websiteUri")),
                "category": category,
                "geography": geography,
                "address": place.get("formattedAddress"),
                "contact": {
                    "phone": place.get("nationalPhoneNumber"),
                    "email": None,
                    "contact_page": None,
                },
                "social_signals": {
                    "google_business_profile": True,
                    "google_rating": place.get("rating"),
                    "review_count": place.get("userRatingCount"),
                    "google_maps_url": place.get("googleMapsUri"),
                    "facebook": None,
                    "instagram": None,
                    "linkedin": None,
                    "yelp": None,
                    "careers_url": None,
                    "active_job_posts": 0,
                    "review_snippets": [],
                    "hiring_snippets": [],
                },
                "source": "google-places-api-v1",
            }
        )
    return candidates


def resolve_osm_tags(niche: str) -> list[tuple[str, str]]:
    lower = niche.lower()
    matched: list[tuple[str, str]] = []
    for token, tags in OSM_TAG_MAP.items():
        if token in lower:
            for pair in tags:
                if pair not in matched:
                    matched.append(pair)
    return matched


def discover_nominatim_pois(
    niche: str,
    geography: str,
    lat: float,
    lon: float,
    limit: int,
    timeout: float,
) -> list[dict[str, Any]]:
    """Fallback bounded POI search via Nominatim when Overpass endpoints are unavailable."""
    # Respect Nominatim's 1 req/sec usage policy after geocoding.
    time.sleep(1.1)
    viewbox = f"{lon - 0.30:.4f},{lat + 0.25:.4f},{lon + 0.20:.4f},{lat - 0.25:.4f}"
    poi_url = "https://nominatim.openstreetmap.org/search?" + urllib.parse.urlencode(
        {
            "q": niche,
            "viewbox": viewbox,
            "bounded": "1",
            "format": "jsonv2",
            "extratags": "1",
            "addressdetails": "1",
            "limit": "40",
        }
    )
    req = urllib.request.Request(poi_url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        items = json.loads(resp.read().decode("utf-8"))

    seen_names: set[str] = set()
    candidates: list[dict[str, Any]] = []
    for item in items:
        if item.get("class") in NON_BUSINESS_OSM_CLASSES:
            continue
        name = (item.get("name") or "").strip()
        if not name or name.lower() in seen_names:
            continue
        seen_names.add(name.lower())

        extratags = item.get("extratags") or {}
        addr = item.get("address") or {}
        url = normalize_url(extratags.get("website") or extratags.get("contact:website"))
        phone = extratags.get("phone") or extratags.get("contact:phone")
        email = extratags.get("email") or extratags.get("contact:email")

        street = " ".join(
            p for p in (addr.get("house_number", ""), addr.get("road", "")) if p
        ).strip()
        locality = addr.get("city") or addr.get("town") or addr.get("suburb") or ""
        state = addr.get("state", "")
        postcode = addr.get("postcode", "")
        addr_bits = [
            b for b in (street, ", ".join(p for p in (locality, state) if p), postcode) if b
        ]
        address = ", ".join(addr_bits) if addr_bits else geography

        candidates.append(
            {
                "id": "",
                "name": name,
                "url": url,
                "category": (
                    extratags.get("healthcare")
                    or item.get("type")
                    or item.get("class")
                    or niche
                ),
                "geography": geography,
                "address": address,
                "contact": {
                    "phone": phone,
                    "email": email,
                    "contact_page": None,
                },
                "social_signals": {
                    "google_business_profile": None,
                    "google_rating": None,
                    "review_count": None,
                    "facebook": normalize_url(
                        extratags.get("contact:facebook") or extratags.get("facebook")
                    ),
                    "instagram": normalize_url(
                        extratags.get("contact:instagram") or extratags.get("instagram")
                    ),
                    "linkedin": normalize_url(
                        extratags.get("contact:linkedin") or extratags.get("linkedin")
                    ),
                    "yelp": None,
                    "careers_url": None,
                    "active_job_posts": 0,
                    "review_snippets": [],
                    "hiring_snippets": [],
                },
                "source": "openstreetmap-nominatim",
            }
        )

    candidates.sort(key=lambda c: 0 if c["url"] else 1)
    selected = candidates[:limit]
    for idx, cand in enumerate(selected, start=1):
        cand["id"] = f"cand-{idx:02d}"
    return selected


def discover_openstreetmap(
    niche: str,
    geography: str,
    limit: int,
    timeout: float,
) -> tuple[list[dict[str, Any]], str]:
    """Zero-key fallback using Nominatim geocoding + Overpass API (with Nominatim POI fallback)."""
    nom_url = "https://nominatim.openstreetmap.org/search?" + urllib.parse.urlencode(
        {"q": geography, "format": "json", "limit": "1"}
    )
    nom_req = urllib.request.Request(nom_url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(nom_req, timeout=timeout) as resp:
        places = json.loads(resp.read().decode("utf-8"))
    if not places:
        raise RuntimeError(f"Nominatim could not geocode geography: {geography}")

    lat = float(places[0]["lat"])
    lon = float(places[0]["lon"])
    radius_m = 15000

    tag_pairs = resolve_osm_tags(niche)
    clauses: list[str] = []
    for key, value in tag_pairs:
        clauses.append(f'  node["{key}"="{value}"]["name"](around:{radius_m},{lat},{lon});')
        clauses.append(f'  way["{key}"="{value}"]["name"](around:{radius_m},{lat},{lon});')

    if not clauses:
        safe_keyword = re.sub(r"[^a-zA-Z0-9\s-]", "", niche).strip() or "service"
        escaped = re.escape(safe_keyword)
        clauses.append(f'  node["name"~"{escaped}",i](around:{radius_m},{lat},{lon});')
        clauses.append(f'  way["name"~"{escaped}",i](around:{radius_m},{lat},{lon});')

    overpass_query = (
        f"[out:json][timeout:{int(max(10, timeout))}];\n(\n"
        + "\n".join(clauses)
        + "\n);\nout center 60;\n"
    )
    ov_data = urllib.parse.urlencode({"data": overpass_query}).encode("utf-8")
    ov_timeout = min(timeout, 8.0)

    elements: list[dict[str, Any]] = []
    for endpoint in OVERPASS_ENDPOINTS:
        ov_req = urllib.request.Request(
            endpoint,
            data=ov_data,
            method="POST",
            headers={"User-Agent": USER_AGENT},
        )
        try:
            with urllib.request.urlopen(ov_req, timeout=ov_timeout) as resp:
                result = json.loads(resp.read().decode("utf-8"))
            candidate_elements = result.get("elements")
            if isinstance(candidate_elements, list) and candidate_elements:
                elements = candidate_elements
                break
        except (urllib.error.URLError, TimeoutError, OSError, ValueError, json.JSONDecodeError):
            continue

    if elements:
        seen_names: set[str] = set()
        candidates: list[dict[str, Any]] = []
        for element in elements:
            tags = element.get("tags") or {}
            name = (tags.get("name") or "").strip()
            if not name or name.lower() in seen_names:
                continue
            seen_names.add(name.lower())

            url = normalize_url(tags.get("website") or tags.get("contact:website"))
            phone = tags.get("phone") or tags.get("contact:phone")
            email = tags.get("email") or tags.get("contact:email")
            street_parts = [
                tags.get("addr:housenumber", ""),
                tags.get("addr:street", ""),
            ]
            street = " ".join(p for p in street_parts if p).strip()
            city = tags.get("addr:city", "")
            state = tags.get("addr:state", "")
            postcode = tags.get("addr:postcode", "")
            addr_bits = [b for b in (street, ", ".join(p for p in (city, state) if p), postcode) if b]
            address = ", ".join(addr_bits) if addr_bits else geography

            candidates.append(
                {
                    "id": "",
                    "name": name,
                    "url": url,
                    "category": (
                        tags.get("craft")
                        or tags.get("amenity")
                        or tags.get("healthcare")
                        or tags.get("shop")
                        or tags.get("office")
                        or niche
                    ),
                    "geography": geography,
                    "address": address,
                    "contact": {
                        "phone": phone,
                        "email": email,
                        "contact_page": None,
                    },
                    "social_signals": {
                        "google_business_profile": None,
                        "google_rating": None,
                        "review_count": None,
                        "facebook": normalize_url(tags.get("contact:facebook") or tags.get("facebook")),
                        "instagram": normalize_url(tags.get("contact:instagram") or tags.get("instagram")),
                        "linkedin": normalize_url(tags.get("contact:linkedin") or tags.get("linkedin")),
                        "yelp": None,
                        "careers_url": None,
                        "active_job_posts": 0,
                        "review_snippets": [],
                        "hiring_snippets": [],
                    },
                    "source": "openstreetmap-overpass",
                }
            )
        if candidates:
            candidates.sort(key=lambda c: 0 if c["url"] else 1)
            selected = candidates[:limit]
            for idx, cand in enumerate(selected, start=1):
                cand["id"] = f"cand-{idx:02d}"
            return selected, "openstreetmap-overpass"

    print(
        "[discover] Overpass unavailable; falling back to OpenStreetMap Nominatim POI search.",
        file=sys.stderr,
    )
    fallback_candidates = discover_nominatim_pois(
        niche=niche,
        geography=geography,
        lat=lat,
        lon=lon,
        limit=limit,
        timeout=timeout,
    )
    return fallback_candidates, "openstreetmap-nominatim"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Discover candidate businesses and public contact/social signals.",
    )
    parser.add_argument(
        "query",
        nargs="*",
        help="Optional shorthand query such as 'HVAC' or 'dentists in Kansas City, MO'.",
    )
    parser.add_argument("--niche", help=f"Target business niche/category (default: {DEFAULT_NICHE}).")
    parser.add_argument(
        "--geography",
        "--city",
        dest="geography",
        help=f"Target geography/city (default: {DEFAULT_GEOGRAPHY}).",
    )
    parser.add_argument("--limit", type=int, default=15, help="Maximum candidates to write (default: 15).")
    parser.add_argument("--seed-file", type=Path, help="Path to local CSV or JSON candidate seed file.")
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT, help="Output JSON path (default: data/candidates.json).")
    parser.add_argument("--timeout", type=float, default=10.0, help="HTTP timeout in seconds (default: 10.0).")
    parser.add_argument("--no-enrich", action="store_true", help="Skip homepage contact/social scraping.")
    parser.add_argument("--dry-run", action="store_true", help="Generate deterministic offline fixture candidates.")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    niche, geography = parse_query_args(args.query, args.niche, args.geography)
    limit = max(1, args.limit)

    if args.dry_run:
        candidates = build_dry_run_candidates(niche=niche, geography=geography, limit=limit)
        mode = "dry-run"
        source = "offline-fixture"
    elif args.seed_file:
        try:
            candidates = load_seed_file(args.seed_file, niche=niche, geography=geography, limit=limit)
        except (OSError, ValueError, json.JSONDecodeError) as exc:
            print(f"[discover] Failed to read seed file: {exc}", file=sys.stderr)
            return 1
        mode = "seed"
        source = f"seed-file:{args.seed_file.name}"
        if not args.no_enrich and candidates:
            candidates = enrich_candidates(candidates, timeout=args.timeout)
    else:
        env_values = load_dotenv(REPO_ROOT / ".env")
        places_key = get_config_value("GOOGLE_PLACES_API_KEY", env_values)
        try:
            if places_key:
                candidates = discover_google_places(
                    api_key=places_key,
                    niche=niche,
                    geography=geography,
                    limit=limit,
                    timeout=args.timeout,
                )
                source = "google-places-api-v1"
            else:
                candidates, source = discover_openstreetmap(
                    niche=niche,
                    geography=geography,
                    limit=limit,
                    timeout=args.timeout,
                )
        except (urllib.error.URLError, TimeoutError, OSError, RuntimeError, ValueError, json.JSONDecodeError) as exc:
            print(
                f"[discover] Live discovery failed ({exc}). "
                "If outbound network access is restricted, retry with --seed-file <path> or --dry-run.",
                file=sys.stderr,
            )
            return 1
        mode = "live"
        if not args.no_enrich and candidates:
            candidates = enrich_candidates(candidates, timeout=args.timeout)

    payload = {
        "metadata": {
            "niche": niche,
            "geography": geography,
            "generated_at": utc_now_iso(),
            "mode": mode,
            "source": source,
            "count": len(candidates),
        },
        "candidates": candidates,
    }

    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"[discover] Wrote {len(candidates)} candidate(s) ({mode}) for '{niche}' in '{geography}' -> {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
