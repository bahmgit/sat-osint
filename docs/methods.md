# Methods and limitations

This document summarizes the remote-sensing methods, verified upstream source contracts, and
known technical boundaries implemented in `sat-osint`. It is an engineering and methodological
reference, not a validation claim for field detection accuracy.

## Remote-sensing and geospatial basis

| Reference | Implementation decision | Boundary here |
| --- | --- | --- |
| [Sentinel-1 Product Specification](https://sentiwiki.copernicus.eu/__attachments/1673968/S1-RS-MDA-52-7441-Sentinel-1-Product-Specification-2025-3.16.3.pdf) | Bilinear interpolation of sigma0 LUT; `DN^2 / lut^2` calibration and annotated thermal-noise subtraction in power space | Verified against synthetic equations; not cross-validated against ESA SNAP on identical live crops |
| [ESA Thermal Noise Removal](https://step.esa.int/main/wp-content/help/versions/13.0.0/snap-toolboxes/eu.esa.microwavetbx.sar.op.calibration.ui/operators/ThermalNoiseRemoval.html) | Negative denoised ocean backscatter remains valid observed coverage; clamped only for display and clutter background stats | Prevents under-reporting searched water in low-wind scenes |
| [ESA SNAP Object Detection](https://step.esa.int/main/wp-content/help/versions/12.0.0/snap-toolboxes/eu.esa.microwavetbx.sar.op.feature.extraction.ui/operators/ObjectDetection.html) | Calibrate first, mask land and incomplete training borders, screen connected bright responses (`10x` local mean, `-15 dB` floor) | CFAR-inspired pilot screen, not SNAP's two-parameter detector and not a calibrated false-alarm probability |
| [ESA SAR Ship Interpretation](https://knowledge-hub-gda.esa.int/training_resource/sar-ship-detection-interpretation/) | Preserve orbit/acquisition metadata; report response extent rather than hull length; do not force nearest-AIS matches | Viewing geometry, sea state, sidelobes, and azimuth shift affect bright returns |
| [ESA SAR Marine Oil-Slick Theory](https://eo4society.esa.int/wp-content/uploads/2022/07/2022-Riga_SAR-Marine_DVelotto_theory.pdf) | Low wind and biogenic films mimic dark oil patches | No automated spill, fire, or smoke classifier; incident review is manual and corroborated |
| [GFW Data Caveats](https://api-doc.globalfishingwatch.org/our-apis/documentation/docs/v3/general-api-doc/data-caveats) | Separate unbuffered mapped coastal water (retained for visual display) from the 300 m buffered offshore screening mask | Less conservative than GFW's 1 km mask; nearshore infrastructure and rocks still require visual context |
| [GSHHG 2.3.7 Shoreline](https://github.com/GenericMappingTools/gshhg-gmt) | Ocean is the complement of high-resolution L1 land polygons (`COAST_SHA256`-pinned, LGPL-3.0); inland lakes excluded | Historical polygons can miss coastal reclamation, jetties, or small rocks |

## Upstream source contracts

- **Copernicus Sentinel-1 / Sentinel-2:** Regional tiles (`0.7°`, 20 m UTM 39N) search the past
  14 days and select the newest footprint covering `>= 80%` of tile water (or greatest available
  coverage otherwise). Mosaics therefore combine dates. Fixed-site terminals (`terminals.py`)
  collect all intersecting scenes in the requested UTC window on a 10 m grid (UTM 37N for Yanbu,
  UTM 39N for Gulf sites), collapsing reprocessed duplicates while keeping adjacent tiles
  distinct. Resampling Sentinel-1 to 10 m does not create 10 m effective radar resolution.
- **IMF PortWatch:** Queries `Daily_Chokepoints_Data` for `chokepoint6` (Hormuz, latest 35 days).
  Measures reported AIS chokepoint transits (`n_tanker`, `n_total`), not oil volume or full-Gulf
  traffic. Weekly comparisons require 14 complete consecutive dates with non-null tanker counts.
- **Global Fishing Watch (v3):** Regional refresh uses `public-global-presence:latest` grouped by
  `FLAG`, ending three days before retrieval to allow publication lag. On-demand `gfw.py` queries
  daily `VESSEL_ID` presence over `terminals.json` windows (<= 31 days) and IMO identity history.
  There is no verified tanker-subclass filter; null rows represent no returned observations,
  never zero traffic. Presence-hours are not continuous tracks, unique ship counts, or berth
  occupancy.
- **UKMTO:** Public HTML at `recent-incidents` may render without dynamic report rows. Absent
  HTML content is flagged `manual_review_required`, never an all-clear.
- **US EIA (v2):** `eia.py` queries weekly petroleum series (`MBBL`, `MBBL/D`) and monthly STEO
  balances (estimates/forecasts). Bounded to a 5-year calendar span and 2 MiB / 5,000 rows per
  call. Preserves decimal strings, original units, and STEO signs; fetch time is not release time.

## Review protocol

1. Establish UTC acquisition time, processing version, footprint, valid searched water, and
   missing/cloud coverage before interpretation.
2. Inspect candidate crops alongside wider clean and annotated tile context to separate vessels
   from sidelobes, wakes, fixed structures, SPM hose strings, and coastal clutter.
3. Keep four quantities strictly separate: image occupancy, AIS presence-hours, chokepoint
   transits, and reported cargo flows.
4. Bind every regional annotation and terminal berth review to the immutable manifest via
   `review.py` and `terminal_review.py`. Abstain (`uncertain` / `unusable`) rather than forcing
   a numeric count under cloud, partial coverage (`< 95%`), or unresolved radar/structure overlap.

## Known technical limits

- Calibrated VV polarization only; no dual-polarization confirmation.
- GCP-based ocean geolocation is not full range-Doppler terrain correction; moving vessels can
  exhibit azimuth displacement.
- Detector training windows exclude ~400 m along tile/scene borders in addition to the 300 m
  shoreline buffer; `searched_water_km2` reports the actual screened area.
- Multi-date regional mosaics can observe the same moving vessel in adjacent tiles; candidate
  totals are never unique fleet counts.
- Representative held-out field precision, recall, and false-alarm rates per searched km² remain
  unmeasured.
