---
name: market-scout
description: Finds target businesses, diagnoses observable operational or digital gaps, and produces a ranked build dossier before any client work starts.
---

# Market Scout & Offer Engine

Run this 3-stage demand-first scouting workflow whenever invoked with `/market-scout <niche or city>` or asked to scout a local market or niche.

**Core principle:** Diagnose real, observable operational or digital gaps and rank opportunities in `OPPORTUNITIES.md` before doing any client work.

## 1. Parse Arguments

Parse `<niche or city>` into `--niche` and `--geography`:

| Operator Input | `--niche` | `--geography` |
| --- | --- | --- |
| Niche only (e.g., `/market-scout HVAC`) | `"HVAC"` | `"St. Louis, MO"` (default) |
| City/region only (e.g., `/market-scout Austin, TX`) | `"local service businesses"` | `"Austin, TX"` |
| Niche + city (e.g., `/market-scout dentists in Kansas City, MO`) | `"dentists"` | `"Kansas City, MO"` |
| Empty / unspecified | `"HVAC"` | `"St. Louis, MO"` |

Keep arguments quoted so spaces and punctuation pass cleanly.

## 2. Run the 3-Stage Pipeline

Run all three stages sequentially from the repository root (`~/projects/market-scout/`). All scripts use Python 3 standard library only and read/write strictly inside this project directory.

### Stage 1 — Discover

Collect candidate businesses (name, URL, category, public contact info, and social signals) into `data/candidates.json`:

```bash
python3 scripts/discover.py --niche "<niche>" --geography "<geography>"
```

Optional flags:
- `--limit <N>` — cap discovered candidates (default: `15`)
- `--seed-file <path>` — ingest and optionally enrich candidates from a local CSV or JSON file
- `--dry-run` — generate offline sample/fixture candidates for smoke testing (never hits the network)
- `--no-enrich` — skip homepage contact/social scraping during live discovery
- `--out <path>` — override output path (default: `data/candidates.json`)

### Stage 2 — Diagnose

Evaluate every candidate across all five observable gap categories (`slow_or_broken_site`, `missing_booking_intake`, `weak_local_seo_schema`, `negative_review_themes`, `hiring_pain`), score ease-of-build and deal value, synthesize offer recommendations, and write ranked output to `data/diagnosed.json`:

```bash
python3 scripts/diagnose.py --input data/candidates.json --out data/diagnosed.json
```

Optional flags:
- `--dry-run` — evaluate offline fixture profiles (auto-enabled when `data/candidates.json` has `metadata.mode == "dry-run"` unless `--live` is passed)
- `--live` — force live HTTP probing
- `--timeout <sec>` — per-site request timeout in seconds (default: `10.0`)
- `--workers <N>` — concurrent probe workers (default: `5`)

### Stage 3 — Brief

Compile the ranked Markdown dossier into `OPPORTUNITIES.md`:

```bash
python3 scripts/brief.py --input data/diagnosed.json --out OPPORTUNITIES.md
```

Optional flags:
- `--top <N>` — include only the top `N` ranked opportunities (default: all)

### Verification Before Presenting

Confirm each stage exited with code `0`, `data/candidates.json` and `data/diagnosed.json` contain valid JSON with matching counts, and `OPPORTUNITIES.md` contains the ranked table (`Rank | Company | Exact Pain Signal | Recommended Build | Estimated Price Band | First Outreach Hook`).

## 3. Hard Approval Gate (STOP HERE)

**NEVER build a deliverable until the operator explicitly approves a target from `OPPORTUNITIES.md`.**

Do not build, generate, scaffold, or send any of the following before approval:
- Websites, landing pages, redesigns, prototypes, or visual mockups
- Booking/intake flows, automations, schemas, or client-specific scripts
- Audit decks, proposal PDFs, or custom technical tear-downs
- Outbound emails, DMs, or contact-form submissions

**Common rationalizations to reject:**
- *"Let me mock up a quick demo for Rank #1 to be helpful."* — No. Stop after generating `OPPORTUNITIES.md`.
- *"I'll draft a starter landing page while waiting for the operator."* — No. Wait for explicit target approval.
- *"I'll just run a deeper audit on the top three prospects."* — No. Present the dossier and stop.

### What to Do After Stage 3

1. Present a concise summary of the top ranked targets from `OPPORTUNITIES.md`, including each target's exact observable pain signal, recommended build, and estimated price band.
2. Point the operator to `OPPORTUNITIES.md` for full evidence and scores.
3. Explicitly ask: **"Which target (rank number or company name) do you approve before any deliverable work begins?"**
4. Stop and wait for the operator's decision.

## 4. Evidence & Integrity Rules

- **Never fabricate live measurements.** Report only observed HTTP status codes, load times, DOM/schema findings, links, review themes, and hiring signals.
- **Label sample runs clearly.** If `--dry-run` was used, state explicitly that the results come from offline sample/fixture data and do not represent real businesses.
- **Stay inside the workspace.** Keep all inputs, outputs, and intermediate files inside `~/projects/market-scout/` (`data/` and `OPPORTUNITIES.md`).
