#!/usr/bin/env python3
"""Stage 2: Diagnose observable operational/digital gaps and score opportunities.

Reads data/candidates.json, evaluates each candidate across 5 gap dimensions:
  1. slow_or_broken_site
  2. missing_booking_intake
  3. weak_local_seo_schema
  4. negative_review_themes
  5. hiring_pain

Scores pain severity, ease-of-build, and deal value, synthesizes offer recommendations,
ranks candidates, and writes data/diagnosed.json using Python stdlib only.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import html.parser
import json
import re
import ssl
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_IN = REPO_ROOT / "data" / "candidates.json"
DEFAULT_OUT = REPO_ROOT / "data" / "diagnosed.json"
USER_AGENT = "MarketScout/1.0 (diagnostic probe; stdlib)"
MAX_HTML_BYTES = 512 * 1024

BOOKING_PLATFORMS = (
    "calendly",
    "acuityscheduling",
    "squareup",
    "servicetitan",
    "housecallpro",
    "getjobber",
    "janeapp",
    "zocdoc",
    "mindbody",
    "typeform",
    "jotform",
    "hubspot",
    "opentable",
    "setmore",
    "schedulicity",
)

BOOKING_CTA_KEYWORDS = (
    "book now",
    "book online",
    "schedule",
    "appointment",
    "request quote",
    "get a quote",
    "free estimate",
    "request estimate",
    "intake",
)

LOCAL_BUSINESS_SCHEMA_TYPES = {
    "localbusiness",
    "hvacbusiness",
    "plumber",
    "electrician",
    "roofingcontractor",
    "dentist",
    "medicalbusiness",
    "medicalclinic",
    "physician",
    "legalservice",
    "attorney",
    "accountingservice",
    "homeandconstructionbusiness",
    "professionalservice",
    "autorepair",
    "veterinarycare",
    "beautysalon",
    "hairsalon",
    "healthclub",
    "restaurant",
    "generalcontractor",
    "locksmith",
}

REVIEW_THEME_RULES: list[tuple[str, tuple[str, ...]]] = [
    (
        "callback/response delay",
        ("callback", "call back", "voicemail", "no response", "never called", "48 hours", "days to respond"),
    ),
    (
        "scheduling/booking friction",
        ("no online booking", "phone tag", "pick a time", "hard to schedule", "scheduling took", "reschedule"),
    ),
    (
        "website/form failure",
        ("website form", "broken form", "threw an error", "form didn't", "site was down", "couldn't submit"),
    ),
    (
        "quote/billing opacity",
        ("unclear", "hidden fee", "invoice", "estimate breakdown", "surprise charge", "pricing quote"),
    ),
    (
        "arrival/wait-time communication",
        ("wait all", "arrival window", "late", "no update", "kept waiting", "hours late"),
    ),
]

HIRING_BOTTLENECK_KEYWORDS = (
    "dispatcher",
    "receptionist",
    "csr",
    "customer service representative",
    "intake coordinator",
    "scheduler",
    "office manager",
    "front desk",
    "service coordinator",
    "billing specialist",
    "urgently hiring",
    "immediately",
)

HIGH_TICKET_CATEGORIES = (
    "hvac",
    "roof",
    "plumb",
    "electric",
    "dent",
    "medical",
    "clinic",
    "chiropract",
    "law",
    "attorney",
    "legal",
    "cpa",
    "account",
    "remodel",
    "contract",
    "insurance",
)

GAP_WEIGHTS = {
    "slow_or_broken_site": 24.0,
    "missing_booking_intake": 26.0,
    "weak_local_seo_schema": 16.0,
    "negative_review_themes": 18.0,
    "hiring_pain": 16.0,
}


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


class DiagnosticHTMLParser(html.parser.HTMLParser):
    """Extract SEO tags, JSON-LD blocks, forms, links, and viewport metadata."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.title_parts: list[str] = []
        self.h1_count = 0
        self.form_count = 0
        self.has_viewport = False
        self.meta_description = ""
        self.has_canonical = False
        self.has_og_tags = False
        self.json_ld_blocks: list[str] = []
        self.hrefs: list[str] = []
        self.anchor_texts: list[str] = []
        self._in_title = False
        self._in_json_ld = False
        self._json_ld_buf: list[str] = []
        self._in_anchor = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        lower = tag.lower()
        attr_map = {k.lower(): (v or "") for k, v in attrs}

        if lower == "title":
            self._in_title = True
        elif lower == "h1":
            self.h1_count += 1
        elif lower == "form":
            self.form_count += 1
        elif lower == "meta":
            name = attr_map.get("name", "").lower()
            prop = attr_map.get("property", "").lower()
            content = attr_map.get("content", "").strip()
            if name == "viewport" and content:
                self.has_viewport = True
            elif name == "description" and content and not self.meta_description:
                self.meta_description = content
            if prop.startswith("og:") and content:
                self.has_og_tags = True
        elif lower == "link":
            rel = attr_map.get("rel", "").lower()
            if "canonical" in rel and attr_map.get("href"):
                self.has_canonical = True
        elif lower == "script":
            if attr_map.get("type", "").lower() == "application/ld+json":
                self._in_json_ld = True
                self._json_ld_buf = []
        elif lower == "a":
            href = attr_map.get("href", "").strip()
            if href:
                self.hrefs.append(href)
            self._in_anchor = True

    def handle_endtag(self, tag: str) -> None:
        lower = tag.lower()
        if lower == "title":
            self._in_title = False
        elif lower == "script" and self._in_json_ld:
            self._in_json_ld = False
            block = "".join(self._json_ld_buf).strip()
            if block:
                self.json_ld_blocks.append(block)
            self._json_ld_buf = []
        elif lower == "a":
            self._in_anchor = False

    def handle_data(self, data: str) -> None:
        if self._in_title:
            self.title_parts.append(data)
        if self._in_json_ld:
            self._json_ld_buf.append(data)
        if self._in_anchor:
            cleaned = data.strip()
            if cleaned:
                self.anchor_texts.append(cleaned)


