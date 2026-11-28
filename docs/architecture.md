# Architecture

The workflow runs locally and on demand. There is no background daemon, web server, scheduler,
trained ML classifier, or automatic publishing stage.

## Deterministic vs. agentic split

1. **Deterministic acquisition and processing** (`refresh.py`, `terminals.py`, `eia.py`,
   `gfw.py`) retrieves bounded upstream payloads, enforces transfer caps, writes content-addressed
   cache artifacts with SHA-256 / ETag provenance, performs radiometric calibration and spatial
   masking, renders clean/annotated views, and writes immutable run manifests (`evidence.json`).
2. **Agentic / analyst review** (`AGENTS.md`) inspects original imagery and external notices,
   records provisional classifications and abstentions in compact JSONL, and validates every
   record against the run manifest (`review.py`, `terminal_review.py`) before drafting a brief.

## Modules

| Module | Responsibility |
| --- | --- |
| `acquire.py` | Copernicus OData/S3 client, IMF PortWatch, GFW regional presence, UKMTO HTML fetch, content-addressed HTTP/S3 cache, per-run 12 GiB transfer budget |
| `imagery.py` | 0.7° regional tiling (20 m UTM 39N), Sentinel-1 VV sigma0 calibration and power-space thermal-noise subtraction, Sentinel-2 L2A rendering and SCL cloud/shadow fractions, GSHHG 2.3.7 ocean/300 m coast masking, CFAR-inspired offshore candidate screening |
| `refresh.py` | File-locked (`.refresh.lock`) orchestration of one regional + fixed-site terminal run, tile selection, checkpointed `evidence.json`, code SHA-256 stamping, atomic `latest` symlink update |
| `terminals.py` | Bounded historical and current acquisitions across fixed loading terminals (`terminals.json`: Yanbu UTM 37N, Gulf UTM 39N), retaining land/infrastructure at 10 m grid spacing |
| `views.py` | Coordinate-labelled clean/annotated regional mosaics, per-tile context panels, and candidate detail cards rendered from saved manifests without re-fetching scenes |
| `review.py` | Manifest-bound validator for regional radar annotations (`annotations.jsonl`) and optical coverage records (`optical-review.json`); rejects mismatched IDs, timestamps, coordinates, duplicates, or missing evidence files |
| `terminal_review.py` | Manifest-bound validator and summarizer for fixed-site berth counts (`reviews.jsonl`); enforces processing SHA-256 match, `>= 95%` clear review-region coverage for numeric counts, same-day conflict rejection, and sensor/orbit-separated seven-day observed-day means |
| `eia.py` | On-demand US EIA v2 petroleum and STEO balance queries with strict date/row/byte bounds, decimal-string preservation, and credential redaction before cache persistence |
| `gfw.py` | On-demand bounded GFW v3 site presence (`VESSEL_ID` grouping, <= 31 days) and IMO identity lookup; preserves null observations and conflicting historical identities |
| `brief.py` | Deterministic plain-text audit summary (`brief.txt`) and HTML-escaped local review gallery (`index.html`); audit artifact, not the operator-facing analyst brief |

## Configuration files

- `sources.json`: Public endpoint URLs, authentication expectations, and documented caveats for
  PortWatch, UKMTO, and GFW.
- `terminals.json`: Six fixed crude-loading terminal AOIs (Yanbu North/South, Kharg East/West,
  Ras Tanura, Ju'aymah) with UTM CRS, review-region bounding boxes, berth scope notes, and public
  chart/manual citations.

## Caching, provenance, and failure boundaries

- **Immutable cache:** HTTP responses are content-addressed by SHA-256 under `cache/` with a
  1-hour default TTL (1 year for pinned GSHHG shoreline archives). S3 measurement assets are
  keyed by object key + ETag and reused across runs. Processed tiles are keyed by product ID +
  SHA-256 of (`imagery.py`, `acquire.py`, `uv.lock`) + tile bounds, so code or dependency changes
  invalidate derived tiles without re-downloading unchanged source rasters.
- **Atomic writes:** JSON artifacts write to `.tmp` and replace atomically. Downloads stream to
  `.part` and unlink on failure or limit overflow so partial bytes never enter the cache.
- **Explicit partial failures:** `refresh.py` records per-source and per-tile errors in
  `evidence.json`, checkpoints after each tile, renders available evidence, and exits nonzero
  when any error occurred. `latest` updates only after rendering completes.
- **No silent fallbacks:** `eia.py` and `gfw.py` fail explicitly on empty, truncated, duplicate,
  paginated, nonnumeric, or unexpected-unit responses rather than interpolating or substituting
  stale cached data.
