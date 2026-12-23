#!/usr/bin/env python3
"""Stage 3: Compile a ranked Markdown dossier (OPPORTUNITIES.md) from data/diagnosed.json."""

from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_IN = REPO_ROOT / "data" / "diagnosed.json"
DEFAULT_OUT = REPO_ROOT / "OPPORTUNITIES.md"

SOCIAL_DISPLAY_NAMES = {
    "facebook": "Facebook",
    "instagram": "Instagram",
    "linkedin": "LinkedIn",
    "yelp": "Yelp",
}


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def clean_outreach_hook(value: Any) -> str:
    """Strip fixture-only 'Simulated ' prefixes from outreach hook copy."""
    return re.sub(r"\bSimulated\s+", "", str(value or ""))


def sanitize_cell(value: Any) -> str:
    """Keep Markdown table cells single-line and escape pipe characters."""
    text = str(value or "—")
    text = re.sub(r"[\r\n\t]+", " ", text)
    text = re.sub(r"\s{2,}", " ", text).strip()
    return text.replace("|", "\\|")


def render_dossier(payload: dict[str, Any], top: int | None = None) -> str:
    meta = payload.get("metadata") or {}
    opportunities: list[dict[str, Any]] = list(payload.get("opportunities") or [])
    if top is not None and top > 0:
        opportunities = opportunities[:top]

    mode = str(meta.get("mode") or "unknown")
    niche = str(meta.get("niche") or "Unspecified")
    geography = str(meta.get("geography") or "St. Louis, MO")
    generated_at = str(meta.get("generated_at") or utc_now_iso())
    total_evaluated = int(meta.get("candidates_evaluated") or len(opportunities))

    lines: list[str] = [
        "# Market Scout Opportunities Dossier",
        "",
        f"- **Niche:** {niche}",
        f"- **Geography:** {geography}",
        f"- **Mode:** `{mode}`",
        f"- **Generated (UTC):** `{generated_at}`",
        f"- **Candidates Evaluated:** {total_evaluated}",
        f"- **Opportunities Ranked:** {len(opportunities)}",
        "",
    ]

    if mode == "dry-run":
        lines.extend(
            [
                "> **Dry-Run Notice:** This dossier was generated from offline sample fixture data "
                "(`.example.com` domains) for smoke testing. No live websites were scraped and no real "
                "businesses are represented below.",
                "",
            ]
        )

    lines.extend(
        [
            "> **Operator Approval Gate:** Do **not** build any website, prototype, booking flow, "
            "automation, audit deck, or send outreach until the operator explicitly approves a specific "
            "target rank from the table below.",
            "",
            "## Ranked Opportunities",
            "",
            "| Rank | Company | Exact Pain Signal | Recommended Build | Estimated Price Band | First Outreach Hook |",
            "| ---: | --- | --- | --- | --- | --- |",
        ]
    )

    for opp in opportunities:
        offer = opp.get("offer") or {}
        row = [
            str(opp.get("rank", "")),
            opp.get("name", ""),
            offer.get("exact_pain_signal", ""),
            offer.get("recommended_build", ""),
            offer.get("estimated_price_band", ""),
            clean_outreach_hook(offer.get("first_outreach_hook", "")),
        ]
        lines.append("| " + " | ".join(sanitize_cell(col) for col in row) + " |")

    lines.extend(["", "## Detailed Target Breakdown", ""])

    for opp in opportunities:
        rank = opp.get("rank", "?")
        name = opp.get("name", "Unknown")
        url = opp.get("url") or "None listed"
        category = opp.get("category") or niche
        address = opp.get("address") or geography
        scores = opp.get("scores") or {}
        contact = opp.get("contact") or {}
        social = opp.get("social_signals") or {}
        gaps = opp.get("gaps") or {}

        lines.append(f"### Rank #{rank}: {name}")
        lines.append("")
        lines.append(
            f"- **Scores:** Opportunity `{scores.get('opportunity_score', 0)}` | "
            f"Ease of Build `{scores.get('ease_of_build_score', 0)}` | "
            f"Deal Value `{scores.get('deal_value_score', 0)}` | "
            f"Pain Severity `{scores.get('pain_severity_score', 0)}`"
        )
        lines.append(f"- **Category / Location:** {category} — {address}")
        lines.append(f"- **Website:** {url}")

        contact_bits: list[str] = []
        if contact.get("phone"):
            contact_bits.append(f"Phone: {contact['phone']}")
        if contact.get("email"):
            contact_bits.append(f"Email: {contact['email']}")
        if contact.get("contact_page"):
            contact_bits.append(f"Contact page: {contact['contact_page']}")
        lines.append(
            "- **Contact Signals:** " + ("; ".join(contact_bits) if contact_bits else "None captured")
        )

        social_bits: list[str] = []
        if social.get("google_rating") is not None:
            rev = social.get("review_count")
            social_bits.append(
                f"Google rating {social['google_rating']}/5 ({rev} reviews)" if rev is not None else f"Google rating {social['google_rating']}/5"
            )
        for platform in ("facebook", "instagram", "linkedin", "yelp"):
            if social.get(platform):
                social_bits.append(SOCIAL_DISPLAY_NAMES[platform])
        if social.get("active_job_posts"):
            social_bits.append(f"{social['active_job_posts']} active job post(s)")
        lines.append(
            "- **Social & Demand Signals:** " + (", ".join(social_bits) if social_bits else "None captured")
        )
        lines.append("")
        lines.append("**Gap Diagnostics:**")
        for gap_info in gaps.values():
            status_tag = "GAP" if gap_info.get("detected") else "OK"
            sev = gap_info.get("severity", 0)
            label = gap_info.get("label", gap_info.get("gap_type", "Gap"))
            evidence = gap_info.get("evidence", "")
            lines.append(f"- `[{status_tag} | sev {sev}/5]` **{label}:** {evidence}")
        lines.append("")

    lines.extend(
        [
            "## Next Step",
            "",
            "Review the table and breakdowns above, then reply with the **rank number or company name** "
            "you approve before any build or outreach work begins.",
            "",
        ]
    )

    return "\n".join(lines)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Compile OPPORTUNITIES.md dossier from data/diagnosed.json.",
    )
    parser.add_argument("--input", type=Path, default=DEFAULT_IN, help="Input diagnosed JSON (default: data/diagnosed.json).")
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT, help="Output Markdown dossier path (default: OPPORTUNITIES.md).")
    parser.add_argument("--top", type=int, default=None, help="Limit dossier to the top N ranked targets.")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if not args.input.is_file():
        print(f"[brief] Input file not found: {args.input}", file=sys.stderr)
        return 1

    try:
        payload = json.loads(args.input.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        print(f"[brief] Failed to parse {args.input}: {exc}", file=sys.stderr)
        return 1

    markdown = render_dossier(payload, top=args.top)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(markdown, encoding="utf-8")
    print(f"[brief] Wrote ranked dossier -> {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