def collect_schema_types(obj: Any, found: set[str]) -> None:
    if isinstance(obj, dict):
        t = obj.get("@type")
        if isinstance(t, str):
            found.add(t)
        elif isinstance(t, list):
            for item in t:
                if isinstance(item, str):
                    found.add(item)
        for value in obj.values():
            collect_schema_types(value, found)
    elif isinstance(obj, list):
        for item in obj:
            collect_schema_types(item, found)


def probe_live_site(candidate: dict[str, Any], timeout: float) -> dict[str, Any]:
    """Perform a single live HTTP probe and return normalized telemetry."""
    url = candidate.get("url")
    if not url:
        return {
            "missing_url": True,
            "http_status": None,
            "load_time_ms": None,
            "uses_https": False,
            "ssl_valid": False,
            "has_viewport": False,
            "html_bytes": 0,
            "error_message": "No website URL listed.",
            "has_booking_platform": False,
            "booking_platform": None,
            "has_intake_form": False,
            "has_booking_cta": False,
            "has_local_business_schema": False,
            "schema_types": [],
            "title": "",
            "meta_description": "",
            "has_h1": False,
            "has_canonical": False,
            "has_og_tags": False,
            "mentions_geography": False,
            "has_careers_link": False,
        }

    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": USER_AGENT,
            "Accept": "text/html,application/xhtml+xml;q=0.9,*/*;q=0.8",
        },
    )
    start = time.monotonic()
    http_status: int | None = None
    final_url = url
    raw = b""
    charset = "utf-8"
    error_message: str | None = None
    ssl_valid = url.lower().startswith("https://")

    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            http_status = getattr(resp, "status", None) or resp.getcode()
            final_url = resp.geturl()
            raw = resp.read(MAX_HTML_BYTES)
            charset = resp.headers.get_content_charset() or "utf-8"
    except urllib.error.HTTPError as exc:
        http_status = exc.code
        final_url = exc.geturl() or url
        error_message = f"HTTP {exc.code} {exc.reason}"
        try:
            raw = exc.read(MAX_HTML_BYTES)
        except Exception:
            raw = b""
    except urllib.error.URLError as exc:
        reason = exc.reason
        if isinstance(reason, ssl.SSLError):
            ssl_valid = False
            error_message = f"TLS/SSL error: {reason}"
        else:
            error_message = f"Unreachable: {reason}"
    except (TimeoutError, OSError, ValueError) as exc:
        error_message = f"Connection error: {exc}"

    load_time_ms = int((time.monotonic() - start) * 1000)
    uses_https = final_url.lower().startswith("https://")
    if uses_https and error_message is None:
        ssl_valid = True

    try:
        html_text = raw.decode(charset, errors="replace")
    except LookupError:
        html_text = raw.decode("utf-8", errors="replace")

    parser = DiagnosticHTMLParser()
    if html_text:
        try:
            parser.feed(html_text)
        except Exception:
            pass

    lower_html = html_text.lower()
    lower_hrefs = [h.lower() for h in parser.hrefs]
    lower_anchors = " ".join(parser.anchor_texts).lower()

    booking_platform: str | None = None
    for platform in BOOKING_PLATFORMS:
        if any(platform in href for href in lower_hrefs) or f"{platform}.com" in lower_html:
            booking_platform = platform.title()
            break

    has_booking_cta = any(
        kw in lower_anchors or any(kw.replace(" ", "-") in h or kw.replace(" ", "") in h for h in lower_hrefs)
        for kw in BOOKING_CTA_KEYWORDS
    )
    has_careers_link = any(
        any(tok in h for tok in ("career", "jobs", "hiring", "employment"))
        for h in lower_hrefs
    )

    schema_types: set[str] = set()
    for block in parser.json_ld_blocks:
        try:
            parsed_json = json.loads(block)
            collect_schema_types(parsed_json, schema_types)
        except json.JSONDecodeError:
            continue

    has_local_business_schema = any(t.lower() in LOCAL_BUSINESS_SCHEMA_TYPES for t in schema_types)
    title = " ".join(parser.title_parts).strip()
    meta_desc = parser.meta_description.strip()

    geography = str(candidate.get("geography") or "")
    city_token = geography.split(",")[0].strip().lower()
    mentions_geography = bool(
        city_token and (city_token in title.lower() or city_token in meta_desc.lower())
    )

    return {
        "missing_url": False,
        "http_status": http_status,
        "final_url": final_url,
        "load_time_ms": load_time_ms,
        "uses_https": uses_https,
        "ssl_valid": ssl_valid,
        "has_viewport": parser.has_viewport,
        "html_bytes": len(raw),
        "error_message": error_message,
        "has_booking_platform": booking_platform is not None,
        "booking_platform": booking_platform,
        "has_intake_form": parser.form_count > 0,
        "has_booking_cta": has_booking_cta,
        "has_local_business_schema": has_local_business_schema,
        "schema_types": sorted(schema_types),
        "title": title,
        "meta_description": meta_desc,
        "has_h1": parser.h1_count > 0,
        "has_canonical": parser.has_canonical,
        "has_og_tags": parser.has_og_tags,
        "mentions_geography": mentions_geography,
        "has_careers_link": has_careers_link,
    }


