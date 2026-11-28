"""Validate analyst terminal counts and summarize comparable observed days only."""

import argparse
import json
from collections import defaultdict
from datetime import datetime, timedelta
from pathlib import Path

import numpy as np
from rasterio.features import geometry_mask
from rasterio.warp import transform_geom
from shapely.geometry import box

from acquire import write_json
from imagery import Grid


def summarize(manifest, reviews):
    observations = {o["id"]: o for o in manifest["observations"]}
    if len(observations) != len(manifest["observations"]):
        raise ValueError("Duplicate manifest observation ID")
    sites = {s["id"]: s for s in manifest["sites"]}
    seen, rows = set(), []
    for review in reviews:
        if review["processing_sha256"] != manifest["processing_sha256"]:
            raise ValueError("Review processing version mismatch")
        observation = observations[review["observation_id"]]
        site = sites[observation["site"]]
        regions = {r["id"]: r for r in site["regions"]}
        region = regions[review["region_id"]]
        key = (observation["id"], region["id"])
        if key in seen:
            raise ValueError("Duplicate observation/region review")
        seen.add(key)
        if (
            review["acquired_at"] != observation["acquired_at"]
            or not review["rationale"].strip()
        ):
            raise ValueError("Review time mismatch or missing rationale")
        count = review["vessels_alongside"]
        if count is not None and (type(count) is not int or count < 0):
            raise ValueError("Count must be a nonnegative integer or null")
        if review["status"] not in {"counted", "uncertain", "unusable"}:
            raise ValueError("Invalid review status")
        if (review["status"] == "counted") != (count is not None):
            raise ValueError("Only a complete counted review may have a numeric count")
        grid = Grid(tuple(site["bbox"]), 10, site["crs"])
        mask = geometry_mask(
            [
                transform_geom(
                    "EPSG:4326", grid.crs, box(*region["bbox"]).__geo_interface__
                )
            ],
            grid.shape,
            grid.transform,
            invert=True,
        )
        with np.load(Path(observation["directory"]) / "coverage.npz") as coverage:
            clear_fraction = float(coverage["clear"][mask].mean())
        if count is not None and clear_fraction < 0.95:
            raise ValueError("Count requires >=95% valid/clear review-region coverage")
        attributes = {a["Name"]: a["Value"] for a in observation["attributes"]}
        geometry = [
            observation["sensor"],
            attributes.get("relativeOrbitNumber"),
            attributes.get("orbitDirection"),
        ]
        rows.append(
            {
                **review,
                "site": site["id"],
                "sensor": observation["sensor"],
                "geometry": geometry,
                "clear_fraction": clear_fraction,
                "provenance": "agent visual interpretation; provisional, not ground truth",
            }
        )
    # Multiple tiles from one pass must not create extra observations or silently disagree.
    daily = defaultdict(list)
    for row in rows:
        key = (row["region_id"], tuple(row["geometry"]), row["acquired_at"][:10])
        if row["vessels_alongside"] is not None:
            daily[key].append(row["vessels_alongside"])
    points = []
    for (region, geometry, day), counts in sorted(daily.items()):
        if len(set(counts)) > 1:
            raise ValueError(
                "Conflicting same-day counts; adjudicate before aggregation"
            )
        points.append(
            {
                "region_id": region,
                "geometry": list(geometry),
                "date": day,
                "vessels_alongside": counts[0],
            }
        )
    for point in points:
        end = datetime.fromisoformat(point["date"])
        window = [
            p
            for p in points
            if p["region_id"] == point["region_id"]
            and p["geometry"] == point["geometry"]
            and end - timedelta(days=7) < datetime.fromisoformat(p["date"]) <= end
        ]
        point["observed_days_7d"] = len(window)
        point["observed_day_mean_7d"] = sum(
            p["vessels_alongside"] for p in window
        ) / len(window)
    return {
        "source_generated_at": manifest["generated_at"],
        "reviews": rows,
        "points": points,
        "reviewed_region_observations": len(seen),
        "total_region_observations": sum(
            len(sites[o["site"]]["regions"]) for o in observations.values()
        ),
        "method": "Large merchant hulls alongside the specified structure; excludes small service craft. Seven-day mean of observed days, separated by sensor/orbit/direction; missing days excluded, never zero or interpolated. Occupancy is not cargo, exports or throughput.",
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--reviews", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    report = summarize(
        json.loads(args.manifest.read_text()),
        [
            json.loads(line)
            for line in args.reviews.read_text().splitlines()
            if line.strip()
        ],
    )
    write_json(args.output, report)


if __name__ == "__main__":
    main()
