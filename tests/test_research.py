import io
import json
import xml.etree.ElementTree as ET
from datetime import date, timedelta
from pathlib import Path

import numpy as np
import pytest
from shapely.geometry import box
from shapely.ops import unary_union

import acquire
from brief import presence_days, table, weekly_change
from imagery import Grid, calibrate, detect, tiles
from refresh import select_product


def vectors(tag, field, value):
    return "".join(
        f"<{tag}><line>{i}</line><pixel>0 10</pixel><{field}>{value} {value}</{field}></{tag}>"
        for i in [0, 10]
    )


def test_calibration_and_noise_are_power_domain_operations():
    cal = ET.fromstring(
        "<calibration>"
        + vectors("calibrationVector", "sigmaNought", 2)
        + "</calibration>"
    )
    noise = ET.fromstring(
        "<noise>"
        + vectors("noiseRangeVector", "noiseRangeLut", 4)
        + """<noiseAzimuthVector>
      <firstAzimuthLine>0</firstAzimuthLine><lastAzimuthLine>10</lastAzimuthLine>
      <firstRangeSample>0</firstRangeSample><lastRangeSample>10</lastRangeSample>
      <line>0 10</line><noiseAzimuthLut>2 2</noiseAzimuthLut>
    </noiseAzimuthVector></noise>"""
    )
    amplitude = np.array([[10, 0], [10, 10]], dtype=np.uint16)
    result, valid = calibrate(
        amplitude, cal, noise, np.array([0, 5]), np.array([0, 5]), False
    )
    np.testing.assert_array_equal(result, [[23, 0], [23, 23]])
    assert not valid[0, 1]
    result, _ = calibrate(
        amplitude, cal, noise, np.array([0, 5]), np.array([0, 5]), True
    )
    assert result[0, 0] == 25  # Already-denoised products must not be denoised twice.


def test_detection_rejects_land_and_missing_training_data():
    power = np.full((150, 150), 0.001, dtype=np.float32)
    power[65:69, 65:75] = 1
    water = np.ones_like(power, dtype=bool)
    valid = water.copy()
    found, _ = detect(power, water, valid)
    assert len(found) == 1
    assert found[0]["response_extent_m"] == 200
    water[60:80, 60:80] = False
    assert detect(power, water, valid)[0] == []
    water[:] = True
    valid[60, 60] = False
    assert detect(power, water, valid)[0] == []


def test_negative_denoised_water_is_not_missing_coverage():
    power = np.full((100, 100), -0.0001, dtype=np.float32)
    mask = np.ones_like(power, dtype=bool)
    found, eligible = detect(power, mask, mask)
    assert found == []
    assert eligible[50, 50]
    assert not eligible[0, 0]


def test_validate_portwatch_enforces_chokepoint_dates_and_counts():
    valid = {
        "features": [
            {
                "attributes": {
                    "date": "2026-10-17",
                    "portid": "chokepoint6",
                    "n_tanker": 12,
                    "n_total": 30,
                }
            }
        ]
    }
    assert len(acquire.validate_portwatch(valid)) == 1
    with pytest.raises(ValueError, match="error"):
        acquire.validate_portwatch({"error": {"code": 500}})
    with pytest.raises(ValueError, match="chokepoint"):
        acquire.validate_portwatch(
            {
                "features": [
                    {
                        "attributes": {
                            "date": "2026-10-17",
                            "portid": "other",
                            "n_tanker": 1,
                            "n_total": 2,
                        }
                    }
                ]
            }
        )
    with pytest.raises(ValueError, match="vessel count"):
        acquire.validate_portwatch(
            {
                "features": [
                    {
                        "attributes": {
                            "date": "2026-10-17",
                            "portid": "chokepoint6",
                            "n_tanker": -1,
                            "n_total": 2,
                        }
                    }
                ]
            }
        )


def test_weekly_comparison_requires_complete_dates_and_counts():
    rows = [
        {"date": str(date(2025, 1, 1) + timedelta(days=i)), "n_tanker": 2}
        for i in range(14)
    ]
    assert weekly_change(rows)["change_pct"] == 0
    rows[2]["date"] = rows[1]["date"]
    assert weekly_change(rows) is None
    rows[2]["date"] = "2025-01-03"
    rows[2]["n_tanker"] = None
    assert weekly_change(rows) is None


def test_gfw_null_is_no_observations_not_zero_activity():
    assert (
        presence_days({"report": {"entries": [{"public-global-presence:v4.0": None}]}})
        == {}
    )
    data = {
        "report": {
            "entries": [
                {
                    "public-global-presence:v4.0": [
                        {"date": "2025-01-01", "hours": 3, "vesselIDs": 2},
                        {"date": "2025-01-01", "hours": 4, "vesselIDs": 2},
                    ]
                }
            ]
        }
    }
    assert presence_days(data) == {"2025-01-01": 7}
    data["report"]["entries"][0]["public-global-presence:v4.0"][0]["hours"] = float(
        "nan"
    )
    with pytest.raises(ValueError):
        presence_days(data)


def test_tiles_cover_full_extent_without_overlap():
    footprints = [box(*g.bbox) for g in tiles()]
    merged = unary_union(footprints)
    assert merged.equals(box(*acquire.BBOX))
    assert sum(p.area for p in footprints) == pytest.approx(merged.area)
    assert all(max(g.shape) < 4500 for g in tiles())