def eval_slow_or_broken_site(telemetry: dict[str, Any]) -> dict[str, Any]:
    issues: list[str] = []
    severity = 0
    status = telemetry.get("http_status")
    load_ms = telemetry.get("load_time_ms")
    uses_https = telemetry.get("uses_https", False)
    ssl_valid = telemetry.get("ssl_valid", uses_https)
    has_viewport = telemetry.get("has_viewport", True)
    error_message = telemetry.get("error_message")

    if telemetry.get("missing_url"):
        issues.append("no website URL listed")
        severity = max(severity, 5)
    elif error_message and (status is None or status >= 400):
        issues.append(error_message)
        severity = max(severity, 5)
    elif status is not None and status >= 400:
        issues.append(f"HTTP {status} error")
        severity = max(severity, 5)

    if not telemetry.get("missing_url"):
        if load_ms is not None and load_ms >= 3000:
            issues.append(f"slow load ({load_ms / 1000:.1f}s)")
            severity = max(severity, 4)
        elif load_ms is not None and load_ms >= 2000:
            issues.append(f"sluggish load ({load_ms / 1000:.1f}s)")
            severity = max(severity, 3)

        if not uses_https or not ssl_valid:
            issues.append("no valid HTTPS/TLS")
            severity = max(severity, 4)

        if not has_viewport:
            issues.append("missing mobile viewport meta tag")
            severity = max(severity, 3)

    detected = len(issues) > 0
    evidence = "; ".join(issues) if issues else (
        f"HTTP {status}, {load_ms}ms load, HTTPS valid, mobile viewport present."
    )
    return {
        "gap_type": "slow_or_broken_site",
        "label": "Slow or Broken Site",
        "detected": detected,
        "severity": severity,
        "confidence": "high" if not telemetry.get("missing_url") else "medium",
        "evidence": evidence,
        "details": {
            "http_status": status,
            "load_time_ms": load_ms,
            "uses_https": uses_https,
            "ssl_valid": ssl_valid,
            "has_viewport": has_viewport,
            "html_bytes": telemetry.get("html_bytes"),
        },
    }


