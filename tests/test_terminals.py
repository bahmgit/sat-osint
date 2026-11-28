import copy
import json

import numpy as np
import pytest
from rasterio.warp import transform
from shapely.geometry import box

from acquire import Client
from imagery import Grid, warp
from terminal_review import summarize
from terminals import observations


def test_yanbu_grid_and_warp_preserve_native_projected_location():
    grid = Grid((38.40, 23.80, 38.41, 23.81), 10, "EPSG:32637")
    data = np.full(grid.shape, 15, dtype=np.float32)
    np.testing.assert_allclose(warp(data, grid.transform, grid.crs, grid=grid), data)
    x, y = grid.transform @ (grid.shape[1] / 2, grid.shape[0] / 2)
    lon, lat = transform(grid.crs, "EPSG:4326", [x], [y])
    assert 38.40 < lon[0] < 38.41 and 23.80 < lat[0] < 23.81


def test_terminal_catalogue_uses_requested_bounds_and_end(tmp_path):
    client = Client.__new__(Client)
    response = tmp_path / "response.json"
    response.write_text('{"value": []}')
    calls = []

    def http(url, *, params):
        calls.append(params)
        return response

    client.http = http
    assert (
        client.catalogue(
            "SENTINEL-2",
            "2026-10-01T00:00:00Z",
            bbox=(38, 23, 39, 24),
            end="2026-10-18T00:00:00Z",
        )
        == []
    )
    assert "38 23,39 23,39 24,38 24,38 23" in calls[0]["$filter"]
    assert "ContentDate/Start lt 2026-10-18" in calls[0]["$filter"]


def test_reprocessed_scene_is_not_extra_occupancy_but_adjacent_tiles_retained():
    product = {
        "Id": "old",
        "Name": "S2A_MSIL2A_A_N_R_T37QDG_X",
        "ContentDate": {"Start": "a", "End": "b"},
        "GeoFootprint": box(38, 23, 39, 24).__geo_interface__,
        "PublicationDate": "1",
    }
    replacement = {**product, "Id": "new", "PublicationDate": "2"}
    adjacent = {**product, "Id": "adjacent", "Name": "S2A_MSIL2A_A_N_R_T37QDH_X"}
    assert {
        p["Id"]
        for p in observations(
            [product, replacement, adjacent], (38.1, 23.1, 38.2, 23.2)
        )
    } == {"new", "adjacent"}


def fixture(tmp_path):
    site = {
        "id": "s",
        "bbox": [38.40, 23.80, 38.41, 23.81],
        "crs": "EPSG:32637",
        "regions": [{"id": "r", "bbox": [38.40, 23.80, 38.41, 23.81]}],
    }
    grid = Grid(tuple(site["bbox"]), 10, site["crs"])
    np.savez(tmp_path / "coverage.npz", clear=np.ones(grid.shape, dtype=bool))
    report = {
        "generated_at": "now",
        "processing_sha256": "test",
        "sites": [site],
        "observations": [],
    }
    reviews = []
    for day, count in [(1, 4), (3, None), (6, 2)]:
        time = f"2026-10-{day:02}T07:00:00Z"
        report["observations"].append(
            {
                "id": str(day),
                "site": "s",
                "sensor": "optical",
                "acquired_at": time,
                "attributes": [],
                "directory": str(tmp_path),
            }
        )
        reviews.append(
            {
                "observation_id": str(day),
                "processing_sha256": "test",
                "region_id": "r",
                "acquired_at": time,
                "vessels_alongside": count,
                "status": "uncertain" if count is None else "counted",
                "rationale": "Visual review",
            }
        )
    return report, reviews


def test_missing_and_uncertain_days_are_not_zero_and_duplicates_not_weighted(tmp_path):
    report, reviews = fixture(tmp_path)
    result = summarize(report, reviews)
    assert result["points"][-1]["observed_day_mean_7d"] == 3
    assert result["points"][-1]["observed_days_7d"] == 2
    with pytest.raises(ValueError, match="Duplicate"):
        summarize(report, reviews + [reviews[0]])
    bad = copy.deepcopy(reviews)
    bad[1]["vessels_alongside"] = 0
    with pytest.raises(ValueError, match="complete counted"):
        summarize(report, bad)


def test_partial_coverage_cannot_be_complete_count(tmp_path):
    report, reviews = fixture(tmp_path)
    grid = Grid(tuple(report["sites"][0]["bbox"]), 10, "EPSG:32637")
    np.savez(tmp_path / "coverage.npz", clear=np.zeros(grid.shape, dtype=bool))
    with pytest.raises(ValueError, match="coverage"):
        summarize(report, reviews)
    # The report remains JSON serializable with honest null abstentions.
    for review in reviews:
        review.update(status="unusable", vessels_alongside=None)
    assert json.loads(json.dumps(summarize(report, reviews)))["points"] == []