def test_selection_prefers_newest_sufficient_coverage():
    grid = Grid((50, 27, 50.7, 27.7), 1000)
    water = np.ones(grid.shape, dtype=bool)
    partial = {
        "GeoFootprint": box(50, 27, 50.1, 27.7).__geo_interface__,
        "Id": "new-partial",
    }
    complete = {
        "GeoFootprint": box(49, 26, 52, 29).__geo_interface__,
        "Id": "older-complete",
    }
    product, fraction = select_product([partial, complete], grid, water)
    assert product["Id"] == "older-complete"
    assert fraction > 0.99


def test_http_cache_preserves_raw_versions_and_does_not_store_token(
    tmp_path, monkeypatch
):
    client = acquire.Client.__new__(acquire.Client)
    client.cache, client.receipts, client.bytes, client.budget = tmp_path, [], 0, 10000
    responses = iter([b"first", b"second"])
    monkeypatch.setattr(
        acquire.urllib.request, "urlopen", lambda *a, **k: io.BytesIO(next(responses))
    )
    one = client.http("https://example.test/data", token="secret", limit=100)
    cached = client.http("https://example.test/data", token="secret", limit=100)
    assert one == cached
    assert client.bytes == 5
    two = client.http("https://example.test/data", token="secret", ttl=0, limit=100)
    assert one.read_bytes() == b"first"
    assert two.read_bytes() == b"second"
    assert "secret" not in json.dumps(client.receipts)
    assert client.bytes == 11


def test_transfer_limit_never_leaves_a_successful_cache_entry(tmp_path):
    client = acquire.Client.__new__(acquire.Client)
    client.bytes, client.budget = 0, 10
    target = tmp_path / "result"
    with pytest.raises(ValueError):
        client.read(io.BytesIO(b"123456"), target, 5)
    assert not target.exists()
    assert not list(tmp_path.glob("*.part"))


def test_html_escapes_source_text():
    rendered = table(["Title"], [["<script>alert(1)</script>"]])
    assert "<script>" not in rendered
    assert "&lt;script&gt;" in rendered


def test_coastal_water_visible_but_excluded_from_offshore_screen(tmp_path, monkeypatch):
    import hashlib
    import zipfile

    import shapefile
    from rasterio.transform import rowcol
    from rasterio.warp import transform

    import imagery

    prefix = tmp_path / "island"
    with shapefile.Writer(str(prefix)) as writer:
        writer.field("name", "C")
        writer.poly(
            [[[50.2, 28.8], [50.2, 29.0], [50.4, 29.0], [50.4, 28.8], [50.2, 28.8]]]
        )
        writer.record("island")
    archive = tmp_path / "coast.zip"
    with zipfile.ZipFile(archive, "w") as bundle:
        for ext in ("shp", "shx", "dbf"):
            bundle.write(prefix.with_suffix("." + ext), "GSHHS_shp/h/GSHHS_h_L1." + ext)
    monkeypatch.setattr(
        imagery, "COAST_SHA256", hashlib.sha256(archive.read_bytes()).hexdigest()
    )

    class Client:
        def http(self, *args, **kwargs):
            return archive

    grid = Grid((49.8, 28.6, 50.5, 29.3), 100)
    water = imagery.water_mask(Client(), grid)
    offshore = imagery.water_mask(Client(), grid, buffer_m=300)
    for lon, lat, expected, screened in [
        (50, 28.9, True, True),
        (50.3, 28.9, False, False),
        (50.199, 28.9, True, False),
        (50.19, 28.9, True, True),
    ]:
        x, y = transform("EPSG:4326", imagery.CRS, [lon], [lat])
        r, c = rowcol(grid.transform, x[0], y[0])
        assert bool(water[r, c]) is expected
        assert bool(offshore[r, c]) is screened
    imagery.coastal_land.cache_clear()


def test_gallery_images_resolve_through_latest_alias(tmp_path):
    from urllib.parse import urljoin, urlparse

    from bs4 import BeautifulSoup

    from brief import render

    run = tmp_path / "runs" / "example"
    run.mkdir(parents=True)
    processed = tmp_path / "cache" / "processed" / "example"
    processed.mkdir(parents=True)
    (processed / "overview.png").write_bytes(b"image fixture")
    report = {
        "generated_at": "2026-10-17T00:00:00Z",
        "radar": [],
        "tiles": [],
        "errors": {},
        "download_bytes": 0,
        "optical": [
            {
                "directory": str(processed),
                "tile": 1,
                "acquired_at": "2026-10-16T00:00:00Z",
                "product": "example",
                "method": "example",
                "limitations": "example",
                "water_km2": 1,
                "water_coverage_fraction": 1,
                "cloud_shadow_fraction_of_observed_water": 0,
            }
        ],
    }
    render(report, run)
    latest = tmp_path / "latest"
    latest.symlink_to(run, target_is_directory=True)
    source = BeautifulSoup((run / "index.html").read_text(), "html.parser").select_one(
        "img"
    )["src"]
    for directory in (run, latest):
        resolved = Path(
            urlparse(urljoin((directory / "index.html").as_uri(), source)).path
        )
        assert resolved.read_bytes() == b"image fixture"