def eval_missing_booking_intake(
    candidate: dict[str, Any],
    telemetry: dict[str, Any],
) -> dict[str, Any]:
    has_platform = bool(telemetry.get("has_booking_platform"))
    platform = telemetry.get("booking_platform")
    has_form = bool(telemetry.get("has_intake_form"))
    has_cta = bool(telemetry.get("has_booking_cta"))
    reviews = (candidate.get("social_signals") or {}).get("review_snippets") or []

    friction_mentions = [
        r for r in reviews
        if any(tok in r.lower() for tok in ("no online booking", "phone tag", "form threw an error", "pick a time", "scheduling"))
    ]

    issues: list[str] = []
    severity = 0

    if not has_platform and not has_form:
        issues.append("no embedded booking platform or intake form detected")
        severity = 5 if friction_mentions else 4
    elif not has_platform and has_form:
        issues.append("basic contact form only (no live self-serve scheduling)")
        severity = 3 if not has_cta else 2
        if friction_mentions:
            severity = max(severity, 4)

    if friction_mentions and has_platform:
        issues.append("booking friction mentioned in review snippet")
        severity = max(severity, 2)
    elif friction_mentions:
        issues.append("review confirms booking/intake friction")

    if not has_cta and not has_platform:
        issues.append("missing clear booking/estimate CTA")
        severity = max(severity, 3)

    detected = len(issues) > 0
    if not detected:
        evidence = f"Booking/intake active ({platform or 'form + CTA'})."
    else:
        evidence = "; ".join(issues)

    return {
        "gap_type": "missing_booking_intake",
        "label": "Missing Booking or Intake",
        "detected": detected,
        "severity": severity,
        "confidence": "high" if not telemetry.get("missing_url") else "medium",
        "evidence": evidence,
        "details": {
            "has_booking_platform": has_platform,
            "booking_platform": platform,
            "has_intake_form": has_form,
            "has_booking_cta": has_cta,
            "friction_review_count": len(friction_mentions),
        },
    }


