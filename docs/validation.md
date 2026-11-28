# Validation

## Deterministic gate

Run for every source change:

```bash
uv sync --locked
uv run ruff check acquire.py imagery.py brief.py refresh.py eia.py gfw.py views.py review.py terminals.py terminal_review.py tests
uv run ruff format --check acquire.py imagery.py brief.py refresh.py eia.py gfw.py views.py review.py terminals.py terminal_review.py tests
uv run pytest -q
git diff --check
```

The GitHub Actions `CI` workflow runs this gate on Ubuntu for pushes to `main`, pull requests,
and manual dispatch using locked dependencies and a read-only checkout without credentials.

## Test policy

Each test owns a distinct observable contract or reproduced regression using hermetic local
fixtures—no live network access, satellite downloads, or API keys are required.

The suite covers:

- **Calibration and screening** (`tests/test_research.py`): power-domain sigma0 calibration and
  thermal-noise subtraction, non-double-denoising, land/invalid training-window exclusion,
  negative denoised sea samples remaining valid coverage, GSHHG unbuffered vs. 300 m buffered
  shoreline masking, non-overlapping regional tiling, product selection (`>= 80%` newest
  coverage), immutable HTTP caching without storing bearer tokens, transfer-budget abort without
  cache pollution, PortWatch temporal completeness, GFW null-vs-zero semantics, HTML escaping,
  and relative gallery links through `latest`.
- **Regional review validation** (`tests/test_review.py`): manifest-bound product ID, timestamp,
  pixel/WGS84 coordinate matching, duplicate rejection, and required evidence-file existence.
- **Terminal acquisitions and occupancy** (`tests/test_terminals.py`): UTM 37N/39N grid warp
  preservation, bounded catalogue query parameters, reprocessed scene deduplication while
  retaining adjacent tiles, abstention/missing-day exclusion from seven-day means, duplicate and
  invalid-count rejection, and the `>= 95%` clear-coverage requirement for numeric counts.
- **Context views** (`tests/test_views.py`): WGS84 coordinate projection consistency for
  candidate markers.
- **EIA and GFW integrations** (`tests/test_eia.py`, `tests/test_gfw.py`): query bounds,
  decimal-string preservation, fail-closed handling of malformed/truncated/paginated responses,
  and verification that `EIA_API_KEY` and `GFW_API_TOKEN` never appear in cached files, saved
  manifests, or raised error messages.

## Synthetic vs. field boundary

Passing tests verify code contracts, data hygiene, and validation invariants on synthetic arrays
and mocked API boundaries. They do **not** establish real-world ship detection precision/recall,
geolocation accuracy against independent ground truth, or upstream API availability. Live source
contracts should be verified explicitly with a real refresh when acquisition or raster processing
changes.
