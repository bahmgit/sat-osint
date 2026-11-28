"""Validate reviewed evidence against its acquisition manifest and expose coverage."""

import argparse
import json
from collections import Counter
from pathlib import Path

from acquire import write_json
from imagery import Grid
from views import locate


def coverage(report, annotations, optical_review):
    candidates = {
        f"T{result['tile']:03}:C{item['id']:03}": (result, item)
        for result in report["radar"]
        for item in result["candidates"]
    }
    seen, counts = set(), Counter()
    for record in annotations:
        identifier = record["id"]
        if identifier in seen or identifier not in candidates:
            raise ValueError(f"Duplicate or unknown annotation: {identifier}")
        result, candidate = candidates[identifier]
        lon, lat = locate(Grid(tuple(result["bbox"])), candidate)
        if (
            record["product_id"] != result["id"]
            or record["acquired_at"] != result["acquired_at"]
            or record["center_row_col"] != [candidate["row"], candidate["col"]]
            or abs(record["longitude"] - lon) > 1e-7
            or abs(record["latitude"] - lat) > 1e-7
        ):
            raise ValueError(f"Annotation source/coordinates mismatch: {identifier}")
        if not record["object_class"] or not record["reason"]:
            raise ValueError(f"Missing classification/rationale: {identifier}")
        for key in ("crop", "review_sheet", "context"):
            if not Path(record[key]).is_file():
                raise ValueError(f"Missing reviewed evidence: {identifier} {key}")
        seen.add(identifier)
        counts[result["tile"]] += 1
    optical = {r["tile"]: r for r in report["optical"]}
    windows, seen_windows = [], set()
    for record in optical_review:
        tile = record["tile"]
        if tile in seen_windows or tile not in optical:
            raise ValueError(f"Duplicate or unknown optical tile: {tile}")
        source = optical[tile]
        if (
            record["product_id"] != source["id"]
            or record["acquired_at"] != source["acquired_at"]
        ):
            raise ValueError(f"Optical source mismatch: {tile}")
        if record["status"] not in {"reviewed", "cloud_limited", "no_coverage"}:
            raise ValueError(f"Incomplete optical review: {tile}")
        area, observed, clear = (
            record[k]
            for k in ("water_km2", "observed_water_km2", "scl_clear_water_km2")
        )
        if not 0 <= clear <= observed <= area <= source["water_km2"]:
            raise ValueError(f"Invalid optical coverage: {tile}")
        seen_windows.add(tile)
        windows.append(
            {
                "tile": tile,
                "status": record["status"],
                "sample_water_km2": area,
                "observed_water_km2": observed,
                "scl_clear_water_km2": clear,
                "tile_water_km2": source["water_km2"],
            }
        )
    return {
        "source_generated_at": report["generated_at"],
        "radar_candidate_total": len(candidates),
        "radar_classified": len(seen),
        "radar_unclassified": len(candidates) - len(seen),
        "radar_tiles": [
            {
                "tile": r["tile"],
                "candidate_total": len(r["candidates"]),
                "classified": counts[r["tile"]],
                "detector_searched_water_km2": r["searched_water_km2"],
                "background_exhaustively_reviewed": False,
            }
            for r in report["radar"]
        ],
        "optical_windows": windows,
        "meaning": "Acquisition, detection and visual review are separate. Sample areas may overlap; sums are not unique regional coverage. No field precision/recall implied.",
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--annotations", type=Path, required=True)
    parser.add_argument("--optical-review", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    result = coverage(
        json.loads(args.manifest.read_text()),
        [json.loads(line) for line in args.annotations.read_text().splitlines()],
        json.loads(args.optical_review.read_text())["records"],
    )
    write_json(args.output, result)
    print(
        f"{result['radar_classified']} radar decisions validated; {result['radar_unclassified']} unclassified candidates remain audit-only."
    )


if __name__ == "__main__":
    main()