def eval_weak_local_seo_schema(telemetry: dict[str, Any]) -> dict[str, Any]:
    issues: list[str] = []
    has_schema = bool(telemetry.get("has_local_business_schema"))
    schema_types = telemetry.get("schema_types") or []
    title = (telemetry.get("title") or "").strip()
    meta_desc = (telemetry.get("meta_description") or "").strip()
    has_h1 = bool(telemetry.get("has_h1"))
    has_canonical = bool(telemetry.get("has_canonical"))
    has_og = bool(telemetry.get("has_og_tags"))
    mentions_geo = bool(telemetry.get("mentions_geography"))

    if not has_schema:
        issues.append("missing LocalBusiness JSON-LD schema")
    if not meta_desc:
        issues.append("missing meta description")
    if not title or len(title) < 20 or not mentions_geo:
        issues.append("title missing target city/niche focus")
    if not has_h1:
        issues.append("missing H1 heading")
    if not has_canonical:
        issues.append("missing canonical link")
    if not has_og:
        issues.append("missing OpenGraph tags")

    missing_count = len(issues)
    if missing_count == 0:
        severity = 0
    elif missing_count >= 5:
        severity = 5
    elif missing_count == 4:
        severity = 4
    elif missing_count == 3:
        severity = 3
    elif missing_count == 2:
        severity = 2
    else:
        severity = 1

    detected = severity > 0
    evidence = "; ".join(issues) if issues else (
        f"LocalBusiness schema ({', '.join(schema_types) or 'present'}), meta, H1, canonical, and geo signals look healthy."
    )

    return {
        "gap_type": "weak_local_seo_schema",
        "label": "Weak Local SEO / Schema",
        "detected": detected,
        "severity": severity,
        "confidence": "high",
        "evidence": evidence,
        "details": {
            "has_local_business_schema": has_schema,
            "schema_types": schema_types,
            "title": title,
            "has_meta_description": bool(meta_desc),
            "has_h1": has_h1,
            "has_canonical": has_canonical,
            "has_og_tags": has_og,
            "mentions_geography": mentions_geo,
        },
    }


def eval_negative_review_themes(candidate: dict[str, Any]) -> dict[str, Any]:
    social = candidate.get("social_signals") or {}
    rating = social.get("google_rating")
    review_count = social.get("review_count")
    snippets = social.get("review_snippets") or []

    matched_themes: list[str] = []
    matched_quotes: list[str] = []
    for snippet in snippets:
        lower = snippet.lower()
        snippet_hit = False
        for theme_name, keywords in REVIEW_THEME_RULES:
            if any(kw in lower for kw in keywords):
                if theme_name not in matched_themes:
                    matched_themes.append(theme_name)
                snippet_hit = True
        if snippet_hit and snippet not in matched_quotes:
            matched_quotes.append(snippet)

    severity = 0
    if matched_themes:
        severity = min(5, 2 + len(matched_themes))
    if rating is not None and rating < 4.0:
        severity = max(severity, 4)
    elif rating is not None and rating < 4.3 and matched_themes:
        severity = max(severity, 3)

    detected = len(matched_themes) > 0 or (rating is not None and rating < 4.0)
    if detected:
        rating_str = f"{rating:.1f}/5 across {review_count} reviews" if rating is not None and review_count else "review signals"
        theme_str = ", ".join(matched_themes) if matched_themes else "below-4.0 rating"
        evidence = f"{theme_str} ({rating_str})"
    elif snippets:
        evidence = "No operational complaint themes detected in available review snippets."
    else:
        evidence = "No review snippets available in this run."

    return {
        "gap_type": "negative_review_themes",
        "label": "Negative Review Themes",
        "detected": detected,
        "severity": severity,
        "confidence": "high" if snippets else "low",
        "evidence": evidence,
        "details": {
            "google_rating": rating,
            "review_count": review_count,
            "themes": matched_themes,
            "cited_snippets": matched_quotes[:3],
        },
    }


def eval_hiring_pain(
    candidate: dict[str, Any],
    telemetry: dict[str, Any],
) -> dict[str, Any]:
    social = candidate.get("social_signals") or {}
    active_posts = int(social.get("active_job_posts") or 0)
    hiring_snippets = social.get("hiring_snippets") or []
    careers_url = social.get("careers_url")
    has_careers_link = bool(telemetry.get("has_careers_link") or careers_url)

    matched_roles: list[str] = []
    for snippet in hiring_snippets:
        lower = snippet.lower()
        for kw in HIRING_BOTTLENECK_KEYWORDS:
            if kw in lower:
                matched_roles.append(snippet)
                break

    severity = 0
    if active_posts >= 3 and matched_roles:
        severity = 5
    elif active_posts >= 2 and matched_roles:
        severity = 4
    elif matched_roles or active_posts >= 2:
        severity = 3
    elif active_posts == 1:
        severity = 2
    elif has_careers_link:
        severity = 1

    detected = severity >= 2
    if detected:
        role_note = f"; bottleneck role(s): {'; '.join(matched_roles[:2])}" if matched_roles else ""
        evidence = f"{active_posts} active job post(s){role_note}"
    elif has_careers_link:
        evidence = "Careers page linked, no open intake/dispatch roles confirmed."
    else:
        evidence = "No active hiring bottleneck signals detected."

    return {
        "gap_type": "hiring_pain",
        "label": "Hiring / Ops Bottleneck",
        "detected": detected,
        "severity": severity,
        "confidence": "high" if (hiring_snippets or active_posts > 0) else "low",
        "evidence": evidence,
        "details": {
            "active_job_posts": active_posts,
            "careers_url": careers_url,
            "has_careers_link": has_careers_link,
            "bottleneck_roles": matched_roles,
        },
    }


