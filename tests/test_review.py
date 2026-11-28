from copy import deepcopy

import pytest

from imagery import Grid
from review import coverage
from views import locate


def test_review_requires_matching_source_coordinates_and_real_evidence(tmp_path):
    evidence = tmp_path / "crop.png"
    evidence.write_bytes(b"evidence")
    candidate = {"id": 1, "row": 100, "col": 200}
    result = {
        "tile": 55,
        "id": "source",
        "acquired_at": "2026-10-16T02:00:00Z",
        "bbox": [56.1, 25.8, 56.8, 26.5],
        "candidates": [candidate],
        "searched_water_km2": 100,
    }
    report = {"generated_at": "now", "radar": [result], "optical": []}
    lon, lat = locate(Grid(tuple(result["bbox"])), candidate)
    record = {
        "id": "T055:C001",
        "product_id": "source",
        "acquired_at": result["acquired_at"],
        "center_row_col": [100, 200],
        "longitude": lon,
        "latitude": lat,
        "object_class": "unresolved",
        "reason": "Point reflector only.",
        "crop": str(evidence),
        "review_sheet": str(evidence),
        "context": str(evidence),
    }
    assert coverage(report, [record], [])["radar_classified"] == 1
    assert coverage(report, [], [])["radar_unclassified"] == 1
    for field, value in [
        ("product_id", "different-source"),
        ("longitude", lon + 0.01),
        ("center_row_col", [101, 200]),
    ]:
        changed = deepcopy(record)
        changed[field] = value
        with pytest.raises(ValueError, match="mismatch"):
            coverage(report, [changed], [])
    with pytest.raises(ValueError, match="Duplicate"):
        coverage(report, [record, record], [])
    evidence.unlink()
    with pytest.raises(ValueError, match="Missing reviewed evidence"):
        coverage(report, [record], [])
