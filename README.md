# sat-osint

On-demand maritime satellite OSINT and shipping-context pipeline for the Strait of Hormuz,
Kharg Island, and key Gulf / Red Sea crude loading terminals. No server, scheduler, trained
classifier, or automatic publication.

The system separates deterministic engineering from analytical reasoning:

- **Deterministic Python** handles Copernicus Sentinel-1 SAR calibration and thermal-noise
  correction, Sentinel-2 optical rendering, GSHHG shoreline masking, fixed-site terminal
  acquisitions, IMF PortWatch / GFW / EIA / UKMTO retrieval, content-addressed caching,
  transfer budgets, and manifest-bound validation.
- **An analyst or LLM agent** (`AGENTS.md`) inspects original imagery and source receipts,
  classifies vessels and terminal berths under explicit epistemic and abstention rules,
  validates its annotations against the immutable acquisition manifest, and writes a dated
  assessment.

Candidate detections and raw downloads are **unvalidated**. They do not establish tanker counts,
cargo volumes, throughput, or incident causes.

## Requirements

- Python 3.12 or 3.13 with [uv](https://docs.astral.sh/uv/).
- Copernicus Data Space S3 credentials for Sentinel-1/2 imagery (`COPERNICUS_S3_*`).
- Optional `GFW_API_TOKEN` (subject to Global Fishing Watch non-commercial API terms) and
  `EIA_API_KEY` for on-demand market-context series.

## Setup

```bash
uv sync --locked
cp .env.example .env
chmod 600 .env
```

Populate credentials in `.env` (or export them in the process environment). Never commit `.env`
or runtime outputs.

## Usage

Run a locked regional + fixed-site terminal refresh:

```bash
uv run python refresh.py
```

Outputs are written under `runs/<utc-timestamp>/` with `latest/` updated only after rendering
completes (`evidence.json`, `overview.png`, `views/`, `terminals/evidence.json`, `brief.txt`,
and the local audit gallery `index.html`).

Re-render clean and annotated regional/tile context views from an existing manifest without
downloading new scenes:

```bash
uv run python views.py --manifest latest/evidence.json --output research/example/views
```

Acquire bounded fixed-site terminal history (`terminals.json` covers Yanbu North/South,
Kharg East/West, Ras Tanura, and Ju'aymah):

```bash
uv run python terminals.py --start 2026-10-01 --end 2026-10-18
```

Validate agent/analyst regional annotations and terminal berth reviews against immutable
manifests before producing a brief:

```bash
uv run python review.py \
  --manifest latest/evidence.json \
  --annotations examples/annotations.example.jsonl \
  --optical-review examples/optical-review.example.json \
  --output research/example/coverage.json

uv run python terminal_review.py \
  --manifest latest/terminals/evidence.json \
  --reviews examples/terminal-reviews.example.jsonl \
  --output research/example/occupancy.json
```

Optional on-demand quantitative context (excluded from routine refreshes):

```bash
uv run python eia.py petroleum --series crude_stocks spr distillate_stocks --start 2026-09-01 --end 2026-10-17
uv run python eia.py balances --series production consumption inventory_withdrawals --start 2026-09 --end 2026-12
uv run python gfw.py presence --site juaymah --start 2026-10-12 --end 2026-10-15
uv run python gfw.py identity --imo 9949431
```

## Documentation

- [Architecture](docs/architecture.md): deterministic vs. agentic boundary, modules, caching, provenance.
- [Methods](docs/methods.md): SAR/optical calibration, source contracts, review protocol, known limits.
- [Validation](docs/validation.md): deterministic test gate, CI, and synthetic-vs-field boundaries.
- [Agent guide](AGENTS.md): operating contract, epistemic boundaries, and validation rules.
- [Security](SECURITY.md) and [contributing](CONTRIBUTING.md).

## Attribution and terms

Data sources remain subject to their upstream terms:
[Copernicus Data Space](https://dataspace.copernicus.eu/) (Sentinel-1/2),
[GSHHG 2.3.7](https://github.com/GenericMappingTools/gshhg-gmt) (LGPL-3.0 shoreline polygons,
fetched on demand and not bundled),
[IMF PortWatch](https://portwatch.imf.org/),
[Global Fishing Watch](https://globalfishingwatch.org/our-apis/) (non-commercial API terms),
[US EIA](https://www.eia.gov/opendata/documentation.php), and
[UKMTO](https://www.ukmto.org/).

Licensed under [Apache-2.0](LICENSE); attribution is in [NOTICE](NOTICE).