def score_candidate(
    candidate: dict[str, Any],
    gaps: dict[str, dict[str, Any]],
) -> dict[str, float | int]:
    # 1. Pain severity (0-100): weighted normalized severity across all 5 gaps
    pain_raw = sum(
        GAP_WEIGHTS[gap_key] * (gaps[gap_key]["severity"] / 5.0)
        for gap_key in GAP_WEIGHTS
    )
    pain_severity_score = round(min(100.0, max(0.0, pain_raw)), 1)

    # 2. Ease of build (0-100): highest when gaps map cleanly to fast productized builds
    ease = 52.0
    if gaps["weak_local_seo_schema"]["detected"]:
        ease += 14.0
    if gaps["missing_booking_intake"]["detected"]:
        ease += 16.0
    if gaps["slow_or_broken_site"]["detected"]:
        status = gaps["slow_or_broken_site"]["details"].get("http_status")
        if status is not None and status >= 500:
            ease += 4.0  # server/hosting reliability adds modest complexity
        else:
            ease += 10.0
    if gaps["hiring_pain"]["detected"]:
        ease -= 4.0  # ops/staffing workflows need slightly more handoff
    if not any(g["detected"] for g in gaps.values()):
        ease = 40.0
    ease_of_build_score = round(min(96.0, max(25.0, ease)), 1)

    # 3. Deal value (0-100): demand/scale proxies (reviews, hiring, high-ticket niche, stacked gaps)
    social = candidate.get("social_signals") or {}
    review_count = int(social.get("review_count") or 0)
    active_jobs = int(social.get("active_job_posts") or 0)
    detected_count = sum(1 for g in gaps.values() if g["detected"])
    category_lower = str(candidate.get("category") or "").lower()

    value = 28.0
    if review_count >= 120:
        value += 24.0
    elif review_count >= 70:
        value += 18.0
    elif review_count >= 35:
        value += 12.0
    elif review_count >= 10:
        value += 6.0

    value += min(20.0, active_jobs * 7.0)
    value += min(18.0, detected_count * 4.0)
    if any(tok in category_lower for tok in HIGH_TICKET_CATEGORIES):
        value += 10.0
    deal_value_score = round(min(100.0, max(15.0, value)), 1)

    opportunity_score = round(
        0.40 * pain_severity_score
        + 0.30 * ease_of_build_score
        + 0.30 * deal_value_score,
        1,
    )

    return {
        "pain_severity_score": pain_severity_score,
        "ease_of_build_score": ease_of_build_score,
        "deal_value_score": deal_value_score,
        "opportunity_score": opportunity_score,
    }


