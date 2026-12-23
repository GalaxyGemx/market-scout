# Market Scout & Offer Engine

Demand-first local market scouting and offer-generation pipeline built with zero third-party dependencies (Python 3.12 standard library only). Finds target businesses, diagnoses observable operational and digital gaps, and produces a ranked `OPPORTUNITIES.md` build dossier before any client work starts.

## Directory Layout

```text
market-scout/
├── .agents/
│   └── skills/
│       └── market-scout/
│           └── SKILL.md       # Summonable project skill (/market-scout)
├── data/
│   ├── candidates.json        # Stage 1 output
│   └── diagnosed.json         # Stage 2 output
├── scripts/
│   ├── discover.py            # Stage 1: discover candidates & public signals
│   ├── diagnose.py            # Stage 2: evaluate 5 gap dimensions & score offers
│   └── brief.py               # Stage 3: compile ranked OPPORTUNITIES.md dossier
├── .gitignore
├── OPPORTUNITIES.md           # Stage 3 output (ranked build dossier)
└── README.md
```

## Using the Project Skill

Invoke the skill from inside this workspace with:

```text
/market-scout <niche or city>
```

- Niche only (e.g., `/market-scout HVAC`) defaults geography to `St. Louis, MO`.
- City/region only (e.g., `/market-scout Austin, TX`) scouts `local service businesses` there.
- Niche + city (e.g., `/market-scout dentists in Kansas City, MO`) sets both.

## Running the 3-Stage Pipeline Manually

### Offline Dry-Run (Smoke Test)

```bash
python3 scripts/discover.py --niche "HVAC" --dry-run
python3 scripts/diagnose.py --dry-run
python3 scripts/brief.py
```

Dry-run mode uses deterministic RFC 2606 `.example.com` fixture records and performs no network requests.

### Live Discovery

```bash
python3 scripts/discover.py --niche "HVAC" --geography "St. Louis, MO" --limit 15
python3 scripts/diagnose.py --input data/candidates.json --out data/diagnosed.json
python3 scripts/brief.py --input data/diagnosed.json --out OPPORTUNITIES.md
```

- **Zero-key default:** Queries OpenStreetMap Nominatim + Overpass API, then enriches homepages for public `mailto:`, `tel:`, social, and careers links.
- **Optional Google Places API v1:** Place `GOOGLE_PLACES_API_KEY=...` in a local `.env` file (ignored by git) or export it in your environment to switch live discovery to Google Places Text Search.

### Seed File Mode

If you already have a prospect list (`.csv` or `.json`) or outbound network access is restricted:

```bash
python3 scripts/discover.py --seed-file path/to/prospects.csv --no-enrich
python3 scripts/diagnose.py --input data/candidates.json --out data/diagnosed.json
python3 scripts/brief.py
```

## Operator Approval Gate

**Do not build any deliverable or send outreach until the operator approves a specific target from `OPPORTUNITIES.md`.** Review the ranked table, confirm the exact observable pain signal, and approve a rank number or company name before any website, prototype, booking flow, automation, or outreach work begins.