def synthesize_offer(
    candidate: dict[str, Any],
    gaps: dict[str, dict[str, Any]],
    scores: dict[str, float | int],
) -> dict[str, str]:
    detected_gaps = sorted(
        [g for g in gaps.values() if g["detected"]],
        key=lambda g: g["severity"],
        reverse=True,
    )

    if not detected_gaps:
        return {
            "exact_pain_signal": "No major observable gaps; site loads cleanly with booking and LocalBusiness schema.",
            "recommended_build": "Optional quarterly CRO & reputation monitoring checkup (low priority)",
            "estimated_price_band": "$1,500–$2,500",
            "first_outreach_hook": (
                f"Took a look at {candidate['name']}'s site and booking flow—everything is already dialed in, "
                "so we'd only reach out if you expand to a new service line or location."
            ),
        }

    # Exact Pain Signal: concise factual summary of top observed findings
    pain_parts: list[str] = []
    for gap in detected_gaps[:3]:
        pain_parts.append(gap["evidence"])
    if len(detected_gaps) > 3 and gaps["hiring_pain"]["detected"] and gaps["hiring_pain"] not in detected_gaps[:3]:
        pain_parts.append(gaps["hiring_pain"]["evidence"])
    exact_pain_signal = "; ".join(pain_parts)

    # Recommended Build: concrete scoped components matching detected gaps
    build_parts: list[str] = []
    if gaps["slow_or_broken_site"]["severity"] >= 3:
        status = gaps["slow_or_broken_site"]["details"].get("http_status")
        if status is not None and status >= 500:
            build_parts.append("Reliable HTTPS Landing Fix")
        else:
            build_parts.append("Fast Mobile Landing Page")
    if gaps["missing_booking_intake"]["detected"]:
        build_parts.append("Instant Estimate & Online Booking Flow")
    if gaps["hiring_pain"]["severity"] >= 3:
        build_parts.append("Automated Intake/Callback Triage")
    if gaps["weak_local_seo_schema"]["severity"] >= 2:
        build_parts.append("LocalBusiness Schema & City SEO Pack")
    if gaps["negative_review_themes"]["detected"] and "quote/billing opacity" in gaps["negative_review_themes"]["details"].get("themes", []):
        build_parts.append("Upfront Estimate Summary Template")

    recommended_build = " + ".join(build_parts[:3]) if build_parts else "Targeted Conversion & Local SEO Fix"

    # Estimated Price Band from deal value and gap stack complexity
    deal_val = float(scores["deal_value_score"])
    gap_count = len(detected_gaps)
    if deal_val >= 82 and gap_count >= 4:
        price_band = "$5,500–$9,000"
    elif deal_val >= 66 and gap_count >= 3:
        price_band = "$4,000–$6,500"
    elif deal_val >= 48 or gap_count >= 2:
        price_band = "$2,500–$4,500"
    else:
        price_band = "$1,500–$2,500"

    # First Outreach Hook: respectful, grounded 1-2 sentences citing top observable gap
    top_gap = detected_gaps[0]
    company = candidate["name"]
    if top_gap["gap_type"] == "slow_or_broken_site":
        detail = top_gap["evidence"]
        hook = (
            f"Noticed {company}'s site currently shows {detail}—which usually costs mobile callers before they ever dial. "
            "Happy to share a short 3-point fix checklist if helpful."
        )
    elif top_gap["gap_type"] == "missing_booking_intake":
        if gaps["negative_review_themes"]["detected"]:
            hook = (
                f"Saw {company} doesn't have self-serve booking live yet, and a recent review mentioned scheduling friction. "
                "Want to see a lightweight estimate/booking flow tailored to your crew?"
            )
        else:
            hook = (
                f"Checked {company}'s site and didn't see a self-serve booking or quote intake option. "
                "Open to a quick note showing how similar local teams capture after-hours requests automatically?"
            )
    elif top_gap["gap_type"] == "hiring_pain":
        hook = (
            f"Noticed {company} is actively hiring for intake/scheduling support—usually a sign phone volume is outpacing the front desk. "
            "Worth sharing a simple intake triage flow that takes repetitive callbacks off the team's plate?"
        )
    elif top_gap["gap_type"] == "negative_review_themes":
        themes = ", ".join(gaps["negative_review_themes"]["details"].get("themes", [])[:2]) or "response friction"
        hook = (
            f"A couple of public reviews for {company} praise the work while flagging {themes}. "
            "Happy to send a quick outline on fixing that handoff automatically before it affects bookings."
        )
    else:
        hook = (
            f"Spot-checked {company}'s site and noticed LocalBusiness schema and city-level SEO tags are missing. "
            "Would a quick checklist of the exact tags you're missing be useful?"
        )

    return {
        "exact_pain_signal": exact_pain_signal,
        "recommended_build": recommended_build,
        "estimated_price_band": price_band,
        "first_outreach_hook": hook,
    }


def diagnose_candidate(
    candidate: dict[str, Any],
    dry_run: bool,
    timeout: float,
) -> dict[str, Any]:
    if dry_run and isinstance(candidate.get("dry_run_profile"), dict):
        telemetry = dict(candidate["dry_run_profile"])
        telemetry.setdefault("missing_url", not bool(candidate.get("url")))
        telemetry_mode = "dry-run-fixture"
    else:
        telemetry = probe_live_site(candidate, timeout=timeout)
        telemetry_mode = "live-http-probe"

    gaps = {
        "slow_or_broken_site": eval_slow_or_broken_site(telemetry),
        "missing_booking_intake": eval_missing_booking_intake(candidate, telemetry),
        "weak_local_seo_schema": eval_weak_local_seo_schema(telemetry),
        "negative_review_themes": eval_negative_review_themes(candidate),
        "hiring_pain": eval_hiring_pain(candidate, telemetry),
    }

    scores = score_candidate(candidate, gaps)
    offer = synthesize_offer(candidate, gaps, scores)

    return {
        "id": candidate.get("id"),
        "name": candidate.get("name"),
        "url": candidate.get("url"),
        "category": candidate.get("category"),
        "geography": candidate.get("geography"),
        "address": candidate.get("address"),
        "contact": candidate.get("contact", {}),
        "social_signals": candidate.get("social_signals", {}),
        "telemetry_mode": telemetry_mode,
        "gaps": gaps,
        "detected_gap_count": sum(1 for g in gaps.values() if g["detected"]),
        "scores": scores,
        "offer": offer,
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Diagnose observable business gaps and score opportunity value.",
    )
    parser.add_argument("--input", type=Path, default=DEFAULT_IN, help="Input candidates JSON (default: data/candidates.json).")
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT, help="Output diagnosed JSON (default: data/diagnosed.json).")
    parser.add_argument("--dry-run", action="store_true", help="Evaluate offline dry_run_profile fixtures without network access.")
    parser.add_argument("--live", action="store_true", help="Force live HTTP probing even if candidates came from dry-run.")
    parser.add_argument("--timeout", type=float, default=10.0, help="HTTP timeout per site in seconds (default: 10.0).")
    parser.add_argument("--workers", type=int, default=5, help="Concurrent HTTP probe workers (default: 5).")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if not args.input.is_file():
        print(f"[diagnose] Input file not found: {args.input}", file=sys.stderr)
        return 1

    try:
        raw_payload = json.loads(args.input.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        print(f"[diagnose] Failed to parse {args.input}: {exc}", file=sys.stderr)
        return 1

    meta = raw_payload.get("metadata") or {}
    candidates = raw_payload.get("candidates") or []
    use_dry_run = bool(args.dry_run or (meta.get("mode") == "dry-run" and not args.live))

    if use_dry_run:
        results = [diagnose_candidate(c, dry_run=True, timeout=args.timeout) for c in candidates]
        mode = "dry-run"
    else:
        with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, args.workers)) as executor:
            results = list(
                executor.map(lambda c: diagnose_candidate(c, dry_run=False, timeout=args.timeout), candidates)
            )
        mode = "live"

    results.sort(
        key=lambda item: (
            item["scores"]["opportunity_score"],
            item["scores"]["deal_value_score"],
            item["scores"]["ease_of_build_score"],
        ),
        reverse=True,
    )
    for rank, item in enumerate(results, start=1):
        item["rank"] = rank

    output = {
        "metadata": {
            "niche": meta.get("niche"),
            "geography": meta.get("geography"),
            "source_candidates_file": str(args.input),
            "generated_at": utc_now_iso(),
            "mode": mode,
            "candidates_evaluated": len(results),
        },
        "opportunities": results,
    }

    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(output, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"[diagnose] Diagnosed and ranked {len(results)} candidate(s) ({mode}) -> {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
